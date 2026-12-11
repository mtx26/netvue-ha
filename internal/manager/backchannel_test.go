package manager

import (
	"context"
	"log/slog"
	"net"
	"slices"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/bluenviron/gortsplib/v5"
	"github.com/bluenviron/gortsplib/v5/pkg/base"
	"github.com/bluenviron/gortsplib/v5/pkg/description"
	"github.com/bluenviron/gortsplib/v5/pkg/format"
	"github.com/mtx26/netvue-ha/internal/netvue"
	"github.com/mtx26/netvue-ha/internal/netvue/netvuetest"
	"github.com/pion/rtp"
)

// Loopback group of this package's simulated cameras (see netvuetest.AllocHost).
const managerCameraGroup = 23

func shortTalkTimers(t *testing.T, silence, maxDuration time.Duration) {
	t.Helper()
	oldSilence, oldMax, oldVoice := talkSilence, talkMaxDuration, talkVoiceFrames
	talkSilence, talkMaxDuration, talkVoiceFrames = silence, maxDuration, 1
	t.Cleanup(func() { talkSilence, talkMaxDuration, talkVoiceFrames = oldSilence, oldMax, oldVoice })
}

// fakeTalk records each speech: the packets its conversion read and how it ended.
type fakeTalk struct {
	mu       sync.Mutex
	openErr  error
	opens    int
	speeches [][]uint16
	ended    chan int // number of the speech whose sink was closed or whose open failed
}

func newFakeTalk(t *testing.T) (*fakeTalk, *backchannelTalk) {
	fake := &fakeTalk{ended: make(chan int, 16)}
	talk := newBackchannelTalk(context.Background(), slog.Default(),
		func(context.Context) (talkSink, error) {
			fake.mu.Lock()
			defer fake.mu.Unlock()
			fake.opens++
			if fake.openErr != nil {
				fake.ended <- fake.opens
				return nil, fake.openErr
			}
			fake.speeches = append(fake.speeches, nil)
			return &fakeTalkSink{fake: fake, speech: fake.opens}, nil
		},
		func(ctx context.Context, source rtpAudioReader, _ talkSink) error {
			for {
				packet, err := source.ReadRTP(ctx)
				if err != nil {
					return nil
				}
				fake.mu.Lock()
				last := len(fake.speeches) - 1
				fake.speeches[last] = append(fake.speeches[last], packet.SequenceNumber)
				fake.mu.Unlock()
			}
		})
	t.Cleanup(talk.close)
	return fake, talk
}

func (fake *fakeTalk) state() (int, [][]uint16) {
	fake.mu.Lock()
	defer fake.mu.Unlock()
	speeches := make([][]uint16, len(fake.speeches))
	for i, speech := range fake.speeches {
		speeches[i] = slices.Clone(speech)
	}
	return fake.opens, speeches
}

func (fake *fakeTalk) waitEnd(t *testing.T, speech int) {
	t.Helper()
	select {
	case got := <-fake.ended:
		if got != speech {
			t.Fatalf("speech %d ended, want %d", got, speech)
		}
	case <-time.After(2 * time.Second):
		t.Fatalf("speech %d did not end", speech)
	}
}

// waitIdle waits for the worker to release the speaker: the sink closes just before.
func waitIdle(t *testing.T, talk *backchannelTalk) {
	t.Helper()
	for deadline := time.Now().Add(2 * time.Second); ; time.Sleep(time.Millisecond) {
		talk.mu.Lock()
		idle := talk.speaker == nil
		talk.mu.Unlock()
		if idle {
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("the speaker was not released")
		}
	}
}

type fakeTalkSink struct {
	fake   *fakeTalk
	speech int
}

func (*fakeTalkSink) AudioFormat() (int, int)                 { return 8000, 1 }
func (*fakeTalkSink) WriteADTS(context.Context, []byte) error { return nil }
func (s *fakeTalkSink) Close(context.Context) error {
	s.fake.ended <- s.speech
	return nil
}

// opusPacket carries a payload of its own: identical frames are silence.
func opusPacket(sequence uint16) *rtp.Packet {
	return &rtp.Packet{Header: rtp.Header{Version: 2, PayloadType: 111, SequenceNumber: sequence},
		Payload: []byte{0x78, byte(sequence >> 8), byte(sequence), 0x03}}
}

// Measured through go2rtc: a muted browser microphone keeps sending the same
// Opus frame 50 times a second, after a few distinct frames at the call start.
func TestBackchannelTalkIgnoresMutedMicrophone(t *testing.T) {
	shortTalkTimers(t, 150*time.Millisecond, time.Minute)
	talkVoiceFrames = 10
	fake, talk := newFakeTalk(t)
	sequence := uint16(0)
	muted := func(duration time.Duration) {
		for end := time.Now().Add(duration); time.Now().Before(end); time.Sleep(10 * time.Millisecond) {
			packet := opusPacket(sequence)
			packet.Payload = []byte{0x78, 0x07, 0xc9, 0x79}
			talk.deliver("browser", packet)
			sequence++
		}
	}
	for range 4 { // encoder start
		talk.deliver("browser", opusPacket(sequence))
		sequence++
	}
	muted(300 * time.Millisecond)
	if opens, _ := fake.state(); opens != 0 {
		t.Fatalf("opens = %d with a muted microphone", opens)
	}
	voice := sequence
	for range 15 {
		talk.deliver("browser", opusPacket(sequence))
		sequence++
	}
	start := time.Now()
	muted(400 * time.Millisecond)
	fake.waitEnd(t, 1)
	if elapsed := time.Since(start); elapsed > time.Second {
		t.Fatalf("speech ended after %v; muted frames must not hold it", elapsed)
	}
	// Speech opens on the tenth voice frame; the first silent frame differs from
	// the last voice frame and passes too.
	if opens, speeches := fake.state(); opens != 1 ||
		!slices.Equal(speeches[0], []uint16{voice + 9, voice + 10, voice + 11, voice + 12, voice + 13, voice + 14, voice + 15}) {
		t.Fatalf("opens = %d, speeches = %v; want the voice from its tenth frame", opens, speeches)
	}
}

// A speech ended by the absence of packets must not lend its voice frames to
// the next sender: a muted microphone joining later must not open a speech.
func TestBackchannelTalkCountsVoiceAfresh(t *testing.T) {
	shortTalkTimers(t, 100*time.Millisecond, time.Minute)
	talkVoiceFrames = 10
	fake, talk := newFakeTalk(t)
	for sequence := range uint16(15) {
		talk.deliver("first", opusPacket(sequence))
	}
	fake.waitEnd(t, 1)
	waitIdle(t, talk)
	for sequence := range uint16(3) { // the call start of a muted microphone
		talk.deliver("second", opusPacket(100+sequence))
	}
	for range 20 {
		packet := opusPacket(200)
		packet.Payload = []byte{0x78, 0x07, 0xc9, 0x79}
		talk.deliver("second", packet)
	}
	time.Sleep(200 * time.Millisecond)
	if opens, _ := fake.state(); opens != 1 {
		t.Fatalf("opens = %d: the muted microphone opened a speech", opens)
	}
}

func TestBackchannelTalkOpensOnFirstPacketAndClosesAfterSilence(t *testing.T) {
	shortTalkTimers(t, 100*time.Millisecond, time.Minute)
	fake, talk := newFakeTalk(t)
	for sequence := range uint16(3) {
		talk.deliver("speaker", opusPacket(sequence))
	}
	fake.waitEnd(t, 1)
	if opens, speeches := fake.state(); opens != 1 || !slices.Equal(speeches[0], []uint16{0, 1, 2}) {
		t.Fatalf("opens = %d, speeches = %v; want one speech with the three packets", opens, speeches)
	}
	// After the pause, the next packet opens a new speech.
	waitIdle(t, talk)
	talk.deliver("speaker", opusPacket(10))
	fake.waitEnd(t, 2)
	if opens, speeches := fake.state(); opens != 2 || !slices.Equal(speeches[1], []uint16{10}) {
		t.Fatalf("opens = %d, speeches = %v", opens, speeches)
	}
}

func TestBackchannelTalkHasOneSpeakerAtATime(t *testing.T) {
	shortTalkTimers(t, 150*time.Millisecond, time.Minute)
	fake, talk := newFakeTalk(t)
	talk.deliver("first", opusPacket(1))
	talk.deliver("second", opusPacket(100))
	talk.deliver("first", opusPacket(2))
	talk.deliver("second", opusPacket(101))
	fake.waitEnd(t, 1)
	waitIdle(t, talk)
	talk.deliver("second", opusPacket(102))
	fake.waitEnd(t, 2)
	if opens, speeches := fake.state(); opens != 2 ||
		!slices.Equal(speeches[0], []uint16{1, 2}) || !slices.Equal(speeches[1], []uint16{102}) {
		t.Fatalf("opens = %d, speeches = %v; the second speaker must wait for the first one's pause", opens, speeches)
	}
}

// go2rtc relays every browser of a stream on one RTSP session: their SSRCs
// must not be mixed into one Opus stream.
func TestBackchannelTalkSeparatesBrowsersOfOneSession(t *testing.T) {
	shortTalkTimers(t, 150*time.Millisecond, time.Minute)
	fake, talk := newFakeTalk(t)
	browser := func(ssrc uint32, sequence uint16) *rtp.Packet {
		packet := opusPacket(sequence)
		packet.SSRC = ssrc
		return packet
	}
	talk.deliver("go2rtc", browser(1, 1))
	talk.deliver("go2rtc", browser(2, 100))
	talk.deliver("go2rtc", browser(1, 2))
	fake.waitEnd(t, 1)
	if opens, speeches := fake.state(); opens != 1 || !slices.Equal(speeches[0], []uint16{1, 2}) {
		t.Fatalf("opens = %d, speeches = %v; the second browser must be ignored", opens, speeches)
	}
}

// deliverFor sends one packet every 10 ms during duration.
func deliverFor(talk *backchannelTalk, speaker string, duration time.Duration, sequence *uint16) {
	for end := time.Now().Add(duration); time.Now().Before(end); time.Sleep(10 * time.Millisecond) {
		talk.deliver(speaker, opusPacket(*sequence))
		*sequence++
	}
}

func TestBackchannelTalkBoundsContinuousSpeech(t *testing.T) {
	shortTalkTimers(t, 100*time.Millisecond, 200*time.Millisecond)
	fake, talk := newFakeTalk(t)
	var sequence uint16
	start := time.Now()
	flowing := make(chan struct{})
	go func() {
		defer close(flowing)
		deliverFor(talk, "speaker", 800*time.Millisecond, &sequence)
	}()
	fake.waitEnd(t, 1)
	if elapsed := time.Since(start); elapsed > 600*time.Millisecond {
		t.Fatalf("speech closed after %v, want the 200 ms bound", elapsed)
	}
	// A flow that never pauses does not reopen the speaker.
	<-flowing
	if opens, _ := fake.state(); opens != 1 {
		t.Fatalf("opens = %d during a continuous flow, want 1", opens)
	}
	time.Sleep(200 * time.Millisecond)
	talk.deliver("speaker", opusPacket(sequence))
	fake.waitEnd(t, 2)
}

func TestBackchannelTalkFailureWaitsForSilence(t *testing.T) {
	shortTalkTimers(t, 100*time.Millisecond, time.Minute)
	fake, talk := newFakeTalk(t)
	fake.openErr = netvue.ErrTalkUnavailable
	var sequence uint16
	deliverFor(talk, "speaker", 300*time.Millisecond, &sequence)
	fake.waitEnd(t, 1)
	if opens, _ := fake.state(); opens != 1 {
		t.Fatalf("opens = %d after a failure during a continuous flow, want 1", opens)
	}
	time.Sleep(200 * time.Millisecond)
	fake.mu.Lock()
	fake.openErr = nil
	fake.mu.Unlock()
	talk.deliver("speaker", opusPacket(sequence))
	fake.waitEnd(t, 2)
}

func TestBackchannelTalkCloseStopsSpeechAndIgnoresPackets(t *testing.T) {
	shortTalkTimers(t, time.Minute, time.Minute)
	fake, talk := newFakeTalk(t)
	talk.deliver("speaker", opusPacket(1))
	talk.close()
	talk.deliver("speaker", opusPacket(2))
	if opens, _ := fake.state(); opens > 1 {
		t.Fatalf("opens = %d after close", opens)
	}
}

// The real chain: an RTSP reader speaks Opus on the backchannel of the main
// stream; the simulated camera receives AAC talk frames between the talk and
// listen directions. An encoder failure after the talk direction is restored
// too, and neither speech disturbs the video session.
func TestBackchannelTalkbackReachesCameraWithoutCuttingVideo(t *testing.T) {
	ffmpeg := netvuetest.Executable(t, "NETVUE_TEST_FFMPEG", "ffmpeg")
	shortTalkTimers(t, 300*time.Millisecond, time.Minute)
	opus := syntheticToneOpus(t, ffmpeg)
	tone, err := netvuetest.ToneADTS(ffmpeg, 8000, 440, 2*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv(subStreamEnv, "0")
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	_ = listener.Close()
	server, err := netvue.ListenRTSP(address)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(server.Close)
	camera := netvuetest.Start(t, netvuetest.Options{
		Host: netvuetest.AllocHost(managerCameraGroup), Audio: true, AudioFrames: tone,
		Video: netvuetest.SolidH264(160, 96, 255, 0, 0, 10),
	})
	manager, err := New(context.Background(), "127.0.0.1", server)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if err := manager.Close(ctx); err != nil {
			t.Error(err)
		}
	})
	var encoder atomic.Pointer[string]
	encoder.Store(&ffmpeg)
	manager.ffmpegPath = func() (string, error) { return *encoder.Load(), nil }
	if _, _, err := manager.AddCamera(camera.Host(), "talk", ""); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	if err := camera.Wait(ctx, "stream", func(s netvuetest.Snapshot) bool { return s.Streaming == 1 && s.VideoFrames >= 5 }); err != nil {
		t.Fatal(err)
	}

	u, err := base.ParseURL("rtsp://" + address + "/talk")
	if err != nil {
		t.Fatal(err)
	}
	protocol := gortsplib.ProtocolTCP
	client := &gortsplib.Client{Scheme: u.Scheme, Host: u.Host, Protocol: &protocol, RequestBackChannels: true}
	if err := client.Start(); err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	var desc *description.Session
	for desc == nil {
		if desc, _, err = client.Describe(u); err != nil {
			if ctx.Err() != nil {
				t.Fatalf("main stream not published: %v", err)
			}
			time.Sleep(100 * time.Millisecond)
		}
	}
	if err := client.SetupAll(desc.BaseURL, desc.Medias); err != nil {
		t.Fatal(err)
	}
	var backchannel *description.Media
	for _, media := range desc.Medias {
		if media.IsBackChannel {
			backchannel = media
		}
	}
	if backchannel == nil {
		t.Fatal("main stream has no backchannel")
	}
	var video atomic.Int64
	client.OnPacketRTPAny(func(media *description.Media, _ format.Format, _ *rtp.Packet) {
		if media.Type == description.MediaTypeVideo {
			video.Add(1)
		}
	})
	if _, err := client.Play(nil); err != nil {
		t.Fatal(err)
	}
	var sequence uint16
	speak := func(packets [][]byte) {
		t.Helper()
		for _, payload := range packets {
			err := client.WritePacketRTP(backchannel, &rtp.Packet{
				Header:  rtp.Header{Version: 2, PayloadType: 111, SequenceNumber: sequence, Timestamp: 960 * uint32(sequence), SSRC: 1},
				Payload: payload,
			})
			if err != nil {
				t.Fatal(err)
			}
			sequence++
			time.Sleep(20 * time.Millisecond)
		}
	}
	waitDirections := func(want ...int) {
		t.Helper()
		if err := camera.Wait(ctx, "audio directions", func(s netvuetest.Snapshot) bool {
			return slices.Equal(s.Directions, want)
		}); err != nil {
			t.Fatalf("%v: directions %v", err, camera.State().Directions)
		}
	}
	before := camera.State()
	waitDirections(1)

	speak(opus[:50])
	waitDirections(1, 3, 1)
	if frames := camera.State().TalkFrames; frames < 5 {
		t.Fatalf("camera received %d talk frames for one second of speech", frames)
	}

	missing := "/nonexistent/ffmpeg"
	encoder.Store(&missing)
	talkFrames := camera.State().TalkFrames
	speak(opus[:10])
	waitDirections(1, 3, 1, 3, 1)
	if frames := camera.State().TalkFrames; frames != talkFrames {
		t.Fatalf("failed speech sent %d talk frames", frames-talkFrames)
	}

	after := camera.State()
	if after.Logins != before.Logins || after.LiveRequests != before.LiveRequests || after.Streaming != 1 ||
		len(after.ProtocolError) != 0 {
		t.Fatalf("talkback disturbed the camera session: before %+v, after %+v", before, after)
	}
	received := video.Load()
	deadline := time.Now().Add(2 * time.Second)
	for video.Load() == received && time.Now().Before(deadline) {
		time.Sleep(20 * time.Millisecond)
	}
	if video.Load() == received {
		t.Fatal("the RTSP reader stopped receiving video")
	}
}
