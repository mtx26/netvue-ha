# Phase 76 — Sortie structurée de l'IA de Frigate

Date : 2026-12-11. Périmètre : configuration GenAI de Frigate (documentée dans
`docs/frigate.md`), alertes de Netvue Local (0.18.0 → 0.19.0). Aucune caméra
contactée. Essais sur des passages réels enregistrés, avec la clé Gemini de
production, une requête à la fois.

## Objectif

Ne plus décider d'une alerte d'après une phrase. Jusqu'ici, une description
commençant par « Livraison » faisait sonner, et « Aucune personne » retirait
l'alerte. Ces deux informations deviennent des champs d'une réponse JSON
imposée par un schéma, et la description elle-même doit être plus juste.

## Décisions

- **Description par personne en JSON.** Frigate (0.18.4) fusionne les
  `runtime_options` du fournisseur dans `GenerateContentConfig` de Gemini.
  `response_mime_type: application/json` et `response_json_schema` imposent
  `{person, delivery, description}`, sans modifier Frigate. Le SDK de l'image
  (google-genai 1.58) accepte ce schéma, `propertyOrdering` compris.
- **Résumés par activité de Frigate (`review.genai`) écartés.** Ils ne sont
  produits qu'à la fin de l'activité, sans champ « personne visible », avec
  un prompt imposé.
- **Prompt v5.** Il dit au modèle que le détecteur se trompe, sans affirmer
  qu'il y a une personne. Il définit chaque champ, avec « en cas de doute,
  false » pour `delivery`. Sa phrase est courte : geste et objets nommés, sans
  genre, vêtements, décor inutile ni absences.
- **Intégration.** `read_description` lit la réponse, et seuls de vrais
  booléens comptent :
  - `person` absent ou mal formé vaut vrai : un doute ne retire jamais une
    alerte ;
  - `delivery` absent vaut faux, et une livraison n'est jamais retirée ;
  - un texte simple, par exemple corrigé à la main dans l'Explorer, s'affiche
    sans drapeaux.
- **Ordre de déploiement.** L'intégration 0.19.0 d'abord, puis la
  configuration de Frigate. Une version plus ancienne afficherait le JSON
  brut. Entre les deux, les livraisons ne sonnent pas et les fausses
  détections ne sont pas retirées.

## Modifications

- `alerts.py` :
  - `read_description` remplace les conventions `DELIVERY` et `NOBODY` ;
  - un objet où l'IA voit enfin une personne sort de l'ensemble « sans
    personne ». Avant, il y restait, et l'alerte pouvait être retirée à tort
    quand un autre objet sans personne la rejoignait.
- `docs/frigate.md` : schéma et prompt v5 dans la configuration, règles des
  alertes, schéma Mermaid, limites (JSON visible dans l'Explorer, second
  fournisseur pour `review.genai`).

## Tests

Hors ligne : 133 tests HA réussis (image `netvue-ha-test`, `--network none`).
Ils couvrent :

- la lecture de la réponse (15 cas : booléens mal formés, contradiction,
  texte simple, JSON incomplet) ;
- les livraisons, retraits et journal sur la réponse JSON ;
- l'affichage d'un texte simple ;
- le correctif de l'objet vu enfin avec une personne.

Essais du prompt : 50 passages réels (28 vraies personnes, 20 fausses
détections, 2 douteux exclus du score). Les images ont été reconstituées
comme celles de `create_thumbnail` de Frigate et envoyées à
`gemini-3.5-flash-lite` avec une réflexion `low`.

| | Fausses détections écartées | Vraies personnes gardées | Fausses livraisons | Défauts du texte | Longueur médiane | Latence médiane |
|---|---|---|---|---|---|---|
| v0 (prompt texte actuel) | 19/20 | 28/28 | 0 | absences 3, « visible » 2, chien et enfant inventés | 76 | 3,1 s |
| v2 | 20/20 (2 essais) | 28/28 (2 essais) | 1 au 2ᵉ essai (passant) | vêtements, genre | 57 | — |
| v4 | 20/20 | 27/28 (silhouette infrarouge manquée 2 fois sur 2) | 0 | — | 56 | — |
| v5 (retenue) | 20/20 | 28/28 | 0 | vêtements une fois, chien du n° 36 | 56 | 1,6 s |

**Livraison réelle du 09/12, 11:07 (garage).** Au premier envoi, celui qui
fait sonner, v0 a mal écrit « Livraison » 2 fois sur 3 : l'alerte n'aurait
pas sonné. v5 a renvoyé `delivery: true` 6 fois sur 6.

**Prompt plus ancien.** Un prompt qui affirmait la présence d'une personne
en a inventé une sur 12 des 18 fausses détections.

**Stabilité entre deux essais.** Décisions (`person`, `delivery`)
identiques sur 49 passages sur 50 pour v2, sur 50 sur 50 pour v4.

## État final

Code et documentation : testés hors ligne. Release 0.19.0 et configuration
de Frigate en production : pas encore faites, chacune sur autorisation.
Validation réelle à faire : premières descriptions JSON, fausses détections
retirées, prochaine vraie livraison.

## Limites

- Les images d'essai sont reconstituées depuis les enregistrements : proches
  de celles de Frigate, mais pas identiques.
- Une seule livraison réelle : c'est un premier test positif, pas une mesure.
- Les fausses détections d'essai sont peu variées : brouillard et voiture
  sombre.
- v5 n'a été essayé qu'une fois sur les 50 passages.
- Les passants dans la rue (caméra de l'entrée) sont décrits comme « dans le
  jardin ». C'est aux zones de Frigate de les écarter.
- Les `runtime_options` valent pour toutes les requêtes de ce fournisseur.
