@AGENTS.md

# Claude Code

Règles communes : `AGENTS.md`, importé ci-dessus. Ce fichier ne contient que
ce qui est propre à Claude Code.

## Outils du projet

| Besoin | Outil |
|---|---|
| Localiser du code, ses relations | `graphify query/path/explain`, puis LSP gopls pour le Go (`findReferences`, `goToDefinition`, `incomingCalls`) |
| Vérifier un changement | `/verify` (contrôles CI choisis selon les fichiers modifiés), `/verify full` avant un changement à risque |
| Question ou changement protocole/médias | agent `netvue-protocol` (lecture seule, preuves graduées) |
| Revue indépendante | agent `netvue-reviewer` ; `/code-review` pour une chasse aux bugs supplémentaire |
| Documentation d'une bibliothèque (gortsplib, pion, HA…) | skill `find-docs` |

## Workflows

- **Debugging** : `superpowers:systematic-debugging`. Reproduire d'abord par
  un test (simulateur `netvuetest`, injection de pannes, fuzz, `-race`),
  localiser la première étape où le comportement diverge, confier les
  hypothèses protocole/vidéo à `netvue-protocol`. Corriger la cause, garder
  le test de non-régression, `/verify`.
- **Implémentation** : chercher l'existant (graphify, LSP, dépendances,
  `find-docs`) avant d'écrire ; REUSE → REPLACE → SIMPLIFY → IMPLEMENT ;
  `superpowers:test-driven-development` quand le comportement est testable.
  `superpowers:brainstorming` et `superpowers:writing-plans` seulement si la
  conception est ouverte ou la tâche multi-étapes, pas pour un correctif
  localisé. Puis `/verify`, `netvue-reviewer`, docs et roadmap.
- **Refactoring** : caractériser le comportement par des tests avant de
  modifier ; trouver tous les appelants avec LSP `findReferences` ; petites
  étapes vérifiées ; supprimer l'ancien code ; `/simplify` sur le diff ;
  `/verify full`.
- **Revue** : `netvue-reviewer` sur le diff, dans un contexte vierge. Traiter
  ses retours avec `superpowers:receiving-code-review` : vérifier chaque
  constat avant de l'appliquer.

## Environnement : le serveur

Le dépôt est développé sur le serveur Linux qui fait aussi tourner la
production : pile Portainer `netvue` (pont, Frigate) et Home Assistant
(conteneur `homeassistant`).

- Aucune règle de `.claude/settings.json` ne demande confirmation : les
  autorisations d'`AGENTS.md` (production, caméras réelles, publication)
  reposent sur l'agent seul.
- Ne jamais lancer `netvue-bridge serve` ni `netvue-sim` sur l'hôte : le pont
  de production tient le port RTSP 8554 et le simulateur prendrait le port de
  découverte 36868. Tests réseau dans des conteneurs `--network none` ou sur
  un réseau Docker interne.
- Go, `gofmt` et `gopls` dans `~/.local/bin` : `go vet` et `go test` sur
  l'hôte. Pas de compilateur C : `/verify` saute `-race`, à lancer dans
  l'image Go du `Dockerfile` (cache de modules monté en lecture seule,
  `GOTOOLCHAIN=local`, `GOPROXY=off`). Le FFmpeg de l'hôte n'est pas fiable
  pour les tests d'intégration : ils font foi en CI.
- Pas de Python avec Home Assistant sur l'hôte : `/verify` échoue aux étapes
  HA et pile Portainer ; lancer `ruff` et `pytest` dans l'image
  `netvue-ha-test:local`
  ([docs/testing.md](docs/testing.md#tests-home-assistant)).
- Hooks : `graphify update .` au démarrage de session, `gofmt -w` sur chaque
  `.go` édité, et `pre-commit` (`core.hooksPath=.githooks`, déjà réglé) qui
  monte la révision du pont.
- Production en lecture passive : statut du pont
  `127.0.0.1:8765/api/v1/status`, API interne de Frigate `127.0.0.1:5005`,
  `docker service logs`. HA installe Netvue Local par son Marketplace, qui
  suit les versions publiées sur GitHub : livrer une version, c'est publier
  la release `vX.Y.Z`, pas copier les fichiers.
