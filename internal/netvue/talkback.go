package netvue

import (
	"context"
	"errors"
	"fmt"
	"net"
	"sync"
	"time"
)

var ErrTalkback = errors.New("Netvue talkback failed")

func talkFailure(reason string, err error) error {
	return atStage("talkback", withReason(reason, fmt.Errorf("%w: %s: %w", ErrTalkback, reason, err)))
}

// sessionWriter serializes whole packets, including deadlines and partial writes.
type sessionWriter struct {
	net.Conn
	mu sync.Mutex
}

// parseADTSFrame validates exactly one AAC-LC ADTS frame and returns its
// sample rate and channel count.
func parseADTSFrame(frame []byte) (rate, channels int, err error) {
	if len(frame) < 7 {
		return 0, 0, errors.New("truncated ADTS header")
	}
	rates := [...]int{96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350}
	// MPEG-4 AAC-LC, no CRC, one raw_data_block, explicit mono/stereo.
	index := int((frame[2] >> 2) & 15)
	channels = int(frame[2]&1)<<2 | int(frame[3]>>6)
	if frame[0] != 0xff || frame[1]&0xfe != 0xf0 || frame[1]&1 == 0 ||
		frame[2]>>6 != 1 || index >= len(rates) || channels < 1 || channels > 2 || frame[6]&3 != 0 {
		return 0, 0, errors.New("unsupported ADTS: require MPEG-4 AAC-LC, no CRC, one block, mono or stereo")
	}
	rate = rates[index]
	if rate < 8000 || rate > 48000 {
		return 0, 0, errors.New("unsupported ADTS sample rate")
	}
	length := int(frame[3]&3)<<11 | int(frame[4])<<3 | int(frame[5]>>5)
	if length <= 7 || length != len(frame) {
		return 0, 0, errors.New("invalid or truncated ADTS frame")
	}
	return rate, channels, nil
}

func waitTalk(ctx context.Context, deadline time.Time) error {
	timer := time.NewTimer(time.Until(deadline))
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return ctx.Err()
	}
}
