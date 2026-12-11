package manager

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os/exec"
	"sync"
	"time"

	"github.com/pion/rtp"
)

// The microphone reaches the camera through the ONVIF backchannel of the main
// RTSP stream (go2rtc relays the browser's Opus). Speech opens after
// talkVoiceFrames distinct frames and closes after talkSilence without one: a
// muted browser microphone keeps sending one identical frame of silence, 50
// times a second, after a few distinct ones at the call start (measured
// through go2rtc with Advanced Camera Card). One speaker at a time,
// identified by RTSP session and RTP SSRC: go2rtc carries every browser of a
// stream on one session, each with its own SSRC. The speaker keeps the floor
// until it pauses, even after a failure or the duration limit, so a continuous
// flow cannot reopen the speaker.
const talkPacketQueue = 32

// Variables so that tests can shorten them.
var (
	talkSilence      = time.Second
	talkVoiceFrames  = 10 // 200 ms of 20 ms frames
	talkMaxDuration  = time.Minute
	talkOpenTimeout  = 5 * time.Second
	talkCloseTimeout = 5 * time.Second
)

type backchannelTalk struct {
	ctx     context.Context
	cancel  context.CancelFunc
	log     *slog.Logger
	open    func(context.Context) (talkSink, error)
	convert func(context.Context, rtpAudioReader, talkSink) error
	mu      sync.Mutex
	closed  bool
	speaker any
	packets chan *rtp.Packet
	// Last frame received and the number of distinct frames in a row, counted
	// afresh after each speech.
	// shortcut: shared by every sender; two browsers sending at once look like voice
	// to each other, still one speaker at a time.
	lastFrame []byte
	voiceRun  int
	workers   sync.WaitGroup
}

func newBackchannelTalk(
	parent context.Context,
	log *slog.Logger,
	open func(context.Context) (talkSink, error),
	convert func(context.Context, rtpAudioReader, talkSink) error,
) *backchannelTalk {
	ctx, cancel := context.WithCancel(parent)
	return &backchannelTalk{ctx: ctx, cancel: cancel, log: log, open: open, convert: convert}
}

type talker struct {
	session any
	ssrc    uint32
}

// deliver is the backchannel callback; it never blocks the RTSP session.
func (t *backchannelTalk) deliver(session any, packet *rtp.Packet) {
	speaker := talker{session, packet.SSRC}
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.closed {
		return
	}
	if bytes.Equal(packet.Payload, t.lastFrame) {
		t.voiceRun = 0
		return
	}
	t.lastFrame = append(t.lastFrame[:0], packet.Payload...)
	t.voiceRun++
	if t.speaker == nil {
		if t.voiceRun < talkVoiceFrames {
			return
		}
		t.speaker = speaker
		t.packets = make(chan *rtp.Packet, talkPacketQueue)
		t.workers.Add(1)
		go t.run(t.packets)
	} else if t.speaker != speaker {
		return
	}
	select {
	case t.packets <- packet.Clone():
	default:
	}
}

// close stops the speech in progress and waits for its end.
func (t *backchannelTalk) close() {
	t.mu.Lock()
	t.closed = true
	t.mu.Unlock()
	t.cancel()
	t.workers.Wait()
}

func (t *backchannelTalk) run(packets <-chan *rtp.Packet) {
	defer t.workers.Done()
	source := &backchannelSource{packets: packets, deadline: time.Now().Add(talkMaxDuration)}
	if err := t.speak(source); err != nil && t.ctx.Err() == nil {
		t.log.Warn("Netvue backchannel talkback ended", "error", err)
	}
	if !source.silent {
		source.waitSilence(t.ctx)
	}
	t.mu.Lock()
	t.speaker, t.packets = nil, nil
	t.lastFrame, t.voiceRun = t.lastFrame[:0], 0
	t.mu.Unlock()
}

func (t *backchannelTalk) speak(source *backchannelSource) error {
	openCtx, cancelOpen := context.WithTimeout(t.ctx, talkOpenTimeout)
	sink, err := t.open(openCtx)
	cancelOpen()
	if err != nil {
		return fmt.Errorf("open talkback: %w", err)
	}
	// Silence and the duration limit end the input; the encoder then flushes
	// without cancelling a write on the camera connection.
	err = t.convert(t.ctx, source, sink)
	closeCtx, cancelClose := context.WithTimeout(context.WithoutCancel(t.ctx), talkCloseTimeout)
	defer cancelClose()
	if source.expired() {
		err = errors.Join(err, errors.New("maximum talk duration reached"))
	}
	return errors.Join(err, sink.Close(closeCtx))
}

// backchannelSource ends with io.EOF after talkSilence without a packet or
// at its deadline.
type backchannelSource struct {
	packets  <-chan *rtp.Packet
	deadline time.Time
	silent   bool
}

func (s *backchannelSource) ReadRTP(ctx context.Context) (*rtp.Packet, error) {
	wait := min(talkSilence, time.Until(s.deadline))
	if wait <= 0 {
		return nil, io.EOF
	}
	timer := time.NewTimer(wait)
	defer timer.Stop()
	select {
	case packet := <-s.packets:
		return packet, nil
	case <-timer.C:
		s.silent = !s.expired()
		return nil, io.EOF
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func (s *backchannelSource) expired() bool { return !time.Now().Before(s.deadline) }

func (s *backchannelSource) waitSilence(ctx context.Context) {
	timer := time.NewTimer(talkSilence)
	defer timer.Stop()
	for {
		select {
		case <-s.packets:
			timer.Reset(talkSilence)
		case <-timer.C:
			return
		case <-ctx.Done():
			return
		}
	}
}

func (manager *Manager) ffmpeg() (string, error) {
	if manager.ffmpegPath != nil {
		return manager.ffmpegPath()
	}
	return exec.LookPath("ffmpeg")
}
