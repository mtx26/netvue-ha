package manager

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"strconv"
	"time"

	"github.com/mtx26/netvue-ha/internal/netvue"
)

// Version identifies the build; the image sets it with
// -ldflags "-X github.com/mtx26/netvue-ha/internal/manager.Version=<commit>".
var Version = "dev"

// revision rises with every change to the bridge's code (checked by CI): Home
// Assistant flags a bridge older than the revision it was written with.
const revision = 1

type statusResponse struct {
	Version  string   `json:"version"`
	Revision int      `json:"revision"`
	Cameras  []Camera `json:"cameras"`
}

type addCameraRequest struct {
	Host       string `json:"host"`
	StreamName string `json:"stream_name"`
	Quality    string `json:"quality"`
}

func (manager *Manager) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/v1/status", manager.handleStatus)
	mux.HandleFunc("GET /api/v1/webrtc/config", manager.handleGetWebRTCConfig)
	mux.HandleFunc("PUT /api/v1/webrtc/config", manager.handlePutWebRTCConfig)
	mux.HandleFunc("POST /api/v1/discovery", manager.handleDiscovery)
	mux.HandleFunc("POST /api/v1/cameras", manager.handleAddCamera)
	mux.HandleFunc("GET /api/v1/cameras/{host}", manager.handleGetCamera)
	mux.HandleFunc("POST /api/v1/cameras/{host}/start", manager.handleStartCamera)
	mux.HandleFunc("POST /api/v1/cameras/{host}/stop", manager.handleStopCamera)
	mux.HandleFunc("DELETE /api/v1/cameras/{host}", manager.handleDeleteCamera)
	mux.HandleFunc("GET /api/v1/webrtc/ice", manager.handleWebRTCICE)
	return mux
}

func (manager *Manager) handleDiscovery(w http.ResponseWriter, r *http.Request) {
	if !manager.discoveryMu.TryLock() {
		writeAPIError(w, http.StatusConflict, "discovery already in progress")
		return
	}
	defer manager.discoveryMu.Unlock()
	manager.mu.RLock()
	closed := manager.closed || manager.ctx.Err() != nil
	manager.mu.RUnlock()
	if closed {
		writeManagerError(w, ErrManagerClosed)
		return
	}
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	stop := context.AfterFunc(manager.ctx, cancel)
	defer stop()
	discovered, err := manager.discoverLAN(ctx, manager.source)
	if err != nil {
		writeManagerError(w, err)
		return
	}
	cameras, err := manager.cacheDiscoveryResults(discovered)
	if err != nil {
		writeManagerError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string][]netvue.DiscoveryResult{"cameras": cameras})
}

func (manager *Manager) handleStatus(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, statusResponse{Version: Version, Revision: revision, Cameras: manager.Cameras()})
}

// decodeJSONRequest decodes a body of exactly one JSON object into request;
// invalid is the error message of a body that does not decode.
func decodeJSONRequest(w http.ResponseWriter, r *http.Request, request any, invalid string) bool {
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(request); err != nil {
		writeAPIError(w, http.StatusBadRequest, invalid)
		return false
	}
	var trailing any
	if err := decoder.Decode(&trailing); !errors.Is(err, io.EOF) {
		writeAPIError(w, http.StatusBadRequest, "request must contain one JSON object")
		return false
	}
	return true
}

type webRTCConfigResponse struct {
	Enabled         bool   `json:"enabled"`
	KeyID           string `json:"key_id"`
	TokenConfigured bool   `json:"token_configured"`
}

func turnResponse(settings turnSettings) webRTCConfigResponse {
	return webRTCConfigResponse{
		Enabled: settings.Enabled, KeyID: settings.KeyID, TokenConfigured: settings.Token != "",
	}
}

func (manager *Manager) handleGetWebRTCConfig(w http.ResponseWriter, _ *http.Request) {
	turn := manager.turn
	turn.mu.Lock()
	settings := turnSettings{Enabled: !turn.disabled, KeyID: turn.keyID, Token: turn.token}
	turn.mu.Unlock()
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, turnResponse(settings))
}

func (manager *Manager) handlePutWebRTCConfig(w http.ResponseWriter, r *http.Request) {
	var request struct {
		Enabled *bool   `json:"enabled"`
		KeyID   *string `json:"key_id"`
		Token   *string `json:"api_token"`
	}
	if !decodeJSONRequest(w, r, &request, "invalid settings request") {
		return
	}
	if request.Enabled == nil && request.KeyID == nil && request.Token == nil {
		writeAPIError(w, http.StatusBadRequest, "no settings provided")
		return
	}
	// Applied in memory: the environment configuration returns on restart.
	turn := manager.turn
	turn.mu.Lock()
	current := turnSettings{Enabled: !turn.disabled, KeyID: turn.keyID, Token: turn.token}
	if request.Enabled != nil {
		current.Enabled = *request.Enabled
	}
	if request.KeyID != nil {
		current.KeyID = *request.KeyID
	}
	if request.Token != nil {
		current.Token = *request.Token
	}
	if !validTURNSettings(current) {
		turn.mu.Unlock()
		writeAPIError(w, http.StatusBadRequest, "invalid TURN settings")
		return
	}
	// HA re-sends unchanged settings at each start: keep the cached credentials then.
	if current != (turnSettings{Enabled: !turn.disabled, KeyID: turn.keyID, Token: turn.token}) {
		turn.disabled, turn.keyID, turn.token = !current.Enabled, current.KeyID, current.Token
		turn.servers, turn.expires, turn.retry = nil, time.Time{}, time.Time{}
	}
	turn.mu.Unlock()
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, turnResponse(current))
}

func (manager *Manager) handleAddCamera(w http.ResponseWriter, r *http.Request) {
	var request addCameraRequest
	if !decodeJSONRequest(w, r, &request, "invalid camera request") || r.Context().Err() != nil {
		return
	}
	camera, added, err := manager.AddCamera(request.Host, request.StreamName, request.Quality)
	if err != nil {
		writeManagerError(w, err)
		return
	}
	status := http.StatusOK
	if added {
		status = http.StatusAccepted
	}
	writeJSON(w, status, camera)
}

func (manager *Manager) handleGetCamera(w http.ResponseWriter, r *http.Request) {
	host := r.PathValue("host")
	if _, err := normalizeCameraHost(host); err != nil {
		writeManagerError(w, err)
		return
	}
	camera, found := manager.Camera(host)
	if !found {
		writeAPIError(w, http.StatusNotFound, ErrCameraNotFound.Error())
		return
	}
	writeJSON(w, http.StatusOK, camera)
}

func (manager *Manager) handleStartCamera(w http.ResponseWriter, r *http.Request) {
	camera, started, err := manager.StartCamera(r.Context(), r.PathValue("host"))
	if err != nil {
		writeManagerError(w, err)
		return
	}
	status := http.StatusOK
	if started {
		status = http.StatusAccepted
	}
	writeJSON(w, status, camera)
}

func (manager *Manager) handleStopCamera(w http.ResponseWriter, r *http.Request) {
	camera, err := manager.StopCamera(r.Context(), r.PathValue("host"))
	if err != nil {
		writeManagerError(w, err)
		return
	}
	writeJSON(w, http.StatusOK, camera)
}

func (manager *Manager) handleDeleteCamera(w http.ResponseWriter, r *http.Request) {
	deleted, err := manager.DeleteCamera(r.Context(), r.PathValue("host"))
	if err != nil {
		writeManagerError(w, err)
		return
	}
	if !deleted {
		writeAPIError(w, http.StatusNotFound, ErrCameraNotFound.Error())
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "deleted"})
}

func writeManagerError(w http.ResponseWriter, err error) {
	switch {
	case errors.Is(err, ErrInvalidCamera):
		writeAPIError(w, http.StatusBadRequest, err.Error())
	case errors.Is(err, ErrCameraNotFound):
		writeAPIError(w, http.StatusNotFound, err.Error())
	case errors.Is(err, ErrCameraConflict):
		writeAPIError(w, http.StatusConflict, err.Error())
	case errors.Is(err, ErrManagerClosed),
		errors.Is(err, context.Canceled),
		errors.Is(err, context.DeadlineExceeded):
		writeAPIError(w, http.StatusServiceUnavailable, err.Error())
	default:
		writeAPIError(w, http.StatusInternalServerError, err.Error())
	}
}

func writeAPIError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"error": message})
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	if err := json.NewEncoder(w).Encode(body); err != nil {
		return
	}
}

// Variables so that tests can shorten the retry or observe the RTSP server.
var (
	rtspListenRetry = 30 * time.Second
	listenRTSP      = netvue.ListenRTSP
)

// Run serves the control API on listenAddress and the camera streams in RTSP
// on 127.0.0.1:8554.
func Run(ctx context.Context, source, listenAddress string) error {
	return run(ctx, source, listenAddress, defaultRTSPAddress)
}

func run(ctx context.Context, source, listenAddress, rtspAddress string) error {
	if ctx == nil {
		return errors.New("service context is required")
	}
	if err := validateLoopbackAddress(listenAddress); err != nil {
		return err
	}
	// During a stack update the previous bridge may still hold the port.
	rtsp, err := listenRTSP(rtspAddress)
	for deadline := time.Now().Add(rtspListenRetry); err != nil && time.Now().Before(deadline); {
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(time.Second):
		}
		rtsp, err = listenRTSP(rtspAddress)
	}
	if err != nil {
		return err
	}
	// Closed after the manager: camera sessions stop publishing first.
	defer rtsp.Close()
	manager, err := New(ctx, source, rtsp)
	if err != nil {
		return err
	}
	manager.restoreCameras()
	listener, err := net.Listen("tcp", listenAddress)
	if err != nil {
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancel()
		if closeErr := manager.Close(shutdownCtx); closeErr != nil {
			return errors.Join(fmt.Errorf("listen for control API: %w", err), closeErr)
		}
		return fmt.Errorf("listen for control API: %w", err)
	}
	server := &http.Server{
		Handler:           manager.Handler(),
		ReadHeaderTimeout: 3 * time.Second,
		ReadTimeout:       5 * time.Second,
		IdleTimeout:       60 * time.Second,
		MaxHeaderBytes:    16 << 10,
	}
	serveResult := make(chan error, 1)
	go func() {
		serveResult <- server.Serve(listener)
	}()
	rtspStopped := make(chan error, 1)
	go func() {
		rtspStopped <- rtsp.Wait()
	}()

	var serveErr error
	select {
	case err := <-serveResult:
		if !errors.Is(err, http.ErrServerClosed) {
			serveErr = fmt.Errorf("serve control API: %w", err)
		}
	case err := <-rtspStopped:
		// The exit makes Swarm restart the bridge.
		serveErr = fmt.Errorf("RTSP server stopped: %w", err)
	case <-ctx.Done():
	}

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	managerErr := manager.Close(shutdownCtx)
	serverErr := server.Shutdown(shutdownCtx)
	if serverErr != nil {
		_ = server.Close()
	}
	if managerErr != nil {
		managerErr = fmt.Errorf("stop camera sessions: %w", managerErr)
	}
	if serverErr != nil {
		serverErr = fmt.Errorf("stop control API: %w", serverErr)
	}
	return errors.Join(serveErr, managerErr, serverErr)
}

func validateLoopbackAddress(address string) error {
	host, portText, err := net.SplitHostPort(address)
	if err != nil {
		return fmt.Errorf("invalid control API address: %w", err)
	}
	ip := net.ParseIP(host)
	port, portErr := strconv.Atoi(portText)
	if ip == nil || !ip.IsLoopback() || portErr != nil || port < 1 || port > 65535 {
		return errors.New("control API must listen on a loopback IP and valid port")
	}
	return nil
}
