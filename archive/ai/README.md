# Détection IA maison — archive

Retirée en phase 73 ([rapport](../../findings/phase73-nouvelle-architecture.md)) :
la détection d'objets passe par [Frigate](https://docs.frigate.video/), lancé
par la stack ([déploiement](../../deployment/go-portainer.md)).

Contenu, sous son chemin d'origine :

- `ai-service/` : service Python YOLOv8n ONNX (port 8766), son image et ses tests ;
- `internal/manager/ai_metadata.go`, `recording_overlay.go` : métadonnées IA
  du pont et export annoté, avec leurs tests ;
- `custom_components/netvue_local/` : zones, automatisations et conditions de
  zones de l'intégration ;
- `custom_components/netvue_local/frontend/detection-zone-editor.js` : éditeur
  de zones de la carte.

Le code retiré de fichiers encore actifs (options, capteurs, vues HTTP,
surimpression de la carte, job CI de publication de l'image) reste dans
l'historique Git. Ces fichiers ne sont ni compilés ni testés : le `go.mod` de
ce dossier les sépare du module Go principal.
