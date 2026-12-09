# Phase 74 — Configuration native Home Assistant et wiki

## Objectif

Remplacer la configuration maison de Netvue Local (une entrée par caméra,
TURN dans des « Paramètres globaux » gardés dans un stockage privé à part)
par une configuration native HA 2026.11, simple et conforme aux bonnes
pratiques ; refaire la documentation en wiki clair.

## Décisions

- **Une entrée « Netvue Bridge »** (`single_config_entry`, `integration_type:
  hub`, `VERSION = 2`). L'ID de clé et le jeton TURN se saisissent à
  l'installation (facultatifs) et se changent par **Reconfigurer** ; ils sont
  vérifiés (pont joignable, pont accepte, Cloudflare délivre des
  identifiants) et stockés dans `entry.data`, comme le font les intégrations
  HA pour leurs secrets.
- **Chaque caméra est une sous-entrée** (`camera`, data `{host}`, unique_id =
  host) : bouton **Ajouter une caméra** (découverte LAN du pont et saisie libre
  dans un même formulaire), **Reconfigurer** (nom, IPv4), **Supprimer**.
- **Un seul coordinateur par pont**, source de vérité : `GET /api/v1/status`
  pour toutes les caméras, ajout des caméras manquantes (et renvoi de TURN :
  pont redémarré), arrêt des sessions non configurées, jamais de relance
  implicite d'une session en échec, sonde RTSP de chaque flux, identifiants
  TURN rafraîchis au même rythme.
- **Décharger ou recharger ne coupe plus les sessions du pont** (Frigate les
  lit) ; seule la suppression les arrête. Les opérations du pont étant
  idempotentes et réconciliées à chaque mise à jour, le mécanisme
  d'« incertitude » (générations, ajout/suppression incertains) et le
  déchargement protégé contre l'annulation ont été supprimés.
- **Migration automatique** des entrées par caméra (≤ 0.5) dans
  `migration.py` (à supprimer quand plus aucune installation ne l'utilise) :
  chaque ancienne entrée devient une sous-entrée de même identifiant, donc
  mêmes unique_id, appareils, entity_id et historique ; TURN repris de
  l'ancien Store, entités retirées supprimées. L'entrée pont est la première
  entrée active ; les caméras désactivées sont fusionnées actives
  (avertissement). Une clé TURN que le pont tenait de son environnement
  (`GET /webrtc/config` activé, jeton inconnu de HA) déclenche une réparation
  « Clé TURN non reprise », effacée dès qu'un jeton est configuré.
- Vérification TURN du formulaire : en cas d'échec après l'envoi au pont, le
  pont reçoit de nouveau les réglages précédents (désactivé à la création).
- Bonnes pratiques ajoutées : `data_description`, erreurs et exceptions
  traduites, `PARALLEL_UPDATES`, diagnostics téléchargeables (clé, jeton, IP,
  série, SSID masqués), journalisation une seule fois des indisponibilités,
  `strings.json` en anglais identique à `translations/en.json`.
- Wiki dans `docs/` (accueil `docs/README.md`, installation, utilisation HA,
  accès distant, Frigate, dépannage, fonctionnement, pont, tests) ;
  `deployment/go-portainer.md`, `docs/architecture.md`,
  `docs/development.md` et `docs/refactor-progress.md` fusionnés puis
  supprimés. Faits périmés corrigés dans les docs protocole (ouverture de la
  parole après 200 ms de voix, restitution au haut-parleur confirmée).

## Tests

- 62 tests HA (78 sous-tests) (harnais HA réel 2026.11.2 et faux pont, image Docker de la
  CI) : flux pont et caméra, reconfiguration, suppression, réconciliation,
  redémarrage du pont, TURN (expiration, panne, réponse invalide),
  diagnostics (y compris pont injoignable), Frigate (caméra supprimée
  pendant l'ajout), métadonnées, migration v1 → v2 (entrée désactivée, clé
  TURN d'environnement).
- E2E HA ↔ pont Go ↔ simulateur en réseau Docker interne (copie locale de
  l'étape CI) : découverte, échec d'authentification diagnostiqué, reprise
  explicite, image décodée, deux caméras, suppression de l'intégration.
- ruff (règles de la CI).

## État final et limites

- Implémenté et testé hors ligne ; **pas encore essayé sur l'installation
  réelle** (migration des deux caméras de production comprise).
- Changer l'IPv4 d'une caméra change le nom de son flux : Frigate n'est pas
  mis à jour automatiquement.
- Les variables `NETVUE_CLOUDFLARE_TURN_*` du pont sont écrasées par la
  configuration de HA à chaque démarrage.
- Une revue indépendante (netvue-reviewer) a été traitée : retour arrière
  TURN, diagnostics sans pont, migration (entrée désactivée, clé
  d'environnement), garde Frigate, ordre d'installation de l'entrée, faux pont
  fidèle au Go (POST idempotent, 409).
