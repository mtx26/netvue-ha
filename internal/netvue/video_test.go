package netvue

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"testing"
	"time"

	"github.com/bluenviron/mediacommon/v2/pkg/codecs/h264"
	"github.com/mtx26/netvue-ha/internal/netvue/netvuetest"
)

func TestPublisherRejectsConflictingParameterSetsWithoutChangingState(t *testing.T) {
	oldSPS := []byte{0x67, 0x42, 0, 0x1e, 0xf4, 0x21, 0x32}
	oldPPS := []byte{0x68, 0xc0}
	publisher := &videoPublisher{
		sps:     append([]byte(nil), oldSPS...),
		pps:     append([]byte(nil), oldPPS...),
		started: true,
	}
	accessUnit := []byte{
		0, 0, 0, 1, 0x67, 0x42, 0, 0x1e, 0xf4, 0x10, 0x4c, 0x80,
		0, 0, 0, 1, 0x68, 0xd0,
		0, 0, 0, 1, 0x68, 0xe0,
	}
	_, err := publisher.Push(accessUnit, 1)
	if !errors.Is(err, ErrProtocol) {
		t.Fatalf("Push() error = %v, want ErrProtocol", err)
	}
	if !bytes.Equal(publisher.sps, oldSPS) || !bytes.Equal(publisher.pps, oldPPS) {
		t.Fatalf("rejected access unit changed stored parameters: SPS=%x PPS=%x", publisher.sps, publisher.pps)
	}
	if !publisher.started {
		t.Fatal("rejected access unit changed publication state")
	}
}

func TestPublisherTracksRepeatedParameterAndResolutionChanges(t *testing.T) {
	tests := []struct {
		width, height int
		sps, pps      []byte
	}{
		{64, 64, []byte{0x67, 0x42, 0, 0x1e, 0xf4, 0x21, 0x32}, []byte{0x68, 0xc0}},
		{128, 64, []byte{0x67, 0x42, 0, 0x1e, 0xf4, 0x10, 0x4c, 0x80}, []byte{0x68, 0xd0}},
		{64, 128, []byte{0x67, 0x42, 0, 0x1e, 0xf4, 0x20, 0x8c, 0x80}, []byte{0x68, 0xe0}},
	}
	publisher := &videoPublisher{}
	for index, test := range tests {
		accessUnit := append([]byte{0, 0, 0, 1}, test.sps...)
		accessUnit = append(accessUnit, 0, 0, 0, 1)
		accessUnit = append(accessUnit, test.pps...)
		if _, err := publisher.Push(accessUnit, uint32(index*33)); err != nil {
			t.Fatalf("Push() with %dx%d SPS/PPS: %v", test.width, test.height, err)
		}
		width, height := publisher.Resolution()
		if width != test.width || height != test.height || !bytes.Equal(publisher.pps, test.pps) {
			t.Fatalf("stored parameters = %dx%d / %x, want %dx%d / %x",
				width, height, publisher.pps, test.width, test.height, test.pps)
		}
	}
}

func TestTimestampClockRecoversCollisionsAndResets(t *testing.T) {
	var clock timestampClock
	for _, step := range []struct {
		value uint32
		want  uint32
	}{
		{value: 1_000, want: 0},
		{value: 1_033, want: 2_970},
		{value: 1_033, want: 3_060},
		{value: 1_033, want: 3_150},
		{value: 0, want: 3_240},
		{value: 17, want: 4_770},
		{value: 10_017, want: 904_770},
		{value: 20_018, want: 904_860},
		{value: 20_019, want: 904_950},
	} {
		if got := clock.update(step.value); got != step.want {
			t.Fatalf("update(%d) = %d RTP ticks, want %d", step.value, got, step.want)
		}
	}
}

func TestTimestampClockPreservesNaturalWrapInRTPDomain(t *testing.T) {
	var clock timestampClock
	base := uint32(0xfffffff0)
	first := base + clock.update(0xffffff00)
	second := base + clock.update(0)
	if delta := second - first; delta != 256*90 {
		t.Fatalf("RTP timestamp delta across source wrap = %d, want %d", delta, 256*90)
	}
}

func TestValidateLocalRTSPURL(t *testing.T) {
	for _, value := range []string{
		"rtsp://127.0.0.1:8554/netvue",
		"rtsp://[::1]:8554/netvue",
	} {
		if err := validateLocalRTSPURL(value); err != nil {
			t.Errorf("rejected %q: %v", value, err)
		}
	}
	for _, value := range []string{
		"rtsp://192.168.1.5:8554/netvue",
		"rtsp://127.0.0.1/netvue",
		"rtsp://user:pass@127.0.0.1:8554/netvue",
		"rtsp://127.0.0.1:8554/",
		"rtsp://127.0.0.1:8554/netvue?token=fake",
	} {
		if err := validateLocalRTSPURL(value); err == nil {
			t.Errorf("accepted unsafe URL %q", value)
		}
	}
}

func TestPrependParametersUsesCurrentSetsAndPreservesAccessUnit(t *testing.T) {
	currentSPS := []byte{byte(h264.NALUTypeSPS), 2}
	currentPPS := []byte{byte(h264.NALUTypePPS), 2}
	staleSPS := []byte{byte(h264.NALUTypeSPS), 1}
	stalePPS := []byte{byte(h264.NALUTypePPS), 1}
	idr := []byte{byte(h264.NALUTypeIDR), 3}

	for _, test := range []struct {
		name       string
		accessUnit h264.AnnexB
		want       h264.AnnexB
	}{
		{
			name:       "prepend current sets without losing existing NAL units",
			accessUnit: h264.AnnexB{staleSPS, stalePPS, idr},
			want:       h264.AnnexB{currentSPS, currentPPS, staleSPS, stalePPS, idr},
		},
		{
			name:       "do not duplicate current sets",
			accessUnit: h264.AnnexB{currentSPS, currentPPS, idr},
			want:       h264.AnnexB{currentSPS, currentPPS, idr},
		},
	} {
		t.Run(test.name, func(t *testing.T) {
			got := prependParameters(test.accessUnit, currentSPS, currentPPS)
			if len(got) != len(test.want) {
				t.Fatalf("got %d NAL units, want %d: %x", len(got), len(test.want), got)
			}
			for index := range test.want {
				if !bytes.Equal(got[index], test.want[index]) {
					t.Fatalf("NAL unit %d = %x, want %x", index, got[index], test.want[index])
				}
			}
		})
	}
}

func TestPrependParametersOrdersIDRWithOnlyOneParameterSet(t *testing.T) {
	currentSPS := []byte{byte(h264.NALUTypeSPS), 2}
	currentPPS := []byte{byte(h264.NALUTypePPS), 2}
	idr := []byte{byte(h264.NALUTypeIDR), 3}

	for _, test := range []struct {
		name       string
		accessUnit h264.AnnexB
	}{
		{
			name:       "SPS only",
			accessUnit: h264.AnnexB{currentSPS, idr},
		},
		{
			name:       "PPS only",
			accessUnit: h264.AnnexB{currentPPS, idr},
		},
	} {
		t.Run(test.name, func(t *testing.T) {
			got := prependParameters(test.accessUnit, currentSPS, currentPPS)
			want := h264.AnnexB{currentSPS, currentPPS, idr}
			if len(got) != len(want) {
				t.Fatalf("emitted %d NAL units, want %d: %x", len(got), len(want), got)
			}
			for index := range want {
				if !bytes.Equal(got[index], want[index]) {
					t.Fatalf("emitted NAL %d = %x, want %x; full order: %x",
						index, got[index], want[index], got)
				}
			}
		})
	}
}

func TestPublisherRejectsMalformedAnnexB(t *testing.T) {
	publisher := newVideoPublisher(RTSPOutput{})
	defer publisher.Close()
	for _, test := range []struct {
		accessUnit []byte
		want       string
	}{
		{[]byte{1, 2, 3}, "Invalid H.264 data [H.264]: missing Annex B initial delimiter"},
		{[]byte{0, 0, 1}, "Invalid H.264 data [H.264]: Annex B access unit contains no NAL units"},
	} {
		_, err := publisher.Push(test.accessUnit, 1)
		if err == nil {
			t.Fatal("malformed Annex B accepted")
		}
		err = atStage("H.264", err)
		if !errors.Is(err, ErrProtocol) || SessionDiagnostic(err) != test.want {
			t.Fatalf("diagnostic = %q, error = %v, want %q", SessionDiagnostic(err), err, test.want)
		}
	}
}

func TestPublisherRequiresPartitionAForPartitionBC(t *testing.T) {
	tests := []struct {
		name      string
		naluTypes []h264.NALUType
		wantClock bool
	}{
		{name: "partition A", naluTypes: []h264.NALUType{h264.NALUTypeDataPartitionA}, wantClock: true},
		{name: "complete partitions", naluTypes: []h264.NALUType{
			h264.NALUTypeDataPartitionA,
			h264.NALUTypeDataPartitionB,
			h264.NALUTypeDataPartitionC,
		}, wantClock: true},
		{name: "orphan B", naluTypes: []h264.NALUType{h264.NALUTypeDataPartitionB}},
		{name: "orphan C", naluTypes: []h264.NALUType{h264.NALUTypeDataPartitionC}},
		{name: "orphan BC with non-partitioned slice", naluTypes: []h264.NALUType{
			h264.NALUTypeNonIDR,
			h264.NALUTypeDataPartitionB,
			h264.NALUTypeDataPartitionC,
		}},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			publisher := newVideoPublisher(RTSPOutput{})
			defer publisher.Close()

			var accessUnit []byte
			for _, naluType := range test.naluTypes {
				accessUnit = append(accessUnit, 0, 0, 0, 1, byte(naluType), 0x80)
			}
			if _, err := publisher.Push(accessUnit, 100); err != nil {
				t.Fatalf("Push() failed: %v", err)
			}
			if publisher.clock.hasPrevious != test.wantClock {
				t.Fatalf("clock advanced = %t, want %t", publisher.clock.hasPrevious, test.wantClock)
			}
		})
	}
}

func TestValidateH264SPSBounds(t *testing.T) {
	valid4K := h264.SPS{
		ChromaFormatIdc:           1,
		PicWidthInMbsMinus1:       239,
		PicHeightInMapUnitsMinus1: 67,
		FrameMbsOnlyFlag:          false,
		FrameCropping:             &h264.SPS_FrameCropping{BottomOffset: 4},
	}
	oversizedCoded := valid4K
	oversizedCoded.PicWidthInMbsMinus1 = 255
	oversizedCoded.FrameCropping = &h264.SPS_FrameCropping{RightOffset: 128, BottomOffset: 4}
	overflowing := valid4K
	overflowing.PicWidthInMbsMinus1 = ^uint32(0)
	invalidCrop := valid4K
	invalidCrop.FrameCropping = &h264.SPS_FrameCropping{BottomOffset: ^uint32(0)}

	tests := []struct {
		name    string
		sps     h264.SPS
		wantErr bool
	}{
		{name: "cropped 4K boundary", sps: valid4K},
		{
			name: "display width exceeds limit",
			sps: h264.SPS{
				PicWidthInMbsMinus1:       240,
				PicHeightInMapUnitsMinus1: 131,
				FrameMbsOnlyFlag:          true,
			},
			wantErr: true,
		},
		{
			name: "display height exceeds limit",
			sps: h264.SPS{
				PicWidthInMbsMinus1:       9,
				PicHeightInMapUnitsMinus1: 135,
				FrameMbsOnlyFlag:          true,
			},
			wantErr: true,
		},
		{name: "coded dimensions exceed limit", sps: oversizedCoded, wantErr: true},
		{name: "maximum uint32 width is rejected", sps: overflowing, wantErr: true},
		{name: "crop removes entire frame", sps: invalidCrop, wantErr: true},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			err := validateH264SPS(test.sps)
			if test.wantErr {
				if !errors.Is(err, ErrProtocol) {
					t.Fatalf("validateH264SPS() error = %v, want ErrProtocol", err)
				}
				return
			}
			if err != nil {
				t.Fatalf("validateH264SPS() error = %v, want nil", err)
			}
		})
	}
}

// The receiver detects keyframe-only video from what Push found in each frame.
func TestReceiverCountsKeyframesFoundByThePublisher(t *testing.T) {
	server, _ := startTestRTSPServer(t)
	publisher := newVideoPublisher(RTSPOutput{Server: server, Path: "/keyframes"})
	t.Cleanup(publisher.Close)
	receiver := liveReceiver{
		ctx: context.Background(), publisher: publisher, log: slog.Default(),
		startupTimeout: time.Minute, silenceTimeout: time.Minute,
	}
	for i, step := range []struct {
		accessUnit []byte
		alone      int
	}{{testIDR[:17], 0}, {testIDR, 1}, {testIDR, 2}, {testPFrame, 0}, {testIDR, 1}} {
		if _, err := receiver.handleVideo(videoFrame{timestamp: uint32(i * 40), accessUnit: step.accessUnit}); err != nil {
			t.Fatal(err)
		}
		if receiver.keyframesAlone != step.alone {
			t.Fatalf("frame %d: consecutive keyframes = %d, want %d", i, receiver.keyframesAlone, step.alone)
		}
	}
}

// benchmarkPublisher publishes to an RTSP server without readers.
func benchmarkPublisher(b *testing.B) *videoPublisher {
	server, err := ListenRTSP("127.0.0.1:0")
	if err != nil {
		b.Fatal(err)
	}
	b.Cleanup(server.Close)
	publisher := newVideoPublisher(RTSPOutput{Server: server, Path: "/bench", Log: slog.New(slog.DiscardHandler)})
	b.Cleanup(publisher.Close)
	return publisher
}

// BenchmarkLiveVideoFrame measures the receiver path of one video frame, in
// GOPs of one 60 kB IDR and 24 P frames of 15 kB.
func BenchmarkLiveVideoFrame(b *testing.B) {
	slice := func(header byte, size int) []byte {
		return append([]byte{0, 0, 0, 1, header}, bytes.Repeat([]byte{0xaa}, size)...)
	}
	frames := [][]byte{append(append([]byte(nil), testIDR[:17]...), slice(0x65, 60_000)...)}
	for range 24 {
		frames = append(frames, slice(0x41, 15_000))
	}
	receiver := liveReceiver{
		ctx: context.Background(), publisher: benchmarkPublisher(b), log: slog.New(slog.DiscardHandler),
		startupTimeout: time.Minute, silenceTimeout: time.Minute,
	}
	for i := 0; b.Loop(); i++ {
		frame := videoFrame{timestamp: uint32(i * 40), accessUnit: frames[i%len(frames)]}
		if _, err := receiver.handleVideo(frame); err != nil {
			b.Fatal(err)
		}
	}
	if receiver.publisher.PublishedFrames() == 0 {
		b.Fatal("nothing published")
	}
}

// BenchmarkPushAudio measures the path of one AAC frame of the camera.
func BenchmarkPushAudio(b *testing.B) {
	publisher := benchmarkPublisher(b)
	parameters := &audioParameters{sampleRate: 8000, sampleSize: 16, channels: 1}
	frames := netvuetest.SilentADTS(8000, 1, 8)
	if err := publisher.PushAudio(audioFrame{payload: frames[0]}, parameters); err != nil {
		b.Fatal(err)
	}
	if _, err := publisher.Push(testIDR, 0); err != nil || publisher.audioMedia == nil {
		b.Fatalf("publication with audio: %v", err)
	}
	for i := 0; b.Loop(); i++ {
		frame := audioFrame{timestamp: uint32(i * 128), payload: frames[i%len(frames)]}
		if err := publisher.PushAudio(frame, parameters); err != nil {
			b.Fatal(err)
		}
	}
	if publisher.Generation() != 1 {
		b.Fatalf("publication restarted: generation %d", publisher.Generation())
	}
}
