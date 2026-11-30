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

Lire `docs/roadmap.md` et les docs concernées avant une tâche importante.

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

## Environnement local (Windows)

- `.claude/settings.json` demande confirmation pour `ssh`, `scp`, `rsync`,
  `git push` et `docker stack|service|context` (production et caméras
  réelles), même en mode automatique ou bypass.
- Au démarrage de session, un hook relance `graphify update .` en
  arrière-plan (graphe à jour des changements faits hors de Claude).
- Un hook passe `gofmt -w` sur chaque fichier `.go` édité ; `core.autocrlf`
  fait signaler à `gofmt -l` les fichiers CRLF sans écart réel, `/verify`
  en tient compte.
- Tests HA : seul `.venv-webrtc` (Python 3.14) contient Home Assistant et
  `pytest-xdist` ; `/verify` le détecte (`NETVUE_HA_PYTHON` pour forcer).
- gopls charge le workspace en ~100 s : le premier appel LSP d'une session
  peut expirer (60 s) ; le relancer une fois.
- FFmpeg et MediaMTX Windows sont dans `tools/` (ignoré par Git) ;
  `/verify full` les utilise pour les tests d'intégration. `-race` fonctionne
  (CGO avec le gcc MSYS2).
