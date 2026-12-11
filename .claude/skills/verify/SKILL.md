---
name: verify
description: Vérifie localement les changements du dépôt Netvue avec les contrôles rapides de la CI (gofmt, go vet/test/-race, ruff, pytest HA, tests de la carte, actionlint, config Portainer), choisis selon les fichiers modifiés. À utiliser avant d'affirmer qu'un changement fonctionne, avant un commit et pendant une revue. `full` ajoute -race complet et fuzzing court.
argument-hint: "[quick|full] [--base <ref>]"
---

# Vérification locale

Lancer depuis la racine du dépôt, avec un timeout Bash de 600000 ms :

```bash
bash .claude/skills/verify/check.sh $ARGUMENTS
```

- Sans argument (`quick`) : zones touchées par les changements non commités
  (fichiers non suivis inclus), ou toutes les zones si rien n'a changé.
- `--base origin/main` : zones touchées par la branche depuis `origin/main`.
- `full` : toutes les zones, `go test -race ./...` et fuzz `10000x` par cible.
  Environ 25 minutes : le lancer en arrière-plan (`run_in_background`).
- Les tests d'intégration Go (FFmpeg, MediaMTX, E2E) ne tournent qu'en CI.
- Sans Python local avec Home Assistant, ruff et pytest tournent dans l'image
  `netvue-ha-test` (à construire selon `docs/testing.md`, `NETVUE_HA_IMAGE`
  pour une autre) ; sans compilateur C, `-race` tourne dans l'image Go du
  `Dockerfile` (déjà téléchargée, hors réseau).

Le script n'affiche que les échecs, puis un résumé `ok` / `FAIL` / `skip`.

## Interpréter

- `FAIL` : lire la sortie, corriger la cause, relancer la même commande.
- `skip` ou tests ignorés : l'étape n'a pas prouvé le comportement ; le dire.
- `note` : intégration Go, image Docker, rendu de la stack Portainer et E2E
  HA↔Go ne tournent qu'en CI ; ne pas les déclarer vérifiés localement.
- Ne jamais affirmer « vérifié » avec un `FAIL`, une étape `skip` pertinente
  ou une zone modifiée non couverte. Un échec préexistant reste un échec :
  le signaler avec la commande qui le reproduit, sans le masquer.
