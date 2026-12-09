# Phase 73 — Nouvelle architecture

Date : 8 décembre 2026. Suite des phases [71](phase71-exploration-possibilites.md)
et [72](phase72-fluidite-congestion.md).

## Cap

Garder dans le projet ce qui est propre à Netvue (protocole, sessions, chien de
garde, talkback) et confier le reste à des briques standards, par lots
réversibles. Le code maison n'est retiré qu'une fois son remplaçant validé.

Décision du mainteneur (8 décembre 2026) : la détection IA maison
(`ai-service/` et ce qui en dépend) et ce que l'intégration HA maison fait en
double d'outils standards seront retirés, et déplacés dans `archive/`, pas
supprimés. L'intégration HA est conservée, réduite à l'ajout des caméras au
pont (formulaire et découverte) et à ce qui reste propre à Netvue.

Cible : pont Go (protocole, sessions, chien de garde, talkback) et intégration
HA réduite ; tout le reste par des outils standards.

| Fonction | Remplaçant standard | Point à vérifier |
|---|---|---|
| Entité caméra, direct | Intégration Frigate (go2rtc de Frigate) | — |
| Détection, zones, règles, notifications | Frigate et automatisations HA | Précision face à l'IA maison (lot 3) |
| Enregistrement, relecture, export | Frigate, Advanced Camera Card | Enregistrements protégés, export annoté |
| Santé et cadence | Capteurs de cadence de l'intégration Frigate | — |
| Ajout des caméras au pont | Gardé dans l'intégration HA (formulaire et découverte) | — |
| Talkback | Standard des caméras : **backchannel RTSP ONVIF (Profile T)**. Le pont expose un backchannel (G.711 → AAC → `Q5`) ; tout go2rtc (HA ou Frigate) relaie alors le micro WebRTC du navigateur. Repli : source `exec:…#backchannel=1` | gortsplib v5.7 gère le backchannel (client et serveur, code source lu) ; relais du backchannel par MediaMTX jusqu'à l'éditeur non vérifié (sinon petit serveur RTSP du pont) ; micro côté Advanced Camera Card et HA à essayer |

Tant que ce chemin n'est pas validé, le direct par le go2rtc de HA et le micro
de l'intégration (lot 2) restent en place.

| Rôle | Cible | Aujourd'hui |
|---|---|---|
| Acquisition | Pont Go : deux sessions par caméra, HD 1080p et sous-flux 360p, publiées en RTSP par MediaMTX | **Lot 1, fait** |
| Direct navigateur | go2rtc de Home Assistant | WebRTC maison (Go, ~2 450 lignes, et carte) |
| Enregistrement et détection | Frigate, à comparer au NVR maison | MediaMTX `record`, gestion Go, service IA ONNX |
| Intégration HA | Capteurs, réglages, talkback | En place |

## Lots

| Lot | Contenu | État | Retour arrière |
|---|---|---|---|
| 1 | Pont : flux principal HD, sous-flux `_sd`, IA sur le sous-flux | Implémenté, testé hors ligne, validé en local sur caméra réelle. **Non déployé** | Image précédente du pont ; le service IA retombe seul sur le flux principal |
| 2 | **Pont = caméra IP standard** : il sert ses flux en RTSP (8554) avec backchannel ONVIF pour le micro ; direct et micro par le go2rtc de HA ; MediaMTX (8556) ne fait plus qu'enregistrer en tirant le flux du pont ; WebRTC du pont archivé | Implémenté, testé hors ligne de bout en bout (caméra simulée → pont → go2rtc configuré comme HA → client WebRTC qui regarde et parle). **Navigateur réel, iOS, accès distant et caméra réelle non validés. Non déployé** | `archive/webrtc-video/`, `archive/webrtc-talk/` et historique Git |
| 3 | Frigate remplace l'IA maison : service et configuration de départ dans la stack, lecture du pont (sous-flux pour la détection, flux principal pour l'enregistrement) | Implémenté ; essai local borné sur caméra réelle concluant. Déployé le 08/12 (garage, jardin, MQTT). Netvue Local propose chaque caméra à Frigate par son API, d'après l'assistant de Frigate (testé hors ligne et sur un Frigate 0.18.4 jetable). Micro par le go2rtc de Frigate : voie retour sur une source à part (`#backchannel=0` sur la source du direct), go2rtc 1.9.14 n'ajoutant pas la voie retour à une connexion en cours ; à valider. Zones à régler | Restaurer le service `netvue-ai` depuis `archive/ai/` |
| 3b | Talkback par backchannel RTSP standard exposé par le pont | Fait (lot 2) | — |
| 3c | IA maison archivée (`archive/ai/`) : service `netvue-ai`, métadonnées et export annoté du pont, options, zones, règles, capteurs, automatisations et notifications IA de l'intégration, surimpression et éditeur de zones de la carte | Fait, testé hors ligne. **Non déployé** | `archive/ai/` et historique Git |
| 4 | Enregistrement maison archivé (`archive/nvr/`) : MediaMTX, modes manuel et continu, conservation, vidéos protégées, replay, frise, téléchargement, navigateur multimédia ; Frigate enregistre et relit | Fait, testé hors ligne. **Non déployé** | `archive/nvr/` et historique Git |

## Lot 1 — Deux sessions par caméra

### Décisions

- **Flux principal en HD fixe (`[1,1]`), sous-flux en SD fixe (`[1,3]`)**, publié
  sur `<flux>_sd`. Deux sessions caméra : leurs encodeurs sont indépendants
  (phase 71). Avec le correctif de la phase 72, AUTO remonte en 1080p ~10 s
  après chaque re-sélection : la charge du 1080p est donc attendue dans les
  deux cas. Le HD fixe supprime en plus le démarrage en 360p et les changements
  de résolution.
- **Le sous-flux est vidéo seule.** L'IA n'a pas besoin d'audio, et une session
  sans audio n'envoie aucun `Q5` : l'effet d'un `Q5 P=[1]` venu d'une autre
  session pendant un talkback n'a jamais été vérifié. Le chien de garde de la
  phase 72 s'applique aux deux sessions et renvoie le `Q3` au même niveau.
- **Le flux principal ne dépend pas du sous-flux.** Le sous-flux a sa propre
  supervision. Une erreur définitive (sélection refusée, limite de sessions)
  ne change pas l'état de la caméra : le pont la journalise et retente chaque
  minute. Audio, talkback, santé et enregistrement restent attachés au flux
  principal.
- **Le service IA choisit seul sa source** : le sous-flux quand MediaMTX le
  publie, sinon le flux principal, sur lequel il retombe dès que le sous-flux
  casse. Il garde le nom du flux principal pour les zones, les règles et les
  événements. Les cadres sont rapportés à la taille de l'image, donc valables
  sur la vidéo HD.
- Pas d'option utilisateur. Seul le scénario E2E HA↔Go de la CI désactive le
  sous-flux (`NETVUE_SUB_STREAM=0`), car il compte les logins et injecte une
  panne à la fois ; les tests E2E Go couvrent les deux sessions.
- Un nom de flux finissant par `_sd` est refusé à l'ajout d'une caméra.
- Les commandes `test`, `run` et `talk` restent en AUTO.

### Modifications

| Fichier | Changement |
|---|---|
| `internal/netvue/session.go`, `live_receiver.go`, `supervisor.go` | Niveaux `QualityAuto`, `QualityHD`, `QualitySD` ; paramètre de qualité de la requête LIVE, repris par le repli vidéo seule et la re-sélection |
| `internal/netvue/supervisor.go` | `RunSubStream` : session SD, vidéo seule |
| `internal/manager/manager.go` | Seconde session supervisée par caméra, retentée chaque minute, arrêtée avec la caméra ; flux principal en HD ; `NETVUE_SUB_STREAM` |
| `ai-service/netvue_ai.py` | Les chemins `_sd` ne sont plus pris pour des caméras ; chaque caméra décode son sous-flux quand il existe, sinon son flux principal |
| `tests/ha_go_e2e_synthetic.py` | Une session par caméra pour ce scénario (`NETVUE_SUB_STREAM=0`) |
| `internal/netvue/netvuetest/camera.go` | Niveau de qualité de chaque requête LIVE dans l'état du simulateur |
| `tests/e2e/` | Deux sessions par caméra ; décodage du sous-flux |

### Essais réels (LAN, production en marche)

Deux sessions de test simultanées (HD et SD) vers un MediaMTX temporaire,
mesurées par ffprobe ; production surveillée : **aucun blocage**.

| Essai | Flux principal | Sous-flux |
|---|---|---|
| Caméra 2, 60 s, audio sur les deux | 1920×1080 dès la première seconde, 12–13 i/s | 640×360, 12–13 i/s |
| Caméra 2, 90 s, audio sur les deux, congestion de 15 s (`SIGSTOP`) | Images-clés seules, un `Q3`, ≥ 10 i/s **3,5 s** après la reprise, toujours en 1080p | Idem, **6,7 s**, toujours en 360p |
| Caméra 1, 60 s, forme finale (sous-flux vidéo seule) | 1920×1080, 12–14 i/s, pistes H.264 et AAC | 640×360, 12–13 i/s, piste H.264 seule |

Le critère de la phase 72 (moins de 10 s) est tenu dans les deux cas en niveau
fixe, sans le passage par 360p observé en AUTO.

### Non couvert

- Le gestionnaire complet (`serve`) n'a pas tourné contre une caméra réelle :
  il publie en dur vers le MediaMTX de production. Les deux sessions ont été
  lancées par un binaire d'essai ; l'enchaînement `serve` → deux chemins est
  couvert par les tests E2E sur simulateur.
- Charge en production : transcodage WebRTC maison en 1080p, disque de
  l'enregistrement HD, Wi-Fi avec quatre sessions (deux caméras), limites CPU
  des conteneurs. À mesurer au déploiement.
- Congestion en forme finale (sous-flux vidéo seule) : non rejouée ; l'essai
  de congestion a été fait avec l'audio sur les deux sessions.
- Scénario E2E HA↔Go de la CI : adapté (une ligne d'environnement), non
  exécuté ici.
- Le sous-flux n'apparaît pas dans le statut de la caméra : son arrêt ne se
  voit que dans le journal du pont (lot 4).

## Lot 2 — Pilote go2rtc

### Mesures (go2rtc 1.9.15, la version embarquée par HA 2026.11.2)

go2rtc local, API en boucle locale, lisant le chemin du MediaMTX temporaire
alimenté par une session réelle bornée (caméra 1, 1080p) ; client WebRTC de test
(Pion) sur la même machine.

| Point | Résultat |
|---|---|
| Ingestion | H.264 et AAC 8 kHz lus ; Opus ajouté par la source `ffmpeg:…#audio=opus`, comme le fait HA |
| WebRTC | Réponse SDP et premier paquet vidéo à **0,44 s** ; 13–14 i/s en 1080p, sans transcodage vidéo ; Opus ~50 paquets/s |
| Snapshot `frame.jpeg` | HTTP 200 en 0,39 s |
| MP4 (MSE) | HTTP 200, ~2 Mbit/s |
| CPU | go2rtc ~2 % et ffmpeg (audio) ~1,4 % d'un cœur |

Deux premiers lancements ont laissé le client en « connecting » : go2rtc ignore
les candidats ICE en boucle locale. Défaut du banc, corrigé en écoutant sur
l'adresse LAN.

### Constats sur le go2rtc de HA (code HA 2026.11.2 et configuration lue)

- HA lance déjà son go2rtc sur ce serveur : API sur socket Unix, RTSP
  `127.0.0.1:18554`, WebRTC `:18555/tcp`.
- HA transmet à go2rtc, avec chaque offre, les serveurs ICE de la
  configuration cliente de la caméra. Le TURN Cloudflare de l'intégration peut
  donc servir sans adaptateur ni identifiants statiques, s'il est enregistré
  auprès de HA.
- Son module `exec` est limité à `ffmpeg` : pas de talkback par
  `exec:…#backchannel` avec le go2rtc de HA.
- La carte `netvue-camera-card` passe par les mêmes commandes `camera/webrtc/*`
  que le lecteur natif : changer le fournisseur de l'entité change aussi la
  carte. Avec go2rtc seul, le push-to-talk serait perdu.

### Décisions (mainteneur, 8 décembre 2026)

1. go2rtc par défaut, sans option, avec le son dans les deux sens comme avant ;
   retirer ce qui ne sert plus et le placer dans `archive/`.
2. « Un pont de caméra le plus standard possible ». Les caméras IP font parler
   le navigateur par le **backchannel RTSP ONVIF** que go2rtc alimente.
   MediaMTX ne relaie pas ce backchannel (ticket MediaMTX #941 ouvert, #4726
   « not planned ») : le pont sert donc lui-même ses flux.

Une première version (micro sur une seconde connexion WebRTC vers le pont,
commandes `netvue_local/talk/*`) a été remplacée le même jour par cette forme.

| Partie | Réalisation |
|---|---|
| Pont | Serveur RTSP (`gortsplib`) sur `127.0.0.1:8554`, TCP : `/<flux>` (H.264, son, backchannel Opus offert aux lecteurs qui le demandent) et `/<flux>_sd` (vidéo seule) ; 404 pour un chemin inconnu, aucune publication acceptée. Description rechargée quand SPS/PPS changent. Les commandes `test`, `run` et `talk` servent à l'adresse `--rtsp` |
| Micro | Backchannel → `LiveTalkback` : ouverture au premier paquet (`Q5 P=[3]`), Opus → AAC-LC/ADTS par FFmpeg, fermeture après 1 s sans paquet (`P=[1]`), un seul locuteur, 60 s au plus ; aucune erreur de parole ne coupe la vidéo |
| MediaMTX | `127.0.0.1:8556` ; chaque chemin enregistré tire `rtsp://127.0.0.1:8554/<flux>` pendant l'enregistrement ; playback, export et protection inchangés |
| Entité HA | Pas de fournisseur ni de WebRTC natif : le go2rtc de HA sert `camera/webrtc/*` depuis `stream_source` (URL inchangée) ; TURN du pont ajouté à la configuration ICE ; plus aucune commande WebSocket propre |
| Carte | Une seule connexion : vidéo `recvonly`, audio `sendrecv` ; appui = `replaceTrack(micro)`, relâchement = `replaceTrack(null)` ; son de la caméra coupé localement pendant l'appui |
| IA | Découverte par l'API du pont, lecture du sous-flux `_sd` |
| Archive | `archive/webrtc-video/` (lecteur RTSP par spectateur, H.264 Baseline, AAC → Opus) et `archive/webrtc-talk/` (Pion, canal `netvue-ptt`, signalisation micro) ; le pont n'a plus de dépendance Pion WebRTC |

**Après revue indépendante.** Un locuteur = une session RTSP et un SSRC (go2rtc
porte tous les navigateurs d'un flux sur une session) ; backchannel offert
seulement si la caméra a de l'audio ; configuration d'enregistrement
réappliquée chaque minute (MediaMTX oublie à son redémarrage les chemins créés
par son API) ; au démarrage, le pont attend jusqu'à 30 s que le port 8554 se
libère (migration de la stack) ; MediaMTX sur 8556 et non 8555, port WebRTC
par défaut de Frigate ; procédure de mise à jour dans le guide Portainer.

**Vérification hors ligne.** Tests Go dans l'image de la CI (138 + 80 + 7, aucun
saut), `-race`, ruff et 117 tests HA, 94 tests de la carte, tests de l'IA, et
scénario HA ↔ pont de la CI en réseau Docker interne : tout passe.

**Essais hors ligne.** Prototype : go2rtc 1.9.15 relaie le micro Opus d'un
client WebRTC au backchannel d'un serveur gortsplib (50 paquets/s ; avec un
backchannel PCMA, go2rtc impose PCMA au navigateur). Bout en bout, dans un
réseau Docker interne : caméra simulée → pont `serve` → go2rtc configuré comme
HA (`[rtsp://127.0.0.1:8554/x, ffmpeg:x#audio=opus]`) → client Pion qui
regarde et parle : vidéo à la cadence de la caméra simulée, son Opus reçu,
56 trames de parole reçues par la caméra en ~7 s, deux sessions caméra, aucune
erreur de protocole.

### Non vérifié

- **Navigateur réel** : la carte et go2rtc n'ont été essayés qu'avec des faux
  navigateurs et un client Pion.
- **iOS** : lecture WebRTC du H.264 Main@4.1 1080p (l'ancien chemin transcodait
  en Baseline pour certains navigateurs) ; micro par `replaceTrack` sur un
  transceiver `sendonly`. Si iOS échoue, restaurer depuis l'archive.
- **Accès distant** : le go2rtc de HA n'écoute qu'en TCP ; le passage par le
  relais TURN reste à essayer.
- go2rtc doit être actif dans HA (`default_config:` ou section `go2rtc:`) ;
  sinon HA ne propose que HLS et la carte n'a pas d'image.

## Lot 3 — Frigate

Décision du mainteneur (8 décembre 2026) : plus d'IA maison, Frigate prend la
détection. Le reste de l'intégration HA (ajout des caméras, santé, réglages,
enregistrements) est gardé.

**Déploiement préparé** (`deployment/go-stack.yaml`, guide Portainer § 5) :
service `frigate` en réseau host, précédé de `frigate-init`, qui écrit une
configuration de départ une seule fois. Elle déplace les ports qui gênaient
sur ce serveur : API interne `127.0.0.1:5005` (5000 est pris), RTSP de son
go2rtc `127.0.0.1:8564` (8554 est le pont). Détection OpenVINO CPU,
enregistrement des mouvements 3 jours, MQTT désactivé, aucune caméra.
Frigate attend cette configuration avant de démarrer : ses valeurs par défaut
prendraient le port du pont. Les caméras, MQTT (Mosquitto existant) et les
zones se règlent ensuite dans Frigate ; l'intégration HA Frigate s'installe
par HACS.

**Essai local borné** (caméra 2, 150 s, pont de test et Frigate dans un
espace réseau Docker isolé, production surveillée sans blocage) : Frigate lit
le sous-flux à 5,0–5,1 images/s, inférence OpenVINO ~10 ms, 5–9 % d'un cœur
et 1,1 Go ; pont 1 % et 12 Mo. Scène calme : aucun événement. Frigate démarre
aussi sans caméra (API 200), et les scripts de la stack ont été exécutés tels
quels dans des conteneurs isolés (configuration écrite une seule fois, `/init`
en PID 1).

**IA maison archivée** (`archive/ai/`) : service `ai-service/` et son job CI,
service `netvue-ai` de la stack, métadonnées IA et export annoté du pont
(routes `/ai/metadata`, `/recordings/{id}/metadata`, paramètre `overlay`),
options, zones, règles, capteurs, interrupteur, automatisations et
notifications IA de l'intégration, surimpression et éditeur de zones de la
carte. La police DejaVu, qui ne servait qu'à l'export annoté, quitte l'image
du pont et la CI.

**Après revue indépendante.** L'API go2rtc de Frigate écoutait sur tout le LAN
sans authentification (vérifié par la liste des sockets) : elle est en boucle
locale, et seuls 8971 (HTTPS avec identifiants) et 8555 (média WebRTC) restent
joignables. Image Frigate épinglée (0.18.4, empreinte) ; configuration de
départ au format 0.18 (mouvements 3 jours, alertes et détections 10 jours),
écrite de façon atomique ; limite mémoire 3 Go. Les anciennes options IA sont
retirées des entrées au chargement, comme les options WebRTC retirées. Le
guide explique la suppression de l'ancien service `netvue-ai` (Portainer ne le
retire pas seul), l'URL de l'intégration HA Frigate et le partage du disque.
Diagrammes UML mis à jour ; l'ancien schéma WebRTC est archivé.

**Vérification hors ligne.** Tests Go en image CI (138 + 73 + 7, aucun saut),
`-race`, ruff et 105 tests HA, 88 tests de la carte, scénario HA ↔ pont de la
CI, `actionlint` : tout passe. Scripts Frigate de la stack exécutés tels quels.

**Non couvert.** Détection d'un objet réel et enregistrement Frigate non
observés pendant l'essai ; intégration HA Frigate et MQTT non essayés ; les
entités IA déjà enregistrées dans HA restent orphelines (à supprimer à la
main).

## Lot 4 — Enregistrement maison archivé

Décision du mainteneur (8 décembre 2026) : tout l'enregistrement passe par
Frigate. La stack ne lance plus que le pont, Frigate et son initialisation.

| Partie | Retiré (dans `archive/nvr/` ou l'historique Git) |
|---|---|
| Pont | Pilotage de MediaMTX, modes manuel et continu, conservation, limite de stockage, vidéos protégées, export, miniatures et leurs routes HTTP ; variables `NETVUE_RECORDINGS_*`, `NETVUE_RECORDING_*`, `NETVUE_PROTECTED_*`. `serve` n'utilise plus aucun répertoire |
| Stack | Services `mediamtx`, `recordings-init`, `protected-recordings-init`, volumes `recordings` et `recordings-protected` |
| Intégration HA | Navigateur multimédia, vues HTTP d'enregistrement, interrupteur, capteur et boutons d'enregistrement, réglages de conservation et de stockage ; version 0.4.0 |
| Carte | Replay, frise, protection, téléchargement, enregistrement manuel, carte des vidéos protégées |
| CI | Extraction de MediaMTX et étape de ses écouteurs ; les tests de la stack passent dans le job HA |

**Réglages TURN.** Le pont gardait le jeton TURN saisi dans HA dans son volume
d'enregistrement. HA le garde désormais dans son stockage privé et le renvoie
au pont au démarrage et quand le pont a redémarré (détecté par le réajout de
la caméra à son registre).

Restent à faire : état du sous-flux dans le diagnostic, essai réel du
`two_way_audio` natif (déclaré en 0.4.2).

## Vérification hors ligne (état final)

| Contrôle | Résultat |
|---|---|
| `go vet`, `gofmt` des fichiers modifiés, `go mod tidy -diff` | OK |
| Tests Go dans l'image de la CI, hors réseau (RTSP, FFmpeg, backchannel, E2E) | 138 + 49 + 6 réussis, aucun saut |
| `go test -race ./...` (conteneur Go, hors réseau) | OK |
| `ruff`, tests HA et de la stack (image HA de la CI) | OK, 101 réussis |
| Tests de la carte (Node 24) | 67 réussis |
| Scénario HA ↔ pont de la CI (réseau Docker interne) | OK |
| `actionlint`, rendu de la stack (`docker stack config`) | OK |

Chaque lot a été relu par une revue indépendante ; ses constats vérifiés ont
été corrigés (détails dans les sections des lots).

## Limites

- Rien n'est déployé : la production tourne encore avec l'ancienne stack
  (une session AUTO par caméra, MediaMTX, IA maison).
- Pas validé en conditions réelles : direct et micro dans un vrai navigateur,
  sur iPhone (1080p Main sans transcodage) et à distance par TURN ;
  restitution du micro sur le haut-parleur ; détection, enregistrement et
  intégration HA de Frigate.
- Essais réels courts (60 à 150 s) ; double session essayée sur une caméra à
  la fois.
- Si la caméra refuse la seconde session, le pont retente chaque minute ;
  Frigate n'a alors pas de sous-flux pour la détection.
- À la mise à jour : supprimer les anciens services (`mediamtx`,
  `recordings-init`, `protected-recordings-init`, `netvue-ai`,
  `netvue-ai-init`), ressaisir le jeton TURN, supprimer les entités
  orphelines et les cartes `netvue-protected-card` ; les volumes de
  l'ancienne stack restent jusqu'à suppression manuelle.
