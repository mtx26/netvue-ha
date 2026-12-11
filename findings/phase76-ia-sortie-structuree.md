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
  - un texte simple (sans la réponse JSON) s'affiche sans drapeaux ; un
    texte réécrit dans l'Explorer n'atteint pas HA (voir la suite).
- **Livraison étiquetée.** Son texte commence par « Livraison : » (traduit) :
  elle peut sonner hors plage horaire, et la phrase du prompt v5 (« une
  personne dépose des colis ») ne dit pas forcément pourquoi.
- **Une personne vue n'est plus retirée.** Frigate décrit un objet deux fois
  (après 10 mises à jour, puis à la fin du suivi). Une personne vue par l'une
  des deux descriptions l'emporte, dans les deux ordres : rater une vraie
  personne coûte plus qu'une fausse alerte.
- **Ordre de déploiement.** L'intégration 0.19.0 d'abord, puis la
  configuration de Frigate. Une version plus ancienne afficherait le JSON
  brut. Entre les deux, les livraisons ne sonnent pas et les fausses
  détections ne sont pas retirées.

## Modifications

- `alerts.py` :
  - `read_description` remplace les conventions `DELIVERY` et `NOBODY` ;
  - l'ensemble des objets « sans personne » devient, par objet décrit, « l'IA
    y a-t-elle vu une personne ». Avant, un objet vu sans personne puis avec
    restait « sans personne », et l'alerte pouvait être retirée à tort quand un
    autre objet sans personne la rejoignait ; vu avec puis sans, elle l'était
    aussi ;
  - préfixe « Livraison : » / « Delivery: » d'une livraison, dans la langue
    de HA.
- `docs/frigate.md` : schéma et prompt v5 dans la configuration, règles des
  alertes, schéma Mermaid, limites (JSON visible et éditeur de l'Explorer,
  schéma appliqué à tout objet décrit, incompatibilité avec `review.genai`,
  qui passe par le même fournisseur).

## Tests

Hors ligne : 135 tests HA réussis (image `netvue-ha-test`, `--network none`).
Ils couvrent :

- la lecture de la réponse (15 cas : booléens mal formés, contradiction,
  texte simple, JSON incomplet) ;
- les livraisons, retraits et journal sur la réponse JSON ;
- l'affichage d'un texte simple ;
- le retrait sans phrase, l'étiquette de livraison (anglais, français) ;
- une personne vue l'emporte, dans les deux ordres de description.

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

**Livraison réelle du 09/12, 11:07 (garage).** Au premier envoi, v0 a mal
écrit « Livraison » 2 fois sur 3 : l'alerte n'aurait sonné qu'avec la
description de fin de suivi (correcte 3 fois sur 3), plus tard. v5 a renvoyé
`delivery: true` 6 fois sur 6.

**Descriptions déjà enregistrées en production** (relevé du 11/12, non
conservé) : une personne inventée sur 12 des 18 fausses détections. Rejoué en
laboratoire, le prompt actuel (v0) n'en invente qu'une sur 20 : ces
descriptions venaient sans doute d'une version antérieure du prompt
(hypothèse non vérifiée).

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

## Suite : fausses alertes étiquetées dans Frigate (0.20.0)

Demande : masquer dans le tableau de bord les vidéos de détection où l'IA ne
voit personne, sans rien supprimer. La carte Advanced Camera Card ne filtre
que par objet et par zone, et le verdict de l'IA n'était connu que de Netvue
Local.

- **Étiquette, pas suppression.** Un objet décrit avec `person` faux reçoit
  la sous-étiquette Frigate `fausse alerte` (langue de HA), même sans
  téléphone ; une description suivante qui voit une personne la retire, et
  elle ne revient plus, comme pour les alertes. Pas de réponse JSON, pas
  d'étiquette.
- **API vérifiée dans la source de Frigate 0.18.4** :
  `POST /api/events/<id>/sub_label`, corps `{"subLabel": "…"}` (100
  caractères au plus), `""` efface ; l'objet suivi et l'événement terminé
  sont mis à jour. Rôle admin demandé : le port interne 5005 de
  l'intégration n'a pas d'authentification. En production, ni reconnaissance
  faciale ni plaques : aucune autre sous-étiquette à écraser.
- **Revues non fiables.** Frigate ne recopie la sous-étiquette que dans une
  revue déjà close (l'objet y devient `person-verified`, suffixe ignoré par
  les alertes) et ne l'en retire jamais. La carte doit donc filtrer les
  objets suivis (événements), pas les revues.
- **Revue du diff** (relecteur indépendant), corrigée :
  - l'id de l'objet vient de MQTT : sans encodage, `../restart?` atteignait
    `POST /api/restart` (et `config/set`, qui écrit la configuration). Il
    est encodé en un seul segment de chemin ;
  - deux descriptions presque simultanées pouvaient arriver à Frigate dans
    le désordre et laisser masquée une vraie personne : les requêtes passent
    une à une, dans l'ordre des descriptions ;
  - « l'IA a vu une personne » n'est plus gardé qu'une fois, par objet, pour
    l'étiquette et les alertes ;
  - doc : un autre objet décrit (chien, voiture) serait étiqueté ; l'éditeur
    de description de Frigate ne publie rien sur MQTT, contrairement à ce
    que disait la doc.
  Gardé : l'étiquette dans la langue de HA, lisible dans Frigate.
- **Mémoire par objet** (100 derniers), perdue au redémarrage de HA et au
  rechargement de Netvue Local : une étiquette posée avant n'est plus
  retirée seule ; Frigate permet de la retirer à la main. Un échec de
  requête n'est pas retenté.
- **Tests** : 139 tests HA réussis hors ligne, dont l'étiquetage de bout en
  bout contre la fausse API Frigate (pose, retrait, personne vue gardée,
  livraison, texte simple, autre caméra), l'ordre des requêtes, l'id
  encodé et les refus de Frigate.
- **Carte** : option `frigate.exclude_sub_labels` du fork
  `advanced-camera-card` (branche `feat/exclude-sub-labels`, build
  `8.2.0-hd.4`, installé le 11/12) : clips et captures d'une sous-étiquette
  exclue retirés, page complétée par les événements suivants. Un clip affiché
  avant le verdict de l'IA reste visible jusqu'au rafraîchissement suivant.
- **Reste** : validation réelle (release 0.20.0 publiée).
