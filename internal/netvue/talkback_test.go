package netvue

import (
	"context"
	"fmt"
	"net"
	"os"
	"sync"
	"testing"
	"time"

	"github.com/mtx26/netvue-ha/internal/netvue/netvuetest"
)

func testADTS(index byte, channels byte, payload byte) []byte {
	return []byte{0xff, 0xf1, 0x40 | index<<2 | channels>>2, channels << 6, 1, 0x1f, 0xfc, payload}
}

func TestTalkADTSValidation(t *testing.T) {
	frame := testADTS(11, 1, 42)
	for _, tc := range []struct {
		name string
		data []byte
		ok   bool
	}{
		{"valid", frame, true},
		{"empty", nil, false},
		{"truncated header", frame[:5], false},
		{"truncated frame", frame[:7], false},
		{"two frames", append(append([]byte{}, frame...), frame...), false},
		{"trailing garbage", append(append([]byte{}, frame...), 1), false},
		{"profile", append([]byte{0xff, 0xf1, 0xac}, frame[3:]...), false},
		{"crc", append([]byte{0xff, 0xf0}, frame[2:]...), false},
		{"mpeg2", append([]byte{0xff, 0xf9}, frame[2:]...), false},
		{"blocks", append(append([]byte{}, frame[:6]...), 0xfd, 42), false},
		{"no channels", testADTS(11, 0, 1), false},
		{"rate over 48 kHz", testADTS(2, 1, 1), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			rate, channels, err := parseADTSFrame(tc.data)
			if (err == nil) != tc.ok {
				t.Fatalf("parseADTSFrame() = %v", err)
			}
			if tc.ok && (rate != 8000 || channels != 1) {
				t.Fatalf("rate=%d channels=%d", rate, channels)
			}
		})
	}
	if rate, channels, err := parseADTSFrame(testADTS(3, 2, 1)); err != nil || rate != 48000 || channels != 2 {
		t.Fatalf("48 kHz stereo: rate=%d channels=%d err=%v", rate, channels, err)
	}
}

func TestTalkADTSFromFFmpeg(t *testing.T) {
	ffmpeg := os.Getenv("NETVUE_TEST_FFMPEG")
	if ffmpeg == "" {
		t.Skip("set NETVUE_TEST_FFMPEG for the synthetic AAC encoder test")
	}
	frames, err := netvuetest.ToneADTS(ffmpeg, 8000, 440, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	for _, frame := range frames {
		if rate, channels, err := parseADTSFrame(frame); err != nil || rate != 8000 || channels != 1 {
			t.Fatalf("FFmpeg ADTS frame: rate=%d channels=%d err=%v", rate, channels, err)
		}
	}
}

type shortWriteConn struct{ net.Conn }

func (c shortWriteConn) Write(p []byte) (int, error) {
	if len(p) > 3 {
		p = p[:3]
	}
	return c.Conn.Write(p)
}

func TestSessionWriterSerializesWholePackets(t *testing.T) {
	client, server := testPipe(t)
	writer := &sessionWriter{Conn: shortWriteConn{client}}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	var wg sync.WaitGroup
	errs := make(chan error, 2)
	for n := 0; n < 2; n++ {
		wg.Add(1)
		go func(n int) {
			defer wg.Done()
			for i := 0; i < 40; i++ {
				packet, err := EncodeCommand([]map[string]any{{"Q": n, "P": fmt.Sprint(i)}})
				if err != nil {
					errs <- err
					return
				}
				if n == 1 {
					packet = makePacketKind(6, 0, packetMedia, []byte{0x20, 1, 2, 3, 4, byte(i)})
				}
				if err := sendSessionCommand(ctx, writer, packet, "test"); err != nil {
					errs <- err
					return
				}
			}
		}(n)
	}
	for i := 0; i < 80; i++ {
		packet, err := ReadPacket(server)
		if err != nil {
			t.Fatal(err)
		}
		if packet.Kind == packetCommand {
			if _, err := ParseUnits(packet.Body); err != nil {
				t.Fatal(err)
			}
		} else if packet.Kind != packetMedia || len(packet.Body) != 6 || packet.Body[0] != 0x20 {
			t.Fatalf("interleaved packet: %+v", packet)
		}
	}

	wg.Wait()
	close(errs)
	for err := range errs {
		t.Fatal(err)
	}
}
