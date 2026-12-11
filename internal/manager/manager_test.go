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
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/mtx26/netvue-ha/internal/netvue"
	"github.com/mtx26/netvue-ha/internal/netvue/netvuetest"
)

func TestManagerRunsFiveIndependentCameras(t *testing.T) {
	started := make(chan string, 5)
	manager := newTestManager(t, func(ctx context.Context, _, host, _ string) error {
		started <- host
		<-ctx.Done()
		return nil
	})

	for i := 10; i < 15; i++ {
		host := fmt.Sprintf("192.168.10.%d", i)
		stream := fmt.Sprintf("camera_%d", i)
		camera, added, err := manager.AddCamera(host, stream, "")
		if err != nil || !added {
			t.Fatalf("AddCamera(%q) = %v, %v", host, added, err)
		}
		if camera.RTSPURL != "rtsp://127.0.0.1:8554/"+stream {
			t.Fatalf("camera RTSP URL = %q", camera.RTSPURL)
		}
	}
	for range 5 {
		select {
		case <-started:
		case <-time.After(time.Second):
			t.Fatal("camera session did not start")
		}
	}

	cameras := manager.Cameras()
	if len(cameras) != 5 {
		t.Fatalf("camera count = %d, want 5", len(cameras))
	}
	for i := 1; i < len(cameras); i++ {
		if cameras[i-1].Host >= cameras[i].Host {
			t.Fatalf("camera list is not sorted: %q >= %q", cameras[i-1].Host, cameras[i].Host)
		}
	}
	if _, added, err := manager.AddCamera("192.168.10.10", "camera_10", ""); err != nil || added {
		t.Fatalf("idempotent AddCamera() = added %v, error %v", added, err)
	}
	if _, _, err := manager.AddCamera("192.168.10.10", "different", ""); !errors.Is(err, ErrCameraConflict) {
		t.Fatalf("same host with another stream error = %v", err)
	}
	if _, _, err := manager.AddCamera("192.168.10.20", "camera_10", ""); !errors.Is(err, ErrCameraConflict) {
		t.Fatalf("duplicate stream error = %v", err)
	}
}

func TestCameraHealthTracksMediaRecoveryWithoutAffectingOtherCameras(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	for _, host := range []string{"192.168.10.20", "192.168.10.21"} {
		if _, _, err := manager.AddCamera(host, "camera_"+host[len(host)-2:], ""); err != nil {
			t.Fatal(err)
		}
	}
	manager.mu.RLock()
	first := manager.cameras["192.168.10.20"]
	second := manager.cameras["192.168.10.21"]
	firstDone, secondDone := first.done, second.done
	manager.mu.RUnlock()
	now := time.Now()
	manager.observeSession(first, firstDone, netvue.SessionEvent{FrameAt: now.Add(-15 * time.Second), FrameRate: 12.5})
	manager.observeSession(second, secondDone, netvue.SessionEvent{FrameAt: now, FrameRate: 0.8, BitrateKbps: 950, Width: 1920, Height: 1080})
	camera, _ := manager.Camera(first.Host)
	if camera.Health.State != "degraded" || camera.Health.DowntimeSeconds < 15 || camera.Health.FrameRate != 0 ||
		camera.Health.BitrateKbps != 0 || camera.Health.Width != 0 {
		t.Fatalf("stalled camera = %+v", camera.Health)
	}
	for range 3 {
		manager.observeSession(first, firstDone, netvue.SessionEvent{Error: "Connection error"})
	}
	camera, _ = manager.Camera(first.Host)
	other, _ := manager.Camera(second.Host)
	if camera.Health.State != "unavailable" || camera.Health.ReconnectionCount != 3 ||
		camera.Health.LastError != "Connection error" || camera.Health.FrameRate != 0 ||
		other.Health.State != "connected" ||
		other.Health.FrameRate != 0.8 || other.Health.BitrateKbps != 950 ||
		other.Health.Width != 1920 || other.Health.Height != 1080 {
		t.Fatalf("health after retries = %+v; other camera = %+v", camera.Health, other.Health)
	}
	manager.observeSession(first, firstDone, netvue.SessionEvent{FrameAt: time.Now()})
	camera, _ = manager.Camera(first.Host)
	if camera.Health.State != "recovered" || camera.Health.DowntimeSeconds < 15 || camera.Health.LastFrameAt == nil {
		t.Fatalf("health after recovery = %+v", camera.Health)
	}
	manager.observeSession(first, make(chan struct{}), netvue.SessionEvent{Error: "obsolete"})
	camera, _ = manager.Camera(first.Host)
	if camera.Health.LastError != "Connection error" || camera.Health.ReconnectionCount != 3 {
		t.Fatalf("obsolete callback changed health: %+v", camera.Health)
	}
}

func TestCameraSubStreamRunsAndStopsWithTheCamera(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	previous := subStreamRetryDelay
	subStreamRetryDelay = time.Millisecond
	t.Cleanup(func() { subStreamRetryDelay = previous })
	started, stopped := make(chan string, 1), make(chan struct{})
	attempts := 0
	manager.runSubStream = func(ctx context.Context, _, _, rtspURL string, observe func(netvue.SessionEvent)) error {
		if attempts++; attempts == 1 {
			// An error the supervisor does not retry must not end the sub-stream for good.
			return netvue.ErrProtocol
		}
		observe(netvue.SessionEvent{FrameAt: time.Now()})
		started <- rtspURL
		<-ctx.Done()
		close(stopped)
		return nil
	}
	if _, _, err := manager.AddCamera("192.168.10.20", "camera_sd", ""); !errors.Is(err, ErrInvalidCamera) {
		t.Fatalf("reserved sub-stream name error = %v", err)
	}
	camera, _, err := manager.AddCamera("192.168.10.20", "camera", "")
	if err != nil {
		t.Fatal(err)
	}
	if url := <-started; url != camera.RTSPURL+"_sd" {
		t.Fatalf("sub-stream URL = %q", url)
	}
	if current, _ := manager.Camera(camera.Host); current.State != stateSupervising ||
		current.SubStream == nil || current.SubStream.State != "connected" || current.SubStream.Error != "" {
		t.Fatalf("after a sub-stream failure and a frame: state %q, sub-stream %+v",
			current.State, current.SubStream)
	}
	if _, err := manager.StopCamera(context.Background(), camera.Host); err != nil {
		t.Fatal(err)
	}
	select {
	case <-stopped:
	default:
		t.Fatal("camera reported stopped while its sub-stream was still running")
	}
}

func TestSDCameraServesItsSubStreamFromItsOnlySession(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	qualities := make(chan string, 1)
	manager.runSession = func(ctx context.Context, _, _, _, quality string, _ *netvue.LiveTalkback, _ func(netvue.SessionEvent)) error {
		qualities <- quality
		<-ctx.Done()
		return nil
	}
	manager.runSubStream = func(context.Context, string, string, string, func(netvue.SessionEvent)) error {
		t.Error("an SD camera opened a second session")
		return nil
	}
	handler := manager.Handler()
	request(t, handler, http.MethodPost, "/api/v1/cameras",
		`{"host":"192.168.10.20","stream_name":"camera","quality":"4k"}`, http.StatusBadRequest)
	body := request(t, handler, http.MethodPost, "/api/v1/cameras",
		`{"host":"192.168.10.20","stream_name":"camera","quality":"sd"}`, http.StatusAccepted).Body.String()
	if !strings.Contains(body, `"quality":"sd"`) || strings.Contains(body, "sub_stream") {
		t.Fatalf("SD camera = %s", body)
	}
	if quality := <-qualities; quality != "sd" {
		t.Fatalf("main session quality = %q", quality)
	}
	// Another quality is another camera: Home Assistant deletes it first.
	request(t, handler, http.MethodPost, "/api/v1/cameras",
		`{"host":"192.168.10.20","stream_name":"camera"}`, http.StatusConflict)
	if _, added, err := manager.AddCamera("192.168.10.20", "camera", "sd"); err != nil || added {
		t.Fatalf("same SD camera again: added %v, error %v", added, err)
	}
}

func TestSubStreamFailureIsReported(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	// Unbuffered: the camera is checked before the sub-stream fails.
	failed := make(chan struct{})
	manager.runSubStream = func(ctx context.Context, _, _, _ string, observe func(netvue.SessionEvent)) error {
		<-failed
		observe(netvue.SessionEvent{Error: "Camera refused the session"})
		failed <- struct{}{}
		<-ctx.Done()
		return nil
	}
	camera, _, err := manager.AddCamera("192.168.10.20", "camera", "")
	if err != nil {
		t.Fatal(err)
	}
	if camera.SubStream == nil || camera.SubStream.State != "connecting" {
		t.Fatalf("new camera sub-stream = %+v", camera.SubStream)
	}
	failed <- struct{}{}
	<-failed
	if current, _ := manager.Camera(camera.Host); current.SubStream.State != "unavailable" ||
		current.SubStream.Error != "Camera refused the session" {
		t.Fatalf("failed sub-stream = %+v", current.SubStream)
	}
}

func TestFailedSessionIsRetriedSlowly(t *testing.T) {
	previous := failedRetryDelay
	failedRetryDelay = 10 * time.Millisecond
	t.Cleanup(func() { failedRetryDelay = previous })
	var attempts atomic.Int32
	retried := make(chan struct{})
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		if attempts.Add(1) == 1 {
			return netvue.ErrAuthenticationRejected
		}
		close(retried)
		<-ctx.Done()
		return nil
	})
	if _, _, err := manager.AddCamera("192.168.10.20", "camera", ""); err != nil {
		t.Fatal(err)
	}
	waitForSignal(t, retried, "retried session")
	if camera, _ := manager.Camera("192.168.10.20"); camera.State != stateSupervising || camera.Error != "" {
		t.Fatalf("retried camera = %+v", camera)
	}
}

func TestStoppingAFailedSessionCancelsItsRetry(t *testing.T) {
	previous := failedRetryDelay
	failedRetryDelay = 20 * time.Millisecond
	t.Cleanup(func() { failedRetryDelay = previous })
	manager := newTestManager(t, func(context.Context, string, string, string) error {
		return netvue.ErrAuthenticationRejected
	})
	if _, _, err := manager.AddCamera("192.168.10.20", "camera", ""); err != nil {
		t.Fatal(err)
	}
	waitForState(t, manager, "192.168.10.20", stateFailed)
	if _, err := manager.StopCamera(context.Background(), "192.168.10.20"); err != nil {
		t.Fatal(err)
	}
	time.Sleep(4 * failedRetryDelay)
	if camera, _ := manager.Camera("192.168.10.20"); camera.State != stateStopped {
		t.Fatalf("stopped camera state = %q after the retry delay", camera.State)
	}
}

func TestCamerasAreRestoredAfterARestart(t *testing.T) {
	file := filepath.Join(t.TempDir(), "cameras.json")
	block := func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	}
	first := newTestManager(t, block)
	first.camerasFile = file
	if _, _, err := first.AddCamera("192.168.10.20", "garage", "sd"); err != nil {
		t.Fatal(err)
	}
	if _, _, err := first.AddCamera("192.168.10.21", "jardin", ""); err != nil {
		t.Fatal(err)
	}
	if _, err := first.DeleteCamera(context.Background(), "192.168.10.21"); err != nil {
		t.Fatal(err)
	}

	restarted := newTestManager(t, block)
	restarted.camerasFile = file
	restarted.restoreCameras()
	cameras := restarted.Cameras()
	if len(cameras) != 1 || cameras[0].Host != "192.168.10.20" || cameras[0].StreamName != "garage" ||
		cameras[0].Quality != "sd" || cameras[0].State != stateSupervising {
		t.Fatalf("restored cameras = %+v", cameras)
	}

	if err := os.WriteFile(file, []byte("not json"), 0o600); err != nil {
		t.Fatal(err)
	}
	unreadable := newTestManager(t, block)
	unreadable.camerasFile = file
	unreadable.restoreCameras()
	if cameras := unreadable.Cameras(); len(cameras) != 0 {
		t.Fatalf("cameras restored from an invalid file: %+v", cameras)
	}
}

func TestManagerCanonicalizesCameraAddressAcrossOperations(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})

	camera, added, err := manager.AddCamera("::ffff:192.168.10.20", "one_camera", "")
	if err != nil || !added || camera.Host != "192.168.10.20" {
		t.Fatalf("AddCamera() = %+v, added %v, error %v", camera, added, err)
	}
	if _, added, err := manager.AddCamera("192.168.10.20", "one_camera", ""); err != nil || added {
		t.Fatalf("duplicate AddCamera() = added %v, error %v", added, err)
	}
	if _, found := manager.Camera("::ffff:192.168.10.20"); !found {
		t.Fatal("camera not found by its IPv4-mapped address")
	}
	if _, err := manager.StopCamera(context.Background(), "::ffff:192.168.10.20"); err != nil {
		t.Fatalf("StopCamera() error = %v", err)
	}
}

func TestManagerConcurrentAddStartsOneSession(t *testing.T) {
	var starts atomic.Int32
	started := make(chan struct{}, 1)
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		starts.Add(1)
		started <- struct{}{}
		<-ctx.Done()
		return nil
	})

	const attempts = 20
	var workers sync.WaitGroup
	var added atomic.Int32
	for range attempts {
		workers.Add(1)
		go func() {
			defer workers.Done()
			_, wasAdded, err := manager.AddCamera("192.168.10.20", "one_camera", "")
			if err != nil {
				t.Errorf("AddCamera() error = %v", err)
				return
			}
			if wasAdded {
				added.Add(1)
			}
		}()
	}
	workers.Wait()
	select {
	case <-started:
	case <-time.After(time.Second):
		t.Fatal("camera session did not start")
	}
	if got := starts.Load(); got != 1 {
		t.Fatalf("session starts = %d, want 1", got)
	}
	if got := added.Load(); got != 1 {
		t.Fatalf("successful additions = %d, want 1", got)
	}
}

func TestManagerStopDeleteAndRestart(t *testing.T) {
	var starts atomic.Int32
	started := make(chan int32, 2)
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		count := starts.Add(1)
		started <- count
		<-ctx.Done()
		return nil
	})

	if _, _, err := manager.AddCamera("192.168.10.20", "one_camera", ""); err != nil {
		t.Fatal(err)
	}
	waitForStart(t, started, 1)
	stopped, err := manager.StopCamera(context.Background(), "192.168.10.20")
	if err != nil || stopped.State != stateStopped {
		t.Fatalf("StopCamera() = %+v, %v", stopped, err)
	}

	if _, startedAgain, err := manager.StartCamera(context.Background(), "192.168.10.20"); err != nil || !startedAgain {
		t.Fatalf("StartCamera() = started %v, error %v", startedAgain, err)
	}
	waitForStart(t, started, 2)
	if deleted, err := manager.DeleteCamera(context.Background(), "192.168.10.20"); err != nil || !deleted {
		t.Fatalf("DeleteCamera() = deleted %v, error %v", deleted, err)
	}
	if _, found := manager.Camera("192.168.10.20"); found {
		t.Fatal("camera remains after deletion")
	}
}

func TestLifecycleOperationsRespectContextWhileWaitingForCameraOperation(t *testing.T) {
	tests := []struct {
		name string
		run  func(*Manager, context.Context) (bool, error)
	}{
		{
			name: "start",
			run: func(manager *Manager, ctx context.Context) (bool, error) {
				_, _, err := manager.StartCamera(ctx, "192.168.10.20")
				return false, err
			},
		},
		{
			name: "stop",
			run: func(manager *Manager, ctx context.Context) (bool, error) {
				_, err := manager.StopCamera(ctx, "192.168.10.20")
				return false, err
			},
		},
		{
			name: "delete",
			run: func(manager *Manager, ctx context.Context) (bool, error) {
				return manager.DeleteCamera(ctx, "192.168.10.20")
			},
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			started := make(chan struct{}, 1)
			manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
				started <- struct{}{}
				<-ctx.Done()
				return nil
			})
			t.Cleanup(func() {
				ctx, cancel := context.WithTimeout(context.Background(), time.Second)
				defer cancel()
				if err := manager.Close(ctx); err != nil {
					t.Errorf("Close() error = %v", err)
				}
			})
			if _, _, err := manager.AddCamera("192.168.10.20", "one_camera", ""); err != nil {
				t.Fatal(err)
			}
			waitForSignal(t, started, "camera session")

			manager.mu.RLock()
			session := manager.cameras["192.168.10.20"]
			manager.mu.RUnlock()
			if err := session.lockOperation(context.Background()); err != nil {
				t.Fatal(err)
			}
			defer session.unlockOperation()

			ctx, cancel := context.WithCancel(context.Background())
			result := make(chan struct {
				deleted bool
				err     error
			}, 1)
			go func() {
				deleted, err := test.run(manager, ctx)
				result <- struct {
					deleted bool
					err     error
				}{deleted: deleted, err: err}
			}()
			cancel()

			select {
			case got := <-result:
				if !errors.Is(got.err, context.Canceled) {
					t.Fatalf("operation error = %v, want context.Canceled", got.err)
				}
				if got.deleted {
					t.Fatal("camera was deleted after operation cancellation")
				}
			case <-time.After(500 * time.Millisecond):
				t.Fatal("operation did not promptly return after context cancellation")
			}

			camera, found := manager.Camera("192.168.10.20")
			if !found || camera.State != stateSupervising {
				t.Fatalf("camera after canceled operation = %+v, found %v", camera, found)
			}
		})
	}
}

func TestManagerStoppingOneCameraLeavesOtherRunning(t *testing.T) {
	active := make(map[string]bool)
	var mu sync.Mutex
	started := make(chan string, 2)
	manager := newTestManager(t, func(ctx context.Context, _, host, _ string) error {
		mu.Lock()
		active[host] = true
		mu.Unlock()
		started <- host
		<-ctx.Done()
		mu.Lock()
		delete(active, host)
		mu.Unlock()
		return nil
	})

	for i := 20; i < 22; i++ {
		host := fmt.Sprintf("192.168.10.%d", i)
		if _, _, err := manager.AddCamera(host, fmt.Sprintf("camera_%d", i), ""); err != nil {
			t.Fatal(err)
		}
	}
	for range 2 {
		select {
		case <-started:
		case <-time.After(time.Second):
			t.Fatal("camera session did not start")
		}
	}
	if _, err := manager.StopCamera(context.Background(), "192.168.10.20"); err != nil {
		t.Fatal(err)
	}
	mu.Lock()
	firstActive, secondActive := active["192.168.10.20"], active["192.168.10.21"]
	mu.Unlock()
	if firstActive || !secondActive {
		t.Fatalf("active cameras after stopping first = first:%v second:%v", firstActive, secondActive)
	}
}

func TestDeleteSerializesWithConcurrentRestart(t *testing.T) {
	stopping := make(chan struct{}, 1)
	release := make(chan struct{})
	var releaseOnce sync.Once
	releaseSession := func() { releaseOnce.Do(func() { close(release) }) }
	defer releaseSession()
	var starts atomic.Int32
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		if starts.Add(1) == 1 {
			<-ctx.Done()
			stopping <- struct{}{}
			<-release
			return nil
		}
		<-ctx.Done()
		return nil
	})
	if _, _, err := manager.AddCamera("192.168.10.20", "one_camera", ""); err != nil {
		t.Fatal(err)
	}

	type deleteResult struct {
		deleted bool
		err     error
	}
	deleted := make(chan deleteResult, 1)
	go func() {
		ok, err := manager.DeleteCamera(context.Background(), "192.168.10.20")
		deleted <- deleteResult{deleted: ok, err: err}
	}()
	select {
	case <-stopping:
	case <-time.After(time.Second):
		t.Fatal("camera session was not canceled")
	}

	restarted := make(chan error, 1)
	go func() {
		_, _, err := manager.StartCamera(context.Background(), "192.168.10.20")
		restarted <- err
	}()
	releaseSession()

	select {
	case result := <-deleted:
		if result.err != nil || !result.deleted {
			t.Fatalf("DeleteCamera() = %v, %v", result.deleted, result.err)
		}
	case <-time.After(time.Second):
		t.Fatal("camera deletion did not finish")
	}
	select {
	case err := <-restarted:
		if !errors.Is(err, ErrCameraNotFound) {
			t.Fatalf("StartCamera() after delete error = %v", err)
		}
	case <-time.After(time.Second):
		t.Fatal("concurrent start did not finish")
	}
	if got := starts.Load(); got != 1 {
		t.Fatalf("session starts = %d, want 1", got)
	}
	if _, found := manager.Camera("192.168.10.20"); found {
		t.Fatal("deleted camera remains registered")
	}
}

func TestManagerFatalSessionCanBeRestartedExplicitly(t *testing.T) {
	var starts atomic.Int32
	started := make(chan struct{}, 1)
	secondStarted := make(chan struct{}, 1)
	manager := newTestManager(t, func(ctx context.Context, _, host, _ string) error {
		if host == "192.168.10.21" {
			secondStarted <- struct{}{}
			<-ctx.Done()
			return nil
		}
		if starts.Add(1) == 1 {
			return fmt.Errorf("%w: sensitive detail", netvue.ErrAuthenticationRejected)
		}
		started <- struct{}{}
		<-ctx.Done()
		return nil
	})

	if _, _, err := manager.AddCamera("192.168.10.20", "one_camera", ""); err != nil {
		t.Fatal(err)
	}
	if _, _, err := manager.AddCamera("192.168.10.21", "second_camera", ""); err != nil {
		t.Fatal(err)
	}
	waitForSignal(t, secondStarted, "second camera session")
	waitForState(t, manager, "192.168.10.20", stateFailed)
	failed, found := manager.Camera("192.168.10.20")
	if !found || failed.Error != "Camera authentication rejected" {
		t.Fatalf("failed camera diagnostic = %+v, found %v", failed, found)
	}
	get := request(t, manager.Handler(), http.MethodGet, "/api/v1/cameras/192.168.10.20", "", http.StatusOK)
	if strings.Contains(get.Body.String(), "sensitive detail") {
		t.Fatalf("camera response contains sensitive detail: %s", get.Body.String())
	}
	if _, added, err := manager.AddCamera("192.168.10.20", "one_camera", ""); err != nil || added {
		t.Fatalf("duplicate add restarted failed camera: added %v, error %v", added, err)
	}
	start := request(t, manager.Handler(), http.MethodPost, "/api/v1/cameras/192.168.10.20/start", "", http.StatusAccepted)
	var camera Camera
	if err := json.Unmarshal(start.Body.Bytes(), &camera); err != nil || camera.Error != "" || camera.State != stateSupervising {
		t.Fatalf("restart response = %+v, error %v", camera, err)
	}
	waitForSignal(t, started, "explicit restart")
	other, found := manager.Camera("192.168.10.21")
	if !found || other.State != stateSupervising {
		t.Fatalf("other camera after restart = %+v, found %v", other, found)
	}
	select {
	case <-secondStarted:
		t.Fatal("restarting the first camera restarted the second")
	default:
	}
}

func TestSessionErrorDiagnosticsDoNotExposeUnderlyingErrors(t *testing.T) {
	tests := []struct {
		name string
		err  error
		want string
	}{
		{"authentication", fmt.Errorf("%w: secret", netvue.ErrAuthenticationRejected), "Camera authentication rejected"},
		{"live version", fmt.Errorf("%w: secret", netvue.ErrLiveResponseVersion), "Unsupported Netvue LIVE response version"},
		{"protocol", fmt.Errorf("%w: secret", netvue.ErrProtocol), "Invalid Netvue protocol data"},
		{"media frame", fmt.Errorf("%w: secret", netvue.ErrMediaFrame), "Invalid Netvue media frame"},
		{"connection", fmt.Errorf("%w: secret", netvue.ErrConnectionClosed), "Connection error"},
		{"video publication", fmt.Errorf("%w: secret", netvue.ErrVideoFatal), "Video publication failed"},
		{"unknown error", errors.New("secret"), "Unexpected camera session error"},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			if got := netvue.SessionDiagnostic(test.err); got != test.want {
				t.Errorf("SessionDiagnostic() = %q, want %q", got, test.want)
			}
		})
	}
}

// lockedBuffer collects the logs of running sessions.
type lockedBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *lockedBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *lockedBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

// Several cameras run two sessions each: every session message must name its
// camera and its stream.
func TestManagerSessionLogsNameCameraAndStream(t *testing.T) {
	var logs lockedBuffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&logs, nil)))
	t.Cleanup(func() { slog.SetDefault(previous) })
	server, err := netvue.ListenRTSP("127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(server.Close)
	camera := netvuetest.Start(t, netvuetest.Options{Host: netvuetest.AllocHost(managerCameraGroup)})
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
	if _, _, err := manager.AddCamera(camera.Host(), "logged", ""); err != nil {
		t.Fatal(err)
	}
	published := `msg="Netvue camera stream published" camera=` + camera.Host()
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		text := logs.String()
		if strings.Contains(text, published+" stream=/logged width=") &&
			strings.Contains(text, published+" stream=/logged_sd width=") {
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("no first publication named by camera and stream for both sessions:\n%s", text)
		}
	}
}

func TestFailedSessionDoesNotLogSensitiveError(t *testing.T) {
	var logs bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&logs, nil)))
	defer slog.SetDefault(previous)

	manager := newTestManager(t, func(context.Context, string, string, string) error {
		return errors.New("sensitive detail")
	})
	if _, _, err := manager.AddCamera("192.168.10.20", "one_camera", ""); err != nil {
		t.Fatal(err)
	}
	waitForState(t, manager, "192.168.10.20", stateFailed)
	camera, found := manager.Camera("192.168.10.20")
	if !found || camera.Error != "Unexpected camera session error" ||
		strings.Contains(logs.String(), "sensitive detail") {
		t.Fatalf("unsafe session diagnostic or log: camera=%+v log=%s", camera, logs.String())
	}
}

func TestFailedSessionExposesSafeProtocolReason(t *testing.T) {
	var logs bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&logs, nil)))
	defer slog.SetDefault(previous)

	manager := newTestManager(t, func(context.Context, string, string, string) error {
		_, err := netvue.ParseUnits([]byte("secret-payload"))
		return err
	})
	if _, _, err := manager.AddCamera("192.168.10.20", "one_camera", ""); err != nil {
		t.Fatal(err)
	}
	waitForState(t, manager, "192.168.10.20", stateFailed)
	response := request(t, manager.Handler(), http.MethodGet, "/api/v1/cameras/192.168.10.20", "", http.StatusOK)
	for _, output := range []string{response.Body.String(), logs.String()} {
		if !strings.Contains(output, "invalid command JSON") || strings.Contains(output, "secret-payload") {
			t.Fatalf("unsafe or missing diagnostic: %s", output)
		}
	}
}

func TestManagerCloseStopsSessionsAndRejectsAdds(t *testing.T) {
	started := make(chan struct{}, 2)
	var active atomic.Int32
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		active.Add(1)
		started <- struct{}{}
		<-ctx.Done()
		active.Add(-1)
		return nil
	})
	for i := 20; i < 22; i++ {
		if _, _, err := manager.AddCamera(
			fmt.Sprintf("192.168.10.%d", i),
			fmt.Sprintf("camera_%d", i), ""); err != nil {
			t.Fatal(err)
		}
	}
	for range 2 {
		select {
		case <-started:
		case <-time.After(time.Second):
			t.Fatal("camera session did not start")
		}
	}

	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := manager.Close(ctx); err != nil {
		t.Fatalf("Close() error = %v", err)
	}
	if got := active.Load(); got != 0 {
		t.Fatalf("active sessions after close = %d", got)
	}
	if _, _, err := manager.AddCamera("192.168.10.30", "late_camera", ""); !errors.Is(err, ErrManagerClosed) {
		t.Fatalf("AddCamera() after close error = %v", err)
	}
}

func TestManagerHTTPRoutesReconcileAndDeleteCameras(t *testing.T) {
	var starts atomic.Int32
	started := make(chan struct{}, 1)
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		starts.Add(1)
		started <- struct{}{}
		<-ctx.Done()
		return nil
	})
	handler := manager.Handler()
	requestBody := `{"host":"192.168.10.20","stream_name":"living_room"}`

	addResult := request(t, handler, http.MethodPost, "/api/v1/cameras", requestBody, http.StatusAccepted)
	var response Camera
	if err := json.Unmarshal(addResult.Body.Bytes(), &response); err != nil {
		t.Fatal(err)
	}
	if response.RTSPURL != "rtsp://127.0.0.1:8554/living_room" || response.Host != "192.168.10.20" {
		t.Fatalf("POST camera response = %+v", response)
	}
	waitForSignal(t, started, "camera session")

	request(t, handler, http.MethodPost, "/api/v1/cameras", requestBody, http.StatusOK)
	if starts.Load() != 1 {
		t.Fatalf("duplicate POST session starts = %d", starts.Load())
	}

	request(t, handler, http.MethodGet, "/api/v1/cameras/192.168.10.20", "", http.StatusOK)
	status := request(t, handler, http.MethodGet, "/api/v1/status", "", http.StatusOK)
	if !strings.Contains(status.Body.String(), "living_room") {
		t.Fatalf("status response = %s", status.Body.String())
	}

	request(t, handler, http.MethodDelete, "/api/v1/cameras/192.168.10.20", "", http.StatusOK)
	request(t, handler, http.MethodGet, "/api/v1/cameras/192.168.10.20", "", http.StatusNotFound)
}

// Home Assistant reads the bridge build and the revision of its code.
func TestStatusReportsBridgeVersionAndRevision(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	status := request(t, manager.Handler(), http.MethodGet, "/api/v1/status", "", http.StatusOK)
	var body map[string]json.RawMessage
	if err := json.Unmarshal(status.Body.Bytes(), &body); err != nil {
		t.Fatal(err)
	}
	if string(body["version"]) != `"dev"` || string(body["revision"]) != fmt.Sprint(revision) || string(body["cameras"]) != "[]" {
		t.Fatalf("status = %s, want version \"dev\" without build flag, revision %d and no camera", status.Body.String(), revision)
	}
}

func TestManagerHTTPDiscovery(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	audio := true
	discoveredCamera := netvue.DiscoveryResult{
		Host:           "192.168.10.20",
		ConnectionPort: 9000,
		Metadata: &netvue.DiscoveryMetadata{
			SerialNumber:    "synthetic-serial",
			FirmwareVersion: "synthetic-firmware",
			Capabilities:    &netvue.DeviceCapabilities{Audio: &audio},
			WiFiSSID:        "synthetic-wifi",
		},
	}
	manager.discoverLAN = func(_ context.Context, source string) ([]netvue.DiscoveryResult, error) {
		if source != "192.168.10.2" {
			t.Errorf("unexpected source %q", source)
		}
		return []netvue.DiscoveryResult{discoveredCamera}, nil
	}
	handler := manager.Handler()
	result := request(t, handler, http.MethodPost, "/api/v1/discovery", "", http.StatusOK)
	var response struct {
		Cameras []netvue.DiscoveryResult `json:"cameras"`
	}
	if err := json.Unmarshal(result.Body.Bytes(), &response); err != nil {
		t.Fatal(err)
	}
	if len(response.Cameras) != 1 || response.Cameras[0].Host != discoveredCamera.Host ||
		response.Cameras[0].ConnectionPort != discoveredCamera.ConnectionPort ||
		response.Cameras[0].Metadata == nil ||
		response.Cameras[0].Metadata.FirmwareVersion != "synthetic-firmware" {
		t.Fatalf("discovery response = %+v", response.Cameras)
	}
	for _, sensitive := range []string{
		"synthetic-key", "offline-token", "secretAccessKey",
		`"key"`, `"offline_token"`, `"ability"`, `"client_version"`,
	} {
		if strings.Contains(result.Body.String(), sensitive) {
			t.Fatalf("discovery response exposed %q: %s", sensitive, result.Body.String())
		}
	}
	manager.discoverLAN = func(context.Context, string) ([]netvue.DiscoveryResult, error) {
		return nil, nil
	}
	result = request(t, handler, http.MethodPost, "/api/v1/discovery", "", http.StatusOK)
	if result.Body.String() != "{\"cameras\":[]}\n" {
		t.Fatalf("empty discovery response = %q", result.Body.String())
	}
	manager.discoverLAN = func(context.Context, string) ([]netvue.DiscoveryResult, error) {
		return nil, errors.New("discovery failed")
	}
	request(t, handler, http.MethodPost, "/api/v1/discovery", "", http.StatusInternalServerError)
}

func TestManagerDiscoveryUpdatesMetadataWithoutRestartingCamera(t *testing.T) {
	var starts atomic.Int32
	started := make(chan string, 2)
	manager := newTestManager(t, func(ctx context.Context, _, host, _ string) error {
		starts.Add(1)
		started <- host
		<-ctx.Done()
		return nil
	})
	handler := manager.Handler()

	audio := true
	initialMetadata := &netvue.DiscoveryMetadata{
		SerialNumber:    "duplicate-serial",
		FirmwareVersion: "fw-1",
		Capabilities:    &netvue.DeviceCapabilities{Audio: &audio},
		WiFiSSID:        "local-network",
	}
	manager.discoverLAN = func(context.Context, string) ([]netvue.DiscoveryResult, error) {
		return []netvue.DiscoveryResult{
			{Host: "192.168.10.20", ConnectionPort: 9000, Metadata: initialMetadata},
			{Host: "192.168.10.21", ConnectionPort: 9001, Metadata: initialMetadata},
		}, nil
	}
	result := request(t, handler, http.MethodPost, "/api/v1/discovery", "", http.StatusOK)
	var discoveryResponse struct {
		Cameras []netvue.DiscoveryResult `json:"cameras"`
	}
	if err := json.Unmarshal(result.Body.Bytes(), &discoveryResponse); err != nil {
		t.Fatal(err)
	}
	if len(discoveryResponse.Cameras) != 2 ||
		discoveryResponse.Cameras[0].Host != "192.168.10.20" ||
		discoveryResponse.Cameras[1].Host != "192.168.10.21" {
		t.Fatalf("discovery results were not kept distinct and sorted: %+v", discoveryResponse.Cameras)
	}

	for _, host := range []string{"192.168.10.20", "192.168.10.21"} {
		body := fmt.Sprintf(`{"host":%q,"stream_name":%q}`, host, "camera_"+strings.ReplaceAll(host, ".", "_"))
		request(t, handler, http.MethodPost, "/api/v1/cameras", body, http.StatusAccepted)
	}
	for range 2 {
		select {
		case <-started:
		case <-time.After(time.Second):
			t.Fatal("camera session did not start")
		}
	}
	first, found := manager.Camera("192.168.10.20")
	if !found || first.Metadata == nil || first.Metadata.SerialNumber != "duplicate-serial" ||
		first.Metadata.FirmwareVersion != "fw-1" || first.ConnectionPort != 9000 {
		t.Fatalf("camera metadata after registration = %+v, found %v", first, found)
	}
	second, found := manager.Camera("192.168.10.21")
	if !found || second.Metadata == nil || second.Metadata.SerialNumber != "duplicate-serial" {
		t.Fatalf("duplicate serial cameras were conflated: %+v, found %v", second, found)
	}

	noAudio := false
	manager.discoverLAN = func(context.Context, string) ([]netvue.DiscoveryResult, error) {
		return []netvue.DiscoveryResult{{
			Host:           "192.168.10.20",
			ConnectionPort: 9010,
			Metadata: &netvue.DiscoveryMetadata{
				FirmwareVersion: "fw-2",
				Capabilities:    &netvue.DeviceCapabilities{Audio: &noAudio},
			},
		}}, nil
	}
	request(t, handler, http.MethodPost, "/api/v1/discovery", "", http.StatusOK)
	first, found = manager.Camera("192.168.10.20")
	if !found || first.Metadata == nil ||
		first.Metadata.SerialNumber != "duplicate-serial" ||
		first.Metadata.FirmwareVersion != "fw-2" ||
		first.Metadata.WiFiSSID != "" ||
		first.Metadata.Capabilities == nil ||
		first.Metadata.Capabilities.Audio == nil || *first.Metadata.Capabilities.Audio ||
		first.ConnectionPort != 9010 {
		t.Fatalf("camera metadata after refresh = %+v, found %v", first, found)
	}
	// The metadata shared with the first discovery was not modified.
	if second, _ := manager.Camera("192.168.10.21"); second.Metadata.FirmwareVersion != "fw-1" ||
		second.Metadata.WiFiSSID != "local-network" || !*second.Metadata.Capabilities.Audio {
		t.Fatalf("refreshing one camera changed another: %+v", second.Metadata)
	}
	manager.discoverLAN = func(context.Context, string) ([]netvue.DiscoveryResult, error) {
		return []netvue.DiscoveryResult{{
			Host: "192.168.10.20", ConnectionPort: 9020,
		}}, nil
	}
	request(t, handler, http.MethodPost, "/api/v1/discovery", "", http.StatusOK)
	first, found = manager.Camera("192.168.10.20")
	if !found || first.Metadata == nil ||
		first.Metadata.SerialNumber != "duplicate-serial" ||
		first.Metadata.FirmwareVersion != "fw-2" ||
		first.Metadata.WiFiSSID != "" || first.Metadata.Capabilities != nil ||
		first.ConnectionPort != 9020 {
		t.Fatalf("camera metadata after omitted fields = %+v, found %v", first, found)
	}
	if got := starts.Load(); got != 2 {
		t.Fatalf("metadata refresh restarted camera sessions: starts = %d, want 2", got)
	}
	status := request(t, handler, http.MethodGet, "/api/v1/status", "", http.StatusOK)
	var managerStatus struct {
		Cameras []Camera `json:"cameras"`
	}
	if err := json.Unmarshal(status.Body.Bytes(), &managerStatus); err != nil {
		t.Fatal(err)
	}
	foundUpdatedFirmware := false
	for _, camera := range managerStatus.Cameras {
		if camera.Host == "192.168.10.20" {
			foundUpdatedFirmware = camera.Metadata != nil &&
				camera.Metadata.FirmwareVersion == "fw-2"
		}
	}
	if !foundUpdatedFirmware {
		t.Fatalf("status API did not expose updated firmware: %s", status.Body.String())
	}
}

func TestManagerHTTPDiscoveryConcurrentAndShutdown(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	started := make(chan struct{})
	manager.discoverLAN = func(ctx context.Context, _ string) ([]netvue.DiscoveryResult, error) {
		close(started)
		<-ctx.Done()
		return nil, ctx.Err()
	}
	handler := manager.Handler()
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		result := httptest.NewRecorder()
		handler.ServeHTTP(result, httptest.NewRequest(http.MethodPost, "/api/v1/discovery", nil))
		done <- result
	}()
	waitForSignal(t, started, "discovery")
	request(t, handler, http.MethodPost, "/api/v1/discovery", "", http.StatusConflict)
	if err := manager.Close(context.Background()); err != nil {
		t.Fatal(err)
	}
	select {
	case result := <-done:
		if result.Code != http.StatusServiceUnavailable {
			t.Fatalf("canceled discovery status = %d", result.Code)
		}
	case <-time.After(time.Second):
		t.Fatal("discovery did not stop on shutdown")
	}
	request(t, handler, http.MethodPost, "/api/v1/discovery", "", http.StatusServiceUnavailable)
}

func TestManagerHTTPRejectsInvalidRequestsAndReportsMissingDelete(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	handler := manager.Handler()
	for _, test := range []struct {
		name string
		body string
	}{
		{"invalid stream", `{"host":"192.168.10.20","stream_name":"../invalid"}`},
		{"unknown field", `{"host":"192.168.10.20","stream_name":"valid","extra":true}`},
		{"trailing JSON", `{"host":"192.168.10.20","stream_name":"valid"} {"extra":true}`},
	} {
		t.Run(test.name, func(t *testing.T) {
			request(t, handler, http.MethodPost, "/api/v1/cameras", test.body, http.StatusBadRequest)
		})
	}
	request(t, handler, http.MethodDelete, "/api/v1/cameras/192.168.10.20", "", http.StatusNotFound)
}

func TestManagerHTTPStopsAndRestartsCamera(t *testing.T) {
	var starts atomic.Int32
	started := make(chan struct{}, 2)
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		starts.Add(1)
		started <- struct{}{}
		<-ctx.Done()
		return nil
	})
	handler := manager.Handler()
	request(t, handler, http.MethodPost, "/api/v1/cameras",
		`{"host":"192.168.10.20","stream_name":"living_room"}`, http.StatusAccepted)
	waitForSignal(t, started, "camera session")

	request(t, handler, http.MethodPost, "/api/v1/cameras/192.168.10.20/stop", "", http.StatusOK)
	if camera, found := manager.Camera("192.168.10.20"); !found || camera.State != stateStopped {
		t.Fatalf("camera after stop = %+v, found = %v", camera, found)
	}

	request(t, handler, http.MethodPost, "/api/v1/cameras/192.168.10.20/start", "", http.StatusAccepted)
	waitForSignal(t, started, "camera restart")
	if got := starts.Load(); got != 2 {
		t.Fatalf("session starts = %d, want 2", got)
	}
}

func TestManagerHasNoPersistentCameraState(t *testing.T) {
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		<-ctx.Done()
		return nil
	})
	if got := manager.Cameras(); len(got) != 0 {
		t.Fatalf("new manager cameras = %v", got)
	}
}

func TestControlAPIOnlyAcceptsLoopbackListenAddresses(t *testing.T) {
	for _, address := range []string{"127.0.0.1:8765", "[::1]:8765"} {
		if err := validateLoopbackAddress(address); err != nil {
			t.Errorf("validateLoopbackAddress(%q) error = %v", address, err)
		}
	}
	for _, address := range []string{"0.0.0.0:8765", "192.168.10.2:8765", "localhost:8765"} {
		if err := validateLoopbackAddress(address); err == nil {
			t.Errorf("validateLoopbackAddress(%q) accepted a non-loopback address", address)
		}
	}
}

func TestRunStopsControlAPIWhenContextIsCanceled(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	if err := listener.Close(); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	result := make(chan error, 1)
	go func() {
		result <- run(ctx, "192.168.10.2", address, "127.0.0.1:0")
	}()

	deadline := time.Now().Add(time.Second)
	for time.Now().Before(deadline) {
		conn, err := net.DialTimeout("tcp", address, 10*time.Millisecond)
		if err == nil {
			_ = conn.Close()
			cancel()
			select {
			case err := <-result:
				if err != nil {
					t.Fatalf("Run() shutdown error = %v", err)
				}
				return
			case <-time.After(time.Second):
				t.Fatal("Run() did not stop after cancellation")
			}
		}
		time.Sleep(time.Millisecond)
	}
	cancel()
	t.Fatal("control API did not start")
}

// During a stack update the previous bridge may still hold the RTSP port.
func TestRunWaitsForTheRTSPPortThenGivesUp(t *testing.T) {
	busy, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	previous := rtspListenRetry
	rtspListenRetry = 1500 * time.Millisecond
	t.Cleanup(func() { rtspListenRetry = previous })
	free, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	api := free.Addr().String()
	_ = free.Close()
	started := time.Now()
	err = run(context.Background(), "192.168.10.2", api, busy.Addr().String())
	if err == nil || time.Since(started) < time.Second {
		t.Fatalf("run() = %v after %v, want an error after retrying", err, time.Since(started))
	}
	// Freed in time: the bridge starts.
	address := busy.Addr().String()
	go func() {
		time.Sleep(500 * time.Millisecond)
		_ = busy.Close()
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	if err := run(ctx, "192.168.10.2", api, address); err != nil {
		t.Fatalf("run() after the port was freed = %v", err)
	}
}

// A stopped RTSP server leaves every camera dark: the bridge must exit so that
// Swarm restarts it, instead of keeping a healthy control API.
func TestRunFailsWhenTheRTSPServerStops(t *testing.T) {
	servers := make(chan *netvue.RTSPServer, 1)
	previous := listenRTSP
	listenRTSP = func(address string) (*netvue.RTSPServer, error) {
		server, err := previous(address)
		if err == nil {
			servers <- server
		}
		return server, err
	}
	t.Cleanup(func() { listenRTSP = previous })
	free, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	api := free.Addr().String()
	_ = free.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	result := make(chan error, 1)
	go func() { result <- run(ctx, "192.168.10.2", api, "127.0.0.1:0") }()
	select {
	case server := <-servers:
		server.Close()
	case <-ctx.Done():
		t.Fatal("the RTSP server did not start")
	}
	if err := <-result; err == nil || ctx.Err() != nil {
		t.Fatalf("run() = %v (context %v), want an error as soon as the RTSP server stops", err, ctx.Err())
	}
}

// newTestManager runs each camera's main session as run(ctx, source, host,
// rtspURL); tests that need its other arguments replace runSession.
func newTestManager(t testing.TB, run func(context.Context, string, string, string) error) *Manager {
	t.Helper()
	manager, err := newManager(context.Background(), "192.168.10.2")
	if err != nil {
		t.Fatalf("newManager() error = %v", err)
	}
	manager.runSession = func(
		ctx context.Context, source, host, rtspURL, _ string, _ *netvue.LiveTalkback, _ func(netvue.SessionEvent),
	) error {
		return run(ctx, source, host, rtspURL)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		if err := manager.Close(ctx); err != nil {
			t.Errorf("Manager.Close() error = %v", err)
		}
	})
	return manager
}

func request(t *testing.T, handler http.Handler, method, path, body string, want int) *httptest.ResponseRecorder {
	t.Helper()
	result := httptest.NewRecorder()
	handler.ServeHTTP(result, httptest.NewRequest(method, path, strings.NewReader(body)))
	if result.Code != want {
		t.Fatalf("%s %s: status = %d, want %d, body = %s", method, path, result.Code, want, result.Body.String())
	}
	return result
}

func waitForSignal(t *testing.T, started <-chan struct{}, description string) {
	t.Helper()
	select {
	case <-started:
	case <-time.After(time.Second):
		t.Fatalf("%s did not start", description)
	}
}

func waitForStart(t *testing.T, started <-chan int32, want int32) {
	t.Helper()
	select {
	case got := <-started:
		if got != want {
			t.Fatalf("session start sequence = %d, want %d", got, want)
		}
	case <-time.After(time.Second):
		t.Fatalf("session %d did not start", want)
	}
}

func waitForState(t *testing.T, manager *Manager, host, state string) {
	t.Helper()
	deadline := time.Now().Add(time.Second)
	for time.Now().Before(deadline) {
		camera, found := manager.Camera(host)
		if found && camera.State == state {
			return
		}
		time.Sleep(time.Millisecond)
	}
	camera, _ := manager.Camera(host)
	t.Fatalf("camera state = %q, want %q", camera.State, state)
}
