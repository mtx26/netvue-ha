# Délais de connexion et reconnexion Netvue

Référence concise des règles utilisées par le pont Go. Ce sont des limites
d'implémentation, sauf indication contraire.

Références : [protocole](./netvue-protocol.md),
[spécification LAN](./netvue-lan-client-spec.md),
[pont](./bridge.md).

## Connexion caméra

| Étape | Délai | Règle |
|---|---:|---|
| Découverte UDP | 2 s | `Q=8,V=2,P=[]`, port 36868 ; cible ou broadcast. |
| TCP caméra | 2 s | Connexion à l'adresse et au port annoncés. |
| Écriture des commandes | 2 s | LOGIN, LIVE, direction audio et talkback. |
| LOGIN | 4 s | Au plus 8 paquets ; exigence `A=1,V=1/2,C=0`. |
| Preflight RTSP local | 2 s | Vérification de l'écoute avant découverte. |
| RTSP gortsplib | 3 s | Lecture et écriture TCP locales. |

Après LOGIN, la caméra reçoit `Q=3,V=2` avec vidéo `[1,0]`, puis audio
`[2,0]` si sa découverte l'annonce. L'intervalle LIVE est limité à maintenant
plus un an.

- En cas de refus A/V, une nouvelle demande vidéo seule est tentée une fois.
- Aucun média n'est accepté avant `A=3,V=1/2,C=0`.
- Après sélection audio, la direction est `P=[1]` pour la réception.
- Talkback : `P=[3]`, puis retour à `P=[1]`.
- Une écriture réussie de `P=[3]` ne prouve ni l'acceptation matérielle ni
  l'émission sonore.

## Watchdog vidéo

| Situation | Délai | Effet |
|---|---:|---|
| Première image publiable | 15 s | Fermeture : démarrage vidéo impossible. |
| Après la première image | 30 s | Fermeture : flux vidéo interrompu. |
| Changement SPS/PPS | 15 s | Attente de la prochaine IDR. |
| Images-clés seules (3 IDR sans image P, sur 2 s ou plus) | ~2,5 s | Renvoi du même `Q3` ; après 2 renvois sans image P, fermeture : flux vidéo interrompu. |

La détection porte sur la réception et la publication vidéo, pas sur l'audio.
Après une congestion, la caméra ne transmet plus que des images-clés
(~1 par 1,2 s) jusqu'au `Q3` suivant ; ce mode satisfait le délai de 30 s,
d'où la re-sélection ([phase 72](../findings/phase72-fluidite-congestion.md)).
Le statut d'une caméra expose la cadence publiée (`health.frame_rate`).
En mode `serve`, chaque caméra a deux sessions (flux principal et sous-flux
`_sd`, vidéo seule) ; chacune a ses propres délais et sa propre reconnexion.
Une erreur définitive du sous-flux n'arrête pas la caméra : il est retenté
chaque minute.
Un paquet vidéo exactement répété avec le même PTS n'est pas republié ; un PTS
invariant pendant 30 s interrompt la session. Une collision ponctuelle ou un
retour de PTS reste accepté. L'APK tolère 30 s d'inactivité de lecture en LAN,
mais cela ne démontre pas son watchdog vidéo.

## Reconnexion

La supervision découvre la caméra puis conserve en mémoire les informations
d'une authentification réussie. Après une coupure, elle tente d'abord TCP et
LOGIN directement ; en cas d'erreur réseau ou de refus du login, elle
redécouvre avant de réessayer. Une découverte fraîche suivie d'un refus de
login reste fatale. La clé n'est ni persistée ni journalisée.

```text
2 s -> 4 s -> 8 s -> 16 s -> 30 s -> 30 s...
```

- Maximum : 30 s, avec une variation aléatoire entre 75 % et 100 % du délai.
- Après au moins 5 min de fonctionnement stable : retour à 2 s.
- Erreurs récupérables : discovery, réseau, EOF, interruption, timeout,
  première vidéo absente et réponse RTSP 503.
- Erreurs fatales : login rejeté, protocole/trame invalide, URL invalide,
  erreur vidéo fatale et RTSP 403.
- Pas de plafond global de tentatives.
- Annulation explicite : fermeture immédiate des sockets.

Pendant les reprises récupérables, l'état HA reste `supervising`.

### Santé par caméra

L'API expose séparément `health` : `connected` après publication vidéo,
`degraded` après 10 s sans image publiée, `reconnecting` pendant les essais,
`unavailable` après trois échecs consécutifs ou une erreur fatale, et
`recovered` pendant 35 s après la reprise. La dégradation ne ferme pas la
session. La carte HA affiche la reconnexion lorsque le diagnostic est connu.

La dernière image publiée est échantillonnée au plus une fois par seconde.
Le compteur compte les sessions récupérables échouées, pas les connexions
réussies. La durée d'indisponibilité est celle de la coupure en cours ou de
la dernière coupure, estimée depuis la dernière image observée. Les compteurs sont
réinitialisés au redémarrage manuel de la supervision. La dernière erreur est
un diagnostic assaini.

## Audio

- Audio demandé uniquement si annoncé dans la découverte.
- AAC/ADTS : publié en RTP ; caméra réelle surtout 8 kHz mono.
- PCM : publié en L16 16 bits ; l'ordre des octets n'est pas établi pour tous
  les firmwares.
- Un format invalide désactive l'audio sans fermer la vidéo.
- Aucun watchdog séparé ne surveille le silence audio.

## Talkback Netvue

| Élément | Valeur |
|---|---:|
| Fichier AAC-LC/ADTS | 30 s max |
| Taille du fichier | 2 MiB max |
| Session autonome | 2 min max |
| Délai initial autonome | 0 à 10 s |
| Écriture/timeout caméra | 2 s |
| Ouverture WebRTC | 5 s |
| Fermeture WebRTC | 5 s |
| Keepalive WebRTC | 2 s |
| Durée continue WebRTC | 1 min |
| Cadence | 1024 échantillons par trame |

Les trames sont cadencées selon la fréquence annoncée, sans rattraper les
écritures lentes par rafale. Le stream talkback est lié à la session active ;
il ne survit pas à une reconnexion.

## Direct et push-to-talk

La vidéo, le son et le micro du direct passent par une seule connexion WebRTC
servie par le go2rtc intégré à Home Assistant ; ses délais sont ceux de HA et
de go2rtc. go2rtc relaie le micro au backchannel RTSP du pont.

| Élément (backchannel du pont) | Valeur |
|---|---:|
| Ouverture de la parole | premier paquet micro |
| Fermeture après silence | 1 s sans paquet |
| Parole continue maximale | 60 s |
| Locuteurs simultanés par caméra | 1 |

Après la borne de 60 s ou une erreur, le locuteur reste muet jusqu'à une pause
de 1 s. Aucune erreur de parole ne coupe la vidéo.

La carte réessaie sa connexion avec un nouvel identifiant : 1, 2, 4, 8, 16 puis
30 s, avec une variation aléatoire. Les essais continuent au maximum de 30 s
tant que la carte est active ; les erreurs classées fatales (`not_found`,
`unknown_command`, `unauthorized`) exigent une reprise manuelle. Les erreurs
WebRTC de HA sont réessayées : go2rtc peut encore démarrer.

Un échec d’envoi de candidat ICE ferme la négociation courante et suit cette
même classification de reprise. Le watchdog vidéo de la carte utilise
`totalVideoFrames - droppedVideoFrames` lorsque le navigateur expose ces
compteurs ; sinon il retombe sur `currentTime`, qui peut aussi avancer pendant
que seul l’audio progresse.

## TURN et HTTP

| Élément | Valeur |
|---|---:|
| TTL TURN Cloudflare | 1 h |
| Renouvellement anticipé | 15 min |
| Délai d'attente après échec TURN | 1 min |
| Validité minimum au démarrage | 10 min |
| Timeout API TURN | 3 s |
| Timeout HTTP HA courant | 5 s |
| Timeout ouverture WebRTC HA | 20 s |
| Attente de réponse SDP dans la carte | 25 s |
| Timeout découverte HA | 30 s |
| Timeout sonde RTSP HA | 4 s |
| Timeout événements HA | 35 s |
| Mise à jour coordinateur HA | 30 s |
| Rafraîchissement TURN HA | 60 s |

Sans au moins 10 min de validité TURN, aucune nouvelle paire ne reçoit ces
credentials.

## Arrêt

L'annulation ferme les sockets Netvue et le serveur RTSP, arrête la parole en
cours, annule les conversions FFmpeg et attend les workers. L'arrêt global possède
une deadline de 20 s.
