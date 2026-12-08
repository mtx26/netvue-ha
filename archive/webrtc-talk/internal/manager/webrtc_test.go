package manager

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"

	"github.com/pion/sdp/v3"
	"github.com/pion/turn/v5"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
)

func requestWebRTC(t *testing.T, handler http.Handler, method, path string, body any) *httptest.ResponseRecorder {
	t.Helper()
	var data []byte
	if body != nil {
		var err error
		data, err = json.Marshal(body)
		if err != nil {
			t.Fatal(err)
		}
	}
	req := httptest.NewRequest(method, path, bytes.NewReader(data))
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, req)
	return response
}

// assertTalkAnswer checks that the bridge only receives the microphone: its
// audio is receive-only and it offers no video.
func assertTalkAnswer(t *testing.T, answer string) {
	t.Helper()
	var session sdp.SessionDescription
	if err := session.UnmarshalString(answer); err != nil {
		t.Fatal(err)
	}
	audio := 0
	for _, m := range session.MediaDescriptions {
		if m.MediaName.Port.Value == 0 {
			continue
		}
		switch m.MediaName.Media {
		case "audio":
			audio++
			if direction := effectiveWebRTCDirection(&session, m); direction != "recvonly" {
				t.Fatalf("answer audio direction %q, want recvonly", direction)
			}
		case "video":
			t.Fatal("answer contains video")
		}
	}
	if audio != 1 {
		t.Fatalf("answer has %d active audio sections, want 1", audio)
	}
}

func TestWebRTCEndToEndSynthetic(t *testing.T) {
	ffmpeg := os.Getenv("NETVUE_TEST_FFMPEG")
	if ffmpeg == "" {
		t.Skip("set NETVUE_TEST_FFMPEG for WebRTC to AAC integration")
	}
	started := make(chan struct{})
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		close(started)
		<-ctx.Done()
		return nil
	})
	manager.source = "127.0.0.1"
	sink := &testTalkSink{first: make(chan struct{}), closeEvents: make(chan struct{}, 4)}
	var audioOpenCount atomic.Int32
	manager.openAudio = func(context.Context, string) (talkSink, error) {
		audioOpenCount.Add(1)
		return sink, nil
	}
	manager.ffmpegPath = func() (string, error) { return ffmpeg, nil }
	host := "192.168.10.20"
	if _, _, err := manager.AddCamera(host, "test"); err != nil {
		t.Fatal(err)
	}
	<-started

	browser := newLocalTestPeerConnection(t)
	defer browser.Close()
	var candidateMu sync.Mutex
	var candidates []webrtc.ICECandidateInit
	browser.OnICECandidate(func(candidate *webrtc.ICECandidate) {
		if candidate != nil {
			candidateMu.Lock()
			candidates = append(candidates, candidate.ToJSON())
			candidateMu.Unlock()
		}
	})
	audio, err := webrtc.NewTrackLocalStaticSample(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeOpus, ClockRate: 48000, Channels: 2}, "microphone", "test")
	if err != nil {
		t.Fatal(err)
	}
	audioTransceiver, err := browser.AddTransceiverFromKind(webrtc.RTPCodecTypeAudio, webrtc.RTPTransceiverInit{
		Direction: webrtc.RTPTransceiverDirectionSendrecv,
	})
	if err != nil {
		t.Fatal(err)
	}
	talkChannel, err := browser.CreateDataChannel(talkChannelLabel, nil)
	if err != nil {
		t.Fatal(err)
	}
	talkStates := make(chan talkMessage, 64)
	talkChannel.OnMessage(func(message webrtc.DataChannelMessage) {
		var parsed talkMessage
		if json.Unmarshal(message.Data, &parsed) == nil {
			talkStates <- parsed
		}
	})
	var negotiations atomic.Int32
	browser.OnNegotiationNeeded(func() { negotiations.Add(1) })
	connected := make(chan struct{}, 1)
	browser.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		if state == webrtc.PeerConnectionStateConnected {
			select {
			case connected <- struct{}{}:
			default:
			}
		}
	})
	var receivedTracks atomic.Int32
	browser.OnTrack(func(*webrtc.TrackRemote, *webrtc.RTPReceiver) { receivedTracks.Add(1) })
	offer, err := browser.CreateOffer(nil)
	if err != nil {
		t.Fatal(err)
	}
	gathered := webrtc.GatheringCompletePromise(browser)
	if err := browser.SetLocalDescription(offer); err != nil {
		t.Fatal(err)
	}
	select {
	case <-gathered:
	case <-time.After(5 * time.Second):
		t.Fatal("ICE gathering timed out")
	}
	api := manager.Handler()
	path := "/api/v1/cameras/" + host + "/webrtc/session_1"
	response := requestWebRTC(t, api, http.MethodPut, path, map[string]string{"offer": offer.SDP})
	if response.Code != http.StatusCreated {
		t.Fatalf("PUT: %d %s", response.Code, response.Body)
	}
	candidateMu.Lock()
	if len(candidates) == 0 {
		candidateMu.Unlock()
		t.Fatal("browser produced no ICE candidates")
	}
	for _, candidate := range candidates {
		response = requestWebRTC(t, api, http.MethodPost, path+"/candidates", map[string]any{"candidate": candidate})
		if response.Code != http.StatusNoContent {
			candidateMu.Unlock()
			t.Fatalf("candidate POST: %d %s", response.Code, response.Body)
		}
	}
	candidateMu.Unlock()
	p := manager.webRTCPeer(host, "session_1")
	httpServer := httptest.NewServer(api)
	defer httpServer.Close()
	var after uint64
	deadline := time.Now().Add(8 * time.Second)
	for {
		if time.Now().After(deadline) {
			p.mu.Lock()
			eventSummary := make([]string, 0, len(p.events))
			for _, event := range p.events {
				eventSummary = append(eventSummary, fmt.Sprintf("%d:%s:%s", event.Seq, event.Type, event.Code))
			}
			p.mu.Unlock()
			candidateMu.Lock()
			candidateCount := len(candidates)
			candidateMu.Unlock()
			p.mu.Lock()
			gatheringState := p.pc.ICEGatheringState()
			localDescription := p.pc.LocalDescription()
			serverCandidateCount := 0
			if localDescription != nil {
				for _, line := range strings.Split(localDescription.SDP, "\r\n") {
					if strings.HasPrefix(line, "a=candidate:") {
						serverCandidateCount++
					}
				}
			}
			p.mu.Unlock()
			t.Fatalf("WebRTC did not connect: browser=%s ICE=%s browser_candidates=%d server_candidates=%d gathering=%s events=%v",
				browser.ConnectionState(), browser.ICEConnectionState(),
				candidateCount, serverCandidateCount, gatheringState, eventSummary)
		}
		pollCtx, pollCancel := context.WithTimeout(context.Background(), time.Second)
		req, err := http.NewRequestWithContext(pollCtx, http.MethodGet,
			fmt.Sprintf("%s%s/events?after=%d", httpServer.URL, path, after), nil)
		if err != nil {
			pollCancel()
			t.Fatal(err)
		}
		poll, err := httpServer.Client().Do(req)
		if err != nil {
			pollCancel()
			select {
			case <-connected:
				goto ready
			default:
				continue
			}
		}
		var reply struct {
			Events []webRTCEvent `json:"events"`
		}
		err = json.NewDecoder(poll.Body).Decode(&reply)
		_ = poll.Body.Close()
		pollCancel()
		if err != nil || poll.StatusCode != http.StatusOK {
			t.Fatalf("GET events: status=%d error=%v", poll.StatusCode, err)
		}
		for _, event := range reply.Events {
			if event.Seq != after+1 {
				t.Fatalf("event sequence: %+v", event)
			}
			after = event.Seq
			switch event.Type {
			case "answer":
				assertTalkAnswer(t, event.Answer)
				if err := browser.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: event.Answer}); err != nil {
					t.Fatal(err)
				}
			case "candidate":
				if err := browser.AddICECandidate(*event.Candidate); err != nil {
					t.Fatal(err)
				}
			case "error":
				t.Fatalf("peer error: %s", event.Code)
			}
		}
		select {
		case <-connected:
			goto ready
		default:
		}
	}
ready:
	audioPackets := make([][]byte, 150)
	for i := range audioPackets {
		audioPackets[i] = []byte{0xf8, 0xff, 0xfe}
	}
	fullFFmpeg := os.Getenv("NETVUE_TEST_FFMPEG_FULL")
	if fullFFmpeg != "" {
		audioPackets = syntheticToneOpus(t, fullFFmpeg)
	}
	waitTalk := func(state string, id uint64) {
		t.Helper()
		timeout := time.After(5 * time.Second)
		for {
			select {
			case message := <-talkStates:
				if message.Type == "error" {
					t.Fatalf("push-to-talk error %q for press %d", message.Code, message.ID)
				}
				if message.State == state && message.ID == id {
					return
				}
			case <-timeout:
				t.Fatalf("no %q state for press %d", state, id)
			}
		}
	}
	sendTalk := func(kind string, id uint64) {
		t.Helper()
		if err := talkChannel.SendText(fmt.Sprintf(`{"t":%q,"id":%d}`, kind, id)); err != nil {
			t.Fatal(err)
		}
	}
	waitTalk(talkStateListening, 0)
	if audioOpenCount.Load() != 0 {
		t.Fatal("talkback opened without a push-to-talk press")
	}

	// The same connection serves every press: no renegotiation, no new tracks.
	negotiationsBeforeTalk := negotiations.Load()
	const presses = 3
	sender := audioTransceiver.Sender()
	for id := uint64(1); id <= presses; id++ {
		sink.mu.Lock()
		framesBefore := len(sink.frames)
		sink.mu.Unlock()
		sendTalk("start", id)
		waitTalk(talkStateSpeaking, id)
		if err := sender.ReplaceTrack(audio); err != nil {
			t.Fatal(err)
		}
		for range 40 {
			if err := audio.WriteSample(media.Sample{Data: audioPackets[0], Duration: 20 * time.Millisecond}); err != nil {
				t.Fatal(err)
			}
			time.Sleep(5 * time.Millisecond)
		}
		speechDeadline := time.Now().Add(5 * time.Second)
		for {
			sink.mu.Lock()
			received := len(sink.frames) > framesBefore
			sink.mu.Unlock()
			if received {
				break
			}
			if time.Now().After(speechDeadline) {
				t.Fatalf("press %d: talkback did not receive audio", id)
			}
			time.Sleep(20 * time.Millisecond)
		}
		sendTalk("stop", id)
		if err := sender.ReplaceTrack(nil); err != nil {
			t.Fatal(err)
		}
		waitTalk(talkStateListening, id)
		select {
		case <-sink.closeEvents:
		case <-time.After(5 * time.Second):
			t.Fatalf("press %d: talkback was not released on stop", id)
		}
		// A late microphone packet after release must never reopen the channel.
		time.Sleep(100 * time.Millisecond)
		if count := audioOpenCount.Load(); count != int32(id) {
			t.Fatalf("after press %d the talkback was opened %d times", id, count)
		}
	}
	if got := negotiations.Load(); got != negotiationsBeforeTalk {
		t.Fatalf("push-to-talk renegotiated the connection (%d -> %d)", negotiationsBeforeTalk, got)
	}
	if browser.ConnectionState() != webrtc.PeerConnectionStateConnected {
		t.Fatalf("connection state after push-to-talk: %s", browser.ConnectionState())
	}
	if got := receivedTracks.Load(); got != 0 {
		t.Fatalf("bridge sent %d media tracks to the browser", got)
	}
	response = requestWebRTC(t, api, http.MethodDelete, path, nil)
	if response.Code != http.StatusNoContent {
		t.Fatalf("DELETE: %d %s", response.Code, response.Body)
	}
	if response = requestWebRTC(t, api, http.MethodDelete, path, nil); response.Code != http.StatusNoContent {
		t.Fatalf("idempotent DELETE: %d", response.Code)
	}
	select {
	case <-p.ctx.Done():
	case <-time.After(2 * time.Second):
		t.Fatal("DELETE did not end the WebRTC session")
	}
	if fullFFmpeg != "" {
		sink.mu.Lock()
		defer sink.mu.Unlock()
		assertAACSignal(t, fullFFmpeg, sink.frames)
	}
}

func newLocalTestPeerConnection(t *testing.T) *webrtc.PeerConnection {
	t.Helper()
	settings := webrtc.SettingEngine{}
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	settings.SetIncludeLoopbackCandidate(true)
	api := webrtc.NewAPI(webrtc.WithSettingEngine(settings))
	peer, err := api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		t.Fatal(err)
	}
	return peer
}

func TestWebRTCOfferRejectsNonTalkOffersBeforeAllocation(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	encoderLookups := 0
	manager.ffmpegPath = func() (string, error) {
		encoderLookups++
		return "", errors.New("encoder should not be needed")
	}
	video := "m=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n" +
		"a=fmtp:96 packetization-mode=1;profile-level-id=42e01f\r\n"
	host := "192.168.10.20"
	for _, test := range []struct{ name, offer string }{
		{"microphone and video", testAudioSDP("sendonly") + video + "a=recvonly\r\n"},
		{"bidirectional video", testAudioSDP("sendrecv") + video + "a=sendrecv\r\n"},
		{"video only", "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n" + video + "a=recvonly\r\n"},
		{"camera audio only", testAudioSDP("recvonly")},
		{"microphone without Opus", strings.Replace(testAudioSDP("sendonly"), "a=rtpmap:111 opus/48000/2\r\n", "", 1)},
	} {
		t.Run(test.name, func(t *testing.T) {
			id := strings.ReplaceAll(test.name, " ", "_")
			response := requestWebRTC(t, manager.Handler(), http.MethodPut,
				"/api/v1/cameras/"+host+"/webrtc/"+id, map[string]string{"offer": test.offer})
			if response.Code != http.StatusBadRequest || !strings.Contains(response.Body.String(), "incompatible WebRTC codecs") {
				t.Fatalf("non-talk offer: %d %s", response.Code, response.Body)
			}
			if manager.webRTCPeer(host, id) != nil {
				t.Fatal("rejected offer allocated a WebRTC peer")
			}
		})
	}
	response := requestWebRTC(t, manager.Handler(), http.MethodPut,
		"/api/v1/cameras/"+host+"/webrtc/malformed", map[string]string{"offer": "m=audio"})
	if response.Code != http.StatusBadRequest || !strings.Contains(response.Body.String(), "invalid WebRTC offer") {
		t.Fatalf("malformed offer: %d %s", response.Code, response.Body)
	}
	if encoderLookups != 0 {
		t.Fatalf("looked up encoder %d times for invalid offers", encoderLookups)
	}
}

func TestWebRTCAudioEncoderFailureLogsCameraAndReason(t *testing.T) {
	var logs bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&logs, nil)))
	t.Cleanup(func() { slog.SetDefault(previous) })
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	manager.ffmpegPath = func() (string, error) { return "", errors.New("sensitive path") }
	response := requestWebRTC(t, manager.Handler(), http.MethodPut,
		"/api/v1/cameras/192.168.10.20/webrtc/test",
		map[string]string{"offer": testAudioSDP("sendonly")})
	if response.Code != http.StatusServiceUnavailable {
		t.Fatalf("encoder failure returned HTTP %d", response.Code)
	}
	if !strings.Contains(logs.String(), "camera=192.168.10.20") ||
		!strings.Contains(logs.String(), "reason=audio_encoder_unavailable") ||
		strings.Contains(logs.String(), "sensitive path") {
		t.Fatalf("missing or unsafe encoder diagnostic: %s", logs.String())
	}
}

func TestWebRTCAcceptsMicrophoneOnlyOffer(t *testing.T) {
	t.Run("direct", func(t *testing.T) { testWebRTCMicrophoneOnly(t, nil) })
	t.Run("through TURN", func(t *testing.T) { testWebRTCMicrophoneOnly(t, localTURN(t)) })
}

func testWebRTCMicrophoneOnly(t *testing.T, servers []webrtc.ICEServer) {
	started := make(chan struct{})
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		close(started)
		<-ctx.Done()
		return nil
	})
	manager.source = "127.0.0.1"
	if len(servers) != 0 {
		manager.turn = &cloudflareTURN{servers: servers, expires: time.Now().Add(time.Hour)}
	}
	// FFmpeg only runs while a press is active; none happens here.
	manager.ffmpegPath = func() (string, error) { return "ffmpeg-not-started", nil }
	host := "192.168.10.20"
	if _, _, err := manager.AddCamera(host, "test"); err != nil {
		t.Fatal(err)
	}
	<-started
	config := webrtc.Configuration{ICEServers: servers}
	if len(servers) != 0 {
		config.ICETransportPolicy = webrtc.ICETransportPolicyRelay
	}
	var settings webrtc.SettingEngine
	settings.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	settings.SetIncludeLoopbackCandidate(true)
	browser, err := webrtc.NewAPI(webrtc.WithSettingEngine(settings)).NewPeerConnection(config)
	if err != nil {
		t.Fatal(err)
	}
	defer browser.Close()
	if _, err := browser.AddTransceiverFromKind(webrtc.RTPCodecTypeAudio, webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionSendonly}); err != nil {
		t.Fatal(err)
	}
	if _, err := browser.CreateDataChannel(talkChannelLabel, nil); err != nil {
		t.Fatal(err)
	}
	offer, err := browser.CreateOffer(nil)
	if err != nil {
		t.Fatal(err)
	}
	if len(servers) != 0 {
		gathered := webrtc.GatheringCompletePromise(browser)
		if err := browser.SetLocalDescription(offer); err != nil {
			t.Fatal(err)
		}
		select {
		case <-gathered:
		case <-time.After(5 * time.Second):
			t.Fatal("browser relay gathering timed out")
		}
		offer = *browser.LocalDescription()
		if !strings.Contains(offer.SDP, " typ relay") {
			t.Fatal("browser did not gather a relay candidate")
		}
	}
	api := manager.Handler()
	path := "/api/v1/cameras/" + host + "/webrtc/microphone"
	if len(servers) == 0 {
		manager.source = "invalid"
		response := requestWebRTC(t, api, http.MethodPut, path, map[string]string{"offer": offer.SDP})
		if response.Code != http.StatusServiceUnavailable {
			t.Fatalf("invalid ICE source: %d %s", response.Code, response.Body)
		}
		if manager.webRTCPeer(host, "microphone") != nil {
			t.Fatal("failed ICE setup retained the camera peer")
		}
		manager.source = "127.0.0.1"
	}
	response := requestWebRTC(t, api, http.MethodPut, path, map[string]string{"offer": offer.SDP})
	if response.Code != http.StatusCreated {
		t.Fatalf("microphone-only offer: %d %s", response.Code, response.Body)
	}
	response = requestWebRTC(t, api, http.MethodGet, path+"/events?after=0", nil)
	var reply struct{ Events []webRTCEvent }
	if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &reply) != nil ||
		len(reply.Events) == 0 || reply.Events[0].Type != "answer" {
		t.Fatalf("microphone-only answer: %d %s", response.Code, response.Body)
	}
	assertTalkAnswer(t, reply.Events[0].Answer)
	if len(servers) != 0 {
		waitForRelayedWebRTC(t, browser, api, path, response)
	}
	if response = requestWebRTC(t, api, http.MethodDelete, path, nil); response.Code != http.StatusNoContent {
		t.Fatalf("microphone-only close: %d", response.Code)
	}
}

func localTURN(t *testing.T) []webrtc.ICEServer {
	t.Helper()
	const username, realm, password = "test-user", "netvue-test", "test-password"
	conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server, err := turn.NewServer(turn.ServerConfig{
		Realm: realm,
		AuthHandler: func(ra *turn.RequestAttributes) (string, []byte, bool) {
			return username, turn.GenerateAuthKey(username, realm, password), ra.Username == username
		},
		PacketConnConfigs: []turn.PacketConnConfig{{
			PacketConn: conn,
			RelayAddressGenerator: &turn.RelayAddressGeneratorStatic{
				RelayAddress: net.ParseIP("127.0.0.1"), Address: "127.0.0.1",
			},
		}},
	})
	if err != nil {
		_ = conn.Close()
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = server.Close() })
	return []webrtc.ICEServer{{
		URLs: []string{"turn:" + conn.LocalAddr().String() + "?transport=udp"}, Username: username, Credential: password,
	}}
}

func waitForRelayedWebRTC(t *testing.T, browser *webrtc.PeerConnection, api http.Handler, path string, response *httptest.ResponseRecorder) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	gotRelay := false
	var after uint64
	for !gotRelay {
		var reply struct{ Events []webRTCEvent }
		if response.Code != http.StatusOK || json.Unmarshal(response.Body.Bytes(), &reply) != nil {
			t.Fatalf("ICE events: HTTP %d", response.Code)
		}
		for _, event := range reply.Events {
			after = event.Seq
			switch event.Type {
			case "answer":
				if err := browser.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: event.Answer}); err != nil {
					t.Fatal(err)
				}
			case "candidate":
				if strings.Contains(event.Candidate.Candidate, " typ relay") {
					if err := browser.AddICECandidate(*event.Candidate); err != nil {
						t.Fatal(err)
					}
					gotRelay = true
				}
			case "error":
				t.Fatalf("bridge ICE error: %s", event.Code)
			}
		}
		if !gotRelay {
			if ctx.Err() != nil {
				t.Fatal("bridge did not gather a relay candidate")
			}
			response = httptest.NewRecorder()
			req := httptest.NewRequest(http.MethodGet, fmt.Sprintf("%s/events?after=%d", path, after), nil).WithContext(ctx)
			api.ServeHTTP(response, req)
		}
	}
	ticker := time.NewTicker(20 * time.Millisecond)
	defer ticker.Stop()
	for browser.ConnectionState() != webrtc.PeerConnectionStateConnected {
		select {
		case <-ctx.Done():
			t.Fatalf("relay-only WebRTC negotiation: %s", browser.ConnectionState())
		case <-ticker.C:
		}
	}
}

func TestWebRTCCloseReservesCameraUntilWorkerFinishes(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error { <-ctx.Done(); return nil })
	p := newWebRTCPeer(manager.ctx, "192.168.10.20", "closing")
	p.workers.Add(1)
	manager.mu.Lock()
	manager.peers[p.key()] = p
	manager.mu.Unlock()
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		done <- requestWebRTC(t, manager.Handler(), http.MethodDelete, "/api/v1/cameras/192.168.10.20/webrtc/closing", nil)
	}()
	deadline := time.After(time.Second)
	for {
		p.mu.Lock()
		closed := p.closed
		p.mu.Unlock()
		if closed {
			break
		}
		select {
		case <-deadline:
			t.Fatal("DELETE did not initiate closure")
		default:
			time.Sleep(time.Millisecond)
		}
	}
	if manager.webRTCPeer(p.host, p.id) == nil {
		t.Fatal("camera reservation released before workers stopped")
	}
	p.workers.Done()
	if response := <-done; response.Code != http.StatusNoContent {
		t.Fatalf("DELETE: %d", response.Code)
	}
	if manager.webRTCPeer(p.host, p.id) != nil {
		t.Fatal("camera reservation was not released")
	}
}

func TestCanceledWebRTCCloseReleasesCameraAfterWorkersStop(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	p := newWebRTCPeer(manager.ctx, "192.168.10.20", "closing")
	p.workers.Add(1)
	manager.mu.Lock()
	manager.peers[p.key()] = p
	manager.wg.Add(1)
	manager.mu.Unlock()
	watchDone := make(chan struct{})
	go func() {
		manager.watchPeer(p, make(chan struct{}), time.Hour)
		close(watchDone)
	}()
	var release sync.Once
	defer func() {
		release.Do(p.workers.Done)
		select {
		case <-watchDone:
		case <-time.After(time.Second):
			t.Error("watcher did not finish during cleanup")
		}
	}()

	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	request := httptest.NewRequest(http.MethodDelete,
		"/api/v1/cameras/192.168.10.20/webrtc/closing", nil).WithContext(ctx)
	requestDone := make(chan struct{})
	go func() {
		manager.Handler().ServeHTTP(httptest.NewRecorder(), request)
		close(requestDone)
	}()
	select {
	case <-p.ctx.Done():
	case <-time.After(time.Second):
		t.Fatal("close did not cancel peer")
	}
	cancel()
	select {
	case <-requestDone:
	case <-time.After(time.Second):
		t.Fatal("canceled close did not return")
	}
	if manager.webRTCPeer(p.host, p.id) == nil {
		t.Fatal("camera released before worker stopped")
	}
	release.Do(p.workers.Done)
	select {
	case <-watchDone:
	case <-time.After(time.Second):
		t.Fatal("watcher did not finish after worker stopped")
	}
	if manager.webRTCPeer(p.host, p.id) != nil {
		t.Fatal("camera still reserved after worker stopped")
	}
}

func TestPeerWorkerWaitsRemainIndependentAfterCancellation(t *testing.T) {
	p := newWebRTCPeer(t.Context(), "192.168.10.20", "closing")
	p.workers.Add(1)
	p.close()
	for range 10 {
		ctx, cancel := context.WithCancel(t.Context())
		cancel()
		if err := waitPeerWorkers(ctx, p); !errors.Is(err, context.Canceled) {
			t.Fatalf("canceled wait = %v, want context.Canceled", err)
		}
	}

	finished := make(chan error, 1)
	go func() { finished <- waitPeerWorkers(t.Context(), p) }()
	select {
	case err := <-finished:
		t.Fatalf("wait returned before worker finished: %v", err)
	default:
	}
	p.workers.Done()
	select {
	case err := <-finished:
		if err != nil {
			t.Fatalf("wait after worker finished: %v", err)
		}
	case <-time.After(time.Second):
		t.Fatal("wait did not finish after worker stopped")
	}
}

func TestCanceledPeerWaitsDoNotAccumulateGoroutines(t *testing.T) {
	const childEnv = "NETVUE_TEST_PEER_WAIT_CHILD"
	if os.Getenv(childEnv) != "1" {
		cmd := exec.CommandContext(t.Context(), os.Args[0],
			"-test.run=^TestCanceledPeerWaitsDoNotAccumulateGoroutines$")
		cmd.Env = append(os.Environ(), childEnv+"=1")
		output, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("isolated wait test: %v\n%s", err, output)
		}
		return
	}

	p := newWebRTCPeer(t.Context(), "192.168.10.20", "closing")
	p.workers.Add(1)
	defer p.workers.Done()
	p.close()
	before := runtime.NumGoroutine()
	for range 64 {
		ctx, cancel := context.WithCancel(t.Context())
		cancel()
		if err := waitPeerWorkers(ctx, p); !errors.Is(err, context.Canceled) {
			t.Fatalf("canceled wait = %v", err)
		}
	}
	if added := runtime.NumGoroutine() - before; added > 4 {
		t.Fatalf("canceled waits left %d goroutines blocked", added)
	}
}

func TestWebRTCCloseActiveAtTombstoneLimit(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error { <-ctx.Done(); return nil })
	p := newWebRTCPeer(manager.ctx, "192.168.10.20", "active")
	manager.mu.Lock()
	manager.peers[p.key()] = p
	for i := 0; i < maxTombstones; i++ {
		manager.tombstones[fmt.Sprintf("old/%d", i)] = time.Now().Add(time.Minute)
	}
	manager.mu.Unlock()
	response := requestWebRTC(t, manager.Handler(), http.MethodDelete, "/api/v1/cameras/192.168.10.20/webrtc/active", nil)
	if response.Code != http.StatusNoContent {
		t.Fatalf("active close at capacity: %d", response.Code)
	}
}

func TestWebRTCCandidateLimit(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error { <-ctx.Done(); return nil })
	p := newWebRTCPeer(manager.ctx, "192.168.10.20", "session")
	pc, err := webrtc.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		t.Fatal(err)
	}
	p.pc = pc
	p.remoteCandidates = webRTCMaxEvents
	manager.mu.Lock()
	manager.peers[p.key()] = p
	manager.mu.Unlock()
	defer p.close()
	response := requestWebRTC(t, manager.Handler(), http.MethodPost,
		"/api/v1/cameras/192.168.10.20/webrtc/session/candidates",
		map[string]any{"candidate": map[string]string{"candidate": ""}})
	if response.Code != http.StatusTooManyRequests {
		t.Fatalf("candidate limit: %d %s", response.Code, response.Body)
	}
}

func TestWebRTCEstablishmentTimeout(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error { <-ctx.Done(); return nil })
	p := newWebRTCPeer(manager.ctx, "192.168.10.20", "session")
	close(p.prepared)
	manager.mu.Lock()
	manager.peers[p.key()] = p
	manager.wg.Add(1)
	manager.mu.Unlock()
	go manager.watchPeer(p, make(chan struct{}), 30*time.Millisecond)
	select {
	case <-p.ctx.Done():
	case <-time.After(time.Second):
		t.Fatal("establishment timeout did not close the peer")
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if len(p.events) == 0 || p.events[0].Code != "connection_timeout" {
		t.Fatalf("timeout event: %+v", p.events)
	}
}

func TestWebRTCStartupAndICEHaveSeparateDeadlines(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		manager := &Manager{peers: make(map[string]*webRTCPeer)}
		p := newWebRTCPeer(t.Context(), "192.168.10.20", "slow")
		manager.peers[p.key()] = p
		manager.wg.Add(1)
		go manager.watchPeer(p, make(chan struct{}), 15*time.Second)
		synctest.Wait()
		time.Sleep(14 * time.Second)
		close(p.prepared)
		synctest.Wait()
		time.Sleep(14 * time.Second)
		synctest.Wait()
		if p.ctx.Err() != nil {
			t.Fatal("RTSP startup consumed the ICE connection deadline")
		}
		time.Sleep(time.Second)
		synctest.Wait()
		manager.wg.Wait()
		if p.ctx.Err() == nil || len(p.events) != 1 || p.events[0].Code != "connection_timeout" {
			t.Fatalf("ICE deadline did not close peer: %+v", p.events)
		}
	})
}

func TestWebRTCUnreadyPublicationHasBoundedStartup(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		manager := &Manager{peers: make(map[string]*webRTCPeer)}
		p := newWebRTCPeer(t.Context(), "192.168.10.20", "unavailable")
		manager.peers[p.key()] = p
		manager.wg.Add(1)
		go manager.watchPeer(p, make(chan struct{}), 15*time.Second)
		synctest.Wait()
		time.Sleep(15 * time.Second)
		synctest.Wait()
		manager.wg.Wait()
		if p.ctx.Err() == nil || len(p.events) != 1 || p.events[0].Code != "startup_timeout" {
			t.Fatalf("startup deadline did not close peer: %+v", p.events)
		}
		if manager.webRTCPeer(p.host, p.id) != nil {
			t.Fatal("timed-out startup retained the peer reservation")
		}
	})
}

func TestWebRTCCameraIsAvailableAfterPeerWorkersStop(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error { <-ctx.Done(); return nil })
	host := "192.168.10.20"
	oldPeer := newWebRTCPeer(manager.ctx, host, "old-session")
	manager.mu.Lock()
	manager.peers[oldPeer.key()] = oldPeer
	manager.wg.Add(1)
	manager.mu.Unlock()
	watchDone := make(chan struct{})
	go func() {
		manager.watchPeer(oldPeer, make(chan struct{}), time.Hour)
		close(watchDone)
	}()
	oldPeer.close()
	select {
	case <-watchDone:
	case <-time.After(time.Second):
		t.Fatal("closed peer did not release its camera")
	}
	if manager.webRTCPeer(host, oldPeer.id) != nil {
		t.Fatal("closed peer still reserves its camera")
	}
	newPeer := newWebRTCPeer(manager.ctx, host, "new-session")
	manager.mu.Lock()
	manager.peers[newPeer.key()] = newPeer
	manager.mu.Unlock()
	defer newPeer.close()
	if manager.webRTCPeer(host, newPeer.id) != newPeer {
		t.Fatal("camera could not accept a replacement WebRTC peer")
	}
}

func TestStopCameraWaitsForItsPeerOnly(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error { <-ctx.Done(); return nil })
	for _, entry := range []struct{ host, name string }{{"192.168.10.20", "a"}, {"192.168.10.21", "b"}} {
		if _, _, err := manager.AddCamera(entry.host, entry.name); err != nil {
			t.Fatal(err)
		}
	}
	p := newWebRTCPeer(manager.ctx, "192.168.10.20", "session")
	other := newWebRTCPeer(manager.ctx, "192.168.10.21", "other")
	p.workers.Add(1)
	manager.mu.Lock()
	manager.peers[p.key()], manager.peers[other.host] = p, other
	manager.mu.Unlock()
	defer other.close()
	done := make(chan error, 1)
	go func() { _, err := manager.StopCamera(context.Background(), p.host); done <- err }()
	select {
	case <-p.ctx.Done():
	case <-time.After(time.Second):
		p.workers.Done()
		t.Fatal("camera stop did not cancel its peer")
	}
	select {
	case <-other.ctx.Done():
		p.workers.Done()
		t.Fatal("stopping one camera canceled the other")
	default:
	}
	select {
	case <-done:
		p.workers.Done()
		t.Fatal("camera stop returned before its peer worker finished")
	default:
	}
	p.workers.Done()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("camera stop did not finish")
	}
}

func TestOpenTalkbackCancellationWhileCameraStopping(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error { <-ctx.Done(); return nil })
	host := "192.168.10.20"
	if _, _, err := manager.AddCamera(host, "a"); err != nil {
		t.Fatal(err)
	}
	manager.mu.RLock()
	camera := manager.cameras[host]
	manager.mu.RUnlock()
	camera.operationMu.Lock()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { _, err := manager.OpenTalkback(ctx, host); done <- err }()
	cancel()
	select {
	case err := <-done:
		if !errors.Is(err, context.Canceled) {
			camera.operationMu.Unlock()
			t.Fatalf("open cancellation: %v", err)
		}
	case <-time.After(time.Second):
		camera.operationMu.Unlock()
		t.Fatal("open ignored cancellation while waiting for camera operation")
	}
	camera.operationMu.Unlock()
}

func TestWebRTCEventsLongPollAndTombstone(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error { <-ctx.Done(); return nil })
	p := newWebRTCPeer(manager.ctx, "192.168.10.20", "abc")
	manager.mu.Lock()
	manager.peers[p.key()] = p
	manager.mu.Unlock()
	api := manager.Handler()
	path := "/api/v1/cameras/192.168.10.20/webrtc/abc"
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() { done <- requestWebRTC(t, api, http.MethodGet, path+"/events?after=0", nil) }()
	select {
	case <-done:
		t.Fatal("events did not wait")
	case <-time.After(30 * time.Millisecond):
	}
	if err := p.answer("synthetic-answer"); err != nil {
		t.Fatal(err)
	}
	response := <-done
	if response.Code != http.StatusOK || !strings.Contains(response.Body.String(), `"seq":1`) {
		t.Fatalf("events: %d %s", response.Code, response.Body)
	}
	if response = requestWebRTC(t, api, http.MethodGet, path+"/events?after=999", nil); response.Code != http.StatusBadRequest {
		t.Fatalf("invalid cursor: %d", response.Code)
	}
	if response = requestWebRTC(t, api, http.MethodDelete, path, nil); response.Code != http.StatusNoContent {
		t.Fatalf("delete: %d", response.Code)
	}
	manager.mu.RLock()
	_, tombstoned := manager.tombstones[webRTCKey("192.168.10.20", "abc")]
	manager.mu.RUnlock()
	if !tombstoned {
		t.Fatal("DELETE failed to tombstone session")
	}
}
