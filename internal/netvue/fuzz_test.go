package netvue

import (
	"context"
	"encoding/binary"
	"log/slog"
	"testing"
	"time"

	"github.com/mtx26/netvue-ha/internal/netvue/netvuetest"
)

// FuzzHandleMedia sends two camera media packets through the LIVE receiver to
// a publication on a real RTSP server: a panic there would stop every camera.
// Two packets reach the parameter changes and the wait for an IDR.
func FuzzHandleMedia(f *testing.F) {
	video := func(timestamp uint32, accessUnit []byte) []byte {
		body := make([]byte, mediaHeaderSize+len(accessUnit))
		body[0] = videoFrameType << 4
		binary.LittleEndian.PutUint32(body[1:], timestamp)
		copy(body[mediaHeaderSize:], accessUnit)
		return body
	}
	// Small images: the fuzzer minimizes every new input, at a cost per byte.
	small := netvuetest.SolidH264(16, 16, 255, 0, 0, 2)
	resized := netvuetest.SolidH264(32, 16, 0, 0, 255, 2)
	f.Add(video(0, small[0].Data), video(40, small[1].Data))
	f.Add(video(0, small[0].Data), video(40, resized[0].Data))
	f.Add(video(0, resized[1].Data), video(40, resized[0].Data))
	f.Add(video(0, testIDR), video(0, testPFrame))
	f.Add(video(0, small[0].Data), []byte{audioFrameType << 4, 0, 0, 0, 0, 0xff, 0xf1})
	f.Add([]byte{videoFrameType << 4, 0, 0, 0, 0, 0, 0, 1}, []byte{})

	server, err := ListenRTSP("127.0.0.1:0")
	if err != nil {
		f.Fatal(err)
	}
	f.Cleanup(server.Close)
	discard := slog.New(slog.DiscardHandler)
	f.Fuzz(func(t *testing.T, first, second []byte) {
		publisher := newVideoPublisher(RTSPOutput{Server: server, Path: "/fuzz", Log: discard})
		defer publisher.Close()
		receiver := liveReceiver{
			ctx: context.Background(), publisher: publisher, log: discard, channelReady: true,
			startupTimeout: time.Minute, silenceTimeout: time.Minute,
		}
		for _, body := range [][]byte{first, second} {
			if _, err := receiver.handleMedia(body); err != nil {
				return
			}
		}
		if width, height := publisher.Resolution(); publisher.PublishedFrames() > 0 &&
			(width <= 0 || height <= 0 || width > maxH264Width || height > maxH264Height) {
			t.Fatalf("published a %dx%d stream", width, height)
		}
	})
}

func FuzzParseAudioFrame(f *testing.F) {
	f.Add([]byte{0x20, 1, 0, 0, 0, 0xaa})
	f.Add([]byte{0x22, 1, 0, 0, 0, 0xaa, 0xbb})
	f.Add([]byte{0x10, 0, 0, 0, 0, 1})
	f.Add([]byte{0x20, 0, 0, 0, 0})
	f.Add([]byte{})
	f.Fuzz(func(t *testing.T, body []byte) {
		frame, audio, err := parseAudioFrame(body)
		if err != nil && audio {
			t.Fatalf("parseAudioFrame returned audio with error %v", err)
		}
		if err != nil {
			return
		}
		if audio && (len(frame.payload) == 0 || len(frame.payload) != len(body)-mediaHeaderSize) {
			t.Fatalf("audio payload length %d for body length %d", len(frame.payload), len(body))
		}
		if audio && frame.pcm != (body[0]&audioPCMFlag != 0) {
			t.Fatal("PCM flag does not match header")
		}
	})
}

func FuzzParseAudioParameters(f *testing.F) {
	for _, seed := range []string{
		`{"P":[[1,1,2,[8000,16,1]]]}`,
		`{"P":[[1,1,1,[0,0,0]],[1,1,2,[48000,16,2]]]}`,
		`{"P":[[1,1,2,[1,16,1]]]}`,
		`{"P":[[1,1,2,[8000,null,1]]]}`,
		`{"P":null}`,
		`{"P":"x"}`,
		`{}`,
	} {
		f.Add([]byte(seed))
	}
	f.Fuzz(func(t *testing.T, body []byte) {
		// The same JSON object model as ParseUnits: one command unit.
		units, err := ParseUnits(append(append([]byte{'['}, body...), ']'))
		if err != nil || len(units) != 1 {
			return
		}
		parameters, err := parseAudioParameters(units[0])
		if err != nil {
			if parameters != nil {
				t.Fatal("parseAudioParameters returned values with an error")
			}
			return
		}
		if parameters != nil && (parameters.sampleRate < 8000 || parameters.sampleRate > 48000 ||
			parameters.channels < 1 || parameters.channels > 2) {
			t.Fatalf("accepted out-of-range parameters %+v", *parameters)
		}
	})
}

func FuzzParseADTSFrame(f *testing.F) {
	frame := testADTS(11, 1, 42)
	f.Add(frame)
	f.Add(append(append([]byte{}, frame...), frame...))
	f.Add(testADTS(3, 2, 1))
	f.Add(frame[:6])
	f.Add([]byte{0xff, 0xf1})
	f.Add([]byte{})
	f.Fuzz(func(t *testing.T, data []byte) {
		rate, channels, err := parseADTSFrame(data)
		if err != nil {
			return
		}
		if rate < 8000 || rate > 48000 || channels < 1 || channels > 2 {
			t.Fatalf("accepted invalid audio: rate=%d channels=%d", rate, channels)
		}
	})
}
