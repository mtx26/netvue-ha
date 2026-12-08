package manager

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os/exec"
	"strings"
	"sync"
	"time"

	"github.com/pion/ice/v4"
	"github.com/pion/webrtc/v4"
)

const (
	webRTCMaxEvents        = 128
	webRTCEstablishTimeout = 15 * time.Second
	// A connected peer is kept alive by ICE consent checks; this only bounds
	// sessions that were never closed by their owner.
	webRTCLifetime = 12 * time.Hour
	// Talk-only peers are cheap; the talk controller allows one speaker at a time.
	webRTCMaxPeersPerHost = 16
)

type webRTCEvent struct {
	Seq       uint64                   `json:"seq"`
	Type      string                   `json:"type"`
	Answer    string                   `json:"answer,omitempty"`
	Candidate *webrtc.ICECandidateInit `json:"candidate,omitempty"`
	Code      string                   `json:"code,omitempty"`
}

type webRTCPeer struct {
	id               string
	host             string
	ctx              context.Context
	cancel           context.CancelFunc
	mu               sync.Mutex
	closed           bool
	pc               *webrtc.PeerConnection
	iceMux           ice.UDPMux
	events           []webRTCEvent
	notify           chan struct{}
	pending          []webrtc.ICECandidateInit
	answered         bool
	remoteCandidates int
	workers          sync.WaitGroup
	workersStopped   chan struct{}
	connected        chan struct{}
	prepared         chan struct{}
	connectOnce      sync.Once
	talk             *talkController
}

func newWebRTCPeer(parent context.Context, host, id string) *webRTCPeer {
	ctx, cancel := context.WithTimeout(parent, webRTCLifetime)
	return &webRTCPeer{
		ctx: ctx, cancel: cancel, host: host, id: id,
		notify: make(chan struct{}), connected: make(chan struct{}),
		workersStopped: make(chan struct{}), prepared: make(chan struct{}),
	}
}

func (p *webRTCPeer) key() string { return webRTCKey(p.host, p.id) }

// spawn starts a worker waited for by close; it fails once the peer is closed.
func (p *webRTCPeer) spawn(work func()) bool {
	p.mu.Lock()
	if p.closed {
		p.mu.Unlock()
		return false
	}
	p.workers.Add(1)
	p.mu.Unlock()
	go func() {
		defer p.workers.Done()
		work()
	}()
	return true
}

func (p *webRTCPeer) eventLocked(e webRTCEvent) bool {
	if len(p.events) >= webRTCMaxEvents {
		return false
	}
	e.Seq = uint64(len(p.events) + 1)
	p.events = append(p.events, e)
	close(p.notify)
	p.notify = make(chan struct{})
	return true
}

func (p *webRTCPeer) candidate(c *webrtc.ICECandidate) {
	if c == nil {
		return
	}
	value := c.ToJSON()
	p.mu.Lock()
	if p.closed {
		p.mu.Unlock()
		return
	}
	ok := true
	if !p.answered {
		if len(p.pending) >= webRTCMaxEvents-1 {
			ok = false
		} else {
			p.pending = append(p.pending, value)
		}
	} else {
		ok = p.eventLocked(webRTCEvent{Type: "candidate", Candidate: &value})
	}
	p.mu.Unlock()
	if !ok {
		p.fail("event_limit")
	}
}

func (p *webRTCPeer) answer(sdp string) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.closed {
		return context.Canceled
	}
	if !p.eventLocked(webRTCEvent{Type: "answer", Answer: sdp}) {
		return errors.New("event limit exceeded")
	}
	p.answered = true
	for i := range p.pending {
		if !p.eventLocked(webRTCEvent{Type: "candidate", Candidate: &p.pending[i]}) {
			return errors.New("event limit exceeded")
		}
	}
	p.pending = nil
	return nil
}

func (p *webRTCPeer) fail(code string) {
	p.mu.Lock()
	report := !p.closed && p.eventLocked(webRTCEvent{Type: "error", Code: code})
	p.mu.Unlock()
	if report && code != "session_closed" {
		slog.Warn("Netvue WebRTC session ended", "camera", p.host, "reason", code)
	}
	p.close()
}

func (p *webRTCPeer) close() {
	p.mu.Lock()
	if p.closed {
		p.mu.Unlock()
		return
	}
	p.closed = true
	pc, mux := p.pc, p.iceMux
	close(p.notify)
	p.mu.Unlock()
	// No worker can be added after closed is set under mu.
	go func() {
		p.workers.Wait()
		close(p.workersStopped)
	}()
	p.cancel()
	if pc != nil {
		_ = pc.Close()
	}
	if mux != nil {
		_ = mux.Close()
	}
}

func (p *webRTCPeer) createPeerConnection(manager *Manager) (*webrtc.PeerConnection, error) {
	sourceIP := net.ParseIP(manager.source)
	if sourceIP == nil || sourceIP.To4() == nil {
		return nil, errors.New("WebRTC source address is invalid")
	}
	udpConn, err := net.ListenPacket("udp4", net.JoinHostPort(manager.source, "0"))
	if err != nil {
		return nil, fmt.Errorf("bind WebRTC ICE to source address: %w", err)
	}
	mux := ice.NewUDPMuxDefault(ice.UDPMuxParams{UDPConn: udpConn})
	settings := webrtc.SettingEngine{}
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	settings.SetIncludeLoopbackCandidate(sourceIP.IsLoopback())
	settings.SetIPFilter(func(ip net.IP) bool { return ip.Equal(sourceIP) })
	settings.SetICEUDPMux(mux)
	api := webrtc.NewAPI(webrtc.WithSettingEngine(settings))
	var config webrtc.Configuration
	if manager.turn != nil {
		config.ICEServers, _ = manager.turn.credentials(p.ctx)
	}
	pc, err := api.NewPeerConnection(config)
	if err != nil {
		_ = mux.Close()
		return nil, err
	}
	p.mu.Lock()
	if p.closed {
		p.mu.Unlock()
		_ = pc.Close()
		_ = mux.Close()
		return nil, context.Canceled
	}
	p.pc = pc
	p.iceMux = mux
	p.mu.Unlock()
	pc.OnICECandidate(p.candidate)
	pc.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		if state == webrtc.PeerConnectionStateConnected {
			p.connectOnce.Do(func() { close(p.connected) })
		}
		if state == webrtc.PeerConnectionStateFailed {
			go p.fail("connection_failed")
		}
	})
	return pc, nil
}

// start answers a push-to-talk offer: the browser microphone and its control
// channel. Nothing is sent back; video and camera audio reach the browser
// through Home Assistant's go2rtc.
func (p *webRTCPeer) start(manager *Manager, offer, ffmpeg string) error {
	pc, err := p.createPeerConnection(manager)
	if err != nil {
		return err
	}
	host := p.host
	p.talk = newTalkController(p.ctx,
		func(ctx context.Context) (talkSink, error) {
			if manager.openAudio != nil {
				return manager.openAudio(ctx, host)
			}
			return manager.OpenTalkback(ctx, host)
		},
		func(ctx context.Context, source rtpAudioReader, sink talkSink) error {
			return transcodeOpusToAAC(ctx, ffmpeg, source, sink)
		},
		p.spawn)
	pc.OnDataChannel(p.attachTalkChannel)
	pc.OnTrack(func(track *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
		if track.Kind() == webrtc.RTPCodecTypeAudio {
			p.spawn(func() { p.receiveMicrophone(track) })
		}
	})
	if !p.spawn(p.talk.run) {
		return context.Canceled
	}
	if err := pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: offer}); err != nil {
		return fmt.Errorf("invalid SDP offer: %w", err)
	}
	answer, err := pc.CreateAnswer(nil)
	if err != nil {
		return err
	}
	if err := pc.SetLocalDescription(answer); err != nil {
		return err
	}
	return p.answer(answer.SDP)
}

func (p *webRTCPeer) attachTalkChannel(dc *webrtc.DataChannel) {
	c := p.talk
	if dc.Label() != talkChannelLabel || !c.claimChannel() {
		_ = dc.Close()
		return
	}
	c.setChannel(dc)
	ready := func() { c.send(talkMessage{Type: "state", State: talkStateListening}) }
	dc.OnOpen(ready)
	dc.OnMessage(func(message webrtc.DataChannelMessage) {
		if message.IsString {
			c.handleMessage(message.Data)
		}
	})
	dc.OnClose(func() { c.command(talkCommand{kind: "release"}) })
	if dc.ReadyState() == webrtc.DataChannelStateOpen {
		ready()
	}
}

// receiveMicrophone drains the browser microphone track. Packets are only used
// while a press is active; the control channel decides that, not their presence.
func (p *webRTCPeer) receiveMicrophone(track *webrtc.TrackRemote) {
	if !strings.EqualFold(track.Codec().MimeType, webrtc.MimeTypeOpus) {
		p.talk.setUnsupportedCodec()
		return
	}
	for p.ctx.Err() == nil {
		if err := track.SetReadDeadline(time.Now().Add(time.Second)); err != nil {
			return
		}
		packet, _, err := track.ReadRTP()
		var networkErr net.Error
		if errors.As(err, &networkErr) && networkErr.Timeout() {
			continue
		}
		if err != nil {
			return
		}
		p.talk.deliver(packet)
	}
}

func findFFmpeg() (string, error) {
	return exec.LookPath("ffmpeg")
}

func (manager *Manager) webRTCFFmpeg() (string, error) {
	if manager.ffmpegPath != nil {
		return manager.ffmpegPath()
	}
	return findFFmpeg()
}
