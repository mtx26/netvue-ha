# Fonctionnement

Cette page explique comment la chaîne fonctionne, de la caméra au navigateur,
pour comprendre un comportement ou contribuer. Les détails du protocole sont
dans les [références protocole](./README.md#référence-protocole).

## Vue d'ensemble

```text
Caméras Netvue (LAN, protocole Netvue UDP/TCP)
        │  découverte, login, LIVE ; micro en AAC
        ▼
Pont Go `netvue-bridge serve`  ── une session + un superviseur par flux
        │  API  127.0.0.1:8765 (HTTP, pilotée par HA)
        │  RTSP 127.0.0.1:8554 /<flux> (1080p, son, backchannel micro)
        │                      /<flux>_sd (360p, vidéo seule)
        ├──────────────► go2rtc intégré à Home Assistant → navigateur (WebRTC)
        └──────────────► Frigate → détection, enregistrement, relecture
```

| Composant | Dossier | Rôle |
|---|---|---|
| Pont Go | `cmd/netvue-bridge/`, `internal/` | Seul à parler le protocole Netvue ; sert chaque caméra comme une caméra IP RTSP |
| Intégration HA | `custom_components/netvue_local/` | Configuration, entités, pilotage de l'API du pont |
| Stack | `deployment/go-stack.yaml` | Lance le pont et Frigate sur le réseau host du nœud |
| Frigate | image officielle | Détection, enregistrement, relecture |

`internal/netvue/` contient le protocole, la vidéo, l'audio et la supervision
(sans dépendance à HA) ; `internal/manager/` gère les sessions multi-caméra,
l'API HTTP, le serveur RTSP, TURN et le micro.

## Cycle de vie d'une caméra

1. L'utilisateur ajoute la caméra dans HA (sous-entrée de **Netvue Bridge**).
2. Le coordinateur HA, qui interroge le pont toutes les 30 s
   (`GET /api/v1/status`), constate qu'elle manque et l'ajoute
   (`POST /api/v1/cameras`).
3. Le pont démarre **deux sessions** : le flux principal en 1080p fixe (son,
   micro) et le sous-flux 360p fixe `_sd` (vidéo seule, pour la détection
   Frigate). Leurs encodeurs sont indépendants ; l'arrêt du sous-flux n'affecte
   pas le flux principal, et le pont le retente chaque minute après une erreur
   définitive.
4. Chaque session enchaîne découverte UDP, connexion TCP, login avec la clé
   annoncée par la caméra, puis demande LIVE.
5. Le pont publie la vidéo dès qu'il a les paramètres SPS/PPS et une image
   IDR, puis sert le flux en RTSP. Personne ne peut publier sur ce serveur.
6. HA sonde le flux RTSP (`DESCRIBE`, H.264 attendu) pour ses capteurs.

**HA est la source de vérité.** Le pont garde la liste de ses caméras (adresse
et nom de flux, sans secret) dans `NETVUE_CAMERAS_FILE` : après un redémarrage,
il les relance tout seul, et Frigate retrouve ses flux même si HA n'est pas
encore démarré. HA réajoute ensuite les caméras manquantes et renvoie la
configuration TURN ; une session présente sur le pont mais absente de HA est
arrêtée. HA ne relance jamais seul une session arrêtée : c'est le rôle du
bouton **Redémarrer la session**.

## Supervision et reconnexions

- Erreurs récupérables (réseau, découverte, fin de flux, délai dépassé…) :
  nouvel essai après 2, 4, 8, 16 puis 30 s au plus, sans limite de nombre ;
  retour à 2 s après 5 min stables. La session reste `supervising`.
- Erreurs fatales (login refusé, protocole ou trame invalide, erreur vidéo
  fatale) : la session passe en `failed`, puis le pont la relance toutes les
  minutes, car la cause peut disparaître (limite de sessions, application
  Netvue ouverte). **Redémarrer la session** relance sans attendre.
- Le sous-flux `_sd` suit la même règle, indépendamment du flux principal ;
  son état est dans `sub_stream` et dans le capteur **Détection Frigate
  indisponible**.
- Chien de garde vidéo : 15 s pour la première image, 30 s sans image ensuite.
  Si la caméra n'envoie plus que des images-clés après une congestion, le pont
  renouvelle la demande LIVE pour retrouver la cadence normale.

Valeurs exactes : [Connexions et reconnexions](./netvue-connections-and-reconnection.md).

## Vidéo, son et micro

- **Vidéo** : H.264 tel que reçu, sans transcodage. **Son** : AAC (surtout
  8 kHz mono sur les caméras testées) ou PCM, publié dans le flux principal.
- **Direct** : le go2rtc de HA lit le RTSP du pont et sert le navigateur en
  WebRTC ; il convertit le son en Opus. L'entité caméra ajoute seulement les
  serveurs TURN du pont à la configuration ICE.
- **Micro** : le navigateur envoie l'Opus à go2rtc, qui le relaie au
  **backchannel RTSP ONVIF** du flux principal. Le pont ouvre la parole après
  200 ms de voix, convertit l'Opus en AAC-LC/ADTS avec FFmpeg et l'envoie sur
  la session caméra déjà ouverte (jamais une seconde session) ; il referme
  après 1 s de silence ou 60 s de parole continue. Un seul locuteur par
  caméra. La caméra est en demi-duplex.
- **Frigate** lit `_sd` pour la détection et le flux principal pour
  l'enregistrement.

Le pont n'écrit ni vidéo ni clé sur disque.

## Sécurité

- L'API (`8765`) et le RTSP (`8554`) écoutent sur `127.0.0.1`, sans
  authentification : tout processus du réseau host du nœud peut les appeler.
  Ne jamais les publier.
- Le protocole Netvue observé n'est pas chiffré : la clé locale envoyée au
  login peut être vue sur le LAN. Utiliser un réseau de confiance.
- Le jeton TURN reste côté serveur (entrée HA, mémoire du pont) ; le
  navigateur ne reçoit que des identifiants temporaires.
- Le conteneur du pont tourne sans privilège (`cap_drop: ALL`), en lecture
  seule, avec un utilisateur non root.

## Ce qui est validé

| Élément | État |
|---|---|
| Protocole, vidéo, son, sous-flux, reconnexions | Tests synthétiques (simulateur) et essais courts sur caméras réelles |
| Pont = caméra RTSP | En production depuis le 08/12/2026 (deux caméras) |
| Micro par le lecteur natif HA | Validé en réel le 09/12/2026 (navigateur, iPhone, LAN) |
| Accès distant par TURN | Validé en réel le 09/12/2026 (4G, vidéo et micro) |
| Frigate | Déployé ; détection et enregistrement réels à observer |
| Configuration HA native (0.6.0) | Testée hors ligne ; essai sur l'installation réelle à faire |

Suivi à jour : [roadmap](./roadmap.md). Rapport de la refonte :
[phase 73](../findings/phase73-nouvelle-architecture.md). Diagrammes :
[uml/](../uml/README.md).

## Voir aussi

- [Pont Go : commandes et API](./bridge.md)
- [Protocole LAN Netvue](./netvue-protocol.md)
- [Spécification du client LAN](./netvue-lan-client-spec.md)
- [Connexions et reconnexions](./netvue-connections-and-reconnection.md)
