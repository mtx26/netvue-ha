package netvue

import (
	"context"
	"errors"
	"fmt"
	"net"
	"time"
)

const (
	connectTimeout = 2 * time.Second
	// Lossy Wi-Fi links (repeaters) can stall TCP for several seconds while a
	// lost segment is retransmitted; the Android LAN client tolerates 30 s.
	videoSilenceTimeout = 30 * time.Second
	videoStartupTimeout = 15 * time.Second
)

// LIVE video quality levels (APK ENvMediaQuality). On the tested cameras HD is
// 1080p and SD 360p; Auto starts in 360p and moves between both (phase 71).
const (
	QualityAuto = 0
	QualityHD   = 1
	QualitySD   = 3
)

var (
	ErrStreamInterrupted      = errors.New("Netvue video stream interrupted")
	ErrLiveResponseVersion    = errors.New("unsupported LIVE response version")
	errSessionDurationElapsed = errors.New("Netvue session duration elapsed")
)

func validateSessionDuration(duration time.Duration) error {
	if duration < 0 {
		return fmt.Errorf("%w: session duration must be non-negative", ErrProtocol)
	}
	return nil
}

// RunSession runs one session and serves its stream at rtspURL; zero
// disables only the duration limit. Cancellation and stream failures can
// still end the session.
func RunSession(ctx context.Context, source, target, rtspURL string, duration time.Duration) error {
	if err := validateSessionDuration(duration); err != nil {
		return err
	}
	if _, _, err := validateSessionAddresses(source, target); err != nil {
		return err
	}
	server, path, err := listenRTSPURL(rtspURL)
	if err != nil {
		return err
	}
	defer server.Close()
	return runSessionWithCachedCamera(
		ctx, source, target, RTSPOutput{Server: server, Path: path}, duration, nil, nil, nil, nil, QualityAuto, false,
	)
}

func validateSessionAddresses(source, target string) (net.IP, net.IP, error) {
	sourceIP, err := validateLANIPv4(source)
	if err != nil {
		return nil, nil, fmt.Errorf("invalid source address: %w", err)
	}
	targetIP, err := validateLANIPv4(target)
	if err != nil {
		return nil, nil, fmt.Errorf("invalid camera address: %w", err)
	}
	if sourceIP.Equal(targetIP) {
		return nil, nil, fmt.Errorf("%w: source and camera addresses must differ", ErrProtocol)
	}
	return sourceIP, targetIP, nil
}

func runSessionWithCachedCamera(
	ctx context.Context,
	source, target string,
	output RTSPOutput,
	duration time.Duration,
	live *LiveTalkback,
	onDiscovery func(DiscoveryResult),
	cached *camera,
	observe func(SessionEvent),
	quality int,
	videoOnly bool,
) error {
	if err := validateSessionDuration(duration); err != nil {
		return err
	}
	var sessionCtx context.Context
	var cancel context.CancelFunc
	if duration == 0 {
		sessionCtx, cancel = context.WithCancel(ctx)
	} else {
		sessionCtx, cancel = context.WithTimeoutCause(ctx, duration, errSessionDurationElapsed)
	}
	defer cancel()
	sourceIP, targetIP, err := validateSessionAddresses(source, target)
	if err != nil {
		return err
	}

	conn, device, err := connectCamera(sessionCtx, sourceIP.String(), targetIP.String(), cached, onDiscovery)
	if err != nil {
		return err
	}
	defer conn.Close()
	if err := contextError(sessionCtx); err != nil {
		return err
	}
	requestAudio := device.audio && !videoOnly
	if err := sendLiveRequestChannels(sessionCtx, conn, requestAudio, quality); err != nil {
		return atStage("LIVE request", err)
	}
	publisher := newVideoPublisher(output)
	defer publisher.Close()
	return receiveLiveObserved(sessionCtx, conn, publisher, videoStartupTimeout, videoSilenceTimeout, requestAudio, live, observe, quality)
}

func connectCamera(
	ctx context.Context, source, target string, cached *camera, onDiscovery func(DiscoveryResult),
) (net.Conn, camera, error) {
	if cached != nil && cached.key != "" {
		conn, err := connectAndAuthenticate(ctx, *cached)
		if err == nil {
			return conn, *cached, nil
		}
		if contextError(ctx) != nil || (!errors.Is(err, ErrAuthenticationRejected) && !retryableSessionError(err)) {
			return nil, camera{}, err
		}
	}
	device, err := discover(ctx, source, target)
	if err != nil {
		return nil, camera{}, atStage("discovery", fmt.Errorf("Netvue discovery failed: %w", err))
	}
	if onDiscovery != nil {
		onDiscovery(device.discoveryResult())
	}
	conn, err := connectAndAuthenticate(ctx, device)
	if err != nil {
		return nil, camera{}, err
	}
	if cached != nil {
		*cached = device
	}
	return conn, device, nil
}

func connectAndAuthenticate(ctx context.Context, device camera) (net.Conn, error) {
	conn, err := (&net.Dialer{Timeout: connectTimeout}).DialContext(ctx, "tcp4", device.endpoint())
	if err != nil {
		return nil, atStage("camera connection", fmt.Errorf("connect to discovered Netvue endpoint: %w", err))
	}
	result, err := authenticate(ctx, conn, device, loginTimeout)
	if err == nil && result != 0 {
		err = fmt.Errorf("%w: result_code=%d", ErrAuthenticationRejected, result)
	}
	if err != nil {
		_ = conn.Close()
		return nil, atStage("authentication", err)
	}
	return conn, nil
}

func sendLiveRequest(ctx context.Context, conn net.Conn) error {
	return sendLiveRequestChannels(ctx, conn, false, QualityAuto)
}

func sendLiveRequestChannels(ctx context.Context, conn net.Conn, includeAudio bool, quality int) error {
	if err := contextError(ctx); err != nil {
		return err
	}
	now := time.Now().Unix()
	channels := [][]int{{1, quality}}
	if includeAudio {
		channels = append(channels, []int{2, 0})
	}
	packet, err := EncodeCommand([]map[string]any{{
		"Q": 3,
		"V": 2,
		"P": []any{1, channels, []int64{now, now + 31_536_000}},
	}})
	if err != nil {
		return err
	}
	return sendSessionCommand(ctx, conn, packet, "LIVE request")
}

func sendAudioDirection(ctx context.Context, conn net.Conn) error {
	packet, err := EncodeCommand([]map[string]any{{
		"Q": 5,
		"V": 1,
		"P": []int{1},
	}})
	if err != nil {
		return err
	}
	return sendSessionCommand(ctx, conn, packet, "audio direction request")
}

func sendSessionCommand(ctx context.Context, conn net.Conn, packet []byte, operation string) error {
	if writer, ok := conn.(*sessionWriter); ok {
		writer.mu.Lock()
		defer writer.mu.Unlock()
	}
	if err := contextError(ctx); err != nil {
		return err
	}
	deadline := time.Now().Add(connectTimeout)
	if ctxDeadline, ok := ctx.Deadline(); ok && ctxDeadline.Before(deadline) {
		deadline = ctxDeadline
	}
	if err := conn.SetWriteDeadline(deadline); err != nil {
		if ctxErr := contextError(ctx); ctxErr != nil {
			return ctxErr
		}
		return fmt.Errorf("set %s deadline: %w", operation, err)
	}
	stopCancel := context.AfterFunc(ctx, func() {
		_ = conn.Close()
	})
	defer stopCancel()
	if err := contextError(ctx); err != nil {
		return err
	}
	if err := writeFull(conn, packet); err != nil {
		if ctxErr := contextError(ctx); ctxErr != nil {
			return ctxErr
		}
		return fmt.Errorf("send %s: %w", operation, err)
	}
	if err := contextError(ctx); err != nil {
		return err
	}
	return nil
}

type livePublisher interface {
	Push([]byte, uint32) error
	PublishedFrames() uint64
	CurrentPublicationFrames() uint64
	Generation() uint64
	Resolution() (width, height int)
}

type liveAudioPublisher interface {
	ExpectAudio()
	PushAudio(audioFrame, *audioParameters) error
}

func receiveLive(ctx context.Context, conn net.Conn, publisher livePublisher) error {
	return receiveLiveWithAudio(ctx, conn, publisher, false)
}

func receiveLiveWithAudio(ctx context.Context, conn net.Conn, publisher livePublisher, requestAudio bool) error {
	return receiveLiveWithTimeoutsAndAudio(
		ctx, conn, publisher, videoStartupTimeout, videoSilenceTimeout, requestAudio,
	)
}

func receiveLiveWithTimeouts(
	ctx context.Context,
	conn net.Conn,
	publisher livePublisher,
	startupTimeout time.Duration,
	silenceTimeout time.Duration,
) error {
	return receiveLiveWithTimeoutsAndAudio(ctx, conn, publisher, startupTimeout, silenceTimeout, false)
}

func receiveLiveWithTimeoutsAndAudio(
	ctx context.Context,
	conn net.Conn,
	publisher livePublisher,
	startupTimeout time.Duration,
	silenceTimeout time.Duration,
	requestAudio bool,
) error {
	return receiveLiveWithTalkController(ctx, conn, publisher, startupTimeout, silenceTimeout, requestAudio, nil)
}

func receiveLiveWithTalkController(
	ctx context.Context,
	conn net.Conn,
	publisher livePublisher,
	startupTimeout, silenceTimeout time.Duration,
	requestAudio bool,
	live *LiveTalkback,
) error {
	return receiveLiveObserved(ctx, conn, publisher, startupTimeout, silenceTimeout, requestAudio, live, nil, QualityAuto)
}

func receiveLiveObserved(
	ctx context.Context,
	conn net.Conn,
	publisher livePublisher,
	startupTimeout, silenceTimeout time.Duration,
	requestAudio bool,
	live *LiveTalkback,
	observe func(SessionEvent),
	quality int,
) error {
	if startupTimeout <= 0 || silenceTimeout <= 0 {
		return fmt.Errorf("%w: video timeouts must be positive", ErrProtocol)
	}
	ctx, cancel := context.WithCancel(ctx)
	defer func() {
		cancel()
		if live != nil {
			live.detach()
		}
	}()
	writer := &sessionWriter{Conn: conn}
	receiver := liveReceiver{
		ctx:            ctx,
		conn:           conn,
		writer:         writer,
		publisher:      publisher,
		startupTimeout: startupTimeout,
		silenceTimeout: silenceTimeout,
		live:           live,
		audioRequested: requestAudio,
		quality:        quality,
		observe:        observe,
	}
	// Control packets and non-video media cannot extend the first-video deadline.
	receiver.startupDeadline = time.Now().Add(startupTimeout)
	// Closing the connection cannot be undone by a later SetReadDeadline call.
	stopCancel := context.AfterFunc(ctx, func() {
		_ = conn.Close()
	})
	defer stopCancel()
	for {
		now := time.Now()
		if done, err := sessionEndResult(
			ctx, publisher, receiver.lastPublished, silenceTimeout, now,
		); done {
			return err
		}
		if publisher.CurrentPublicationFrames() == 0 &&
			!now.Before(receiver.startupDeadline) {
			return receiver.startupError(
				"no publication before startup deadline",
				"no video publication before startup deadline",
			)
		}
		packet, retry, err := receiver.readPacket(now)
		if err != nil {
			return err
		}
		if retry {
			continue
		}
		switch packet.Kind {
		case packetCommand:
			if err := receiver.handleCommand(packet.Body); err != nil {
				return err
			}
		case packetMedia:
			done, err := receiver.handleMedia(packet.Body)
			if done || err != nil {
				return err
			}

		default:
			return atStage("LIVE packet", withReason("unexpected packet type", fmt.Errorf("%w: unexpected packet type during LIVE", ErrProtocol)))
		}
	}
}

func sessionEndResult(
	ctx context.Context,
	publisher livePublisher,
	lastPublished time.Time,
	silenceTimeout time.Duration,
	now time.Time,
) (bool, error) {
	err, cause := contextStatus(ctx)
	if err == nil {
		return false, nil
	}
	if !errors.Is(cause, errSessionDurationElapsed) {
		return true, err
	}
	if publisher.CurrentPublicationFrames() > 0 &&
		!lastPublished.IsZero() && now.Sub(lastPublished) <= silenceTimeout {
		return true, nil
	}
	return true, fmt.Errorf("%w: no active RTSP publication at session end", ErrVideoStartup)
}
