package netvue

import (
	"context"
	"errors"
	"slices"
	"sync/atomic"
	"testing"
	"time"

	"github.com/bluenviron/mediacommon/v2/pkg/codecs/h264"
	"github.com/mtx26/netvue-ha/internal/netvue/netvuetest"
)

// deltaCountingPublisher publishes everything and counts P frames.
type deltaCountingPublisher struct {
	frames atomic.Uint64
	deltas atomic.Uint64
	bytes  atomic.Uint64
}

func (p *deltaCountingPublisher) Push(accessUnit []byte, _ uint32) error {
	var annexB h264.AnnexB
	if err := annexB.Unmarshal(accessUnit); err != nil {
		return err
	}
	if info, err := inspectH264AccessUnit(annexB, nil, nil); err == nil && info.hasVCL && !info.hasIDR {
		p.deltas.Add(1)
	}
	p.frames.Add(1)
	p.bytes.Add(uint64(len(accessUnit)))
	return nil
}
func (p *deltaCountingPublisher) ExpectAudio()                                 {}
func (p *deltaCountingPublisher) PushAudio(audioFrame, *audioParameters) error { return nil }
func (p *deltaCountingPublisher) PublishedFrames() uint64                      { return p.frames.Load() }
func (p *deltaCountingPublisher) CurrentPublicationFrames() uint64             { return p.frames.Load() }
func (p *deltaCountingPublisher) Generation() uint64                           { return 1 }
func (p *deltaCountingPublisher) Resolution() (int, int)                       { return 640, 360 }

type congestionCase struct {
	camera    *netvuetest.Camera
	publisher *deltaCountingPublisher
	done      chan struct{} // closed when the session ends, after err is set
	err       error
	ctx       context.Context
}

// startCongestionCase runs one real LIVE receiver against the simulator with
// a short keyframe-only delay; degraded, the camera sends a keyframe per 100 ms.
func startCongestionCase(t *testing.T, audio bool, live *LiveTalkback, observe func(SessionEvent)) *congestionCase {
	t.Helper()
	previous := keyframeOnlyDelay
	keyframeOnlyDelay = 250 * time.Millisecond
	t.Cleanup(func() { keyframeOnlyDelay = previous })
	camera := netvuetest.Start(t, netvuetest.Options{
		Host: netvuetest.AllocHost(simulatorGroup), Audio: audio, FrameInterval: 10 * time.Millisecond,
	})
	ctx := simulatorContext(t, 20*time.Second)
	ctx, cancel := context.WithCancel(ctx)
	conn, device, err := connectCamera(ctx, "127.0.0.1", camera.Host(), nil, nil, false)
	if err != nil {
		t.Fatal(err)
	}
	if err := sendLiveRequestChannels(ctx, conn, device.audio, QualityHD); err != nil {
		t.Fatal(err)
	}
	c := &congestionCase{camera: camera, publisher: &deltaCountingPublisher{}, done: make(chan struct{}), ctx: ctx}
	go func() {
		c.err = receiveLiveObserved(ctx, conn, c.publisher, 2*time.Second, 3*time.Second, device.audio, nil, live, observe, QualityHD)
		close(c.done)
	}()
	t.Cleanup(func() {
		cancel()
		<-c.done
		_ = conn.Close()
	})
	c.waitDeltas(t, 5)
	return c
}

func (c *congestionCase) waitLiveRequests(t *testing.T, n int) {
	t.Helper()
	if err := c.camera.Wait(c.ctx, "LIVE requests", func(s netvuetest.Snapshot) bool { return s.LiveRequests >= n }); err != nil {
		t.Fatalf("%v (state %+v)", err, c.camera.State())
	}
}

// waitDeltas waits until n more P frames reach the publisher.
func (c *congestionCase) waitDeltas(t *testing.T, n uint64) {
	t.Helper()
	target := c.publisher.deltas.Load() + n
	for c.publisher.deltas.Load() < target {
		select {
		case <-c.done:
			t.Fatalf("session ended while waiting for P frames: %v", c.err)
		case <-c.ctx.Done():
			t.Fatal("no P frames before deadline")
		case <-time.After(10 * time.Millisecond):
		}
	}
}

func TestLiveReselectionRestoresPFramesAfterKeyframesOnly(t *testing.T) {
	c := startCongestionCase(t, false, nil, nil)
	c.camera.Degrade("keyframes", false)
	c.waitLiveRequests(t, 2)
	c.waitDeltas(t, 20)
	if s := c.camera.State(); s.LiveRequests != 2 || !slices.Equal(s.Qualities, []int{QualityHD, QualityHD}) {
		t.Fatalf("LIVE requests = %d with qualities %v, want one re-selection at the same quality", s.LiveRequests, s.Qualities)
	}
}

func TestLiveReselectionAfterVideoLossWithHeartbeatBurst(t *testing.T) {
	c := startCongestionCase(t, false, nil, nil)
	// No video and a Q15 burst: tolerated, and not yet a reason to re-select.
	c.camera.Degrade("no-video", true)
	time.Sleep(time.Second)
	select {
	case <-c.done:
		t.Fatalf("Q15 burst ended the session: %v", c.err)
	default:
	}
	if s := c.camera.State(); s.LiveRequests != 1 || len(s.ProtocolError) != 0 {
		t.Fatalf("state during Q15 burst: %+v", s)
	}
	// Phase 71: the video then comes back as keyframes only.
	c.camera.Degrade("keyframes", false)
	c.waitLiveRequests(t, 2)
	c.waitDeltas(t, 20)
}

func TestLiveStaticSceneKeepsSessionWithoutReselection(t *testing.T) {
	c := startCongestionCase(t, false, nil, nil)
	// The fixture is a static scene: tiny skip P frames between IDRs.
	time.Sleep(time.Second)
	if s := c.camera.State(); s.LiveRequests != 1 {
		t.Fatalf("static scene triggered %d LIVE requests", s.LiveRequests)
	}
}

// waitInterrupted waits for the session to end with a retryable interruption.
func (c *congestionCase) waitInterrupted(t *testing.T) {
	t.Helper()
	select {
	case <-c.done:
		if !errors.Is(c.err, ErrStreamInterrupted) || !retryableSessionError(c.err) {
			t.Fatalf("session ended with %v, want a retryable stream interruption", c.err)
		}
	case <-c.ctx.Done():
		t.Fatal("session kept running in keyframe-only mode")
	}
}

func TestLiveIneffectiveReselectionDelegatesToReconnection(t *testing.T) {
	c := startCongestionCase(t, false, nil, nil)
	c.camera.Degrade("keyframes", true)
	c.waitInterrupted(t)
	if s := c.camera.State(); s.LiveRequests != 1+maxReselections {
		t.Fatalf("LIVE requests = %d, want %d bounded re-selections", s.LiveRequests, maxReselections)
	}
}

// A refused re-selection must not stop the camera for good: the supervisor
// only retries a stream interruption.
func TestLiveRejectedReselectionDelegatesToReconnection(t *testing.T) {
	c := startCongestionCase(t, true, nil, nil)
	if err := c.camera.FailNext("live", "rejected-result"); err != nil {
		t.Fatal(err)
	}
	c.camera.Degrade("keyframes", true)
	c.waitInterrupted(t)
}

// An AUTO resolution change sends up to three IDRs within a second, then P
// frames (measured): not a degradation.
func TestLiveKeyframeBurstIsNotADegradation(t *testing.T) {
	c := startCongestionCase(t, false, nil, nil)
	frames := netvuetest.SolidH264(64, 64, 0, 0, 255, 10)
	c.camera.SetVideo(append([]netvuetest.Frame{frames[0], frames[0], frames[0]}, frames...))
	c.waitDeltas(t, 100) // about eight bursts, well over the keyframe-only delay
	if s := c.camera.State(); s.LiveRequests != 1 {
		t.Fatalf("keyframe burst triggered %d LIVE requests", s.LiveRequests)
	}
}

func TestLiveReselectionRepeatsForEachDegradation(t *testing.T) {
	c := startCongestionCase(t, false, nil, nil)
	for requests := 2; requests <= 4; requests++ {
		c.camera.Degrade("keyframes", false)
		c.waitLiveRequests(t, requests)
		c.waitDeltas(t, 20)
	}
	if s := c.camera.State(); s.LiveRequests != 4 {
		t.Fatalf("LIVE requests = %d, want one per degradation", s.LiveRequests)
	}
}

func TestLiveReselectionKeepsActiveTalkback(t *testing.T) {
	live := NewLiveTalkback()
	c := startCongestionCase(t, true, live, nil)
	stream, err := live.Open(c.ctx)
	if err != nil {
		t.Fatal(err)
	}
	c.camera.Degrade("keyframes", false)
	c.waitLiveRequests(t, 2)
	c.waitDeltas(t, 20)
	select {
	case <-stream.Done():
		t.Fatalf("re-selection ended the talkback: %v", stream.Err())
	default:
	}
	before := c.camera.State().TalkFrames
	if err := stream.WriteADTS(c.ctx, netvuetest.SilentADTS(8000, 1, 1)[0]); err != nil {
		t.Fatal(err)
	}
	if err := c.camera.Wait(c.ctx, "talk frame", func(s netvuetest.Snapshot) bool { return s.TalkFrames > before }); err != nil {
		t.Fatal(err)
	}
	if s := c.camera.State(); len(s.Directions) != 2 || s.Directions[0] != 1 || s.Directions[1] != 3 || len(s.ProtocolError) != 0 {
		t.Fatalf("state = %+v, want receive then talk only and no protocol error", s)
	}
}

func TestLiveObservationReportsFrameRateAndBitrate(t *testing.T) {
	events := make(chan SessionEvent, 64)
	c := startCongestionCase(t, false, nil, func(event SessionEvent) {
		if event.FrameRate > 0 {
			select {
			case events <- event:
			default:
			}
		}
	})
	select {
	case event := <-events:
		// 10 ms frames: about 100 frames per second.
		if event.FrameRate < 50 || event.FrameRate > 150 {
			t.Fatalf("frame rate = %.1f, want about 100", event.FrameRate)
		}
		// The bitrate counts the access units the camera sent over the same interval.
		meanBytes := float64(c.publisher.bytes.Load()) / float64(c.publisher.frames.Load())
		want := event.FrameRate * meanBytes * 8 / 1000
		if event.BitrateKbps < want/2 || event.BitrateKbps > want*2 {
			t.Fatalf("bitrate = %.1f kbit/s, want about %.1f", event.BitrateKbps, want)
		}
		if event.Width != 640 || event.Height != 360 {
			t.Fatalf("resolution = %dx%d, want the publisher's 640x360", event.Width, event.Height)
		}
	case <-c.ctx.Done():
		t.Fatal("no frame rate observed")
	}
}
