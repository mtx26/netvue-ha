# Architecture

```text
Home Assistant (configuration et entités)
    | HTTP sur loopback
    v
gestionnaire Go -- session + superviseur par caméra --> LAN Netvue
    | serveur RTSP 127.0.0.1:8554 (H.264, son, backchannel micro)
    v
go2rtc de HA (direct, micro), Frigate (détection, enregistrement, relecture)
```

- `cmd/netvue-bridge/` fournit `test`, `run` et `serve`.
- `internal/manager/` gère les sessions et l'API de découverte, ajout, état, arrêt,
  reprise et suppression.
- `internal/netvue/` isole découverte LAN et unicast, authentification, transport
  vidéo, publication et supervision ; il ne dépend pas de HA.
- `custom_components/netvue_local/` gère les entrées et entités HA ; seul Go
  parle le protocole caméra.
- `deployment/go-stack.yaml` lance le pont et Frigate sur le réseau host du nœud.

## Cycle d'une caméra

HA enregistre la configuration et demande au gestionnaire Go de créer la
session. Chaque caméra possède son propre superviseur et ses opérations de
cycle de vie sont sérialisées. Le superviseur lance successivement découverte,
connexion TCP, authentification et sélection LIVE ; il réessaie les erreurs
récupérables. L'arrêt annule la session et ferme ses connexions. Les délais et
les erreurs considérées fatales sont précisés dans le [guide du pont](./bridge.md).

## Parcours média

Le client Netvue valide les trames et sert le H.264 et l'audio pris en charge
sur le serveur RTSP du pont (`127.0.0.1:8554`), comme une caméra IP standard :
`/<flux>` (1080p, son, backchannel ONVIF Opus pour le micro) et `/<flux>_sd`
(360p, vidéo seule). Le go2rtc de HA et Frigate le
lisent ; personne ne peut y publier. La publication
vidéo attend notamment les paramètres SPS/PPS et une image IDR ; les détails
et limites des horloges sont documentés dans la
[spécification LAN](./netvue-lan-client-spec.md).

Le lecteur interactif est unique : la carte Lovelace `netvue-camera-card`
(`custom_components/netvue_local/frontend/`). Elle ouvre une seule connexion
WebRTC par les commandes `camera/webrtc/*` de l'entité, servies par le **go2rtc
intégré à Home Assistant** depuis le RTSP du pont : vidéo `recvonly`, audio
`sendrecv` (son de la caméra reçu, micro envoyé). L'intégration n'enregistre
aucun fournisseur WebRTC ; elle ajoute seulement les serveurs TURN du pont à
la configuration ICE ([phase 73](../findings/phase73-nouvelle-architecture.md)).

Push-to-talk : appui = `replaceTrack(micro)`, relâchement = `replaceTrack(null)`,
sans renégociation ; la carte coupe localement le son de la caméra pendant
l'appui (une autre carte de la même caméra ouverte ailleurs continue de le
jouer). go2rtc relaie le micro Opus au backchannel RTSP du pont. Le pont ouvre
la parole au premier paquet (`LiveTalkback`, direction `Q5 P=[3]`), convertit
l'Opus en AAC-LC/ADTS avec FFmpeg, la referme après 1 s sans paquet
(`P=[1]`) ; un seul locuteur à la fois, 60 s de parole continue au plus. Aucune
erreur de parole ne coupe la vidéo. La restitution sur le haut-parleur n'est
pas établie sur matériel réel.

L'ancien WebRTC du pont (Pion : vidéo, transcodage, canal de push-to-talk) est
conservé dans [`archive/webrtc-video/`](../archive/webrtc-video/) et
[`archive/webrtc-talk/`](../archive/webrtc-talk/).

## Détection et enregistrement : Frigate

La détection d'objets, l'enregistrement et la relecture sont confiés à
[Frigate](https://docs.frigate.video/), lancé par la stack sur le même nœud
([déploiement](../deployment/go-portainer.md)). Il lit le sous-flux 360p du
pont pour la détection et le flux 1080p pour l'enregistrement, sans session
caméra supplémentaire. Zones, objets suivis, relecture, exports, notifications
et automatisations se règlent dans Frigate et son intégration Home Assistant
(MQTT). L'ancienne détection maison est conservée dans
[`archive/ai/`](../archive/ai/), l'ancien enregistrement (MediaMTX, vidéos
protégées, replay de la carte, navigateur multimédia) dans
[`archive/nvr/`](../archive/nvr/).

## Intégration Home Assistant

L'entrée HA crée un coordinateur qui réconcilie la caméra auprès de l'API Go
et vérifie séparément la disponibilité RTSP. Les entités exposent ces états ;
la signalisation du micro passe par l'API sans traiter le protocole
Netvue en Python. Le déchargement retire les plateformes puis arrête la session
du pont, avec restauration des plateformes si le déchargement échoue.

HA conserve les entrées ; le registre Go est volatil. Après redémarrage du
pont, HA réajoute une entrée absente, mais ne relance pas une session présente
arrêtée ou en échec. La suppression HA retire la session. HA peut lancer une
recherche sur le LAN du pont, sélectionner un candidat ou saisir une IPv4.

Le gestionnaire expose l'état du superviseur et, en cas d'échec définitif, une
catégorie d'erreur non sensible. HA fournit un capteur de session, un bouton
de reprise explicite et un capteur RTSP indépendant : une session supervisée
ne garantit pas un flux, et les causes transitoires ne sont pas exposées.

L'API `127.0.0.1:8765` et le serveur RTSP du pont `127.0.0.1:8554` n'ont pas
d'authentification distincte ; tout processus du même espace réseau peut y
accéder. Le protocole Netvue observé n'est pas chiffré. Détails et limites :
[pont](./bridge.md), [protocole](./netvue-protocol.md),
[déploiement](../deployment/go-portainer.md) et [roadmap](./roadmap.md).
