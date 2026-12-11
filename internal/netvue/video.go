package netvue

import (
	"bytes"
	"crypto/rand"
	"encoding/binary"
	"errors"
	"fmt"
	"net"
	"net/url"
	"strconv"
	"time"

	"github.com/bluenviron/gortsplib/v5"
	"github.com/bluenviron/gortsplib/v5/pkg/description"
	"github.com/bluenviron/gortsplib/v5/pkg/format"
	"github.com/bluenviron/gortsplib/v5/pkg/format/rtph264"
	"github.com/bluenviron/gortsplib/v5/pkg/format/rtplpcm"
	"github.com/bluenviron/gortsplib/v5/pkg/format/rtpmpeg4audio"
	"github.com/bluenviron/mediacommon/v2/pkg/codecs/h264"
)

const (
	maxAccessUnitSize = maxBody - 1 - mediaHeaderSize
	maxH264Pixels     = 3840 * 2160
	maxH264Width      = 3840
	maxH264Height     = 2160
	// One extra macroblock permits the coded padding used at the 4K boundary.
	maxCodedH264Width  = maxH264Width + 16
	maxCodedH264Height = maxH264Height + 16
	maxCodedH264Pixels = maxCodedH264Width * maxCodedH264Height
	maxTimestampGap    = 10_000
	// Covers several AAC frames (128 ms each at 8 kHz) after the first IDR.
	firstAudioWait = time.Second
)

var (
	ErrVideoStartup  = errors.New("H.264 startup failed")
	ErrVideoNotReady = errors.New("H.264 stream is not ready")
	ErrVideoFatal    = errors.New("fatal video publisher error")
)

type timestampClock struct {
	hasPrevious bool
	previous    uint32
	elapsedRTP  uint32
	elapsedMS   int64
}

func (clock *timestampClock) update(value uint32) uint32 {
	deltaMS := uint32(0)
	if clock.hasPrevious {
		delta := value - clock.previous
		if delta == 0 || delta > 0x80000000 || delta > maxTimestampGap {
			// Advance by the smallest source-time unit instead of guessing a frame rate.
			delta = 1
		}
		deltaMS = delta
	}
	clock.previous = value
	clock.hasPrevious = true
	clock.elapsedMS += int64(deltaMS)
	clock.elapsedRTP += deltaMS * 90
	return clock.elapsedRTP
}

type videoPublisher struct {
	output              RTSPOutput
	stream              *gortsplib.ServerStream
	media               *description.Media
	encoder             *rtph264.Encoder
	audioMedia          *description.Media
	audioTrack          *audioTrack
	audioAACEncoder     *rtpmpeg4audio.Encoder
	audioLPCMEncoder    *rtplpcm.Encoder
	rtpBase             uint32
	videoRTPStart       uint32
	videoElapsedMSStart int64
	nextAudioSample     int64
	hasAudioTimestamp   bool
	sps                 []byte
	pps                 []byte
	clock               timestampClock
	audioDeadline       time.Time
	started             bool
	waitingIDR          bool
	published           uint64
	generationPublished uint64
	generation          uint64
}

type h264AccessUnitInfo struct {
	hasIDR            bool
	hasVCL            bool
	hasPartitionA     bool
	hasPartitionBC    bool
	parametersChanged bool
	sps               []byte
	pps               []byte
}

func newVideoPublisher(output RTSPOutput) *videoPublisher {
	return &videoPublisher{output: output}
}

func inspectH264AccessUnit(
	accessUnit h264.AnnexB,
	currentSPS, currentPPS []byte,
) (h264AccessUnitInfo, error) {
	info := h264AccessUnitInfo{sps: currentSPS, pps: currentPPS}
	var accessUnitSPS, accessUnitPPS []byte
	for _, nalu := range accessUnit {
		if len(nalu) == 0 || nalu[0]&0x80 != 0 {
			return h264AccessUnitInfo{}, withReason(
				"invalid NAL unit",
				fmt.Errorf("%w: invalid H.264 NAL unit", ErrProtocol),
			)
		}
		switch h264.NALUType(nalu[0] & 0x1f) {
		case h264.NALUTypeNonIDR:
			info.hasVCL = true
		case h264.NALUTypeDataPartitionA:
			info.hasVCL = true
			info.hasPartitionA = true
		case h264.NALUTypeDataPartitionB, h264.NALUTypeDataPartitionC:
			info.hasPartitionBC = true
		case h264.NALUTypeIDR:
			info.hasVCL = true
			info.hasIDR = true
		case h264.NALUTypeSPS:
			if accessUnitSPS != nil && !bytes.Equal(accessUnitSPS, nalu) {
				return h264AccessUnitInfo{}, withReason(
					"conflicting SPS in one access unit",
					fmt.Errorf("%w: multiple SPS values in one access unit", ErrProtocol),
				)
			}
			accessUnitSPS = nalu
			var parsed h264.SPS
			if err := parsed.Unmarshal(nalu); err != nil {
				return h264AccessUnitInfo{}, withReason(
					"invalid SPS",
					fmt.Errorf("%w: parse H.264 SPS: %w", ErrProtocol, err),
				)
			}
			if err := validateH264SPS(parsed); err != nil {
				return h264AccessUnitInfo{}, err
			}
			if !bytes.Equal(info.sps, nalu) {
				info.parametersChanged = currentSPS != nil
				info.sps = nalu
			}
		case h264.NALUTypePPS:
			if accessUnitPPS != nil && !bytes.Equal(accessUnitPPS, nalu) {
				return h264AccessUnitInfo{}, withReason(
					"conflicting PPS in one access unit",
					fmt.Errorf("%w: multiple PPS values in one access unit", ErrProtocol),
				)
			}
			accessUnitPPS = nalu
			if len(nalu) < 2 {
				return h264AccessUnitInfo{}, withReason(
					"truncated PPS",
					fmt.Errorf("%w: truncated H.264 PPS", ErrProtocol),
				)
			}
			if !bytes.Equal(info.pps, nalu) {
				info.parametersChanged = info.parametersChanged || currentPPS != nil
				info.pps = nalu
			}
		}
	}
	return info, nil
}

// Push publishes an access unit and returns what inspecting it found.
func (publisher *videoPublisher) Push(accessUnit []byte, timestamp uint32) (h264AccessUnitInfo, error) {
	if len(accessUnit) == 0 || len(accessUnit) > maxAccessUnitSize {
		return h264AccessUnitInfo{}, withReason("access unit size out of range", fmt.Errorf("%w: access unit size out of range", ErrProtocol))
	}
	var annexB h264.AnnexB
	if err := annexB.Unmarshal(accessUnit); err != nil {
		reason := "invalid Annex B access unit"
		switch {
		case errors.Is(err, h264.ErrAnnexBNoInitialDelimiter):
			reason = "missing Annex B initial delimiter"
		case errors.Is(err, h264.ErrAnnexBNoNALUs):
			reason = "Annex B access unit contains no NAL units"
		}
		return h264AccessUnitInfo{}, withReason(reason, fmt.Errorf("%w: parse Annex B access unit: %w", ErrProtocol, err))
	}

	info, err := inspectH264AccessUnit(annexB, publisher.sps, publisher.pps)
	if err != nil {
		return info, err
	}
	if info.hasPartitionBC && !info.hasPartitionA {
		// Incomplete data partitions cannot be published or update stream parameters.
		return info, nil
	}
	if !bytes.Equal(publisher.sps, info.sps) {
		publisher.sps = append(publisher.sps[:0], info.sps...)
	}
	if !bytes.Equal(publisher.pps, info.pps) {
		publisher.pps = append(publisher.pps[:0], info.pps...)
	}
	if info.parametersChanged && publisher.started {
		// Resume at an IDR so decoders can consume the new parameter sets.
		publisher.output.logger().Info("Netvue RTSP H.264 parameters changed", "action", "waiting for IDR")
		publisher.waitingIDR = true
	}
	if !info.hasVCL {
		return info, nil
	}
	elapsedRTP := publisher.clock.update(timestamp)
	if !publisher.started {
		if !info.hasIDR {
			return info, nil
		}
		// A first description without the selected audio would be replaced,
		// dropping go2rtc and Frigate, as soon as the audio arrives.
		if publisher.audioTrack == nil && time.Now().Before(publisher.audioDeadline) {
			return info, nil
		}
		if len(publisher.sps) == 0 || len(publisher.pps) == 0 {
			return info, withReason("IDR arrived before SPS/PPS", fmt.Errorf("%w: IDR arrived before SPS/PPS", ErrVideoNotReady))
		}
		if err := publisher.start(); err != nil {
			return info, atStage("RTSP publication", err)
		}
		publisher.videoRTPStart = publisher.rtpBase + elapsedRTP
		publisher.videoElapsedMSStart = publisher.clock.elapsedMS
		publisher.hasAudioTimestamp = false
	}
	if publisher.waitingIDR && !info.hasIDR {
		return info, nil
	}
	if info.hasIDR {
		annexB = prependParameters(annexB, publisher.sps, publisher.pps)
		if publisher.waitingIDR {
			// Readers that connect later describe the new parameter sets.
			publisher.media.Formats[0].(*format.H264).SafeSetParams(
				append([]byte(nil), publisher.sps...), append([]byte(nil), publisher.pps...),
			)
			publisher.stream.ReloadDesc()
		}
		publisher.waitingIDR = false
	}

	packets, err := publisher.encoder.Encode(annexB)
	if err != nil {
		return info, fmt.Errorf("packetize H.264 access unit: %w", err)
	}
	rtpTimestamp := publisher.rtpBase + elapsedRTP
	for _, packet := range packets {
		packet.Timestamp = rtpTimestamp
		if err := publisher.stream.WritePacketRTP(publisher.media, packet); err != nil {
			return info, atStage("RTSP publication", fmt.Errorf("write RTSP RTP packet: %w", err))
		}
	}
	publisher.published++
	publisher.generationPublished++
	return info, nil
}

// ExpectAudio delays the publication, up to firstAudioWait, until the first
// audio frame gives its format.
func (publisher *videoPublisher) ExpectAudio() {
	publisher.audioDeadline = time.Now().Add(firstAudioWait)
}

func (publisher *videoPublisher) PushAudio(frame audioFrame, parameters *audioParameters) error {
	candidate, aac, err := newAudioTrack(frame, parameters)
	if err != nil {
		return atStage("audio", err)
	}
	if !publisher.audioTrack.matches(&candidate) {
		if err := candidate.setFormat(); err != nil {
			return atStage("audio", err)
		}
		publisher.audioTrack = &candidate
		if publisher.started {
			publisher.output.logger().Info("Netvue RTSP publication restarting", "reason", "audio format changed")
			publisher.stop()
		}
		return nil
	}
	if !publisher.started {
		return nil
	}

	packets, err := publisher.audioTrack.encode(frame, aac, publisher.audioAACEncoder, publisher.audioLPCMEncoder)
	if err != nil {
		return atStage("audio", err)
	}
	publisher.timestampAudioPackets(frame.timestamp, packets)
	for _, packet := range packets {
		if err := publisher.stream.WritePacketRTP(publisher.audioMedia, packet.packet); err != nil {
			return atStage("audio", fmt.Errorf("write RTSP RTP packet: %w", err))
		}
	}
	return nil
}

func (publisher *videoPublisher) timestampAudioPackets(timestamp uint32, packets []timedAudioPacket) {
	if len(packets) == 0 {
		return
	}
	last := packets[len(packets)-1]
	frameBase := publisher.audioRTPTimestamp(timestamp, last.sampleOffset+last.sampleCount)
	for _, packet := range packets {
		packet.packet.Timestamp = frameBase + packet.sampleOffset
	}
}

func (publisher *videoPublisher) audioRTPTimestamp(timestamp uint32, durationSamples uint32) uint32 {
	audioBase := int64(publisher.videoRTPStart) * int64(publisher.audioTrack.sampleRate) / 90_000
	elapsedMS := publisher.clock.elapsedMS - publisher.videoElapsedMSStart
	if publisher.clock.hasPrevious {
		// Audio and video share the source millisecond clock. Use the nearest
		// video sample as an epoch anchor, not a signed delta from session start:
		// the latter breaks after 2^31 ms in a long-lived publication.
		elapsedMS += int64(int32(timestamp - publisher.clock.previous))
	}
	elapsedSamples := elapsedMS * int64(publisher.audioTrack.sampleRate) / 1000
	if publisher.hasAudioTimestamp && elapsedSamples < publisher.nextAudioSample {
		// Avoid overlap with the whole previous payload, including multi-AU
		// AAC and fragmented RTP packets, without comparing wrapped RTP values.
		elapsedSamples = publisher.nextAudioSample
	}
	publisher.nextAudioSample = elapsedSamples + int64(durationSamples)
	publisher.hasAudioTimestamp = true
	return uint32(audioBase + elapsedSamples)
}

func validateH264SPS(sps h264.SPS) error {
	// SPS dimensions are macroblock counts; use uint64 before cropping to avoid overflow.
	widthInMbs := uint64(sps.PicWidthInMbsMinus1) + 1
	heightInMapUnits := uint64(sps.PicHeightInMapUnitsMinus1) + 1
	frameHeightFactor := uint64(1)
	if !sps.FrameMbsOnlyFlag {
		frameHeightFactor = 2
	}
	codedWidth := widthInMbs * 16
	codedHeight := heightInMapUnits * 16 * frameHeightFactor
	if codedWidth > maxCodedH264Width || codedHeight > maxCodedH264Height ||
		codedWidth*codedHeight > maxCodedH264Pixels {
		return withReason("coded dimensions exceed configured limit", fmt.Errorf("%w: coded H.264 dimensions exceed configured limit", ErrProtocol))
	}

	chromaArrayType := sps.ChromaFormatIdc
	if sps.SeparateColourPlaneFlag {
		chromaArrayType = 0
	}
	cropUnitX, cropUnitY := uint64(1), frameHeightFactor
	switch chromaArrayType {
	case 0:
	case 1:
		cropUnitX, cropUnitY = 2, 2*frameHeightFactor
	case 2:
		cropUnitX, cropUnitY = 2, frameHeightFactor
	case 3:
		cropUnitX, cropUnitY = 1, frameHeightFactor
	default:
		return withReason("unsupported chroma format", fmt.Errorf("%w: unsupported H.264 chroma format", ErrProtocol))
	}
	if sps.FrameCropping != nil {
		cropWidth := (uint64(sps.FrameCropping.LeftOffset) +
			uint64(sps.FrameCropping.RightOffset)) * cropUnitX
		cropHeight := (uint64(sps.FrameCropping.TopOffset) +
			uint64(sps.FrameCropping.BottomOffset)) * cropUnitY
		if cropWidth >= codedWidth || cropHeight >= codedHeight {
			return withReason("invalid frame cropping", fmt.Errorf("%w: invalid H.264 frame cropping", ErrProtocol))
		}
		codedWidth -= cropWidth
		codedHeight -= cropHeight
	}
	if codedWidth > maxH264Width || codedHeight > maxH264Height ||
		codedWidth*codedHeight > maxH264Pixels {
		return withReason("displayed dimensions exceed configured limit", fmt.Errorf("%w: displayed H.264 dimensions exceed configured limit", ErrProtocol))
	}
	return nil
}

func (publisher *videoPublisher) start() error {
	h264Format := &format.H264{
		PayloadTyp:        96,
		SPS:               append([]byte(nil), publisher.sps...),
		PPS:               append([]byte(nil), publisher.pps...),
		PacketizationMode: 1,
	}
	encoder, err := h264Format.CreateEncoder()
	if err != nil {
		return fmt.Errorf("%w: create H.264 RTP encoder: %w", ErrVideoFatal, err)
	}
	media := &description.Media{
		Type:    description.MediaTypeVideo,
		Formats: []format.Format{h264Format},
	}
	medias := []*description.Media{media}
	var audioAACEncoder *rtpmpeg4audio.Encoder
	var audioLPCMEncoder *rtplpcm.Encoder
	var audioMedia *description.Media
	if publisher.audioTrack != nil {
		audioMedia = &description.Media{
			Type:    description.MediaTypeAudio,
			Formats: []format.Format{publisher.audioTrack.format},
		}
		switch audioFormat := publisher.audioTrack.format.(type) {
		case *format.MPEG4Audio:
			audioAACEncoder, err = audioFormat.CreateEncoder()
		case *format.LPCM:
			audioLPCMEncoder, err = audioFormat.CreateEncoder()
		default:
			return fmt.Errorf("%w: unsupported RTSP audio format", ErrAudioFrame)
		}
		if err != nil {
			return fmt.Errorf("%w: create RTSP audio encoder: %w", ErrAudioFrame, err)
		}
		medias = append(medias, audioMedia)
	}
	if publisher.output.Backchannel != nil && audioMedia != nil {
		// ONVIF backchannel, offered only to readers that require it, and only
		// with camera audio: talkback needs the selected audio channel. go2rtc
		// imposes its codec on the browser: Opus keeps the microphone in Opus.
		medias = append(medias, &description.Media{
			Type:          description.MediaTypeAudio,
			IsBackChannel: true,
			Formats:       []format.Format{&format.Opus{PayloadTyp: 111, ChannelCount: 2}},
		})
	}
	var initialTimestamp [4]byte
	if _, err := rand.Read(initialTimestamp[:]); err != nil {
		return fmt.Errorf("%w: generate RTP timestamp base: %w", ErrVideoFatal, err)
	}
	stream, err := publisher.output.Server.publish(publisher.output, &description.Session{Medias: medias})
	if err != nil {
		return err
	}
	publisher.stream = stream
	publisher.media = media
	publisher.encoder = encoder
	publisher.audioMedia = audioMedia
	publisher.audioAACEncoder = audioAACEncoder
	publisher.audioLPCMEncoder = audioLPCMEncoder
	publisher.rtpBase = binary.BigEndian.Uint32(initialTimestamp[:])
	publisher.generation++
	publisher.started = true
	publisher.generationPublished = 0
	return nil
}

func (publisher *videoPublisher) stop() {
	if publisher.stream != nil {
		publisher.output.Server.unpublish(publisher.output, publisher.stream)
	}
	publisher.stream = nil
	publisher.media = nil
	publisher.encoder = nil
	publisher.audioMedia = nil
	publisher.audioAACEncoder = nil
	publisher.audioLPCMEncoder = nil
	publisher.started = false
	publisher.waitingIDR = false
	publisher.generationPublished = 0
}

func (publisher *videoPublisher) Close() {
	publisher.stop()
}

func (publisher *videoPublisher) PublishedFrames() uint64 {
	return publisher.published
}

func (publisher *videoPublisher) CurrentPublicationFrames() uint64 {
	return publisher.generationPublished
}

func (publisher *videoPublisher) Generation() uint64 {
	return publisher.generation
}

// Resolution returns the size declared by the current SPS, or zeros.
func (publisher *videoPublisher) Resolution() (width, height int) {
	var sps h264.SPS
	if sps.Unmarshal(publisher.sps) != nil {
		return 0, 0
	}
	return sps.Width(), sps.Height()
}

func validateLocalRTSPURL(value string) error {
	parsed, err := url.Parse(value)
	if err != nil {
		return fmt.Errorf("invalid RTSP output URL: %w", err)
	}
	host := net.ParseIP(parsed.Hostname())
	if parsed.Scheme != "rtsp" || host == nil || !host.IsLoopback() ||
		parsed.User != nil || parsed.Port() == "" || parsed.Path == "" ||
		parsed.Path == "/" || parsed.RawQuery != "" || parsed.Fragment != "" {
		return errors.New("RTSP output must be a loopback URL with an explicit port and path")
	}
	port, err := strconv.Atoi(parsed.Port())
	if err != nil || port < 1 || port > 65535 {
		return errors.New("RTSP output port is invalid")
	}
	return nil
}

func prependParameters(accessUnit h264.AnnexB, sps, pps []byte) h264.AnnexB {
	hasSPS, hasPPS := false, false
	for _, nalu := range accessUnit {
		hasSPS = hasSPS || bytes.Equal(nalu, sps)
		hasPPS = hasPPS || bytes.Equal(nalu, pps)
	}
	if hasSPS && !hasPPS {
		for index, nalu := range accessUnit {
			if bytes.Equal(nalu, sps) {
				out := make(h264.AnnexB, 0, len(accessUnit)+1)
				out = append(out, accessUnit[:index+1]...)
				out = append(out, pps)
				return append(out, accessUnit[index+1:]...)
			}
		}
	}
	out := make(h264.AnnexB, 0, len(accessUnit)+2)
	if !hasSPS {
		out = append(out, sps)
	}
	if !hasPPS {
		out = append(out, pps)
	}
	return append(out, accessUnit...)
}
