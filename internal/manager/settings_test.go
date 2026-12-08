package manager

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
)

func settingsRequest(t *testing.T, handler http.Handler, method, path, body string, status int) string {
	t.Helper()
	response := httptest.NewRecorder()
	handler.ServeHTTP(response, httptest.NewRequest(method, path, strings.NewReader(body)))
	if response.Code != status {
		t.Fatalf("%s %s: got status %d, want %d: %s", method, path, response.Code, status, response.Body.String())
	}
	return response.Body.String()
}

func TestRuntimeTURNConfigurationIsRedactedAndImmediate(t *testing.T) {
	t.Setenv("NETVUE_CLOUDFLARE_TURN_KEY_ID", "env-key")
	t.Setenv("NETVUE_CLOUDFLARE_TURN_API_TOKEN", "env-token")
	manager := newTestManager(t, func(context.Context, string, string, string) error { return nil })
	handler := manager.Handler()
	requests := 0
	manager.turn.client.Transport = turnTestTransport(func(req *http.Request) (*http.Response, error) {
		requests++
		if req.Header.Get("Authorization") != "Bearer new-token" || !strings.Contains(req.URL.Path, "/new-key/") {
			t.Error("updated credentials not used")
		}
		body := `{"iceServers":[{"username":"user","credential":"secret","urls":["turn:turn.cloudflare.com:3478?transport=udp"]}]}`
		return &http.Response{StatusCode: http.StatusCreated, Body: io.NopCloser(strings.NewReader(body))}, nil
	})
	for _, body := range []string{
		settingsRequest(t, handler, "PUT", "/api/v1/webrtc/config", `{"enabled":true,"key_id":"new-key","api_token":"new-token"}`, 200),
		settingsRequest(t, handler, "GET", "/api/v1/webrtc/config", "", 200),
	} {
		if strings.Contains(body, "new-token") || strings.Contains(body, "api_token") {
			t.Fatal("API token exposed")
		}
	}
	settingsRequest(t, handler, "GET", "/api/v1/webrtc/ice", "", 200)
	// Home Assistant re-sends the same settings at each start: the cache stays.
	settingsRequest(t, handler, "PUT", "/api/v1/webrtc/config", `{"enabled":true,"key_id":"new-key","api_token":"new-token"}`, 200)
	settingsRequest(t, handler, "GET", "/api/v1/webrtc/ice", "", 200)
	if requests != 1 {
		t.Fatalf("TURN requests = %d", requests)
	}
	settingsRequest(t, handler, "PUT", "/api/v1/webrtc/config", `{"enabled":false}`, 200)
	settingsRequest(t, handler, "GET", "/api/v1/webrtc/ice", "", 204)
	settingsRequest(t, handler, "PUT", "/api/v1/webrtc/config", `{"enabled":true}`, 200)
	settingsRequest(t, handler, "GET", "/api/v1/webrtc/ice", "", 200)
	if requests != 2 {
		t.Fatal("TURN cache survived configuration change")
	}
	settingsRequest(t, handler, "PUT", "/api/v1/webrtc/config", `{"api_token":""}`, 400)
	body := settingsRequest(t, handler, "GET", "/api/v1/webrtc/config", "", 200)
	if !strings.Contains(body, `"key_id":"new-key"`) || !strings.Contains(body, `"token_configured":true`) {
		t.Fatalf("rejected change altered the config: %s", body)
	}
}

func TestRuntimeSettingsRejectInvalidRequestsWithoutChangingState(t *testing.T) {
	t.Setenv("NETVUE_CLOUDFLARE_TURN_KEY_ID", "")
	t.Setenv("NETVUE_CLOUDFLARE_TURN_API_TOKEN", "")
	manager := newTestManager(t, func(context.Context, string, string, string) error { return nil })
	handler := manager.Handler()
	for _, body := range []string{`{}`, `{"enabled":true}`, `{"key_id":"bad/key"}`, `{"enabled":false} {}`, `{"unknown":1}`} {
		settingsRequest(t, handler, "PUT", "/api/v1/webrtc/config", body, 400)
	}
	settingsRequest(t, handler, "GET", "/api/v1/webrtc/ice", "", 204)
}

func TestRuntimeTURNConcurrentRequests(t *testing.T) {
	t.Setenv("NETVUE_CLOUDFLARE_TURN_KEY_ID", "")
	t.Setenv("NETVUE_CLOUDFLARE_TURN_API_TOKEN", "")
	manager := newTestManager(t, func(context.Context, string, string, string) error { return nil })
	manager.turn.client.Transport = turnTestTransport(func(*http.Request) (*http.Response, error) {
		body := `{"iceServers":[{"username":"user","credential":"secret","urls":["turn:turn.cloudflare.com:3478?transport=udp"]}]}`
		return &http.Response{StatusCode: http.StatusCreated, Body: io.NopCloser(strings.NewReader(body))}, nil
	})
	handler := manager.Handler()
	var wg sync.WaitGroup
	for range 3 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for range 10 {
				response := httptest.NewRecorder()
				handler.ServeHTTP(response, httptest.NewRequest("PUT", "/api/v1/webrtc/config",
					strings.NewReader(`{"enabled":true,"key_id":"key","api_token":"token"}`)))
				if response.Code != http.StatusOK {
					t.Errorf("PUT config: %d", response.Code)
				}
				response = httptest.NewRecorder()
				handler.ServeHTTP(response, httptest.NewRequest("GET", "/api/v1/webrtc/ice", nil))
				if response.Code != http.StatusOK {
					t.Errorf("GET ice: %d", response.Code)
				}
			}
		}()
	}
	wg.Wait()
}
