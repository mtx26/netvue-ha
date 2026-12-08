# Cartes Lovelace et panneau de réglages maison — archive

Retirés après la phase 73 : le lecteur natif de Home Assistant offre la vidéo
WebRTC (go2rtc de HA) et le micro (two-way audio, HA 2026.11), validé en réel
dans le navigateur et sur iPhone ; les réglages caméra et TURN restent dans
**Configurer** (options natives de l'intégration).

Contenu, sous son chemin d'origine :

- `custom_components/netvue_local/frontend/` : cartes `netvue-camera-card`,
  `netvue-camera-wall-card`, `netvue-camera-status-card`, éditeurs, connexion
  WebRTC, push-to-talk et panneau `netvue-settings-panel` ;
- `tests/frontend/` : leurs tests `node --test`.

L'enregistrement de ces fichiers dans HA (chemin statique, module JS, panneau)
et le job CI des tests de la carte restent dans l'historique Git. Ces fichiers
ne sont ni servis ni testés.
