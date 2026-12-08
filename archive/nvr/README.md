# Enregistrement maison — archive

Retiré en phase 73 ([rapport](../../findings/phase73-nouvelle-architecture.md)) :
l'enregistrement, la relecture, les exports et les captures passent par
[Frigate](https://docs.frigate.video/), qui lit directement le serveur RTSP du
pont ([déploiement](../../deployment/go-portainer.md)).

Contenu, sous son chemin d'origine :

- `deployment/mediamtx.yml` : MediaMTX, qui enregistrait en fMP4 ;
- `internal/manager/recording*.go`, `protected_recording_test.go` : pilotage de
  MediaMTX, modes manuel et continu, conservation, limite de stockage,
  vidéos protégées et export multi-segments, avec leurs tests ;
- `custom_components/netvue_local/media_source.py`, `switch.py` : navigateur
  multimédia HA et interrupteur d'enregistrement continu ;
- `custom_components/netvue_local/frontend/recording-timeline.js`,
  `netvue-protected-card.js` : frise du replay et carte des vidéos protégées ;
- `docs/protected-recordings.md` et les tests correspondants (Go, HA, carte,
  e2e, script HA synthétique avec MediaMTX).

Le code retiré de fichiers encore actifs (routes HTTP du pont, vues et entités
HA, replay de la carte, services `mediamtx`, `recordings-init` et
`protected-recordings-init` de la stack, étapes MediaMTX de la CI) reste dans
l'historique Git. Ces fichiers ne sont ni compilés ni testés : le `go.mod` de
ce dossier les sépare du module Go principal.

Les enregistrements déjà écrits restent dans les volumes Docker `recordings`
et `recordings-protected` de l'ancienne stack tant qu'on ne les supprime pas.
