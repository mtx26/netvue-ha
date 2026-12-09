package manager

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"net"
	"os"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/mtx26/netvue-ha/internal/netvue"
)

const (
	defaultRTSPAddress = "127.0.0.1:8554"
	// The SD sub-stream of a camera is published on <stream name>_sd.
	subStreamSuffix = "_sd"
	qualityHD       = "hd"
	qualitySD       = "sd"
	// NETVUE_SUB_STREAM=0 keeps one session per camera.
	subStreamEnv = "NETVUE_SUB_STREAM"
	// NETVUE_CAMERAS_FILE keeps the cameras across bridge restarts.
	camerasFileEnv   = "NETVUE_CAMERAS_FILE"
	stateSupervising = "supervising"
	stateStopping    = "stopping"
	stateStopped     = "stopped"
	stateFailed      = "failed"
)

// What stops a session for good (session limit, the Netvue app holding the
// camera, refused selection) can clear up: both streams are retried slowly,
// without a restart of the camera.
var (
	subStreamRetryDelay = time.Minute
	failedRetryDelay    = time.Minute
)

var (
	ErrInvalidCamera  = errors.New("invalid camera configuration")
	ErrCameraConflict = errors.New("camera or stream already exists")
	ErrCameraNotFound = errors.New("camera not found")
	ErrManagerClosed  = errors.New("camera manager is shutting down")
)

type Camera struct {
	Host       string `json:"host"`
	StreamName string `json:"stream_name"`
	RTSPURL    string `json:"rtsp_url"`
	// Quality is qualityHD, or qualitySD for a weak link: one SD session then
	// serves the main stream and the sub-stream, in 360p.
	Quality        string                    `json:"quality"`
	State          string                    `json:"state"`
	Error          string                    `json:"error,omitempty"`
	ConnectionPort int                       `json:"connection_port,omitempty"`
	Metadata       *netvue.DiscoveryMetadata `json:"metadata,omitempty"`
	Health         *CameraHealth             `json:"health,omitempty"`
	// SubStream is the SD stream Frigate detects on; absent when disabled or
	// when the main stream is SD.
	SubStream *SubStreamStatus `json:"sub_stream,omitempty"`
}

// SubStreamStatus: "connecting" until the first frame, "connected" while
// frames arrive, "unavailable" otherwise.
type SubStreamStatus struct {
	State       string     `json:"state"`
	LastFrameAt *time.Time `json:"last_frame_at,omitempty"`
	Error       string     `json:"error,omitempty"`
}

type CameraHealth struct {
	State       string     `json:"state"`
	LastFrameAt *time.Time `json:"last_frame_at,omitempty"`
	// FrameRate is the published cadence; under 3 the camera is likely
	// sending keyframes only.
	FrameRate         float64 `json:"frame_rate"`
	BitrateKbps       float64 `json:"bitrate_kbps"`
	Width             int     `json:"width,omitempty"`
	Height            int     `json:"height,omitempty"`
	ReconnectionCount uint64  `json:"reconnection_count"`
	DowntimeSeconds   float64 `json:"downtime_seconds"`
	LastError         string  `json:"last_error,omitempty"`
}

type cameraSession struct {
	Camera
	// Serialize lifecycle operations; recheck manager.cameras after acquiring it
	// because the session may have been deleted while waiting.
	operationMu sync.Mutex
	cancel      context.CancelFunc
	done        chan struct{}
	talkback    *netvue.LiveTalkback
	health      *cameraHealth
	subStream   *subStreamHealth
}

type subStreamHealth struct {
	lastFrame time.Time
	lastError string
}

type cameraHealth struct {
	state          string
	lastFrame      time.Time
	frameRate      float64
	bitrateKbps    float64
	width, height  int
	downSince      time.Time
	recoveredUntil time.Time
	downtime       time.Duration
	reconnections  uint64
	failures       int
	lastError      string
}

func (session *cameraSession) snapshot(now time.Time) Camera {
	camera := session.Camera
	if sub := session.subStream; sub != nil {
		status := &SubStreamStatus{State: "unavailable", Error: sub.lastError}
		if !sub.lastFrame.IsZero() {
			lastFrame := sub.lastFrame
			status.LastFrameAt = &lastFrame
		}
		if session.State == stateSupervising {
			if !sub.lastFrame.IsZero() && now.Sub(sub.lastFrame) < 10*time.Second {
				status.State = "connected"
			} else if sub.lastFrame.IsZero() && sub.lastError == "" {
				status.State = "connecting"
			}
		}
		camera.SubStream = status
	}
	health := session.health
	if health == nil {
		return camera
	}
	result := &CameraHealth{
		State: health.state, ReconnectionCount: health.reconnections,
		DowntimeSeconds: health.downtime.Seconds(), LastError: health.lastError,
	}
	if !health.lastFrame.IsZero() {
		lastFrame := health.lastFrame
		result.LastFrameAt = &lastFrame
	}
	if session.State != stateSupervising {
		result.State = "unavailable"
	} else if health.state == "connected" || health.state == "recovered" {
		if !health.lastFrame.IsZero() && now.Sub(health.lastFrame) >= 10*time.Second {
			result.State = "degraded"
			result.DowntimeSeconds = now.Sub(health.lastFrame).Seconds()
		} else {
			result.FrameRate, result.BitrateKbps = health.frameRate, health.bitrateKbps
			result.Width, result.Height = health.width, health.height
			if health.state == "recovered" && !now.Before(health.recoveredUntil) {
				result.State = "connected"
			}
		}
	}
	if !health.downSince.IsZero() {
		result.DowntimeSeconds = now.Sub(health.downSince).Seconds()
	}
	camera.Health = result
	return camera
}

func (manager *Manager) observeSession(session *cameraSession, done chan struct{}, event netvue.SessionEvent) {
	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.cameras[session.Host] != session || session.done != done ||
		session.State != stateSupervising || session.health == nil {
		return
	}
	health := session.health
	if event.Error != "" {
		health.lastError = event.Error
		health.frameRate, health.bitrateKbps = 0, 0
		health.reconnections++
		health.failures++
		health.state = "reconnecting"
		if health.failures >= 3 {
			health.state = "unavailable"
		}
		if health.downSince.IsZero() {
			health.downSince = time.Now()
			if !health.lastFrame.IsZero() {
				health.downSince = health.lastFrame
			}
		}
		return
	}
	if event.FrameAt.IsZero() {
		return
	}
	if health.downSince.IsZero() && !health.lastFrame.IsZero() &&
		event.FrameAt.Sub(health.lastFrame) >= 10*time.Second {
		health.downSince = health.lastFrame
	}
	if !health.downSince.IsZero() {
		health.downtime = event.FrameAt.Sub(health.downSince)
		health.downSince = time.Time{}
		health.state = "recovered"
		health.recoveredUntil = event.FrameAt.Add(35 * time.Second)
	} else if health.state != "recovered" || !event.FrameAt.Before(health.recoveredUntil) {
		health.state = "connected"
	}
	health.failures = 0
	health.lastFrame = event.FrameAt
	if event.FrameRate > 0 {
		health.frameRate, health.bitrateKbps = event.FrameRate, event.BitrateKbps
	}
	if event.Width > 0 {
		health.width, health.height = event.Width, event.Height
	}
}

type sessionRunner func(context.Context, string, string, string) error

func (manager *Manager) observeSubStream(session *cameraSession, done chan struct{}, event netvue.SessionEvent) {
	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.cameras[session.Host] != session || session.done != done || session.subStream == nil {
		return
	}
	if event.Error != "" {
		session.subStream.lastError = event.Error
	} else if !event.FrameAt.IsZero() {
		session.subStream.lastFrame, session.subStream.lastError = event.FrameAt, ""
	}
}

type Manager struct {
	mu            sync.RWMutex
	discoveryMu   sync.Mutex
	ctx           context.Context
	cancel        context.CancelFunc
	source        string
	runSession    sessionRunner
	runObserved   func(context.Context, string, string, string, string, *netvue.LiveTalkback, func(netvue.SessionEvent)) error
	runSubStream  func(context.Context, string, string, string, func(netvue.SessionEvent)) error
	ffmpegPath    func() (string, error)
	turn          *cloudflareTURN
	discoverLAN   func(context.Context, string) ([]netvue.DiscoveryResult, error)
	discovered    map[string]netvue.DiscoveryResult
	cameras       map[string]*cameraSession
	camerasFile   string
	saveMu        sync.Mutex
	closed        bool
	closeOnce     sync.Once
	closeComplete chan struct{}
	wg            sync.WaitGroup
}

// New serves the camera streams on rtsp, the bridge's RTSP server.
func New(ctx context.Context, source string, rtsp *netvue.RTSPServer) (*Manager, error) {
	manager, err := newManager(ctx, source, netvue.RunContinuous)
	if err == nil {
		output := func(rtspURL string) netvue.RTSPOutput {
			return netvue.RTSPOutput{Server: rtsp, Path: strings.TrimPrefix(rtspURL, "rtsp://"+defaultRTSPAddress)}
		}
		manager.runObserved = func(
			ctx context.Context,
			source, target, rtspURL, quality string,
			live *netvue.LiveTalkback,
			observe func(netvue.SessionEvent),
		) error {
			talk := manager.newBackchannelTalk(ctx, live)
			defer talk.close()
			main := output(rtspURL)
			main.Backchannel = talk.deliver
			level := netvue.QualityHD
			if quality == qualitySD {
				level, main.Alias = netvue.QualitySD, main.Path+subStreamSuffix
			}
			return netvue.RunContinuousObserved(
				ctx, source, target, main, live, manager.updateDiscoveryMetadata, observe, level,
			)
		}
		// A second camera session: its encoder is independent (phase 71).
		if os.Getenv(subStreamEnv) != "0" {
			manager.runSubStream = func(
				ctx context.Context, source, target, rtspURL string, observe func(netvue.SessionEvent),
			) error {
				return netvue.RunSubStream(ctx, source, target, output(rtspURL), observe)
			}
		}
		manager.camerasFile = os.Getenv(camerasFileEnv)
	}
	return manager, err
}

// newBackchannelTalk sends the backchannel microphone to the camera's talkback.
func (manager *Manager) newBackchannelTalk(ctx context.Context, live *netvue.LiveTalkback) *backchannelTalk {
	// Speeches are sequential: each one sets the encoder before converting.
	var ffmpeg string
	return newBackchannelTalk(ctx,
		func(ctx context.Context) (talkSink, error) {
			path, err := manager.ffmpeg()
			if err != nil {
				return nil, fmt.Errorf("audio encoder unavailable: %w", err)
			}
			ffmpeg = path
			return live.Open(ctx)
		},
		func(ctx context.Context, source rtpAudioReader, sink talkSink) error {
			return transcodeOpusToAAC(ctx, ffmpeg, source, sink)
		})
}

func newManager(
	ctx context.Context,
	source string,
	runSession sessionRunner,
) (*Manager, error) {
	if ctx == nil || runSession == nil {
		return nil, fmt.Errorf("%w: missing context or session runner", ErrInvalidCamera)
	}
	sourceIP := net.ParseIP(source)
	if sourceIP == nil || sourceIP.To4() == nil {
		return nil, fmt.Errorf("%w: source address must be IPv4", ErrInvalidCamera)
	}
	if err := netvue.ValidateLANIPv4(sourceIP.String()); err != nil {
		return nil, fmt.Errorf("%w: invalid source address: %v", ErrInvalidCamera, err)
	}
	source = sourceIP.To4().String()

	managerCtx, cancel := context.WithCancel(ctx)
	manager := &Manager{
		ctx:           managerCtx,
		cancel:        cancel,
		source:        source,
		runSession:    runSession,
		discoverLAN:   netvue.DiscoverLANMetadata,
		discovered:    make(map[string]netvue.DiscoveryResult),
		cameras:       make(map[string]*cameraSession),
		closeComplete: make(chan struct{}),
	}
	turn, err := cloudflareTURNFromEnv()
	if err != nil {
		cancel()
		return nil, err
	}
	manager.turn = turn
	return manager, nil
}

// AddCamera registers a camera. added is false for an existing identical camera.
func (manager *Manager) AddCamera(host, streamName, quality string) (Camera, bool, error) {
	camera, added, err := manager.addCamera(host, streamName, quality)
	if added {
		manager.saveCameras()
	}
	return camera, added, err
}

func (manager *Manager) addCamera(host, streamName, quality string) (Camera, bool, error) {
	host, err := normalizeCameraHost(host)
	if err != nil {
		return Camera{}, false, err
	}
	if quality == "" {
		quality = qualityHD
	}
	if quality != qualityHD && quality != qualitySD {
		return Camera{}, false, fmt.Errorf("%w: quality must be %s or %s", ErrInvalidCamera, qualityHD, qualitySD)
	}
	if host == manager.source {
		return Camera{}, false, fmt.Errorf("%w: camera and source addresses must differ", ErrInvalidCamera)
	}
	if !validStreamName(streamName) || strings.HasSuffix(streamName, subStreamSuffix) {
		return Camera{}, false, fmt.Errorf("%w: invalid RTSP stream name", ErrInvalidCamera)
	}
	rtspURL := "rtsp://" + defaultRTSPAddress + "/" + streamName

	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.closed || manager.ctx.Err() != nil {
		return Camera{}, false, ErrManagerClosed
	}
	if existing := manager.cameras[host]; existing != nil {
		if existing.StreamName != streamName || existing.Quality != quality {
			return Camera{}, false, ErrCameraConflict
		}
		return existing.snapshot(time.Now()), false, nil
	}
	for _, existing := range manager.cameras {
		if existing.StreamName == streamName {
			return Camera{}, false, ErrCameraConflict
		}
	}

	session := &cameraSession{Camera: Camera{
		Host: host, StreamName: streamName, RTSPURL: rtspURL, Quality: quality, State: stateSupervising,
	}, talkback: netvue.NewLiveTalkback()}
	discovery, discovered := manager.discovered[host]
	if discovered {
		manager.applyDiscoveryResultLocked(session, discovery)
	}
	manager.cameras[host] = session
	manager.startLocked(session)
	return session.snapshot(time.Now()), true, nil
}

// StartCamera starts a stopped camera; started is false if already supervising.
func (manager *Manager) StartCamera(host string) (Camera, bool, error) {
	host, err := normalizeCameraHost(host)
	if err != nil {
		return Camera{}, false, err
	}
	manager.mu.RLock()
	session := manager.cameras[host]
	closed := manager.closed || manager.ctx.Err() != nil
	manager.mu.RUnlock()
	if closed {
		return Camera{}, false, ErrManagerClosed
	}
	if session == nil {
		return Camera{}, false, ErrCameraNotFound
	}
	session.operationMu.Lock()
	defer session.operationMu.Unlock()

	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.closed || manager.ctx.Err() != nil {
		return Camera{}, false, ErrManagerClosed
	}
	if manager.cameras[host] != session {
		return Camera{}, false, ErrCameraNotFound
	}
	switch session.State {
	case stateSupervising:
		return session.snapshot(time.Now()), false, nil
	case stateStopping:
		return Camera{}, false, ErrCameraConflict
	default:
		session.State = stateSupervising
		session.Error = ""
		manager.startLocked(session)
		return session.snapshot(time.Now()), true, nil
	}
}

func (manager *Manager) StopCamera(ctx context.Context, host string) (Camera, error) {
	camera, _, err := manager.stopSession(ctx, host, false)
	if err != nil {
		return Camera{}, err
	}
	return camera, nil
}

// DeleteCamera stops and removes a camera. Deleting an absent camera succeeds
// with deleted false.
func (manager *Manager) DeleteCamera(ctx context.Context, host string) (bool, error) {
	_, deleted, err := manager.stopSession(ctx, host, true)
	if errors.Is(err, ErrCameraNotFound) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	manager.saveCameras()
	return deleted, nil
}

type savedCamera struct {
	Host       string `json:"host"`
	StreamName string `json:"stream_name"`
	Quality    string `json:"quality,omitempty"`
}

// saveCameras lets a restarted bridge serve Frigate before Home Assistant is
// up; Home Assistant stays the only editor of the list.
func (manager *Manager) saveCameras() {
	if manager.camerasFile == "" {
		return
	}
	manager.saveMu.Lock()
	defer manager.saveMu.Unlock()
	manager.mu.RLock()
	saved := make([]savedCamera, 0, len(manager.cameras))
	for _, session := range manager.cameras {
		saved = append(saved, savedCamera{Host: session.Host, StreamName: session.StreamName, Quality: session.Quality})
	}
	manager.mu.RUnlock()
	sort.Slice(saved, func(i, j int) bool { return saved[i].Host < saved[j].Host })
	data, err := json.Marshal(saved)
	if err == nil {
		temporary := manager.camerasFile + ".tmp"
		if err = os.WriteFile(temporary, data, 0o600); err == nil {
			err = os.Rename(temporary, manager.camerasFile)
		}
	}
	if err != nil {
		slog.Warn("Unable to save the cameras; a restarted bridge waits for Home Assistant", "error", err)
	}
}

// restoreCameras starts the cameras saved before a restart.
func (manager *Manager) restoreCameras() {
	if manager.camerasFile == "" {
		return
	}
	data, err := os.ReadFile(manager.camerasFile)
	if errors.Is(err, fs.ErrNotExist) {
		return
	}
	var saved []savedCamera
	if err == nil {
		err = json.Unmarshal(data, &saved)
	}
	if err != nil {
		slog.Warn("Unable to restore the saved cameras", "error", err)
		return
	}
	for _, camera := range saved {
		if _, _, err := manager.addCamera(camera.Host, camera.StreamName, camera.Quality); err != nil {
			slog.Warn("Unable to restore a saved camera", "camera", camera.Host, "error", err)
		}
	}
}

func (manager *Manager) Camera(host string) (Camera, bool) {
	host, err := normalizeCameraHost(host)
	if err != nil {
		return Camera{}, false
	}
	manager.mu.RLock()
	defer manager.mu.RUnlock()
	session := manager.cameras[host]
	if session == nil {
		return Camera{}, false
	}
	return session.snapshot(time.Now()), true
}

func (manager *Manager) Cameras() []Camera {
	manager.mu.RLock()
	cameras := make([]Camera, 0, len(manager.cameras))
	for _, session := range manager.cameras {
		cameras = append(cameras, session.snapshot(time.Now()))
	}
	manager.mu.RUnlock()
	sort.Slice(cameras, func(i, j int) bool {
		return cameras[i].Host < cameras[j].Host
	})
	return cameras
}

// Close begins shutdown once. If ctx expires, shutdown continues until workers exit.
func (manager *Manager) Close(ctx context.Context) error {
	if ctx == nil {
		return errors.New("shutdown context is required")
	}
	manager.closeOnce.Do(func() {
		manager.mu.Lock()
		manager.closed = true
		manager.cancel()
		for _, session := range manager.cameras {
			if session.State == stateSupervising {
				session.State = stateStopping
			}
		}
		manager.mu.Unlock()
		go func() {
			manager.wg.Wait()
			close(manager.closeComplete)
		}()
	})
	select {
	case <-manager.closeComplete:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (manager *Manager) stopSession(ctx context.Context, host string, remove bool) (Camera, bool, error) {
	if ctx == nil {
		return Camera{}, false, errors.New("request context is required")
	}
	host, err := normalizeCameraHost(host)
	if err != nil {
		return Camera{}, false, err
	}
	manager.mu.RLock()
	session := manager.cameras[host]
	manager.mu.RUnlock()
	if session == nil {
		return Camera{}, false, ErrCameraNotFound
	}
	if err := lockCameraOperation(ctx, &session.operationMu); err != nil {
		return Camera{}, false, err
	}
	defer session.operationMu.Unlock()

	manager.mu.Lock()
	if manager.cameras[host] != session {
		manager.mu.Unlock()
		return Camera{}, false, ErrCameraNotFound
	}
	if session.State != stateStopped {
		session.State = stateStopping
		session.cancel()
	}
	done := session.done
	manager.mu.Unlock()

	select {
	case <-done:
	case <-ctx.Done():
		return Camera{}, false, ctx.Err()
	}

	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.cameras[host] != session {
		return Camera{}, false, ErrCameraNotFound
	}
	session.State = stateStopped
	session.Error = ""
	if remove {
		delete(manager.cameras, host)
		return session.snapshot(time.Now()), true, nil
	}
	return session.snapshot(time.Now()), false, nil
}

func lockCameraOperation(ctx context.Context, mu *sync.Mutex) error {
	for !mu.TryLock() {
		timer := time.NewTimer(10 * time.Millisecond)
		select {
		case <-ctx.Done():
			timer.Stop()
			return ctx.Err()
		case <-timer.C:
		}
	}
	if err := ctx.Err(); err != nil {
		mu.Unlock()
		return err
	}
	return nil
}

func (manager *Manager) startLocked(session *cameraSession) {
	ctx, cancel := context.WithCancel(manager.ctx)
	done := make(chan struct{})
	session.cancel = cancel
	session.done = done
	if manager.runObserved != nil {
		session.health = &cameraHealth{state: "reconnecting"}
	}
	if manager.runSubStream != nil && session.Quality == qualityHD {
		session.subStream = &subStreamHealth{}
	}
	manager.wg.Add(1)
	go manager.run(ctx, session, done)
}

func (manager *Manager) applyDiscoveryResultLocked(
	session *cameraSession,
	result netvue.DiscoveryResult,
) {
	session.ConnectionPort = result.ConnectionPort
	session.Metadata = mergeDiscoveryMetadata(session.Metadata, result.Metadata)
}

func (manager *Manager) updateDiscoveryMetadata(result netvue.DiscoveryResult) {
	host, err := normalizeCameraHost(result.Host)
	if err != nil || host != result.Host ||
		result.ConnectionPort < 1 || result.ConnectionPort > 65535 {
		slog.Warn("Ignoring invalid camera metadata from discovery")
		return
	}

	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.closed {
		return
	}
	session := manager.cameras[host]
	if session == nil {
		return
	}
	manager.applyDiscoveryResultLocked(session, result)
	manager.discovered[host] = cloneDiscoveryResult(result)
}

func (manager *Manager) cacheDiscoveryResults(
	results []netvue.DiscoveryResult,
) ([]netvue.DiscoveryResult, error) {
	discovered := make(map[string]netvue.DiscoveryResult, len(results))
	for _, result := range results {
		host, err := normalizeCameraHost(result.Host)
		if err != nil || host != result.Host ||
			result.ConnectionPort < 1 || result.ConnectionPort > 65535 {
			return nil, fmt.Errorf("%w: invalid discovery result", ErrInvalidCamera)
		}
		if _, exists := discovered[host]; exists {
			continue
		}
		discovered[host] = cloneDiscoveryResult(result)
	}

	cameras := make([]netvue.DiscoveryResult, 0, len(discovered))
	for _, result := range discovered {
		cameras = append(cameras, result)
	}
	sort.Slice(cameras, func(i, j int) bool {
		return cameras[i].Host < cameras[j].Host
	})

	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.closed || manager.ctx.Err() != nil {
		return nil, ErrManagerClosed
	}
	manager.discovered = discovered
	for _, result := range cameras {
		if session := manager.cameras[result.Host]; session != nil {
			manager.applyDiscoveryResultLocked(session, result)
		}
	}
	return cameras, nil
}

func cloneDiscoveryResult(result netvue.DiscoveryResult) netvue.DiscoveryResult {
	result.Metadata = cloneDiscoveryMetadata(result.Metadata)
	return result
}

func cloneDiscoveryMetadata(metadata *netvue.DiscoveryMetadata) *netvue.DiscoveryMetadata {
	if metadata == nil {
		return nil
	}
	cloned := *metadata
	if metadata.WiFiSignalLevel != nil {
		signal := *metadata.WiFiSignalLevel
		cloned.WiFiSignalLevel = &signal
	}
	if metadata.Capabilities != nil {
		capabilities := *metadata.Capabilities
		if metadata.Capabilities.Audio != nil {
			value := *metadata.Capabilities.Audio
			capabilities.Audio = &value
		}
		if metadata.Capabilities.Flip != nil {
			value := *metadata.Capabilities.Flip
			capabilities.Flip = &value
		}
		if metadata.Capabilities.Light != nil {
			value := *metadata.Capabilities.Light
			capabilities.Light = &value
		}
		if metadata.Capabilities.SDCard != nil {
			value := *metadata.Capabilities.SDCard
			capabilities.SDCard = &value
		}
		cloned.Capabilities = &capabilities
	}
	return &cloned
}

func mergeDiscoveryMetadata(
	current, next *netvue.DiscoveryMetadata,
) *netvue.DiscoveryMetadata {
	merged := cloneDiscoveryMetadata(current)
	if next == nil {
		if merged != nil {
			merged.WiFiSSID = ""
			merged.WiFiSignalLevel = nil
			merged.Capabilities = nil
		}
		return merged
	}
	if merged == nil {
		merged = &netvue.DiscoveryMetadata{}
	}
	next = cloneDiscoveryMetadata(next)
	if next.SerialNumber != "" {
		merged.SerialNumber = next.SerialNumber
	}
	if next.FirmwareVersion != "" {
		merged.FirmwareVersion = next.FirmwareVersion
	}
	merged.WiFiSSID = next.WiFiSSID
	merged.WiFiSignalLevel = next.WiFiSignalLevel
	merged.Capabilities = next.Capabilities
	return merged
}

func (manager *Manager) run(ctx context.Context, session *cameraSession, done chan struct{}) {
	var err error
	subDone := make(chan struct{})
	go func() {
		defer close(subDone)
		// The main stream does not depend on it; its consumers fall back to the main stream.
		observe := func(event netvue.SessionEvent) { manager.observeSubStream(session, done, event) }
		for manager.runSubStream != nil && session.Quality == qualityHD {
			err := manager.runSubStream(ctx, manager.source, session.Host, session.RTSPURL+subStreamSuffix, observe)
			if ctx.Err() != nil {
				return
			}
			diagnostic := netvue.SessionDiagnostic(err)
			observe(netvue.SessionEvent{Error: diagnostic})
			slog.Error("Camera sub-stream stopped; it will retry", "camera", session.Host,
				"error", diagnostic, "delay", subStreamRetryDelay)
			select {
			case <-ctx.Done():
				return
			case <-time.After(subStreamRetryDelay):
			}
		}
	}()
	if manager.runObserved != nil {
		err = manager.runObserved(ctx, manager.source, session.Host, session.RTSPURL, session.Quality, session.talkback,
			func(event netvue.SessionEvent) { manager.observeSession(session, done, event) })
	} else {
		err = manager.runSession(ctx, manager.source, session.Host, session.RTSPURL)
	}
	canceled := ctx.Err() != nil
	session.cancel()
	<-subDone
	var diagnostic string
	if err != nil && !canceled {
		diagnostic = netvue.SessionDiagnostic(err)
		slog.Error("Camera supervisor stopped", "camera", session.Host, "error", diagnostic)
	}

	manager.mu.Lock()
	if manager.cameras[session.Host] == session && session.done == done {
		switch {
		case canceled:
			session.State = stateStopped
			session.Error = ""
		case err != nil:
			session.State = stateFailed
			session.Error = diagnostic
			time.AfterFunc(failedRetryDelay, func() { manager.retryFailed(session, done) })
			if session.health != nil {
				session.health.state = "unavailable"
				session.health.lastError = diagnostic
				if session.health.downSince.IsZero() {
					session.health.downSince = time.Now()
					if !session.health.lastFrame.IsZero() {
						session.health.downSince = session.health.lastFrame
					}
				}
			}
		default:
			session.State = stateStopped
			session.Error = ""
		}
	}
	close(done)
	manager.mu.Unlock()
	manager.wg.Done()
}

// retryFailed restarts a session still failed since the run that ended with
// done; a manual restart, stop or deletion in between wins.
func (manager *Manager) retryFailed(session *cameraSession, done chan struct{}) {
	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.closed || manager.ctx.Err() != nil || manager.cameras[session.Host] != session ||
		session.done != done || session.State != stateFailed {
		return
	}
	slog.Info("Retrying the failed camera session", "camera", session.Host)
	session.State = stateSupervising
	session.Error = ""
	manager.startLocked(session)
}

func normalizeCameraHost(host string) (string, error) {
	ip := net.ParseIP(host)
	if ip == nil || ip.To4() == nil {
		return "", fmt.Errorf("%w: camera address must be IPv4", ErrInvalidCamera)
	}
	if err := netvue.ValidateLANIPv4(ip.String()); err != nil {
		return "", fmt.Errorf("%w: invalid camera address: %v", ErrInvalidCamera, err)
	}
	return ip.To4().String(), nil
}

func validStreamName(name string) bool {
	if len(name) == 0 || len(name) > 128 {
		return false
	}
	for _, char := range name {
		if (char < 'a' || char > 'z') &&
			(char < 'A' || char > 'Z') &&
			(char < '0' || char > '9') &&
			char != '_' && char != '-' {
			return false
		}
	}
	return true
}
