# WebRTC vidéo du pont Go — archive

Code retiré en phase 73 ([rapport](../../findings/phase73-nouvelle-architecture.md)) :
le direct navigateur passe désormais par le go2rtc intégré à Home Assistant.
Le reste du WebRTC du pont est dans [`../webrtc-talk/`](../webrtc-talk/).

Contenu, sous son chemin d'origine :

- `internal/manager/webrtc_rtsp.go` : lecteur RTSP par spectateur ;
- `internal/manager/h264_transcode.go` : adaptation H.264 Baseline 3.1 par
  FFmpeg, partagée par caméra ;
- `internal/manager/aac_opus.go` : audio caméra AAC vers Opus et coupure
  pendant la parole (`audioGate`) ;
- leurs tests.

Le code retiré de fichiers encore actifs (`webrtc.go`, `webrtc_sdp.go`,
`webrtc_http.go`, `camera.py`, `webrtc.py`, carte) reste dans l'historique Git.

Ces fichiers ne sont ni compilés ni testés : le `go.mod` de ce dossier les
sépare du module principal. Pour les restaurer, les remettre à leur chemin
d'origine et reprendre dans l'historique Git les parties retirées des fichiers
actifs.
