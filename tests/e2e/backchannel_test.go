package e2e

import (
	"bytes"
	"fmt"
	"os/exec"
	"slices"
	"sort"
	"testing"
	"time"

	"github.com/bluenviron/gortsplib/v5"
	"github.com/bluenviron/gortsplib/v5/pkg/base"
	"github.com/bluenviron/gortsplib/v5/pkg/description"
	"github.com/bluenviron/gortsplib/v5/pkg/format"
	"github.com/mtx26/netvue-ha/internal/netvue/netvuetest"
	"github.com/pion/rtp"
)

// opusTone returns 20 ms Opus packets of a sine wave from ffmpeg (libopus).
func opusTone(t *testing.T, ffmpeg string, hz int, seconds int) [][]byte {
	t.Helper()
	command := exec.Command(ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
		"-i", fmt.Sprintf("sine=frequency=%d:sample_rate=48000:duration=%d", hz, seconds),
		"-ac", "1", "-c:a", "libopus", "-application", "voip", "-frame_duration", "20", "-f", "ogg", "pipe:1")
	data, err := command.Output()
	if err != nil {
		netvuetest.RequireIntegration(t, "ffmpeg cannot encode Opus (libopus missing?): %v", err)
		return nil
	}
	var packets [][]byte
	var current []byte
	for len(data) >= 27 {
		if string(data[:4]) != "OggS" {
			t.Fatal("invalid Ogg page")
		}
		segments := int(data[26])
		table := data[27 : 27+segments]
		data = data[27+segments:]
		for _, size := range table {
			current = append(current, data[:size]...)
			data = data[size:]
			if size < 255 {
				packets = append(packets, current)
				current = nil
			}
		}
	}
	// The first two packets are OpusHead and OpusTags.
	if len(packets) < 50 {
		t.Fatalf("only %d Ogg packets", len(packets))
	}
	return packets[2:]
}

// Microphone (Opus on the ONVIF RTSP backchannel, as go2rtc sends it) ->
// bridge -> AAC ADTS -> simulated camera. The camera's recording is decoded
// independently and its cadence is checked.
func TestE2EBackchannelTalkback(t *testing.T) {
	stack := StartStack(t)
	tone, err := netvuetest.ToneADTS(stack.FFmpeg, 8000, 440, 2*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	camera := netvuetest.Start(t, netvuetest.Options{
		Host: netvuetest.AllocHost(group), Audio: true, AudioFrames: tone,
		Video: netvuetest.SolidH264(160, 96, 255, 0, 0, 10),
	})
	url := stack.AddCamera(t, camera.Host(), "talk")
	ctx := ctxFor(t, 90*time.Second)
	if err := camera.Wait(ctx, "stream", func(s netvuetest.Snapshot) bool { return s.Streaming == 2 && s.VideoFrames >= 5 }); err != nil {
		t.Fatal(err)
	}

	u, err := base.ParseURL(url)
	if err != nil {
		t.Fatal(err)
	}
	client := &gortsplib.Client{Scheme: u.Scheme, Host: u.Host, Protocol: ptr(gortsplib.ProtocolTCP), RequestBackChannels: true}
	if err := client.Start(); err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	var desc *description.Session
	for desc == nil {
		// The path answers 404 until the first IDR is published.
		if desc, _, err = client.Describe(u); err != nil {
			if ctx.Err() != nil {
				t.Fatalf("describe %s: %v", url, err)
			}
			time.Sleep(200 * time.Millisecond)
		}
	}
	var microphone *description.Media
	for _, media := range desc.Medias {
		if media.IsBackChannel {
			microphone = media
		}
	}
	if microphone == nil {
		t.Fatal("the main stream offers no backchannel")
	}
	if opus, ok := microphone.Formats[0].(*format.Opus); !ok || opus.ChannelCount != 2 {
		t.Fatalf("backchannel format %#v, want Opus/48000/2", microphone.Formats[0])
	}
	if err := client.SetupAll(desc.BaseURL, desc.Medias); err != nil {
		t.Fatal(err)
	}
	if _, err := client.Play(nil); err != nil {
		t.Fatal(err)
	}

	beforeTalk := camera.State()
	if beforeTalk.TalkFrames != 0 || slices.Contains(beforeTalk.Directions, 3) {
		t.Fatalf("talkback opened without speech: %+v", beforeTalk)
	}
	// Speak a 700 Hz tone in real time, 20 ms per packet; speech opens on
	// the first packet and closes after one second without one.
	packets := opusTone(t, stack.FFmpeg, 700, 4)
	ticker := time.NewTicker(20 * time.Millisecond)
	defer ticker.Stop()
	for i, payload := range packets {
		<-ticker.C
		err := client.WritePacketRTP(microphone, &rtp.Packet{
			Header:  rtp.Header{Version: 2, PayloadType: 111, SequenceNumber: uint16(i), Timestamp: uint32(i) * 960, SSRC: 1},
			Payload: payload,
		})
		if err != nil {
			t.Fatal(err)
		}
		if s := camera.State(); s.TalkFrames >= 20 {
			break
		}
	}
	talkCtx := ctxFor(t, 10*time.Second)
	if err := camera.Wait(talkCtx, "talkback frames", func(s netvuetest.Snapshot) bool { return s.TalkFrames >= 12 }); err != nil {
		t.Fatal(err)
	}
	if err := camera.Wait(talkCtx, "listen direction restored", func(s netvuetest.Snapshot) bool {
		// The video-only sub-stream session sends no audio direction.
		return slices.Equal(s.Directions, []int{1, 3, 1})
	}); err != nil {
		t.Fatalf("%v: directions %v", err, camera.State().Directions)
	}
	state := camera.State()
	if state.Logins != beforeTalk.Logins || state.LiveRequests != beforeTalk.LiveRequests || state.Streaming != 2 {
		t.Fatalf("talkback restarted the camera session: before %+v, after %+v", beforeTalk, state)
	}
	if len(state.ProtocolError) != 0 {
		t.Fatalf("protocol errors: %v", state.ProtocolError)
	}

	frames := camera.Talk()
	// Content: valid ADTS at 8 kHz mono that decodes to the spoken tone.
	var adts []byte
	for _, f := range frames {
		adts = append(adts, f.Payload...)
	}
	split, rate, channels, err := netvuetest.SplitADTS(adts)
	if err != nil || len(split) != len(frames) || rate != 8000 || channels != 1 {
		t.Fatalf("talk payloads are not one ADTS frame each at 8 kHz mono: %d/%d frames, %d Hz, %d ch: %v", len(split), len(frames), rate, channels, err)
	}
	command := exec.CommandContext(ctx, stack.FFmpeg, "-hide_banner", "-loglevel", "error", "-f", "aac", "-i", "pipe:0", "-f", "s16le", "-ar", "8000", "-ac", "1", "pipe:1")
	command.Stdin = bytes.NewReader(adts)
	pcm, err := command.Output()
	if err != nil {
		t.Fatalf("decode talkback AAC: %v", err)
	}
	if peak := netvuetest.PeakS16LE(pcm); peak < 1000 {
		t.Fatalf("talkback audio is silent (peak %d)", peak)
	}
	// Every AAC frame must carry the tone, not only the stream on average.
	steady := pcm[len(pcm)/4:]
	for i := 0; i+2048 <= len(steady); i += 2048 {
		if peak := netvuetest.PeakS16LE(steady[i : i+2048]); peak < 1000 {
			t.Fatalf("talkback frame block %d is silent or damaged (peak %d)", i/2048, peak)
		}
	}
	// Skip the AAC priming/Opus ramp-up at the start before measuring pitch.
	if hz := zeroCrossingHz(pcm[len(pcm)/4:], 8000); hz < 600 || hz > 800 {
		t.Fatalf("talkback pitch %.0f Hz, spoken tone is 700 Hz", hz)
	}

	// Cadence: one AAC frame (1024 samples at 8 kHz = 128 ms) per packet, in order.
	var gaps, steps []float64
	for i := 1; i < len(frames); i++ {
		gaps = append(gaps, float64(frames[i].At.Sub(frames[i-1].At))/float64(time.Millisecond))
		step := int64(frames[i].PTS) - int64(frames[i-1].PTS)
		if step <= 0 {
			t.Fatalf("talk PTS not increasing at frame %d: %d -> %d", i, frames[i-1].PTS, frames[i].PTS)
		}
		steps = append(steps, float64(step))
	}
	if m := median(gaps); m < 90 || m > 170 {
		t.Fatalf("median talk packet interval %.0f ms, want about 128 ms", m)
	}
	if m := median(steps); m < 100 || m > 150 {
		t.Fatalf("median talk PTS step %.0f ms, want about 128 ms", m)
	}
}

func zeroCrossingHz(pcm []byte, rate int) float64 {
	crossings, previous, n := 0, int16(0), len(pcm)/2
	for i := 0; i < n; i++ {
		v := int16(uint16(pcm[2*i]) | uint16(pcm[2*i+1])<<8)
		if i > 0 && (previous < 0) != (v < 0) {
			crossings++
		}
		previous = v
	}
	return float64(crossings) / 2 / (float64(n) / float64(rate))
}

func median(values []float64) float64 {
	sorted := slices.Clone(values)
	sort.Float64s(sorted)
	return sorted[len(sorted)/2]
}
