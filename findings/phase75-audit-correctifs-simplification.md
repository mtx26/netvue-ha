# Phase 75 — Audit, correctifs, simplification

Date : 2026-12-11. Périmètre : pont Go, intégration Netvue Local (0.17.1 →
0.18.0), CI et documentation. Aucune caméra contactée, rien de déployé ni
publié. Niveaux de preuve : **APK**, **Réel**, **Go** (choix
d'implémentation), **Hypothèse**.

## Objectif

Auditer le projet (pont, intégration, protocole, CI), corriger les défauts
trouvés, simplifier, et ajouter les fonctions retenues par le propriétaire.

## Décisions du propriétaire

- Alertes : garder toutes les fonctions, implémentées au plus simple (pas de
  blueprint tiers).
- Retenu : version du pont et réparation, appareil « Netvue Bridge »,
  miniatures sur le sous-flux. Reporté : add-on HA et image arm64.
- Capteur de signal Wi-Fi abandonné : le champ vaut 0 sur les trois caméras
  réelles (lecture passive du statut de production) ; il est retiré.
- Réglages d'image : étude seulement (voir Limites).

## Défauts corrigés

| Défaut | Effet | Correctif |
|---|---|---|
| TURN perdu au redémarrage du pont | Depuis le rechargement de `cameras.json` (55233d6), HA ne renvoyait TURN que si une caméra manquait : accès distant coupé jusqu'au redémarrage de HA | HA renvoie TURN quand le pont le dit désactivé alors que l'entrée a un jeton, une fois par perte |
| Rappel de déchargement des alertes | Une liste renvoyée à `async_on_unload` faisait échouer le déchargement pendant l'attente de l'IA | Fonction sans valeur de retour |
| Serveur RTSP arrêté sans le savoir | gortsplib arrête son serveur à la première erreur d'`Accept` ; santé verte, caméras noires | `serve` attend `Wait()` et sort en erreur |
| `A=11` ignorée | Attente de 15 s puis délai générique | Session arrêtée aussitôt, code nommé (APK `ENvCameraCMDError`) ; état HA « Direct refusé par la caméra » |
| Course au retrait d'une caméra | `KeyError` si une interrogation tombait avant le rechargement | Instantané des caméras dans le coordinateur |
| Filtre anti-micro-muet | Compteur non remis à zéro en fin de parole | Remise à zéro sous verrou |
| Alerte « hors ligne » répétée | Mémoire perdue à chaque rechargement | Mémoire dans `hass.data` |
| `turn_not_migrated` | Réparation non persistante | Persistante, liée à l'entrée |
| Traduction | `reconfigure_successful` absent | Ajouté (fr, en) |
| Go 1.26.1 | `govulncheck` : 28 vulnérabilités de la bibliothèque standard atteintes | Go 1.26.12 (`toolchain`, Dockerfile) : 0 atteinte |

## Ajouts

- Pont : `version` (ldflags, SHA du commit en CI) et `revision` dans
  `/api/v1/status`, augmentée de un par version du code du pont par le hook
  `pre-commit` (`.githooks`, `git config core.hooksPath .githooks`) ;
  l'intégration demande la même (`BRIDGE_REVISION`), la CI vérifie les deux
  (job `bridge_revision`, aussi dans `/verify`) ; journaux portant caméra et flux, un `Info` à la première
  image publiée ; fuzz `FuzzHandleMedia` (analyse H.264/audio de la caméra).
- Intégration : réparations `bridge_outdated` et `frigate_refused_<caméra>` ;
  appareil « Netvue Bridge » (capteur de connectivité, `sw_version`), caméras
  rattachées ; miniatures prises sur `_sd` par `ffmpeg.async_get_image` quand
  une taille est demandée, flux principal sinon ou si le sous-flux ne donne
  pas d'image. Mesure synthétique (FFmpeg 7.0.2, image JPEG tirée d'un H.264
  GOP 15) : ~0,3 s de CPU en 1080p contre ~0,05 s en 360p par miniature.
- CI : `dependabot.yml`, `govulncheck`, matrice HA 2026.11 / 2026.12,
  `--build-arg VERSION`.

## Simplifications

- Pont : un seul lanceur de session (celui de la production), décodage JSON
  unifié, copie simple des métadonnées, `TalkStream.Done/Err` supprimés,
  sémaphore à canal au lieu d'une scrutation (`StartCamera(ctx)` : un départ
  abandonné par le client répond 503), analyse vidéo non dupliquée, piste
  audio recréée seulement si l'ADTS change (−24 % de temps par trame audio,
  9 allocations au lieu de 16). `manager.go` : 907 → 848 lignes.
- Intégration : noms de flux enregistrés dans la sous-entrée (migration 2.2,
  nom dérivé de `frigate_host` si un déplacement Frigate était en attente) ;
  déplacement de caméra dans Frigate supprimé (`frigate.py` 333 → 264
  lignes) ; alertes : une `_Review` par revue au lieu de neuf dictionnaires,
  options et clés inchangées. Une session présente sous un autre nom de flux
  est recréée.
- Docs : protocole (qualités demandées, `A=11`), reconnexion (délais réels,
  talkback par backchannel), roadmap (lignes de la carte archivée retirées).

## Tests (hors ligne)

- Go : `go vet`, `go test ./...`, `-race` (conteneur Go 1.26.12), intégration
  dans l'image CI HA 2026.11.2 (60 + 142 + 6 tests, 0 sauté), fuzz 10 000×
  par cible (9 cibles) et 3 min sur `FuzzHandleMedia` sans plantage.
- HA : 124 tests sous 2026.11.2 et 2026.12.1 (103 au départ ; 2 échecs
  sous 2026.12 sur `main`, dus aux tests), ruff, hassfest.
- E2E HA ↔ Go ↔ simulateur (réseau Docker interne, comme la CI) : réussi.
- Image Docker construite localement (version inscrite dans le binaire) ;
  non démarrée sur cet hôte (port 8554 de la production).

## Relecture indépendante

Corrigés : renvoi TURN bloqué après une erreur réseau passagère (drapeau levé
avant l'envoi ; désormais seulement après un envoi réussi ou un refus 4xx) ;
miniature vide quand le sous-flux tombe entre deux interrogations (repli sur
le flux principal). Non retenus, faute de cas réel : migration de deux
déplacements Frigate en attente croisés ; description « Aucune personne »
reçue avant que la revue liste l'objet (Frigate décrit un objet après l'avoir
rattaché à sa revue).

## Alerte sans phrase de l'IA (signalée le 11/12)

Notification « Garage — person » à 06:58. **Réel** (API Frigate en lecture
seule) : l'événement de 7 s n'a aucune description, comme les autres passages
courts du garage ; seuls deux passages de 14–15 s en ont une. **Code Frigate
0.18.4** (`data_processing/post/object_descriptions.py`) : la demande
anticipée part à la 10e mise à jour d'un objet en mouvement, et la demande de
fin n'existe qu'avec `tracked_object_end: true`. La configuration recommandée
par `docs/frigate.md` le désactivait : un passage court n'était jamais
décrit, l'intégration n'avait rien pour remplacer « person ». Doc corrigée
(`tracked_object_end: true`). Production (autorisée) : clé changée le 11/12 à
07:15 par `PUT /api/config/set` (seule différence sémantique vérifiée, copie
de la configuration précédente gardée hors du dépôt), Frigate redémarré
(36 s), trois caméras reparties. À confirmer sur le prochain passage court.

## Renommage et changement d'adresse (demandés le 11/12)

- **Nom du flux** (décidé le 11/12) : à l'ajout, `netvue_<numéro de série>`
  (minuscules, hors `[a-z0-9]` → `_`, 100 caractères au plus, jamais `…_sd`)
  si la recherche du pont a trouvé la caméra, sinon `netvue_<IPv4 avec _>`
  (`…_2` si pris). Le nom ne change plus ensuite, ni avec l'adresse ni avec le
  nom : c'est ce qui garde Frigate branché. Aucun renommage automatique
  (choix de l'utilisateur) : un renommage ultérieur réécrit Frigate en direct
  et coupe tout autre lecteur, et il fallait pour être sûr une écriture unique,
  un verrou et la prise en compte de tous les lecteurs (version écrite, revue,
  puis retirée). Les trois caméras de production sont renommées à la main au
  déploiement. Bout en bout HA ↔ pont Go ↔ simulateurs : flux nommés d'après
  le numéro du simulateur, y compris pour une IPv4 saisie.
- **Renommer dans HA** (Reconfigurer, ou page de l'appareil : `name_by_user`)
  change le nom des alertes, du journal et le `friendly_name` de la caméra
  dans Frigate. Frigate 0.18.4 n'a pas d'API pour renommer une caméra
  (**code Frigate**) ; changer sa clé détacherait enregistrements et entités.
  `PUT /api/config/set` avec `requires_restart: 0` remplace la configuration
  de l'API sans redémarrer : vérifié contre un Frigate 0.18.4 jetable hors
  réseau (YAML réécrit au seul champ, `/api/config` à jour, 0 redémarrage).
  Déclenché au chargement (message `frigate/available` retenu) et au
  renommage d'un appareil. Production : noms identiques dans HA et Frigate,
  rien ne sera écrit au déploiement (registre HA lu, autorisé).
- **Changement d'IPv4** : le numéro de série lu par le pont (découverte LAN,
  paramètre 0 de `A=8`) est retenu dans la sous-entrée. Une session
  « indisponible » (3 échecs) ou un autre numéro à l'adresse déclenche une
  recherche `POST /api/v1/discovery`, au plus toutes les 5 min ; la caméra
  trouvée ailleurs prend la nouvelle adresse (sous-entrée et `unique_id`,
  libérés d'abord pour un échange) ; une adresse d'une caméra qui reste n'est
  jamais prise. La réconciliation arrête d'abord les sessions périmées : un
  échange se règle en un passage (le pont refuse un nom de flux déjà servi).
  L'appareil garde le numéro de sa caméra. **Reconfigurer** efface le numéro
  (réappris à l'adresse donnée : autre caméra ou caméra remplacée) ; une
  caméra connue trouvée ailleurs n'est plus proposée à l'ajout (doublon
  évité). Testé hors ligne (déplacement, échange, caméra introuvable, adresse
  occupée, session arrêtée, reconfiguration, formulaire d'ajout) ; numéros présents et uniques
  sur les trois caméras réelles (statut et découverte du pont lus en
  production, valeurs non relevées).

## État final

Fusionné dans `main` (PR #3) et déployé en production le 11/12 (autorisé) :

- pont mis à jour par l'API Portainer, image seule (Frigate épinglé, non
  redémarré) ;
- intégration 0.18.0 installée à la main, HA arrêté ;
- trois flux renommés à la main en `netvue_<numéro>` : sous-entrées
  (`stream_name`, `serial_number`, `frigate_host` retiré, version mineure 2,
  donc pas de migration 2.2) et chemins des caméras et de go2rtc dans la
  configuration de Frigate, puis Frigate redémarré.

**Réel** : le pont annonce sa version et la révision 1, et HA ne lève aucune
réparation. À la première réconciliation de HA, le pont recrée les trois
sessions sous leur nouveau nom, sans reconnexion. Frigate lit les trois flux
à 5 i/s sans erreur ; go2rtc a ses nouvelles sources.

## Limites et validations à faire

- Réel : TURN en 4G après une relance du pont ; migration 2.2 automatique
  (non exercée : production renommée à la main) ; latence des miniatures
  `_sd` (attente d'une image-clé, un FFmpeg par miniature) et gain CPU ;
  appareil du pont ; état « Direct refusé » sur une vraie `A=11`.
- Rupture visible : l'attribut `wifi_signal_level` du capteur de diagnostic
  disparaît (à signaler dans les notes de version).
- Changement d'adresse : non essayé en réel ; suivi par HA seulement (HA
  arrêté, le pont rappelle l'ancienne adresse) ; une caméra remplacée par une
  autre à la même adresse est cherchée toutes les 5 min jusqu'à un
  **Reconfigurer** ; si une caméra prend l'adresse d'une autre qui
  reste éteinte, rien ne bouge et le flux de cette dernière montre la
  première. Un nom affiché changé dans Frigate seul est remplacé par celui de
  HA au chargement suivant. Le suivi croit la découverte LAN, non
  authentifiée, comme tout le protocole (clé locale annoncée en clair par la
  découverte et renvoyée en clair au login, **APK**) : un appareil du LAN peut
  annoncer le numéro d'une caméra perdue et recevoir sa session, comme il peut
  déjà usurper son adresse. Aucune session authentifiée ne prouverait
  l'identité ; garde-fous : IPv4 privée validée, adresse d'une autre caméra
  configurée jamais prise, avertissement au journal, une recherche par 5 min.
- Une caméra ajoutée sans que la recherche du pont la trouve garde un nom
  d'adresse.
- `A=11` avant l'ACK LIVE est traitée comme fatale (**Go**) ; seul `P=[2]` en
  REPLAY a été observé en réel : une `A=11` non fatale ferait boucler la
  session (**Hypothèse** à écarter en réel).
- Dependabot ne se prouve qu'une fois poussé ; il ne suit ni `HA_IMAGE`, ni
  l'image Frigate de `go-stack.yaml`, ni la directive `toolchain`.
- Réglages d'image : retournement et exposition dynamique ont des commandes
  LAN `Q6`/`Q7` dans l'APK (**APK**), mais `Q6` n'a jamais répondu
  (**Réel**, phase 71). L'APK officielle 5.27.0 a été retéléchargée
  (SHA-256 identique à la phase 1) ; sa décompilation attend l'autorisation
  d'installer Java et jadx. Vision nocturne : aucune commande LAN trouvée,
  cloud probable (**Hypothèse forte**) ; luminosité non prise en charge
  (`isBrightnessAdjustable=false`).
