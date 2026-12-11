# Pont Netvue Go

Référence du programme `netvue-bridge` : commandes, API HTTP et limites
vidéo. Pour l'installer, voir [Installation](./installation.md) ; pour
comprendre son rôle, [Fonctionnement](./fonctionnement.md).

## Compiler et tester

Go 1.26+, depuis la racine :

```sh
go build ./cmd/netvue-bridge
go test ./...
```

Stratégie de tests complète : [Tests et développement](./testing.md). Aucun
test ne doit recevoir l'adresse d'une caméra réelle.

## Commandes

| Commande | Usage |
|---|---|
| `serve` | Production : API HTTP, serveur RTSP `127.0.0.1:8554`, deux sessions par caméra ajoutée par HA |
| `run` | Une caméra supervisée jusqu'à Ctrl+C ou SIGTERM, servie à l'adresse `--rtsp` |
| `test` | Session bornée par `--duration` (obligatoire, positive) |

```text
netvue-bridge serve --source 192.168.10.10 --listen 127.0.0.1:8765
netvue-bridge test --source 192.168.10.10 --camera 192.168.10.20 \
  --rtsp rtsp://127.0.0.1:8560/netvue_test --duration 15s
netvue-bridge run --source 192.168.10.10 --camera 192.168.10.20 \
  --rtsp rtsp://127.0.0.1:8560/netvue_test
```

- `--source` : IPv4 locale du nœud sur le réseau des caméras (interface de
  découverte).
- `test` et `run` contactent une **caméra réelle** : à n'utiliser
  qu'avec autorisation, jamais en parallèle d'un `serve` qui gère la même
  caméra, et sur un autre port que 8554. L'URL `--rtsp` exige un hôte loopback,
  un port explicite et un chemin.
- La durée de `test` inclut découverte, authentification et publication ; le
  démarrage vidéo a une échéance absolue de 5 s.
- `run` réessaie les erreurs récupérables après 2, 4, 8, 16 puis 30 s au plus
  (retour à 2 s après 5 min stables), sans plafond ; refus d'authentification,
  configuration invalide et erreur critique arrêtent le programme.
- Le micro passe par le backchannel RTSP de `serve`.

Variables d'environnement de `serve` : `NETVUE_SUB_STREAM=0` désactive le
sous-flux `_sd` (utilisé par le scénario E2E de la CI) ;
`NETVUE_CAMERAS_FILE` est le fichier où le pont garde ses caméras pour les
relancer à son redémarrage (`/data/cameras.json` dans la stack, volume
`netvue-bridge-data`). Les variables
`NETVUE_CLOUDFLARE_TURN_KEY_ID` et `NETVUE_CLOUDFLARE_TURN_API_TOKEN` existent
mais Home Assistant écrase ces réglages à chaque démarrage : configurer TURN
dans HA.

## API HTTP (`serve`)

Écoute sur `--listen` (`127.0.0.1:8765` dans la stack), JSON, sans
authentification : ne jamais la publier. `{host}` est l'IPv4 de la caméra.

| Méthode et chemin | Rôle |
|---|---|
| `GET /api/v1/status` | `{"version": "…", "revision": 1, "cameras": [...]}` : version du pont, révision de son code et état de toutes les caméras |
| `GET /api/v1/cameras/{host}` | État d'une caméra (404 si absente) |
| `POST /api/v1/cameras` | Ajoute `{host, stream_name, quality}` et démarre ; `quality` vaut `hd` (par défaut) ou `sd` ; idempotent (202 si ajoutée, 200 si déjà présente, 409 si présente avec un autre nom ou une autre qualité) |
| `POST /api/v1/cameras/{host}/start` | Relance une session arrêtée ou en échec |
| `POST /api/v1/cameras/{host}/stop` | Arrête la session sans la retirer |
| `DELETE /api/v1/cameras/{host}` | Arrête et retire la caméra (404 si absente) |
| `POST /api/v1/discovery` | Diffusion UDP sur le réseau de `--source`, 2 s d'écoute ; `{"cameras": [{"host": "…"}]}` ; 409 si une recherche est déjà en cours |
| `GET /api/v1/webrtc/config` | Réglages TURN : `enabled`, `key_id`, `token_configured` (jamais le jeton) |
| `PUT /api/v1/webrtc/config` | Modifie `enabled`, `key_id`, `api_token` (en mémoire seulement) |
| `GET /api/v1/webrtc/ice` | Identifiants TURN temporaires : 200 `{ice_servers, expires_in}`, 204 si TURN désactivé, 503 si Cloudflare ne répond pas |

État d'une caméra :

```json
{
  "host": "192.168.10.20",
  "stream_name": "netvue_192_168_10_20",
  "rtsp_url": "rtsp://127.0.0.1:8554/netvue_192_168_10_20",
  "quality": "hd",
  "state": "supervising",
  "error": "…seulement en échec…",
  "connection_port": 5555,
  "metadata": {"serial_number": "…", "firmware_version": "…",
               "wifi_ssid": "…",
               "capabilities": {"audio": true}},
  "sub_stream": {"state": "connected", "last_frame_at": "…", "error": "…"},
  "health": {"state": "connected", "last_frame_at": "…",
             "frame_rate": 12.5, "bitrate_kbps": 900,
             "width": 1920, "height": 1080,
             "reconnection_count": 0, "downtime_seconds": 0,
             "last_error": "…"}
}
```

`state` vaut `supervising`, `stopping`, `stopped` ou `failed` ;
`health.state` vaut `connected`, `degraded`, `reconnecting`, `unavailable` ou
`recovered` ; `sub_stream.state` vaut `connecting`, `connected` ou
`unavailable`. `sub_stream` est absent si le sous-flux est désactivé ou si
la caméra est en `sd`. Les champs `metadata`, `health`, `sub_stream`,
`connection_port`, `error` et `last_error` sont facultatifs. Erreurs : 400 requête invalide, 404 inconnue,
409 conflit, 503 gestionnaire arrêté ou requête abandonnée par le client
pendant une autre opération sur la caméra, avec `{"error": "…"}`.

Un nom de flux est unique et ne peut pas finir par `_sd`.

`version` est fixée à la compilation (le commit pour l'image publiée, `dev`
sinon) et journalisée au démarrage. `revision` (entier, `revision` dans
`internal/manager/http.go`) augmente de un à chaque version du code du pont
(fichiers Go hors tests sous `cmd/` et `internal/`), d'elle-même avec le hook
`pre-commit` (voir [Tests](testing.md#démarrer)) ; Netvue Local demande la
révision avec laquelle il a été écrit (`BRIDGE_REVISION`, égale) et signale un
pont plus ancien par la réparation **Pont Netvue à mettre à jour**. La CI
vérifie les deux règles (voir [Tests](testing.md#ce-que-vérifie-la-ci)).

`netvue-bridge healthcheck` interroge `GET /api/v1/status` (3 s au plus) :
c'est le contrôle de santé de l'image, qui fait remplacer par Swarm un pont
dont l'API ne répond plus. Si le serveur RTSP s'arrête de lui-même (sa
bibliothèque l'arrête à la première erreur d'acceptation de connexion),
`serve` se termine en erreur. La stack relance le pont sans limite de
tentatives.

## Serveur RTSP

`127.0.0.1:8554`, TCP, comme une caméra IP :

- `/<stream_name>` : H.264 1080p (360p en qualité `sd`), son, et backchannel
  ONVIF Opus offert aux lecteurs qui le demandent (seulement si la caméra a
  du son) ;
- `/<stream_name>_sd` : H.264 360p, vidéo seule ; en qualité `sd`, le même
  flux que `/<stream_name>` (une seule session caméra) ;
- 404 pour un chemin inconnu ; aucune publication acceptée.

Au démarrage, le pont attend jusqu'à 30 s que le port 8554 se libère.

## Diagnostics et journaux

Les erreurs distinguent protocole, trame média, traitement H.264, connexion et
publication, avec une étape et une raison prédéfinies. Chaque nouvel essai
récupérable est précédé d'un avertissement indiquant le délai. Les erreurs de
protocole ou de trame restent fatales : ne pas les réessayer indéfiniment sans
preuve qu'elles sont passagères. Les journaux ne contiennent ni données
brutes, ni clé caméra, ni erreur système reçue ; ils contiennent l'IPv4 des
caméras.

Une erreur signalée par la caméra (`A=11`) en réponse à la demande LIVE
arrête aussitôt la session, sans attendre l'échéance de démarrage, avec le
diagnostic `Camera reported an error [LIVE response]` suivi du code nommé
(par exemple `camera session limit reached (SESSIONS_LIMIT_EXCESS)`) ; elle
reste réessayée comme une coupure. Une `A=11` reçue pendant un LIVE établi
est ignorée.

Les messages d'une session portent `camera` (IPv4) et `stream` (chemin RTSP,
`/<stream_name>` ou `/<stream_name>_sd`). Chaque connexion journalise sa
première image publiée (`Netvue camera stream published`, avec la
résolution) : une reprise après des essais en échec y est visible.

## Limites vidéo

- Démarrage après SPS, PPS et IDR. Le SPS est vérifié avant et après
  recadrage, avec calculs bornés. En cas de changement de paramètres, la
  publication reste ouverte et la vidéo attend l'IDR suivant avec les
  nouveaux SPS/PPS ; l'audio continue. Plusieurs SPS/PPS contradictoires dans
  une même unité d'accès sont rejetés. Validé synthétiquement avec FFmpeg et
  lors d'un changement réel 640×360 → 1920×1080 (alors via MediaMTX).
- Annex B, SPS et limites de résolution sont vérifiés ; les images ne sont pas
  décodées en production. B-frames et fragments répartis sur plusieurs
  paquets restent non vérifiés.
- L'horloge RTP accepte le wrap naturel 32 bits. Timestamp dupliqué, retour
  arrière ou saut de plus de 10 s : incrément de 1 ms (90 ticks), sans
  inférer la cadence. Cela garantit l'ordre de sortie, pas la continuité
  temporelle réelle. Un DTS non monotone signalé par FFmpeg lors du changement
  de résolution réel reste d'origine inconnue.
- La stabilité prolongée et la compatibilité d'autres modèles ne sont pas
  établies par les tests synthétiques.

## Voir aussi

- [Fonctionnement](./fonctionnement.md)
- [Connexions et reconnexions](./netvue-connections-and-reconnection.md)
- [Protocole LAN Netvue](./netvue-protocol.md)
- [Tests et développement](./testing.md)
