package netvue

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"time"
)

// After about 12 s of congestion the camera sends only IDRs, about one per
// 1.2 s, until the next LIVE request (phase 71). A healthy stream, even of a
// static scene, has P frames between IDRs; three IDRs in a row over this delay
// excludes the burst of IDRs of an AUTO resolution change. A variable so tests
// can shorten it.
var keyframeOnlyDelay = 2 * time.Second

const (
	keyframeOnlyCount = 3
	// Re-selections tried before leaving the session to the supervisor.
	maxReselections = 2
)

type liveReceiver struct {
	ctx             context.Context
	conn            net.Conn
	writer          *sessionWriter
	publisher       livePublisher
	log             *slog.Logger
	startupTimeout  time.Duration
	silenceTimeout  time.Duration
	live            *LiveTalkback
	channelReady    bool
	audioRequested  bool
	quality         int
	audioFallback   bool
	audioDirection  bool
	audioDisabled   bool
	talkDisabled    bool
	liveAttached    bool
	selectedAudio   *audioParameters
	lastVideo       time.Time
	lastPublished   time.Time
	lastTimestamp   uint32
	timestampAt     time.Time
	lastAccessUnit  []byte
	startupDeadline time.Time
	observe         func(SessionEvent)
	lastObserved    time.Time
	observedFrames  uint64
	videoBytes      uint64
	observedBytes   uint64
	keyframesAlone  int // consecutive IDR access units without a P frame
	aloneSince      time.Time
	reselections    int // since the last P frame
}

func (receiver *liveReceiver) readPacket(now time.Time) (Packet, bool, error) {
	deadline := now.Add(receiver.silenceTimeout)
	if !receiver.lastVideo.IsZero() {
		deadline = receiver.lastVideo.Add(receiver.silenceTimeout)
	}
	if receiver.publisher.CurrentPublicationFrames() == 0 &&
		receiver.startupDeadline.Before(deadline) {
		deadline = receiver.startupDeadline
	}
	if ctxDeadline, ok := receiver.ctx.Deadline(); ok && ctxDeadline.Before(deadline) {
		deadline = ctxDeadline
	}
	if err := receiver.conn.SetReadDeadline(deadline); err != nil {
		if contextError(receiver.ctx) != nil {
			return Packet{}, true, nil
		}
		return Packet{}, false, atStage(
			"LIVE packet",
			fmt.Errorf("set Netvue read deadline: %w", err),
		)
	}

	packet, err := ReadPacket(receiver.conn)
	if err == nil {
		return packet, false, nil
	}
	if contextError(receiver.ctx) != nil {
		return Packet{}, true, nil
	}
	var networkError net.Error
	if errors.As(err, &networkError) && networkError.Timeout() {
		if receiver.publisher.CurrentPublicationFrames() == 0 &&
			!time.Now().Before(receiver.startupDeadline) {
			return Packet{}, false, receiver.startupError(
				"no publication before startup deadline",
				"no video publication before startup deadline",
			)
		}
		return Packet{}, false, atStage("LIVE packet", withReason(
			"no video received before timeout",
			fmt.Errorf("%w: no video received before timeout", ErrStreamInterrupted),
		))
	}
	return Packet{}, false, atStage(
		"LIVE packet",
		fmt.Errorf("read Netvue LIVE packet: %w", err),
	)
}

func (receiver *liveReceiver) startupError(reason, detail string) error {
	return atStage("H.264", withReason(
		reason,
		fmt.Errorf("%w: %s", ErrVideoNotReady, detail),
	))
}

func (receiver *liveReceiver) handleCommand(body []byte) error {
	units, err := ParseUnits(body)
	if err != nil {
		return atStage("LIVE response", err)
	}
	for _, unit := range units {
		action, actionOK := unitInt(unit, "A")
		version, versionOK := unitInt(unit, "V")
		if receiver.live != nil && actionOK && action == 5 {
			if result, ok := unitInt(unit, "C"); !ok || result != 0 {
				receiver.talkDisabled = true
				receiver.live.detach()
				receiver.liveAttached = false
			}
		}
		if actionOK && action == 11 && !receiver.channelReady {
			return atStage("LIVE response", cameraError(unit))
		}
		if !actionOK || action != 3 {
			continue
		}
		if !versionOK || (version != 1 && version != 2) {
			reason := "unsupported version"
			if !versionOK {
				reason = "missing or invalid version"
			}
			return atStage("LIVE response", withReason(
				reason,
				fmt.Errorf(
					"%w: %w (present=%t, value=%d)",
					ErrProtocol, ErrLiveResponseVersion, versionOK, version,
				),
			))
		}
		result, resultOK := unitInt(unit, "C")
		if !resultOK {
			return atStage("LIVE response", withReason(
				"missing or invalid result",
				fmt.Errorf("%w: LIVE response has no explicit result", ErrProtocol),
			))
		}
		if result != 0 {
			if receiver.reselections > 0 {
				// A camera that refuses the re-selection keeps the supervisor's retries.
				return atStage("LIVE response", withReason(
					"re-selection rejected",
					fmt.Errorf("%w: LIVE re-selection rejected, result_code=%d", ErrStreamInterrupted, result),
				))
			}
			if receiver.audioRequested && !receiver.audioFallback {
				if err := sendLiveRequestChannels(receiver.ctx, receiver.writer, false, receiver.quality); err != nil {
					return atStage("LIVE request", err)
				}
				receiver.audioRequested = false
				receiver.audioFallback = true
				return nil
			}
			return atStage("LIVE response", withReason(
				"selection rejected",
				fmt.Errorf("%w: LIVE selection rejected, result_code=%d", ErrProtocol, result),
			))
		}

		oldAudio := receiver.selectedAudio
		receiver.selectedAudio, err = parseAudioParameters(unit)
		if err != nil {
			if !errors.Is(err, ErrUnsupportedAudioParameters) {
				return atStage("LIVE response", err)
			}
			receiver.disableAudio(atStage("audio parameters", err))
			receiver.selectedAudio = nil
		}
		if receiver.live != nil && receiver.liveAttached &&
			(oldAudio == nil || receiver.selectedAudio == nil ||
				*oldAudio != *receiver.selectedAudio) {
			if err := receiver.live.invalidateSelection(receiver.ctx); err != nil {
				return err
			}
			receiver.liveAttached = false
		}
		if receiver.selectedAudio != nil && !receiver.audioDirection {
			if err := sendAudioDirection(receiver.ctx, receiver.writer); err != nil {
				return atStage("audio direction", err)
			}
			receiver.audioDirection = true
			if audioPublisher, ok := receiver.publisher.(liveAudioPublisher); ok {
				audioPublisher.ExpectAudio()
			}
		}
		receiver.channelReady = true
	}
	return nil
}

// Reasons of the A=11 codes, sent as P=[code] (APK ENvCameraCMDError).
var cameraErrorReasons = []string{
	"unknown camera error (UNKNOWN)",
	"camera token invalid (TOKEN_INVALID)",
	"playback file not found (PLAYBACK_FILE_NOT_FOUND)",
	"camera codec error (CODEC_ERROR)",
	"camera session limit reached (SESSIONS_LIMIT_EXCESS)",
}

func cameraError(unit map[string]json.RawMessage) error {
	var params []int64
	if json.Unmarshal(unit["P"], &params) == nil && len(params) > 0 &&
		params[0] >= 0 && params[0] < int64(len(cameraErrorReasons)) {
		return withReason(cameraErrorReasons[params[0]], fmt.Errorf("%w: code %d", ErrCameraError, params[0]))
	}
	return withReason("unrecognized camera error code", ErrCameraError)
}

func (receiver *liveReceiver) handleMedia(body []byte) (bool, error) {
	if !receiver.channelReady {
		return false, atStage("LIVE response", withReason(
			"media before confirmation",
			fmt.Errorf("%w: media arrived before LIVE confirmation", ErrProtocol),
		))
	}
	if receiver.audioDisabled && isAudioPacket(body) {
		return false, nil
	}
	audio, isAudio, err := parseAudioFrame(body)
	if err != nil {
		if isAudioPacket(body) {
			receiver.disableAudio(err)
			return false, nil
		}
		return false, atStage("media frame", err)
	}
	if isAudio {
		return false, receiver.handleAudio(audio)
	}
	frame, isVideo, err := parseMediaFrame(body)
	if err != nil {
		return false, atStage("media frame", err)
	}
	if !isVideo {
		return false, nil
	}
	return receiver.handleVideo(frame)
}

func isAudioPacket(body []byte) bool {
	return len(body) > 0 && body[0]>>4 == audioFrameType
}

func (receiver *liveReceiver) handleAudio(audio audioFrame) error {
	if receiver.selectedAudio == nil {
		return nil
	}
	audioPublisher, ok := receiver.publisher.(liveAudioPublisher)
	if !ok {
		return atStage(
			"audio",
			fmt.Errorf("%w: publisher does not support audio", ErrAudioFrame),
		)
	}
	before := receiver.publisher.CurrentPublicationFrames()
	if err := audioPublisher.PushAudio(audio, receiver.selectedAudio); err != nil {
		if errors.Is(err, ErrAudioFrame) {
			receiver.disableAudio(err)
			return nil
		}
		return err
	}
	if before > 0 && receiver.publisher.CurrentPublicationFrames() == 0 {
		receiver.startupDeadline = time.Now().Add(receiver.startupTimeout)
		receiver.lastPublished = time.Time{}
	}
	return nil
}

func (receiver *liveReceiver) handleVideo(frame videoFrame) (bool, error) {
	now := time.Now()
	if !receiver.timestampAt.IsZero() && frame.timestamp == receiver.lastTimestamp {
		if now.Sub(receiver.timestampAt) >= receiver.silenceTimeout {
			return false, atStage("H.264", withReason(
				"video timestamp stopped advancing",
				fmt.Errorf("%w: video timestamp stopped advancing", ErrStreamInterrupted),
			))
		}
		if bytes.Equal(frame.accessUnit, receiver.lastAccessUnit) {
			return false, nil
		}
	} else {
		receiver.timestampAt = now
	}
	receiver.lastTimestamp = frame.timestamp
	receiver.lastAccessUnit = frame.accessUnit
	beforeGeneration := receiver.publisher.Generation()
	before := receiver.publisher.CurrentPublicationFrames()
	beforePublished := receiver.publisher.PublishedFrames()
	info, err := receiver.publisher.Push(frame.accessUnit, frame.timestamp)
	if err != nil {
		if contextError(receiver.ctx) != nil {
			return false, nil
		}
		if done, endErr := sessionEndResult(
			receiver.ctx,
			receiver.publisher,
			receiver.lastPublished,
			receiver.silenceTimeout,
			time.Now(),
		); done {
			return true, endErr
		}
		return false, atStage("H.264", err)
	}

	if beforePublished == 0 && receiver.publisher.PublishedFrames() > 0 {
		// The supervisor logs only failures: this shows a working connection.
		width, height := receiver.publisher.Resolution()
		receiver.log.Info("Netvue camera stream published", "width", width, "height", height)
	}
	now = time.Now()
	if err := receiver.restoreDeltaFrames(info, now); err != nil {
		return false, err
	}
	receiver.lastVideo = now
	receiver.videoBytes += uint64(len(frame.accessUnit))
	current := receiver.publisher.CurrentPublicationFrames()
	generationChanged := receiver.publisher.Generation() != beforeGeneration
	if generationChanged {
		receiver.startupDeadline = time.Time{}
		receiver.lastPublished = time.Time{}
	}
	if current > 0 {
		receiver.startupDeadline = time.Time{}
		if generationChanged || current > before {
			receiver.lastPublished = now
			if receiver.observe != nil && (receiver.lastObserved.IsZero() || now.Sub(receiver.lastObserved) >= time.Second) {
				event := SessionEvent{FrameAt: now}
				event.Width, event.Height = receiver.publisher.Resolution()
				frames := receiver.publisher.PublishedFrames()
				if !receiver.lastObserved.IsZero() {
					elapsed := now.Sub(receiver.lastObserved).Seconds()
					event.FrameRate = float64(frames-receiver.observedFrames) / elapsed
					event.BitrateKbps = float64(receiver.videoBytes-receiver.observedBytes) * 8 / 1000 / elapsed
				}
				receiver.observe(event)
				receiver.lastObserved, receiver.observedFrames = now, frames
				receiver.observedBytes = receiver.videoBytes
			}
		}
		if !receiver.lastPublished.IsZero() &&
			now.Sub(receiver.lastPublished) > receiver.silenceTimeout {
			return false, atStage("H.264", withReason(
				"no published image before timeout",
				fmt.Errorf("%w: no published H.264 image before timeout", ErrStreamInterrupted),
			))
		}
		receiver.startTalkbackIfReady()
	} else {
		receiver.lastPublished = time.Time{}
		if receiver.startupDeadline.IsZero() || before > 0 {
			receiver.startupDeadline = now.Add(receiver.startupTimeout)
		}
		if !now.Before(receiver.startupDeadline) {
			return false, receiver.startupError(
				"no IDR after startup or parameter change",
				"no IDR after startup or parameter change",
			)
		}
	}
	return false, nil
}

// restoreDeltaFrames repeats the same LIVE request when the camera sends
// keyframes only; it then resumes normal video within a second (phase 72).
// Repeated failure ends the session, so the supervisor reconnects.
// No Q5 follows: P=[1] would end an active talkback.
func (receiver *liveReceiver) restoreDeltaFrames(info h264AccessUnitInfo, now time.Time) error {
	if !info.hasVCL {
		return nil
	}
	if !info.hasIDR {
		receiver.keyframesAlone, receiver.reselections = 0, 0
		return nil
	}
	if receiver.keyframesAlone == 0 {
		receiver.aloneSince = now
	}
	receiver.keyframesAlone++
	if receiver.keyframesAlone < keyframeOnlyCount || now.Sub(receiver.aloneSince) < keyframeOnlyDelay {
		return nil
	}
	if receiver.reselections == maxReselections {
		return atStage("H.264", withReason(
			"keyframes only after LIVE re-selection",
			fmt.Errorf("%w: no P frame after LIVE re-selection", ErrStreamInterrupted),
		))
	}
	receiver.log.Warn("Netvue camera sends keyframes only; repeating LIVE request",
		"attempt", receiver.reselections+1)
	if err := sendLiveRequestChannels(receiver.ctx, receiver.writer, receiver.audioRequested, receiver.quality); err != nil {
		if contextError(receiver.ctx) != nil {
			return nil
		}
		return atStage("LIVE request", err)
	}
	receiver.reselections++
	receiver.keyframesAlone = 0
	return nil
}

func (receiver *liveReceiver) startTalkbackIfReady() {
	if receiver.live != nil && !receiver.liveAttached &&
		receiver.selectedAudio != nil && receiver.audioDirection && !receiver.talkDisabled {
		receiver.live.attachIfAbsent(receiver.ctx, receiver.writer, receiver.selectedAudio)
		receiver.liveAttached = true
	}
}

func (receiver *liveReceiver) disableAudio(err error) {
	if !receiver.audioDisabled {
		receiver.log.Warn(
			"Netvue audio disabled; video will continue",
			"diagnostic", SessionDiagnostic(atStage("audio", err)),
		)
	}
	receiver.audioDisabled = true
}
