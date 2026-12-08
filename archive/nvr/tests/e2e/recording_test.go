package e2e

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"github.com/mtx26/netvue-ha/internal/netvue/netvuetest"
)

// MediaMTX records by pulling the bridge's stream: the recording becomes
// active, MediaMTX serves the pulled stream, and a recorded segment is listed
// and downloaded through the bridge's playback API.
func TestE2ERecorderPullsBridgeStream(t *testing.T) {
	stack := StartStack(t)
	// The bridge configures MediaMTX to record under /recordings, as deployed.
	if err := os.MkdirAll("/recordings", 0o750); err != nil {
		netvuetest.RequireIntegration(t, "MediaMTX cannot record under /recordings: %v", err)
	}
	tone, err := netvuetest.ToneADTS(stack.FFmpeg, 8000, 440, 2*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	camera := netvuetest.Start(t, netvuetest.Options{
		Host: netvuetest.AllocHost(group), Audio: true, AudioFrames: tone,
		Video: netvuetest.SolidH264(160, 96, 255, 0, 0, 10),
	})
	stack.AddCamera(t, camera.Host(), "recorded")
	ctx := ctxFor(t, 120*time.Second)
	if err := camera.Wait(ctx, "stream", func(s netvuetest.Snapshot) bool { return s.Streaming == 2 && s.VideoFrames >= 5 }); err != nil {
		t.Fatal(err)
	}
	cameraPath := "/api/v1/cameras/" + camera.Host()
	if status, body := stack.Do(t, http.MethodPost, cameraPath+"/recording/start", nil); status != http.StatusOK {
		t.Fatalf("start recording: %d %s", status, body)
	}
	t.Cleanup(func() { stack.Do(t, http.MethodPost, cameraPath+"/recording/stop", nil) })

	poll := func(what string, done func() bool) {
		t.Helper()
		for !done() {
			if ctx.Err() != nil {
				t.Fatalf("%s: %v", what, ctx.Err())
			}
			time.Sleep(500 * time.Millisecond)
		}
	}
	poll("recording active", func() bool {
		_, body := stack.Do(t, http.MethodGet, cameraPath+"/recording", nil)
		var status struct {
			Active bool `json:"active"`
		}
		return json.Unmarshal(body, &status) == nil && status.Active
	})
	pixel, err := netvuetest.DecodeVideoPixel(ctx, stack.FFmpeg, "rtsp://"+recorderRTSP+"/recorded", 160, 96)
	if err != nil || !netvuetest.IsRed(pixel) {
		t.Fatalf("MediaMTX does not serve the pulled stream: %v %v", pixel, err)
	}

	var segment struct {
		ID       string  `json:"id"`
		Duration float64 `json:"duration"`
	}
	poll("recorded segment", func() bool {
		status, body := stack.Do(t, http.MethodGet, cameraPath+"/recordings", nil)
		var list struct {
			Recordings []struct {
				ID       string  `json:"id"`
				Duration float64 `json:"duration"`
			} `json:"recordings"`
		}
		if status != http.StatusOK || json.Unmarshal(body, &list) != nil || len(list.Recordings) == 0 {
			return false
		}
		last := list.Recordings[len(list.Recordings)-1]
		segment.ID, segment.Duration = last.ID, last.Duration
		return segment.Duration >= 3
	})
	request, err := http.NewRequestWithContext(ctx, http.MethodGet,
		fmt.Sprintf("%s%s/recordings/%s/download?duration=2", stack.API, cameraPath, segment.ID), nil)
	if err != nil {
		t.Fatal(err)
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	data, err := io.ReadAll(response.Body)
	if err != nil || response.StatusCode != http.StatusOK {
		t.Fatalf("download segment: %d %v %s", response.StatusCode, err, data)
	}
	file := filepath.Join(t.TempDir(), "segment.mp4")
	if err := os.WriteFile(file, data, 0o600); err != nil {
		t.Fatal(err)
	}
	probe := exec.CommandContext(ctx, stack.FFmpeg, "-hide_banner", "-loglevel", "error",
		"-i", file, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-")
	if output, err := probe.CombinedOutput(); err != nil {
		t.Fatalf("recorded segment does not decode as video and audio: %v: %s", err, output)
	}
	frame := exec.CommandContext(ctx, stack.FFmpeg, "-hide_banner", "-loglevel", "error",
		"-i", file, "-an", "-vf", "scale=1:1", "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1")
	output, err := frame.Output()
	if err != nil || len(output) < 3 || !netvuetest.IsRed([3]byte(output[:3])) {
		t.Fatalf("recorded video is not the camera's: %x %v", output, err)
	}
}
