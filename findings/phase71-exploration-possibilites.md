# Phase 71 — Exploration : protocoles et outils standards

Date : 2026-12-04. Périmètre : APK Netvue 5.27.0, deux caméras réelles
(`192.168.129.1` et `.2`, firmware `4203411735`), documentation actuelle des
outils tiers. Aucune modification de code de production, de réglage caméra ni
de firmware.

Niveaux de preuve : **APK** (code décompilé), **Réel** (essai de cette phase
sur les caméras), **Go** (choix de l'implémentation actuelle), **Hypothèse**.

## 1. Résumé

1. **Réel** : le second entier de `[1,0]` est la qualité `ENvMediaQuality`
   (0 AUTO, 1 HD, 2 BALANCE, 3 SD). Le niveau 1 donne **1920×1080** (~2 Mbit/s) ;
   2 et 3 donnent 640×360 (~0,3 Mbit/s). AUTO (utilisé par Go) démarre en 360p
   puis monte seul en 1080p après ~10 s, et redescend en cas de congestion.
   **Anomalie de production (§ 6 bis)** : après une congestion, la caméra
   n'envoie plus que des images-clés (~0,8 i/s), sans jamais revenir. Sur 48 h,
   81 % (caméra 1) et 60 % (caméra 2) des enregistrements sont sous 3 i/s.
   Un simple `Q3` rétablit immédiatement 12,5 i/s ; le superviseur Go ne le
   détecte pas.
2. **Réel** : deux encodeurs indépendants. Une session HD ne change pas le flux
   360p de la production, et cinq sessions simultanées par caméra (dont deux en
   HD) ont été acceptées sans coupure. Cela permet un vrai couple flux
   principal / sous-flux.
3. **Réel** : en cours de session, un nouveau `Q3` change de qualité en environ
   0,2 s, avec un second ACK `A=3`.
4. **Réel** : la caméra n'expose que TCP/5555 et UDP/36868. Il n'y a ni RTSP, ni
   ONVIF, ni HTTP, ni WS-Discovery, ni SSDP, ni mDNS. Le pont Go reste
   indispensable.
5. **APK + Réel** : pas d'événements, de snapshot, de PTZ ni de lecture SD par
   le LAN. Les événements passent par le cloud (AWS IoT et push) ; `Q2`, `Q6` et
   le canal IMAGE sont ignorés ; `REPLAY` est refusé faute de carte SD.
6. **APK** : le champ `ability` de la découverte déclare `canVideoSelect`,
   `canTalk` sans `canTwoWay` (parole en alternat), H.264 sans HEVC et pas de
   PTZ.
7. **Doc tierce** : go2rtc 1.10 sait exporter WebRTC/TURN, MSE, HLS, snapshot,
   HomeKit et ONVIF, avec backchannel `exec`. HA 2026.11 apporte l'audio
   bidirectionnel natif en préversion. Frigate 0.18 et Advanced Camera Card
   couvrent le NVR et l'interface.
8. **Recommandation** : d'abord un chien de garde « images P absentes →
   re-sélection `Q3` ». Ensuite, garder le pont Go limité à Netvue → RTSP (HD
   et SD) et au talkback, remplacer progressivement le WebRTC/TURN maison par
   go2rtc, et évaluer Frigate en parallèle avant toute suppression.
9. **Gain immédiat** : 1080p pour le live et l'enregistrement, 360p pour l'IA,
   sans session ni code protocolaire nouveaux. Le coût est surtout CPU (le
   transcodage WebRTC en 1080p) et disque.
10. **Risques** : CPU déjà chargé (load ~5 sur un Ryzen 3 5400U), TURN
    Cloudflare dynamique et talkback hors Frigate dans les outils standards.

## 2. Méthode et garde-fous

- APK : téléchargement APKPure, `com.netviewtech` 5.27.0 (SHA-256
  `ebeecf31…c3607`). Ce n'est pas le même build que l'archive de référence
  `9907dbd6…` (152 Mo, versionCode 121868) : même version publique, autre
  empaquetage. Décompilé avec JADX 1.5.1 dans le scratchpad, hors dépôt.
- Caméra : scan TCP complet à 150 paquets/s maximum ; sondes UDP ciblées,
  revérifiées port par port avec 1 s d'intervalle (limitation ICMP) ; sondes
  multicast WS-Discovery, SSDP et mDNS.
- Sessions : [`tools/phase71_probe.py`](../tools/phase71_probe.py). La sonde
  refuse toute commande hors `Q2/Q3/Q5[1]/Q6`, masque la clé, le SSID, les
  tokens et les plugins Wi-Fi, et ne conserve aucun média (seulement tailles,
  PTS et SPS). Chaque session dure 20 s au plus.
- Production : [`tools/phase71_prodwatch.py`](../tools/phase71_prodwatch.py)
  lit l'API loopback MediaMTX pendant chaque essai. **0 blocage
  (« stall ») et 0 chemin tombé** sur l'ensemble des essais.
- Aucune commande `Q7` (réglage), `Q12` (Wi-Fi), `Q13`, `Q14` ni mise à jour de
  firmware n'a été envoyée.
- Enquête de fluidité :
  - métadonnées seulement (résolution, nombre d'images, durée, taille) des
    enregistrements MediaMTX existants, lues avec ffprobe en lecture seule ;
  - observation passive de 6 s de la connexion de production
    ([`tools/phase71_flowheaders.py`](../tools/phase71_flowheaders.py)) :
    réassemblage TCP en mémoire, décodage des seuls en-têtes Netvue et média,
    sans fichier ni contenu ; le login datant de 23 h, aucun secret n'était en
    transit ;
  - contre-pression volontaire sur des sessions de test uniquement (sous-commande
    `adapt` de la sonde, au plus 45 s par session).

## 3. Découvertes APK

| Sujet | Constat APK | Portée |
|---|---|---|
| Table des commandes | `1` login, `2` ListChannelInfo, `3` SelectChannel, `4` UpdateReplayTime, `5` AudioDirection, `6` ListPluginInfo, `7` SetPluginInfo, `8` découverte, `9` WiFiConfigSucceed, `10` UpdateDownloadStatus, `11` SendErrorToClient, `12` WifiConfig, `13` CloseChannel, `14` FaceDetect (rectangle x,y,l,h), `15` HeartBeat | Classes `packet/camera/cmd/req` |
| Qualité | `ENvMediaQuality` : AUTO 0, HD 1, BALANCE 2, SD 3. `getMediaTypeAndLevel` met **le même niveau** pour l'audio et la vidéo. L'interface propose HD, SD et AUTO, et le changement de qualité renvoie `Q3` (`selectChannel` → `selectLiveChannel`). | `NvCameraRequestMaker`, `NvCameraServiceCenter` |
| Tâches et médias | Tâches canal : LIVE 1, REPLAY 2, DOWNLOAD 3. Types média : VIDEO 1, AUDIO 2, IMAGE 3. | `ENvMediaChannel*` |
| Paramètres vidéo de l'ACK | `[bitrate, framerate, largeur, hauteur, ppx, ppy, dx, dy, playTime, codec]` | `NvCameraChannelParamVideo` |
| Erreurs caméra | `UNKNOWN 0`, `TOKEN_INVALID 1`, `PLAYBACK_FILE_NOT_FOUND 2`, `CODEC_ERROR 3`, `SESSIONS_LIMIT_EXCESS 4` (via `A/Q=11`) | `ENvCameraCMDError` |
| Plugins (`Q6` lecture, `Q7` écriture) | AUDIO 1, FLIP 2, LIGHT 3, SDCARD 4, WIFI 5 (contient SSID et **mot de passe**), TH 6, PTZ 7 (`[up, degré, left, degré]`), LULLABY 8, WIFILIST 9, SYNCTIME 10, TIMEZONE 11, LOCK 12, VOLUME 13, DYNAMIC_EXPOSURE 14 | `ENvCameraPluginType` |
| Séquence de l'app | Un seul paquet : `Q7 audioOn` + `Q3` + `Q6 [[],[]]` (+ `Q6 LIGHT` en live). Le heartbeat reçu est seulement journalisé, sans réponse. | `doSelectChannelAndReadPlugins` |
| `ability` (`P[6]` de la découverte) | Bitmasks `CN`, `CN2` et `VI` décodés par `NvCameraAbility` (voir § 4) | — |
| Événements, réglages, snapshot | MQTT **AWS IoT** (thèmes serveur→client et appareil→client, `control`/`shadow`/`reboot`…) et API REST cloud (`GetDeviceAlarmEvents`…). Aucun canal d'événement LAN trouvé. | `NvIoTMQTTClient`, `ENvIoTAction` |
| RTSP / ONVIF / HTTP local | Aucun pour les caméras Netvue. Les chaînes `rtsp` relèvent du SDK AddX/A4x (autres appareils, URL fournies par le cloud) et des lecteurs génériques. | `com/ai/addx…` |
| Transports alternatifs | CameraII, relais TCP, Agora RTSA (`supportRTSA`), WebRTC AddX (`libjingle_peerconnection`) : tous dépendent du cloud. | `NvCameraServiceCenter.start` |
| Matter / HomeKit | Aucune référence dans l'APK (« matter » ne correspondait qu'à « formatter »). Alexa/Echo Show via `canEchoShow` (cloud). | — |

## 4. Découvertes caméra (réel)

### Surface réseau

| Sonde | Caméra 1 | Caméra 2 |
|---|---|---|
| TCP 1–65535 (nmap `-sT`, 150 pkt/s, 875 s) | 5555 seul ouvert | 5555 seul ouvert |
| TCP 22, 23, 80, 443, 554, 1935, 5555, 8000, 8080, 8554, 9000, 34567 | 5555 seulement | 5555 seulement |
| UDP 69, 123, 3702, 8000, 32100, 32108, 37777, 9999 (vérifiés un par un) | — | fermés |
| WS-Discovery 3702, SSDP 1900, mDNS 5353 (multicast + unicast) | aucune réponse | aucune réponse |
| Discovery Netvue UDP/36868 | répond (197 o) | répond (197 o) |

Un premier balayage UDP rapide indiquait 69, 123, 8000, 32100, 32108 et 3702
« open|filtered ». La revérification lente les donne **fermés** : c'était un
artefact de la limitation ICMP. Aucun port P2P de type PPCS/CS2 n'est ouvert.

### Métadonnées de découverte (`ability`)

Les deux caméras ont des valeurs identiques : `CN=546849463`, `CN2=99548441`,
`VI=32` et `clientVersion=104`. Un `offlineToken` de 8 caractères est présent ;
il n'est pas affiché.

| Déclaré vrai | Déclaré faux (pertinents) |
|---|---|
| supportVideo, canAudioOpen, **canVideoSelect**, canTalk, canMotion, canMotion2, supportTFCard, canSmartLink, supportEth, supportWiFi, canSensitivitySet, canMDZoneSelect, canFullRecord, canEchoShow, canIPCSpeakerVolumeSet, canSleep, canSetNightVisionMode, canSetStartUpTone, canSetStatusLight, supportMotionVideo, supportRemoteTFFormat, supportRemoteReboot, supportHumanDetection (+ Lab/Advanced), supportRTSA, **supportH264**, canFlip | **canPTZ**, **canTwoWay**, supportLight, **supportHEVC**, isDoorBell, canSmartGuard, canDetectSound, canBattery, canLock, isBrightnessAdjustable |

Interprétation **APK** : avec `canTalk` mais sans `canTwoWay`, l'app affiche la
parole en alternat avec un conseil (« speaking tip »), pas un duplex. Cela
conforte le push-to-talk de la phase 54. Le bit `supportTFCard` contredit le
booléen carte SD de `P[5]` (`false`) : il s'agit probablement de la capacité
du modèle et non de la présence d'une carte (**hypothèse**).

## 5. Fonctionnalités → options standards

| Fonctionnalité | Aujourd'hui (Go/HA maison) | Option standard | Ce que la caméra permet | Verdict |
|---|---|---|---|---|
| Acquisition | Pont Go Netvue → RTSP MediaMTX | Aucune : ni RTSP ni ONVIF natifs | LAN propriétaire seulement | **Garder** le pont |
| Qualité | `[1,0]` → 360p | — | HD 1080p et SD 360p simultanés | **Ajouter** `_hd` et `_sd` |
| Distribution RTSP | MediaMTX 1.21.4 | MediaMTX (à jour : 1.22.1) ou go2rtc RTSP | — | Garder MediaMTX |
| Live navigateur | WebRTC Pion maison, adaptation H.264 Baseline, AAC↔Opus, TURN Cloudflare (~2 450 lignes Go) | go2rtc (WebRTC, `ice_servers` TURN, MSE/HLS de secours) ; MediaMTX WHEP (`webrtcICEServers2`) ; HA WebRTC natif via go2rtc externe (`url`) | — | **Remplaçable** (pilote) |
| Talkback | Opus→AAC→`Q5[3]` + type 201 (Go) | go2rtc `exec:…#backchannel=1` (PCMA ou PCM vers stdin) ; RTSP `?backchannel=1` (non documenté, AAC 8/16 kHz) ; HA 2026.11 `two_way_audio` (préversion, WebRTC) | Alternat (`canTalk`, sans `canTwoWay`) | Garder l'encodeur Netvue, **standardiser l'entrée** |
| UI live/replay | Carte `netvue-camera-card` (~4 240 lignes JS) | Advanced Camera Card 8.2 (go2rtc/ha/webrtc-card ; timeline et micro seulement avec Frigate) ; carte HA native | — | Partiel : l'overlay IA et les zones restent maison sans Frigate |
| Enregistrement / replay | MediaMTX `record` + gestion Go (~1 530 lignes) | MediaMTX record/playback (déjà) ; Frigate record et review | Pas de SD lisible en LAN | Garder ou basculer sur Frigate |
| Détection IA | Service ONNX YOLOv8n + métadonnées Go | Frigate (OpenVINO CPU/iGPU, ONNX, visages, LPR, recherche sémantique) | 360p idéal pour la détection | **Évaluer Frigate** sur le sous-flux |
| Zones / automatisations | Éditeur maison + déclencheurs HA | Zones Frigate + MQTT/HA | `canMDZoneSelect` reste cloud | Dépend de Frigate |
| Événements caméra | Aucun | Frigate (détection locale) | Uniquement cloud (AWS IoT) | Détection locale obligatoire |
| Snapshot | Image tirée du RTSP | go2rtc `/api/frame.jpeg` ; Generic `still_image_url` | Canal IMAGE ignoré | Standardiser via go2rtc |
| PTZ | — | ONVIF PTZ | `canPTZ=false` | Sans objet |
| ONVIF | — | Serveur ONVIF go2rtc (RTSP TCP, sans événements) | — | Utile seulement pour exporter vers un NVR tiers |
| HomeKit | — | Serveur HomeKit go2rtc (H.264 + Opus) ; HomeKit Bridge HA (HKSV en 2026.12, audio unidirectionnel) | — | Option faible coût |
| Matter | — | Caméras Matter 1.5 côté contrôleur (HA ≥ 2026.11) | Aucun support caméra ou APK | Pas de pont Matter ouvert identifié (**non vérifié**) |
| MQTT | — | Frigate → HA | AWS IoT cloud seulement | Via Frigate |

## 6. Résultats des essais

Tous les essais ont été faits sur la caméra 2, sauf mention contraire. Durée :
6 à 10 s par session. Production surveillée à chaque essai : aucune
interruption.

| # | Essai | Résultat | Conclusion |
|---|---|---|---|
| 1 | Découverte ×2 | `A=8 V=2 C=0`, `P` de 9 éléments, `ability` = dict `{CN, CN2, VI}`, `clientVersion=104` | Confirme le parseur APK V2 |
| 2 | Login en parallèle de la production | `A=1 C=0` | Les sessions multiples sont admises |
| 3 | `Q2 []` et `Q6 [[],[]]`, seuls, groupés ou après LIVE | Aucun ACK `A=2` ni `A=6` en 5–6 s | Non pris en charge par ce firmware (ou exige un autre contexte) |
| 4 | Session sans canal | La caméra envoie `Q=15 V=1 C=0` à ~3 s ; jamais vu pendant un LIVE | Heartbeat émis par la caméra lorsqu'il n'y a pas de média |
| 5 | LIVE `[[1,0],[2,0]]` | 640×360, Main@3.0, ~12,6 paquets vidéo/s, 318 kbit/s ; audio ADTS (`fff1`) 8 kHz mono, ~27 kbit/s | Référence production |
| 6 | LIVE `[[1,1],[2,0]]` | **1920×1080**, Main@4.1, ~12,9 paquets/s, **1 930 kbit/s** ; ACK vidéo `[0,0,1920,1080,…]` | HD disponible en LAN |
| 7 | LIVE niveaux 2 et 3 | 640×360, 240–290 kbit/s | BALANCE et SD = 360p sur ce modèle |
| 8 | Caméra 1, `[[1,1],[2,1]]` | 1920×1080, 2,1 Mbit/s, audio 8 kHz inchangé | Identique sur les deux caméras |
| 9 | Production pendant une session HD | Débit de production inchangé (~35 Kio/s), ffprobe : 640×360 à 15 i/s | Encodeurs indépendants |
| 10 | 2, 3 puis 4 sessions parallèles (+ prod), dont 2 HD + 2 SD | Toutes `A=3 C=0`, médias continus, aucune erreur `SESSIONS_LIMIT_EXCESS` | ≥ 5 sessions simultanées ; limite exacte non cherchée |
| 11 | Re-sélection en session (`[1,0]` puis `Q3 [[1,1]]`) | Deuxième `A=3` (70 o) à +0,22 s, SPS 1080p après le SPS 360p | Changement de qualité à chaud. Les deux ACK historiques (68 puis 70 o) correspondent à la montée AUTO vers 1080p (§ 6 bis) |
| 12 | Canal IMAGE `[[3,0]]` seul, puis `[[3,1],[1,0]]` | Seul : ni ACK ni média. Combiné : seule la vidéo est servie | Pas de snapshot natif |
| 13 | Tâche REPLAY (`P[0]=2`) | Rafale d'`A=11 V=1 C=0 P=[2]` (PLAYBACK_FILE_NOT_FOUND) | Cohérent avec l'absence de carte SD ; à fermer vite côté client |
| 14 | Scan TCP complet des deux caméras | Seul 5555 est ouvert. Les quelques ports « filtered » sont dispersés, différents d'une caméra à l'autre, et revérifiés fermés (pertes Wi-Fi) | Aucun service caché (HTTP, RTSP, ONVIF, Telnet) |

Images-clés : 8 à 9 IDR en ~9,5 s dans toutes les qualités, soit un GOP
d'environ 1 s, adapté à HLS, à WebRTC et au découpage d'enregistrement.
L'audio reste à 8 kHz même avec le niveau 1 (`[8000,1,1]`).

## 6 bis. Anomalie de fluidité en production (enquête)

### Constat

- Flux RTSP publié, mesuré sur 10 s : ~1,1 unité vidéo par seconde,
  **toutes IDR**, ~285 kbit/s, sur les deux caméras.
- Métadonnées des enregistrements MediaMTX sur 48 h : 81 % (caméra 1) et 60 %
  (caméra 2) des segments sont sous 3 i/s. La caméra 1 est restée ainsi 23 h
  d'affilée (3 déc. 02:28 → 4 déc. 01:20). Hors de ces périodes, la production
  enregistre 12,5 i/s, en 360p ou en 1080p.
- Chronologie de la caméra 2 :

  | Période | Résolution et fluidité |
  |---|---|
  | 3 déc. 00:06 → 12:21 | 360p sous 3 i/s |
  | Redémarrage de 12:22 | 360p fluide, puis 1080p dans le même segment |
  | 12:32 → 15:42 | 1080p à 12,5 i/s |
  | 15:52 → 4 déc. 01:24 | 1080p à 3–10 i/s (nuit) |
  | Depuis la reconnexion de 01:27 | 360p sous 3 i/s |

- Les ~40 messages Go « H.264 parameters changed » en 8 jours correspondent à
  ces changements de résolution AUTO.

### Cause racine (preuves)

1. **Go n'est pas en cause.** Une observation passive de 6 s de la connexion de
   production, faite en mémoire et limitée aux en-têtes, montre 4 unités vidéo,
   toutes `SPS+PPS+IDR`, un delta PTS de 1 200 ms, 38 paquets audio et **0 image
   P envoyée par la caméra**. Côté Go, `Recv-Q` reste à 0 (aucune
   contre-pression) ; les 12,5 i/s sont bien publiés quand ils arrivent.
2. **La caméra se dégrade après une congestion, session par session.**
   Reproduit sur une session de test en suspendant la lecture : une pause de 5 s
   reste sans effet (les images sont mises en tampon puis vidées) ; une pause de
   12 s fait passer AUTO en 360p et en **I seules**. En niveaux fixes SD et HD,
   on obtient aussi I seules, voire aucune vidéo pendant ~7 s accompagnée de
   ~50 `Q15` par seconde.
3. **Rien ne la fait remonter.** En production, aucune remontée n'a été vue en
   10 h et plus. L'APK n'envoie aucun retour de flux en LAN ; l'app fonctionne
   par sessions courtes.
4. **Remède vérifié** : renvoyer `Q3` (même canal) sur la session dégradée rend
   immédiatement 12 i/s, en AUTO comme en HD fixe, et arrête la rafale `Q15`.
5. **Pourquoi Go ne réagit pas** : son chien de garde déclare une interruption
   après 30 s sans vidéo. Une image-clé par seconde suffit à le satisfaire.

| Essai (session de test, caméra 2) | Résultat |
|---|---|
| AUTO sans pause, 25 s | 360p puis 1080p spontané à +11 s, 12–14 i/s |
| AUTO, pause 5 s | 1080p à +10 s ; rattrapage de 70 images, pas de dégradation |
| AUTO, pause 12 s | Retour en 360p, puis `I1 P0` chaque seconde |
| AUTO, pause 12 s puis `Q3` | `I1 P0` jusqu'au `Q3`, puis 12 i/s immédiatement |
| SD fixe, pause 12 s | `I1 P0`, ~50 `Q15`/s |
| HD fixe, pause 12 s | 7 s sans vidéo puis `I1 P0` |
| HD fixe, pause 12 s puis `Q3` | 1080p à 12 i/s rétabli en 0,5 s, `Q15` arrêtés |

Production surveillée pendant tous ces essais : aucune interruption.

### Impact

Live, replay, export et IA reçoivent la plupart du temps ~1 i/s. La
détection rate les objets rapides, et les vidéos paraissent saccadées. Cette
anomalie relativise les mesures IA et de fluidité des phases précédentes faites
sur la production.

## 7. Scénarios d'architecture

| | A. Pont actuel + HD | B. Pont minimal + go2rtc | C. Pont + go2rtc + Frigate | D. Pont + HA natif maximal |
|---|---|---|---|---|
| Garde | Tout | Go Netvue→RTSP, talkback Netvue, MediaMTX (ou go2rtc seul) | Go Netvue→RTSP, talkback | Intégration HA, Go |
| Supprime | Rien | WebRTC Pion, SDP, TURN Cloudflare, transcodage AAC↔Opus et Baseline (~2 450 lignes Go) ; WebRTC de la carte | En plus de B : enregistrement Go, service IA, métadonnées, zones, éditeur (~3 000 lignes Go/Python + JS) | Bouton parler et lecteur de la carte, remplacés par l'UI HA |
| Gagne | 1080p, sous-flux pour l'IA | Composant maintenu, MSE/HLS de secours, snapshot, HomeKit et ONVIF gratuits | NVR mature : review, visages, LPR, recherche, MQTT, Advanced Camera Card complète | Talk natif HA (préversion), moins de JS |
| Perd | — | Diagnostics fins de la reprise WebRTC (phase 66), TURN dynamique sauf adaptateur | Enregistrements protégés, export annoté, overlay maison, règles IA maison | Fonctions spécifiques de la carte |
| Effort | Faible (1 paramètre + 2 chemins) | Moyen (go2rtc externe, `exec` backchannel, câblage HA `url`) | Élevé (migration, comparaison IA, données) | Faible à moyen |
| Charge serveur | +2 Mbit/s par caméra en entrée ; disque ×6 si l'enregistrement passe en HD ; transcodage 1080p coûteux | go2rtc ne transcode pas (Opus requis seulement pour l'audio WebRTC/HomeKit) | Détection CPU sur 360p à 5 i/s : raisonnable sur AVX2. Décodage plus enregistrement de 2 flux. Load de base déjà ~5 | Neutre |
| Risques | Transcodage Baseline en 1080p (iOS) ; limite CPU de 0,5 du conteneur | Backchannel non documenté ou en préversion ; TURN | Fonctionnalités maison perdues ; deux enregistreurs pendant la transition | Préversion Labs, support limité au WebRTC |

### Recommandation

Procéder par étapes réversibles. Chaque étape doit être validée avant de
supprimer du code.

0. **Corriger d'abord la fluidité** (quel que soit le scénario). Dans le
   récepteur Go, détecter l'absence d'images P (par exemple plus de 5 s avec
   seulement des IDR, ou moins de 3 i/s) et renvoyer le `Q3` de la session.
   Reconnecter seulement si cela échoue. Exposer la cadence reçue dans le
   statut. Validation : tests synthétiques, puis reproduction réelle par
   congestion contrôlée.
1. **Scénario A tout de suite.** Ajouter le niveau de qualité à la sélection LIVE
   et publier `netvue_<ip>` en HD avec un sous-flux `…_sd`, via deux sessions,
   ce qui est confirmé possible. Ne garder qu'une session si la HD n'est pas
   souhaitée. Le sous-flux alimente l'IA et les miniatures ; la HD alimente le
   live et l'enregistrement. Vérifier le transcodage WebRTC en 1080p avant
   d'activer la HD pour les navigateurs qui exigent Baseline.
2. **Pilote B en parallèle.** Ajouter un go2rtc externe qui lit les chemins
   MediaMTX, sans nouvelle session caméra. Le comparer au WebRTC maison
   (démarrage, reprise, TURN, iOS). Le talkback passerait par
   `exec:netvue-bridge talk --stdin#backchannel=1` (PCM vers AAC/ADTS) ou par
   l'API actuelle.
3. **Évaluer C** sur le sous-flux, comme le prévoit déjà la roadmap
   (« Comparaison Frigate »), sans supprimer le NVR maison avant comparaison.
4. **D en complément.** Déclarer `two_way_audio` sur l'entité caméra : l'offre
   WebRTC native existe déjà. À tester avec le toggle Labs.

## 8. Pistes classées (gain / effort)

| Rang | Piste | Gain | Effort | Preuve |
|---|---|---|---|---|
| 0 | Chien de garde « I seules » → re-sélection `Q3` | Critique (~1 i/s → 12,5 i/s, 60–80 % du temps) | Faible | Réel (cause et remède reproduits) |
| 1 | Sélection de qualité HD (`[1,1]`) configurable | Très fort (×9 pixels) | Faible | Réel |
| 2 | Sous-flux SD dédié à l'IA et aux miniatures | Fort (CPU IA, qualité live) | Faible | Réel (sessions parallèles) |
| 3 | `two_way_audio` HA natif sur l'entité existante | Moyen | Faible | Code HA 2026.11.2 local ; acceptation du micro par l'offre **non vérifiée** |
| 4 | Pilote go2rtc externe (WebRTC, MSE, snapshot) | Fort (réduction de code) | Moyen | Doc go2rtc 1.10 |
| 5 | Snapshot standard (`frame.jpeg` go2rtc) | Moyen | Faible | Doc |
| 6 | Comparaison Frigate 0.18 sur le sous-flux | Fort | Moyen à élevé | Doc ; essai à autoriser |
| 7 | Export HomeKit via go2rtc | Faible à moyen | Faible | Doc ; audio Opus requis |
| 8 | Talkback via `exec#backchannel` go2rtc | Moyen | Moyen | Doc (PCMA/PCM) ; non testé |
| 9 | Mise à jour MediaMTX 1.21.4 → 1.22.1 | Faible | Faible | Doc |
| — | ONVIF, PTZ, événements LAN, snapshot natif, Matter | Nul | — | Non pris en charge par la caméra ou absent de l'APK |

## 9. Limites et questions ouvertes

- La limite exacte de sessions n'a pas été cherchée (≥ 5 constatées) ; l'effet
  de nombreuses sessions HD sur le Wi-Fi n'a pas été mesuré.
- La réponse au `Q15` de la caméra n'a pas été testée : un ACK `A=15`
  éviterait-il la dégradation ? L'APK ne répond pas.
- Le seuil exact de congestion (entre 5 et 12 s de pause) et le comportement
  sur une vraie coupure Wi-Fi n'ont pas été mesurés.
- La remontée automatique d'AUTO de 360p vers 1080p après une re-sélection n'a
  pas été observée au-delà de 10 s.
- `Q2`/`Q6` sans réponse : un autre contexte (tâche CONFIG, `V=2`) n'a pas été
  essayé.
- Le `samplesize` audio reste non élucidé.
- Le talkback par go2rtc et la préversion HA n'ont pas été essayés.
- Matter : HA est contrôleur de caméras Matter, mais aucun pont logiciel ouvert
  « RTSP → caméra Matter » n'a été vérifié.

## 10. Sources

- APK Netvue 5.27.0 (`com.netviewtech`, APKPure), décompilé localement : classes
  `NvCameraRequestMaker`, `NvCameraServiceTpl`, `NvCameraServiceCenter`,
  `NvCameraAbility`, `ENvMediaQuality`, `ENvCameraCMDError`,
  `ENvCameraPluginType`, `NvCameraChannelParamVideo`, `NvIoTMQTTClient`,
  `CameraPlayerModel`.
- Home Assistant 2026.11.2 installé : `components/camera/entity.py`
  (`CameraEntityCapabilities.two_way_audio`) ; `components/go2rtc/const.py`
  (`RECOMMENDED_VERSION = 1.9.15`).
- go2rtc v1.10.0 (2026-11-29) : https://github.com/AlexxIT/go2rtc/releases/tag/v1.10.0 ;
  README, `internal/exec`, `internal/rtsp`, `internal/webrtc`,
  `internal/homekit` et `internal/onvif` (dépôt `master`).
- Intégration go2rtc HA : https://www.home-assistant.io/integrations/go2rtc/
- MediaMTX v1.22.1 (2026-12-03) : https://github.com/bluenviron/mediamtx/releases/tag/v1.22.1 ;
  backchannel non pris en charge : https://github.com/bluenviron/mediamtx/issues/941
- Frigate v0.18.3 (2026-11-19) : https://github.com/blakeblackshear/frigate/releases/tag/v0.18.3 ;
  https://docs.frigate.video/configuration/live ;
  https://docs.frigate.video/configuration/object_detectors ;
  https://docs.frigate.video/frigate/hardware
- Advanced Camera Card v8.2.0 (2026-11-09) : https://github.com/dermotduffy/advanced-camera-card/releases/tag/v8.2.0 ;
  docs `2-way-audio.md`, `live-provider.md`, `engine.md`
- HA : https://www.home-assistant.io/integrations/generic/ ,
  https://www.home-assistant.io/integrations/onvif/ ,
  https://www.home-assistant.io/integrations/homekit/ ,
  https://www.home-assistant.io/blog/2026/11/04/release-202611/ ,
  https://www.home-assistant.io/blog/2026/12/02/release-202612/ ,
  https://contributors.home-assistant.io/blog/2026/10/24/camera-two-way-audio/
- Matter 1.5 : https://csa-iot.org/newsroom/matter-1-5-introduces-cameras-closures-and-enhanced-energy-management-capabilities/
- ONVIF Streaming (backchannel) : https://www.onvif.org/specs/stream/ONVIF-Streaming-Spec.pdf
- Scrypted v0.147.0 : https://github.com/koush/scrypted/releases/tag/v0.147.0
