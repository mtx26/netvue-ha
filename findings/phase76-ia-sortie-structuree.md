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

## Suite : verdict selon le type d'objet, IA réglée depuis HA (0.21.0)

Demande : l'étiquette doit rester juste si d'autres objets (voiture, chien)
sont suivis et décrits, et l'IA doit suivre la sélection d'objets faite dans
HA, sans réglage à la main dans Frigate. Le schéma JSON de Gemini est fixé au
niveau du fournisseur : en 0.20.0, une voiture décrite répondait `person`
faux, était étiquetée `fausse alerte`, sa phrase ignorée, et comptait comme
une personne non vue.

- **Verdict = champ du nom du type** (`person`, `car`…), absent → pas de
  verdict (phrase affichée, ni retrait ni étiquette). Écarté : un champ
  générique « l'objet est vraiment là », qui changeait le format des
  personnes.
- **Type lu dans `frigate/events`** : le message de description de Frigate
  0.18.4 ne porte que `type`, `id`, `description` et `camera` (vérifié dans
  `frigate/comms/dispatcher.py`) ; Frigate publie l'objet avant de le faire
  décrire. Mémoire des 100 derniers types, toutes caméras (production : au
  plus 20 objets en 5 min). Type inconnu seulement si HA redémarre entre le
  dernier message sur l'objet et sa description : pas de verdict, même pour
  une fausse personne (écart assumé avec 0.20.0).
- **Alertes de personnes décidées par leurs personnes seules** : la
  description d'un autre objet ne les fait ni sonner, ni sortir de l'attente,
  ni revenir après un retrait ; une voiture jamais décrite ne garde plus une
  alerte dont la personne est fausse (changement voulu).
- **IA réglée par Netvue Local** (décisions de Matis) : objets = option
  **Objets** des alertes, vide = tous ceux que Frigate suit sur les caméras
  Netvue ; `objects.genai.objects`, booléens obligatoires du
  `response_json_schema` et **un seul prompt** `objects.genai.prompt` (avec
  `{label}`, une ligne par objet, règles de la personne reprises du prompt
  v5, pièges « voiture, tas de bois, sac » dans la seule ligne `person`) ;
  `object_prompts` supprimés, Frigate les préférant. Écrit à chaque
  chargement, à chaque démarrage de Frigate et dès que l'option **Objets**
  change (l'enregistrement des options ne recharge pas l'entrée : écouteur
  limité à cette option), seulement si différent.
- **Gardes** : rien n'est écrit sans fournisseur Gemini au rôle
  `descriptions` (format 0.17 à fournisseur unique compris) ni sans caméra
  Netvue à `objects.genai.enabled` ; un fournisseur qui sert aussi le chat,
  ou une caméra à `review.genai`, est laissé tel quel avec un avertissement,
  la réponse JSON les casserait.
- **Frigate 0.18.4, vérifié dans son code puis sur un Frigate jetable hors
  réseau, en écoutant son canal interne** (`ConfigSubscriber("config/")`) :
  `config/set` avec `update_topic: config/genai` recharge le fournisseur
  (nouveau `required` reçu) ; `config/cameras/*/object_genai` ne publie
  rien (`CameraConfig` n'a pas cet attribut), d'où
  `config/cameras/*/objects`, qui envoie à chaque caméra son `ObjectConfig`
  avec les nouveaux objets, `object_prompts` vide et le nouveau prompt ; sans
  redémarrage. Une liste est remplacée, un dictionnaire fusionné, une valeur
  vide supprime la clé (une clé absente ferait échouer l'appel) : toute clé
  lue dans l'ancien schéma et absente du nouveau est supprimée, à toute
  profondeur. Sans cela, une clé ajoutée à la main dans une propriété (cas
  trouvé sur le Frigate jetable) faisait réécrire le schéma à chaque
  synchronisation. Frigate formate le prompt (`format(**event)`) : accolades
  doublées dans un type saisi. nginx garde les `GET /api` 5 s en cache :
  Netvue Local envoie `X-Cache-Bypass` pour lire ce qu'il vient d'écrire.
- **Revues indépendantes**, corrigées : la phrase d'une voiture refaisait
  sonner une alerte de personnes retirée ou terminait son attente
  (bloquant) ; topic `object_genai` sans effet sur les caméras (bloquant) ;
  options enregistrées sans synchronisation ; gardes chat, résumés de revue
  et objets non décrits ; lectures périmées du cache ; formulations de la
  doc, de la roadmap et des commentaires.
- **Tests** : verdict d'une voiture avec ou sans champ, type inconnu,
  messages `frigate/events` mal formés, alertes de personnes avec une voiture
  décrite ou jamais décrite, attente non terminée par une voiture ; réglages
  de l'IA (sélection ou objets suivis, retrait d'un objet et des clés
  ajoutées à la main, rien si déjà réglé, accolades, en-tête de cache,
  écriture dès l'enregistrement de l'option **Objets**, fournisseur absent,
  non Gemini, au format 0.17 ou partagé avec le chat ou les résumés,
  objets non décrits, refus de Frigate). Prompt des personnes : ligne
  `delivery` et règles de la phrase identiques au prompt v5 de la
  production ; pièges « voiture, tas de bois, sac » passés de
  l'introduction à la ligne `person` ; introduction (`{label}`), consigne
  d'ouverture de la phrase et dernière phrase (`({label})` au lieu de
  `person`) reformulées pour tous les objets. Écart calculé hors ligne sur
  la config de production : ces trois reformulations, la description du
  champ `description` du schéma, `object_prompts` supprimés.
- **Prompt 0.21.0 rejoué avec Gemini** (prompt et schéma générés par le
  code, images reconstituées comme en phase 76, une requête à la fois) :
  sur les 13 passages réels du 11/12 depuis 14:11 (2 vraies personnes, 11
  fausses détections), verdicts identiques 13 fois sur 13 à ceux du v5 en
  production, tous justes ; livraison du 09/12, `delivery` vrai 6 fois sur
  6 (3 envois en début de suivi, 3 en fin), comme le v5. Phrases
  équivalentes ; une plus juste (deux personnes, que le v5 comptait pour
  une). Latence médiane 2,1 s.
- **État** : testé hors ligne et sur Frigate 0.18.4 jetable (deux
  sélections, seconde synchronisation sans écriture) ; non publié.
  **Reste** : release 0.21.0, puis validation réelle ; lignes des objets
  autres que la personne jamais essayées avec Gemini. Au premier chargement,
  la production verra son schéma, son prompt et ses `object_prompts`
  réécrits.
