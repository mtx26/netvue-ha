package manager

import (
	"errors"
	"strings"
	"testing"
)

const testVideoMedia = "m=video 9 UDP/TLS/RTP/SAVPF 109\r\n" +
	"a=rtpmap:109 H264/90000\r\n" +
	"a=fmtp:109 packetization-mode=1;profile-level-id=42e01f\r\n"

func TestWebRTCTalkOfferAudioDirections(t *testing.T) {
	for _, test := range []struct {
		name   string
		offer  string
		accept bool
	}{
		{name: "send only", offer: testAudioSDP("sendonly"), accept: true},
		{name: "bidirectional", offer: testAudioSDP("sendrecv"), accept: true},
		{name: "session send only", offer: testSessionDirection(testAudioSDP(""), "sendonly"), accept: true},
		{name: "media overrides session", offer: testSessionDirection(testAudioSDP("sendonly"), "recvonly"), accept: true},
		{name: "receive only", offer: testAudioSDP("recvonly")},
		{name: "inactive", offer: testAudioSDP("inactive")},
		{name: "session receive only", offer: testSessionDirection(testAudioSDP(""), "recvonly")},
		{name: "media inactive overrides session", offer: testSessionDirection(testAudioSDP("inactive"), "sendrecv")},
		{name: "rejected media", offer: strings.Replace(testAudioSDP("sendonly"), "m=audio 9", "m=audio 0", 1)},
		{name: "no Opus", offer: strings.Replace(testAudioSDP("sendonly"), "a=rtpmap:111 opus/48000/2\r\n", "a=rtpmap:111 PCMU/8000\r\n", 1)},
		{name: "unmapped payload", offer: strings.Replace(testAudioSDP("sendonly"), "SAVPF 111", "SAVPF 112", 1)},
		{name: "no audio", offer: strings.Replace(testAudioSDP(""), "m=audio", "m=application", 1)},
	} {
		t.Run(test.name, func(t *testing.T) {
			err := validateTalkOffer(test.offer)
			if test.accept && err != nil {
				t.Fatalf("microphone offer rejected: %v", err)
			}
			if !test.accept && !errors.Is(err, errWebRTCCodecMismatch) {
				t.Fatalf("offer without an Opus microphone: %v", err)
			}
		})
	}
}

func TestWebRTCTalkOfferRejectsVideo(t *testing.T) {
	for _, test := range []struct {
		name   string
		offer  string
		accept bool
	}{
		{name: "receive only", offer: testAudioSDP("sendonly") + testVideoMedia + "a=recvonly\r\n"},
		{name: "bidirectional", offer: testAudioSDP("sendonly") + testVideoMedia + "a=sendrecv\r\n"},
		{name: "default direction", offer: testAudioSDP("sendonly") + testVideoMedia},
		{name: "session receive only", offer: testSessionDirection(testAudioSDP("sendonly")+testVideoMedia, "recvonly")},
		{name: "send only", offer: testAudioSDP("sendonly") + testVideoMedia + "a=sendonly\r\n", accept: true},
		{name: "inactive", offer: testAudioSDP("sendonly") + testVideoMedia + "a=inactive\r\n", accept: true},
		{name: "rejected media", offer: testAudioSDP("sendonly") + strings.Replace(testVideoMedia, "m=video 9", "m=video 0", 1), accept: true},
	} {
		t.Run(test.name, func(t *testing.T) {
			err := validateTalkOffer(test.offer)
			if test.accept && err != nil {
				t.Fatalf("offer requesting no video rejected: %v", err)
			}
			if !test.accept && !errors.Is(err, errWebRTCCodecMismatch) {
				t.Fatalf("offer requesting video: %v", err)
			}
		})
	}
	if err := validateTalkOffer("m=audio"); err == nil || errors.Is(err, errWebRTCCodecMismatch) {
		t.Fatalf("malformed SDP: %v", err)
	}
}

func testSessionDirection(sdp, direction string) string {
	return strings.Replace(sdp, "t=0 0\r\n", "t=0 0\r\na="+direction+"\r\n", 1)
}

func testAudioSDP(direction string) string {
	sdp := "v=0\r\n" +
		"o=- 0 0 IN IP4 127.0.0.1\r\n" +
		"s=-\r\n" +
		"t=0 0\r\n" +
		"m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n" +
		"c=IN IP4 0.0.0.0\r\n" +
		"a=rtpmap:111 opus/48000/2\r\n"
	if direction != "" {
		sdp += "a=" + direction + "\r\n"
	}
	return sdp
}

// Moved from fuzz_concurrency_test.go.
func FuzzWebRTCSDP(f *testing.F) {
	video := "m=video 9 UDP/TLS/RTP/SAVPF 102\r\nc=IN IP4 0.0.0.0\r\na=rtpmap:102 H264/90000\r\n" +
		"a=fmtp:102 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64001f\r\na=recvonly\r\n"
	head := "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
	f.Add(testAudioSDP("sendonly"))
	f.Add(testAudioSDP("sendrecv") + video)
	f.Add(head + video)
	f.Add(testAudioSDP("recvonly"))
	f.Add(testAudioSDP("inactive"))
	f.Add(head + "m=audio 0 UDP/TLS/RTP/SAVPF 111\r\na=rtpmap:111 opus/48000/2\r\na=sendonly\r\n")
	f.Add("")
	f.Add("m=video")
	f.Fuzz(func(t *testing.T, text string) {
		if len(text) > 128<<10 {
			return
		}
		if validateTalkOffer(text) == nil && !strings.Contains(strings.ToLower(text), "opus/48000/2") {
			t.Fatal("talk offer accepted without an Opus microphone")
		}
	})
}
