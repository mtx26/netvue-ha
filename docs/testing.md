# Tests et développement

Cette page explique comment compiler, tester et contribuer. Aucun compte
Netvue ni caméra réelle n'est nécessaire : tout repose sur le simulateur
synthétique ci-dessous, des ports éphémères et des réseaux isolés. Ces tests
ne prouvent ni la compatibilité matérielle ni la stabilité prolongée ;
expurger les journaux avant de les partager.

## Démarrer

Go 1.26+ et, pour l'intégration HA, Python ≥ 3.14.2 (ou Docker). Depuis la
racine :

```sh
git config core.hooksPath .githooks   # une fois par clone
go build ./cmd/netvue-bridge
go test ./...
```

Le hook `pre-commit` augmente de un la révision du pont (`revision` dans
`internal/manager/http.go` et `BRIDGE_REVISION` dans l'intégration) au premier
commit qui modifie son code depuis `origin/main` : une fois par version, sans
autre action. Sans hook, la CI refuse le changement et dit quoi augmenter.

Organisation du code : [Fonctionnement](./fonctionnement.md). Règles de
contribution (ordre REUSE → REPLACE → SIMPLIFY → IMPLEMENT, tests,
protocole, sécurité) : [AGENTS.md](../AGENTS.md).

| Catégorie | Emplacement | Outils requis |
|---|---|---|
| Go (unitaires, concurrence, fuzzing) | `internal/`, `cmd/` | Go 1.26+ |
| Home Assistant | `tests/ha/`, `tests/test_home_assistant_*.py` | Python ≥ 3.14.2 |
| Bout en bout | `tests/e2e/`, `internal/netvue/*_integration_test.go`, `tests/ha_go_e2e_synthetic.py` | FFmpeg (+ Docker pour HA↔Go) |
| Endurance et performances | `internal/manager/endurance_test.go`, workflow `endurance.yml` | Go |

## Tests Go

```sh
go test ./...
go test -race ./...
go vet ./...
```

Les tests qui exigent FFmpeg sont ignorés (`SKIP`) s'il est absent. Variables :
`NETVUE_TEST_FFMPEG`, `NETVUE_TEST_FFPROBE`. Avec `NETVUE_REQUIRE_INTEGRATION=1`, un outil manquant
devient un échec : c'est le mode de la CI.

Les tests `tests/e2e` compilent la passerelle une seule fois en local.
`NETVUE_TEST_GO_BRIDGE` permet de fournir un exécutable déjà construit :
la CI utilise `/ci/netvue-bridge`, sans installer Go dans le conteneur HA.
Un chemin explicitement configuré mais invalide fait échouer le test.

Fuzzing natif (toutes les cibles `Fuzz*`, durée par cible) :

```sh
bash scripts/ci/fuzz.sh 10s
go test ./internal/netvue -run='^$' -fuzz='^FuzzParseDatagram$' -fuzztime=30s
```

## Tests Home Assistant

```sh
python -m pip install -r tests/requirements-homeassistant.txt   # Python ≥ 3.14.2
python -m pytest tests/ha tests/test_home_assistant_integration.py -q
```

`requirements-homeassistant.txt` épingle la version minimale supportée
(`hacs.json`), `requirements-homeassistant-2026.12.txt` la dernière version
testée ; chaque fichier reprend les versions de dépendances de sa version de HA
(`package_constraints.txt`).

Sans environnement Python local, utiliser l'image HA de la CI (Home Assistant
et ses dépendances déjà installés) :

```sh
cat > /tmp/Dockerfile.netvue-ha <<'DOCKERFILE'
FROM ghcr.io/home-assistant/home-assistant:2026.11.2
RUN pip install --no-cache-dir pytest==9.2.0 ruff==0.14.6
DOCKERFILE
docker build -t netvue-ha-test -f /tmp/Dockerfile.netvue-ha /tmp
docker run --rm --network none -v "$PWD:/repo" -w /repo \
  -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python netvue-ha-test \
  -m pytest -q -p no:cacheprovider tests/ha tests/test_home_assistant_integration.py \
  tests/test_portainer_config.py
```

`--network none` garantit qu'aucun test ne sort de la machine ; les tests
n'écoutent que sur la boucle locale du conteneur.

`tests/ha/harness.py` démarre un vrai `HomeAssistant` par test (dossier
temporaire, aucun listener, aucun accès à une HA de production) avec un faux
gestionnaire HTTP local. C'est l'unique système de fixtures.
`pytest-homeassistant-custom-component` n'est pas utilisé : sa dernière version
exige `homeassistant==2026.2.3` et échoue à l'import avec 2026.11.2. À
réévaluer à chaque montée de version HA.

Couverture : entrée Netvue Bridge et TURN, ajout de caméra (découverte LAN,
saisie), reconfiguration, validation, entités, image caméra, disponibilité,
panne du gestionnaire, rechargement, suppression, réconciliation avec le pont,
direct et micro laissés au go2rtc de HA avec le TURN du pont, migration des
entrées antérieures à la 0.6.0, Frigate, diagnostics.

## Simulateur Netvue

Package Go [`internal/netvue/netvuetest`](../internal/netvue/netvuetest) :
découverte UDP, authentification par clé, TCP, sélection LIVE, vidéo H.264,
audio AAC, talkback, paquets incorrects, coupures (`Drop`), changements de
résolution, plusieurs instances indépendantes. Fixtures déterministes. Dans un
test Go, l'importer directement ; hors Go (HA E2E), utiliser le binaire :

```sh
go build -o netvue-sim ./tests/simulator/netvue-sim
```

## Bout en bout

```sh
export NETVUE_REQUIRE_INTEGRATION=1 NETVUE_TEST_FFMPEG=$(which ffmpeg)
go test -race -count=1 ./tests/e2e/ ./internal/netvue/
```

`tests/e2e` vérifie pont → lecteur RTSP (vidéo et audio décodables,
synchronisation, reconnexion, changement de résolution, nettoyage), l'isolation
d'une panne entre deux caméras et le micro par backchannel RTSP → Go → AAC → caméra (directions
`1 → 3 → 1`) sans nouvelle authentification ni sélection LIVE. Ces tests
servent sur le port local 8554, qui doit être libre.

Le scénario HA → Go → caméras simulées → RTSP → HA
(`tests/ha_go_e2e_synthetic.py`) s'exécute dans des conteneurs sur un réseau
Docker `--internal` ; la séquence de commandes de référence est le job
`integration` de [ci.yml](../.github/workflows/ci.yml).
L'injection HTTP d'une panne (`/fault-next/{stage}/{fault}`) coupe toujours la
session courante : une nouvelle authentification est attendue avant la panne,
y compris pour une panne média. Une reconnexion supplémentaire après une erreur
fatale reste un échec.

## Endurance

Workflow [endurance.yml](../.github/workflows/endurance.yml) (nuit ou
`workflow_dispatch`, jamais sur PR) : race répété sur la suite générale, fuzzing
long (`fuzztime`) et tests d'endurance multi-caméra répétés. Les tests
`TestManagerEndurance` sont exclus du job race général et restent exécutés par
le job multi-caméra, sans supprimer de scénario. En local :

```sh
go test -race -run '^TestManagerEndurance' -count=10 ./internal/manager
```

## Interpréter les erreurs

- `SKIP` en local : outil manquant, relancer avec les variables ci-dessus.
- `SKIP` ou échec « required » en CI : un outil d'intégration a disparu, le test
  n'a pas réellement tourné.
- Échec `-race` : course de données ; le rapport donne les deux piles.
- Un fuzz en échec écrit son entrée dans `testdata/fuzz/…` : la relancer avec
  `go test`, corriger, conserver le fichier comme test de régression.
- La CI rapide utilise `10000x` plutôt qu'un délai pour éviter l'échec
  intermittent du lanceur Go à l'expiration du fuzzing
  ([golang/go#76901](https://github.com/golang/go/issues/76901)).
  Les erreurs restent bloquantes et le fuzzing long conserve sa durée.
- Tests E2E : la sortie du simulateur et du bridge est incluse dans le log.

## Docker et déploiement

`Dockerfile` construit l'image du pont ; `.dockerignore` limite le contexte
aux sources Go requises. `tests/test_portainer_config.py` protège les
principaux réglages de sécurité de la stack (pont et Frigate). Le rendu de la
stack sans déploiement est décrit dans
[Installation](./installation.md#versions-et-vérification).

## Ce que vérifie la CI

[ci.yml](../.github/workflows/ci.yml), jobs parallèles : `bridge_revision`
(code du pont modifié → `revision` augmentée, `BRIDGE_REVISION` de
l'intégration égale ; [script](../scripts/ci/bridge_revision.sh), aussi lancé
par `/verify` contre `origin/main` et, pour augmenter, par le hook
`pre-commit`), `go` (test, race, vet,
build, fuzz 10 000 exécutions par cible, actionlint, `govulncheck`), `ha`
(ruff + pytest, sous HA 2026.11 et 2026.12), `build` + `integration`
(binaires compilés une fois ; RTSP/FFmpeg, backchannel/audio, E2E ; aucun `SKIP`
toléré), `docker` (image construite, démarrée, `/api/v1/status`, rendu de la
stack Portainer sans déploiement). `publish` n'a lieu que sur `main` après
succès de tous les jobs ; jamais sur PR, aucun déploiement automatique.

Sur une PR, les jobs `build`, `integration` et `docker` sont ignorés uniquement
si tous les fichiers modifiés sont sous `docs/`, `findings/` ou `README.md`.
Tout autre changement, ainsi que chaque push sur `main` et lancement manuel,
conserve la validation complète avant publication. Les tests Go et HA rapides
restent exécutés sur chaque PR.

`govulncheck` échoue si du code appelé est touché par une vulnérabilité
connue, y compris de la bibliothèque standard de la version de Go installée
depuis `go.mod` : une nouvelle publication peut donc faire échouer la CI sans
changement du dépôt. [Dependabot](../.github/dependabot.yml) propose chaque
semaine une PR groupée par écosystème (actions, modules Go, images du
`Dockerfile`, pytest) ; Home Assistant et ses dépendances épinglées, l'image
Frigate et la version de Go de `go.mod` se mettent à jour à la main (pour
l'image `golang`, Dependabot ne propose que les correctifs).

## Voir aussi

- [Pont Go : commandes et API](./bridge.md)
- [Fonctionnement](./fonctionnement.md)
- [Accueil du wiki](./README.md)
