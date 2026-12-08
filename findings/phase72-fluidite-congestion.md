# Phase 72 — Fluidité après congestion

Date : 8 décembre 2026. Suite de la [phase 71](phase71-exploration-possibilites.md) § 6 bis.

## Objectif

Après ~12 s de congestion, la caméra ne transmet plus que des images-clés
(~1 IDR toutes les 1,2 s, aucune image P) et n'en sort jamais seule. Le chien
de garde Go (30 s sans vidéo) ne voyait pas ce mode. Objectif : le détecter, le
corriger en renvoyant la requête LIVE, et exposer la cadence.

## Décisions

- **Déclencheur : le symptôme observé.** Trois unités d'accès IDR d'affilée
  sans image P, étalées sur au moins 2 s. Un flux sain, même d'une scène
  statique, a des images P entre deux IDR ; les 2 s écartent la salve d'IDR
  d'un changement de résolution AUTO (jusqu'à 3 IDR dans la même seconde,
  mesuré). Le lien est vivant puisque des images arrivent : une coupure Wi-Fi
  ne peut pas déclencher la re-sélection, et la tolérance de 30 s est intacte.
- **Remède : le même `Q3`**, avec les canaux de la session
  (`sendLiveRequestChannels`, déjà utilisé par le repli vidéo seule). L'écriture
  passe par le verrou de `sessionWriter`, partagé avec le talkback.
- **Pas de `Q5` après la re-sélection.** Un `P=[1]` couperait un talkback en
  cours ; les essais montrent que l'audio et le talkback continuent sans lui.
- **Échec répété : reconnexion existante.** Après 2 re-sélections sans image P,
  la session se termine (`ErrStreamInterrupted`, récupérable) et le superviseur
  reconnecte avec son délai croissant. La fréquence est bornée par construction :
  au plus un `Q3` par 3 images-clés et 2 s, 2 par épisode. Une re-sélection
  refusée par la caméra (`A=3`, `C≠0`) suit le même chemin, au lieu d'arrêter
  la caméra comme le ferait un refus au démarrage.
- **Deux approches écartées par les essais réels** (voir plus bas) : mesurer
  l'absence d'images P sur l'horloge de la caméra (trop lent, ses horodatages
  avancent à peine en mode dégradé) ; déclencher sur 5 s réelles sans image P
  (le `Q3` part pendant la congestion et reste sans effet).
- **Vidéo absente avec rafale de `Q15`** : tolérée et ignorée. La vidéo revient
  ensuite en IDR seules (phase 71), ce qui déclenche la re-sélection. Si elle ne
  revient pas, le chien de garde de 30 s reconnecte.
- Le niveau de qualité est inchangé (AUTO `[1,0]`).

## Modifications

| Fichier | Changement |
|---|---|
| `internal/netvue/live_receiver.go` | `restoreDeltaFrames` : détection et re-sélection ; cadence publiée dans `SessionEvent.FrameRate` |
| `internal/netvue/supervisor.go` | Champ `SessionEvent.FrameRate` |
| `internal/manager/manager.go` | `health.frame_rate` dans le statut d'une caméra |
| `custom_components/netvue_local/` | Attribut `frame_rate` du capteur de diagnostic ; facultatif, donc compatible avec un pont plus ancien |
| `internal/netvue/netvuetest/` | `Camera.Degrade` (images-clés seules, vidéo absente avec `Q15`) ; `SolidH264` émet une IDR puis des images P « skip », comme une caméra |
| `tests/e2e/playback_test.go` | Attend la prochaine IDR après un redémarrage de publication (le fixture n'est plus tout en IDR) |

## Tests hors ligne

`internal/netvue/congestion_test.go`, sur le simulateur :

- retour des images P après le passage en images-clés seules ;
- vidéo absente avec rafale de `Q15`, puis images-clés seules, puis retour ;
- scène statique : aucune re-sélection ;
- re-sélection sans effet : 2 tentatives puis interruption récupérable ;
- re-sélection refusée : interruption récupérable ;
- salve de 3 IDR suivie d'images P (changement AUTO) : aucune re-sélection ;
- une re-sélection par dégradation, sur trois dégradations successives ;
- talkback actif conservé pendant la re-sélection, sans `Q5` parasite ;
- cadence rapportée.

Résultats, version finale :

| Contrôle | Résultat |
|---|---|
| `go vet`, `gofmt` des fichiers modifiés | OK |
| Tests Go dans l'image de la CI, hors réseau (intégration MediaMTX/FFmpeg, E2E) | 138 + 114 + 6 réussis, aucun saut (arbre final, lot 1 de la phase 73 compris) |
| `go test -race ./...` (conteneur Go, hors réseau) | OK |
| `ruff` et tests HA (image HA de la CI) | 126 réussis |

Sur l'hôte, deux tests d'intégration échouent avant comme après le changement :
le FFmpeg local (7.0.2) refuse le filtre `select=eq(iw\,…)`. Ils passent dans
l'image de la CI.

## Essais réels (LAN, production en marche)

Pont local corrigé (`test` ou `talk`, une session bornée), publié vers un
MediaMTX temporaire (RTSP 28554, API 29997, `readTimeout` porté à 30 s car le
pont suspendu ne publie plus). Mesure : ffprobe sur ce MediaMTX, images par
seconde, type I/P et résolution à l'arrivée. Congestion : `SIGSTOP` du pont
pendant 15 s. Production surveillée chaque seconde : **aucun blocage**. Aucun
média conservé, aucun réglage caméra.

| Essai | Caméra | Version | Résultat |
|---|---|---|---|
| a | 2 | — | Interrompu à 1 s par le script d'essai : il a pris un chemin de production jamais alimenté pour un blocage. Corrigé |
| a | 2 | 1 | 360p à 12–13 i/s, 1080p à +11 s, aucune re-sélection en 45 s |
| a | 1 | finale | Idem, 1080p à +11 s |
| b | 2 | 1 (horloge caméra, 5 s) | 9 s sans vidéo, puis IDR seules ; `Q3` 16 s après la reprise ; ≥ 10 i/s à **16,9 s** |
| b | 2 | 2 (5 s réelles) | `Q3` à l'instant de la reprise : **sans effet** ; second `Q3` 15 s plus tard ; ≥ 10 i/s à **15,3 s** |
| b | 2 | finale | 9 s sans vidéo, IDR seules à +10 s, `Q3` à +12 s ; ≥ 10 i/s à **12,5 s** |
| c | 1 | finale, talkback silencieux de 28 s | IDR seules dès la reprise, `Q3` à +2 s ; ≥ 10 i/s à **2,6 s** ; talkback envoyé jusqu'au bout |
| c | 2 | finale, talkback silencieux | Idem ; ≥ 10 i/s à **3,3 s** |

Dans tous les essais b et c, la caméra repasse en 360p à la dégradation, le
`Q3` rétablit 12–13 i/s en moins d'une seconde, et AUTO remonte en 1080p
10–11 s plus tard. Un seul `Q3` par épisode avec la version finale.

**Critère « ≥ 10 i/s en moins de 10 s après la congestion »** : tenu dans les
deux essais c (2,6 s et 3,3 s), **non tenu** dans l'essai b final (12,5 s). Go
réagit 2 à 3 s après le début des images-clés seules ; les ~9,5 s restantes
sont un silence vidéo de la caméra elle-même, pendant lequel un `Q3` n'a pas
d'effet (essai b, version 2). La cause de ce silence, présent en b et absent en
c, n'est pas établie : la suspension commençait 14 s après le passage en 1080p
en b, 3 s après en c, et un talkback était actif en c.

## État final

- Code : implémenté et testé hors ligne.
- Validation réelle locale : détection, re-sélection et retour à 12 i/s
  confirmés sur les deux caméras, talkback compris. Délai de retour de 2,6 à
  12,5 s selon l'essai.
- Production : **non déployé**.

## Limites

- Le haut-parleur n'a pas été écouté : le talkback d'essai était silencieux.
  Seule la poursuite de l'envoi est prouvée.
- Congestion simulée par suspension du pont, pas par un Wi-Fi saturé. Le pont
  de production, lui, reste actif pendant une congestion.
- Un modèle de caméra qui n'émettrait que des IDR, lentement, serait
  re-sélectionné deux fois puis reconnecté en boucle. Aucun n'est connu.
- **Point à arbitrer (revue).** Si deux `Q3` restent sans effet alors que les
  images-clés arrivent encore, la session est coupée puis reconnectée avec un
  délai de 2 à 30 s. Ce cas n'a pas été observé ; rien ne prouve qu'une
  reconnexion réussisse là où le `Q3` échoue, et le flux serait alors absent
  au lieu d'être à ~1 i/s. L'autre option est de garder la session et
  d'espacer les `Q3`. À trancher avec le nombre de reconnexions relevé pendant
  les 48 h de validation.
- `readTimeout` MediaMTX vaut 10 s en production : une interruption de
  publication plus longue ferme le chemin RTSP, que le pont republie.
- Le simulateur rétablit la vidéo à chaque `Q3` : c'est un modèle des mesures,
  pas une preuve.

## Déploiement (à faire, autorisation requise)

1. Fusionner et pousser sur `main` : la CI publie les images GHCR.
2. Mettre à jour la stack Portainer ([procédure](../deployment/go-portainer.md)),
   puis l'intégration HA par HACS.
3. Vérifier : `health.frame_rate` proche de 12 dans
   `GET /api/v1/cameras/{host}` ; journal du pont, message
   `Netvue camera sends keyframes only; repeating LIVE request`.
4. Critère de validation : sur 48 h, **moins de 5 % des segments enregistrés
   sous 3 i/s**, mesuré comme en phase 71 (ffprobe en lecture seule sur les
   métadonnées des segments MediaMTX : nombre d'images et durée). Référence
   avant correctif : 81 % (caméra 1) et 60 % (caméra 2).
5. Si le critère n'est pas tenu, relever dans le journal la fréquence des
   re-sélections et des reconnexions avant toute nouvelle modification.
