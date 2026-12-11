package manager

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// Close racing with every mutating operation: each caller must get either its
// normal result or a defined sentinel, Close must wait for all runners, and the
// manager must refuse work afterwards.
func TestManagerCloseRacesWithLifecycleOperations(t *testing.T) {
	const cameras = 6
	var active, launched atomic.Int32
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		launched.Add(1)
		active.Add(1)
		defer active.Add(-1)
		<-ctx.Done()
		return nil
	})
	acceptable := func(err error) bool {
		return err == nil || errors.Is(err, ErrManagerClosed) || errors.Is(err, ErrCameraNotFound) ||
			errors.Is(err, ErrCameraConflict) || errors.Is(err, context.Canceled)
	}
	begin := make(chan struct{})
	var workers sync.WaitGroup
	for i := range cameras {
		host := fmt.Sprintf("192.168.10.%d", 100+i)
		name := fmt.Sprintf("race_%d", i)
		workers.Add(1)
		go func() {
			defer workers.Done()
			<-begin
			ctx := context.Background()
			for range 50 {
				for _, err := range []error{
					func() error { _, _, err := manager.AddCamera(host, name, ""); return err }(),
					func() error { _, err := manager.StopCamera(ctx, host); return err }(),
					func() error { _, _, err := manager.StartCamera(ctx, host); return err }(),
					func() error { _, err := manager.DeleteCamera(ctx, host); return err }(),
				} {
					if !acceptable(err) {
						t.Errorf("%s: unexpected error %v", host, err)
						return
					}
				}
				_ = manager.Cameras()
			}
		}()
	}
	close(begin)
	closeCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	closeResults := make(chan error, 2)
	for range 2 { // Close must be idempotent and safe to call concurrently.
		go func() { closeResults <- manager.Close(closeCtx) }()
	}
	for range 2 {
		if err := <-closeResults; err != nil {
			t.Fatalf("Close() = %v", err)
		}
	}
	workers.Wait()
	if got := active.Load(); got != 0 {
		t.Fatalf("%d sessions still running after Close returned", got)
	}
	if _, _, err := manager.AddCamera("192.168.10.200", "late", ""); !errors.Is(err, ErrManagerClosed) {
		t.Fatalf("AddCamera after Close = %v, want ErrManagerClosed", err)
	}
}

// A slow runner must be waited for; the caller's deadline bounds Close without
// abandoning the shutdown itself.
func TestManagerCloseHonorsCallerDeadlineThenCompletes(t *testing.T) {
	release := make(chan struct{})
	started := make(chan struct{})
	manager := newTestManager(t, func(ctx context.Context, _, _, _ string) error {
		close(started)
		<-ctx.Done()
		<-release
		return nil
	})
	if _, _, err := manager.AddCamera("192.168.10.20", "slow", ""); err != nil {
		t.Fatal(err)
	}
	waitForSignal(t, started, "slow session")
	short, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	if err := manager.Close(short); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("Close with a stuck runner = %v, want DeadlineExceeded", err)
	}
	close(release)
	long, cancelLong := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancelLong()
	if err := manager.Close(long); err != nil {
		t.Fatalf("Close after the runner returned = %v", err)
	}
}
