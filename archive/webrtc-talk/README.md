# Push-to-talk WebRTC du pont Go — archive

Code retiré quand le pont est devenu une caméra IP standard : il sert ses flux
lui-même en RTSP et reçoit le micro par le backchannel RTSP ONVIF (Opus) que
go2rtc alimente depuis le navigateur. Le pont n'a plus de pile WebRTC (Pion).

Contenu, sous son chemin d'origine :

- `internal/manager/webrtc.go`, `webrtc_http.go`, `webrtc_sdp.go` : pair
  WebRTC micro seul, signalisation par l'API de contrôle
  (`/api/v1/cameras/{host}/webrtc/...`) et validation de l'offre SDP ;
- `internal/manager/webrtc_talk.go` : contrôleur de la parole piloté par le
  canal de données `netvue-ptt` ;
- `internal/manager/talkback_test.go` : test de `Manager.OpenTalkback`,
  retiré avec cette méthode ;
- leurs tests, dont `FuzzWebRTCSDP` (déplacé de `fuzz_concurrency_test.go`)
  et le scénario de bout en bout `tests/e2e/webrtc_test.go`.

Restent actifs : `cloudflare_turn.go` et `GET /api/v1/webrtc/ice` (TURN de
go2rtc), et la conversion Opus → AAC (`opus_aac.go`), utilisée par le
backchannel.

Ces fichiers ne sont ni compilés ni testés : le `go.mod` de ce dossier les
sépare du module principal. Pour les restaurer, les remettre à leur chemin
d'origine et reprendre dans l'historique Git les parties retirées des fichiers
actifs (`manager.go`, `http.go`).
