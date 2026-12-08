package manager

import (
	"errors"
	"strings"

	"github.com/pion/sdp/v3"
)

var errWebRTCCodecMismatch = errors.New("SDP must send an Opus microphone and request no video")

// validateTalkOffer accepts only push-to-talk offers: the browser sends an Opus
// microphone and asks for no video. Video and camera audio reach the browser
// through Home Assistant's go2rtc, never through this bridge.
func validateTalkOffer(text string) error {
	var session sdp.SessionDescription
	if err := session.UnmarshalString(text); err != nil {
		return err
	}
	microphone := false
	for _, m := range session.MediaDescriptions {
		if m.MediaName.Port.Value == 0 {
			continue
		}
		direction := effectiveWebRTCDirection(&session, m)
		switch m.MediaName.Media {
		case "video":
			if direction == "sendrecv" || direction == "recvonly" {
				return errWebRTCCodecMismatch
			}
		case "audio":
			if direction != "sendrecv" && direction != "sendonly" {
				continue
			}
			for _, payload := range m.MediaName.Formats {
				if mediaHasRTPMap(m, payload, "opus/48000/2") {
					microphone = true
				}
			}
		}
	}
	if !microphone {
		return errWebRTCCodecMismatch
	}
	return nil
}

func effectiveWebRTCDirection(session *sdp.SessionDescription, media *sdp.MediaDescription) string {
	if direction := webRTCDirection(media.Attributes); direction != "" {
		return direction
	}
	if direction := webRTCDirection(session.Attributes); direction != "" {
		return direction
	}
	return "sendrecv"
}

func webRTCDirection(attributes []sdp.Attribute) string {
	for _, attribute := range attributes {
		switch attribute.Key {
		case "sendrecv", "sendonly", "recvonly", "inactive":
			return attribute.Key
		}
	}
	return ""
}

func mediaHasRTPMap(m *sdp.MediaDescription, payload, codec string) bool {
	for _, a := range m.Attributes {
		if a.Key == "rtpmap" {
			fields := strings.Fields(a.Value)
			if len(fields) == 2 && fields[0] == payload && strings.EqualFold(fields[1], codec) {
				return true
			}
		}
	}
	return false
}
