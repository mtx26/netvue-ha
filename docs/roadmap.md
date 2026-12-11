# Netvue Bridge — Roadmap

## Objectif

Développer une passerelle locale Netvue vers RTSP et Home Assistant,
fiable, performante, modulaire et simple à installer.

## États

- ✅ Terminé et validé
- 🧪 Implémenté, validation réelle nécessaire
- 🔄 En développement
- ⬜ À faire
- 💡 À étudier
- Les travaux terminés sont retirés des tableaux ; les lignes restantes sont
  les développements ou validations encore nécessaires.

## 1. Fiabilité et intégration

| État | Fonctionnalité | Objectif |
|---|---|---|
| 🧪 | Métadonnées LAN | Série, firmware, capacités et SSID exposés et testés hors ligne ; présence réelle des champs et compatibilité d'autres modèles à vérifier. Niveau de signal Wi-Fi retiré en phase 75 : toujours 0 sur les trois caméras réelles, donc inexploitable |
| 💡 | Informations appareil supplémentaires | Étudier modèle, version matérielle, MAC, IP Wi-Fi/Ethernet, propriétaire et état cloud ; sources et faisabilité locale à vérifier, sans dépendance cloud obligatoire |
| 🧪 | Configurateur Home Assistant | Configuration native 0.6.0 : une entrée Netvue Bridge (clé et jeton TURN saisis à l'installation, vérifiés auprès du pont et de Cloudflare, modifiables par Reconfigurer), caméras en sous-entrées (recherche LAN ou IPv4, reconfiguration, suppression), HA source de vérité pour le pont, diagnostics, migration automatique des entrées par caméra. Phase 75 : nom de flux enregistré dans chaque caméra (migration 2.2 qui garde les noms lus par Frigate), réparations HA (pont trop ancien, caméra refusée par Frigate), appareil « Netvue Bridge » avec capteur de connectivité et version du pont, caméra suivie par son numéro de série quand son IPv4 change (deux caméras qui échangent leurs adresses comprises), flux nommé à l'ajout d'après le numéro de série, nom de HA donné aux alertes et au nom affiché dans Frigate. Implémenté et testé hors ligne (renommage aussi contre un Frigate 0.18.4 jetable) ; changement d'IPv4 réel à essayer. Déployé en production le 11/12 (0.18.0) : trois flux renommés à la main d'après le numéro de série, relus par Frigate, pont en révision 1 sans réparation ; migration 2.2 automatique non exercée en réel (remplacée par ce renommage) ([phase 74](../findings/phase74-config-native-ha-et-wiki.md), [phase 75](../findings/phase75-audit-correctifs-simplification.md)) |
| 🔄 | Reprise réseau multi-caméra | Supervision Go et reprise testées synthétiquement ; détection de blocage vidéo corrigée. Reprise TCP validée une fois sur Entrée ; pertes Wi-Fi, tests HA complets et charge restent à consolider ([phase 69](../findings/phase69-fiabilite-connexion.md)) |
| 🧪 | Fluidité après congestion | Le pont détecte les images-clés seules, renvoie le `Q3` et expose la cadence (`frame_rate`). Testé hors ligne ; sur les deux caméras en local, retour à 12 i/s en 2,6 à 12,5 s après une congestion de 15 s (objectif de 10 s non tenu dans un essai : silence vidéo de la caméra). Déploiement et mesure sur 48 h (moins de 5 % des segments sous 3 i/s) à faire ([phase 72](../findings/phase72-fluidite-congestion.md)) |
| 🧪 | Qualité HD et sous-flux SD | Deux sessions par caméra : flux principal 1080p, sous-flux 360p `_sd` lu par Frigate. Testé hors ligne ; deux sessions réelles simultanées validées en local, congestion comprise. État du sous-flux exposé (statut du pont, capteur « Détection Frigate indisponible ») ; une session en échec et le sous-flux sont relancés chaque minute ; le pont garde ses caméras et les relance à son redémarrage, et Swarm le relance sans limite avec contrôle de santé (testé hors ligne). Charge CPU, disque et Wi-Fi à mesurer ; qualité « SD seulement » par caméra pour un Wi-Fi faible : une session 360p servie sous les deux noms (testé hors ligne) ; miniatures HA prises sur le sous-flux quand une taille est demandée (testé hors ligne, latence et gain CPU à mesurer en réel) ([phase 73](../findings/phase73-nouvelle-architecture.md)) |
| 🧪 | Fiabilité du pont (phase 75) | Accès distant TURN rétabli automatiquement après un redémarrage du pont (perdu jusque-là jusqu'au redémarrage de HA) ; arrêt du serveur RTSP détecté (le pont sort pour être relancé) ; erreur caméra `A=11` signalée aussitôt (« Direct refusé par la caméra ») ; journaux attribués à chaque caméra et flux ; version du pont dans `/api/v1/status` ; Go 1.26.12 (0 vulnérabilité connue atteinte). Testé hors ligne (unitaires, `-race`, intégration, E2E HA↔Go synthétique) ; à valider après déploiement : TURN en 4G après une relance du pont ([phase 75](../findings/phase75-audit-correctifs-simplification.md)) |
| ✅ | Pont = caméra IP standard | Le pont sert ses flux en RTSP (8554) avec backchannel ONVIF pour le micro ; direct et micro par le go2rtc de HA ; Frigate lit ces flux ; WebRTC du pont, MediaMTX et enregistrement maison archivés. Déployé le 08/12 ; flux HD et SD connectés sur caméra réelle ; accès distant par TURN validé en 4G le 09/12 (vidéo et micro) ([phase 73](../findings/phase73-nouvelle-architecture.md)) |

## 2. Audio

| État | Fonctionnalité | Objectif |
|---|---|---|
| ✅ | Talkback natif Home Assistant | La caméra déclare `two_way_audio` : avec la préversion Labs de HA 2026.11 et en HTTPS, le lecteur natif offre le micro, relayé par le go2rtc de HA vers le backchannel RTSP du pont. Validé en réel le 09/12 dans le navigateur et sur iPhone, sur le LAN et en 4G par TURN ; son entendu sur le haut-parleur, micro de la caméra coupé pendant la parole ; cartes et panneau maison archivés en 0.5.0 ([archive](../archive/ha-cards/README.md)). La caméra annonce une parole en alternat (`canTalk` sans `canTwoWay`) ([phase 73](../findings/phase73-nouvelle-architecture.md)) |

## 3. Détection, enregistrement et relecture

| État | Fonctionnalité | Objectif |
|---|---|---|
| 🧪 | Frigate | Frigate remplace l'IA et l'enregistrement maison (archivés dans `archive/ai/` et `archive/nvr/`) : détection sur le sous-flux `_sd`, enregistrement et relecture par événements sur le flux principal, exports, captures, intégration HA par MQTT (Mosquitto existant). Service et configuration de départ dans la stack ; essai local borné sur caméra réelle (5 i/s, ~10 ms par inférence OpenVINO, 5–9 % d'un cœur). Déployé le 08/12 (garage, jardin). Netvue Local propose chaque caméra à Frigate une fois par son API, l'une après l'autre avec un seul rechargement, d'après l'assistant de Frigate (testé hors ligne contre une fausse API et un Frigate 0.18.4 jetable, pas encore en production). Micro de la carte par le go2rtc de Frigate à valider ; alertes, nouvelles ou promues depuis une détection, envoyées aux téléphones choisis dans les options du pont, filtrées par caméra, objet, plage horaire (ou maison vide hors plage) et délai entre deux alertes du même objet toutes caméras, livraisons et fausses détections signalées par la réponse JSON de l'IA (champ `delivery` et un booléen par type d'objet), livraisons toujours sonnées ([phase 76](../findings/phase76-ia-sortie-structuree.md), testé hors ligne, à valider en réel), objets que l'IA ne voit pas étiquetés `fausse alerte` dans Frigate pour masquer leurs vidéos sans rien supprimer, masquées par l'option `frigate.exclude_sub_labels` de la carte du fork (8.2.0-hd.4, installée le 11/12 ; testé hors ligne, à valider en réel), objets décrits, réponse JSON et prompt de l'IA réglés dans Frigate d'après l'option **Objets** (0.21.0, testé hors ligne et sur un Frigate 0.18.4 jetable, à valider en réel ; seul le prompt des personnes est validé sur les caméras), texte remplacé par la description de l'IA générative de Frigate si elle est configurée, caméras reconnues par leur nom réel dans Frigate, absence de MQTT signalée dans les options et le journal (testé hors ligne, à valider en réel) ; alertes réécrites en phase 75 sans perte de fonction, alerte « caméra hors ligne » envoyée une seule fois par coupure même après un rechargement (testé hors ligne) ; zones à régler dans Frigate ([phase 73](../findings/phase73-nouvelle-architecture.md)) |

## 4. Expérience utilisateur

| État | Fonctionnalité | Objectif |
|---|---|---|
| ⬜ | Dashboard | Centraliser les informations |
| 🧪 | Refaire le readme | README réécrit (présentation, schéma, démarrage rapide, lien vers le wiki) ; relecture par l'utilisateur à faire |
| 🧪 | Mettre à jour la documentation | Wiki dans `docs/` (accueil, installation, utilisation HA, accès distant, Frigate, dépannage, fonctionnement, pont, tests) ; guides redondants fusionnés. Copie vers le wiki GitHub et relecture par l'utilisateur à faire |
| 💡 | Réglages d'image des caméras | Retournement et exposition dynamique : commandes LAN de « plugins » (`Q6`/`Q7`) présentes dans l'APK, mais `Q6` jamais répondu en réel. Étape 1 : format exact par décompilation de l'APK 5.27.0 (téléchargée et vérifiée, décompilateur à autoriser) ; étape 2 : essai réel réversible sur une caméra, avec autorisation. Vision nocturne : cloud seulement (très probable) ; luminosité : non prise en charge (`isBrightnessAdjustable=false`) |
| 💡 | Add-on Home Assistant et image arm64 | Installation en un clic sous HA OS (Raspberry Pi, HA Green) ; reporté |
| 💡 | Vérification du changement d'heure | S'assurer que le système gère correctement les changements d'heure et que les événements et statistiques sont correctement horodatés |

## Règles de suivi

- Mettre à jour les états après chaque développement.
- Distinguer implémentation et validation réelle.
- Ajouter une fonctionnalité lorsqu'un nouveau besoin apparaît.
- Éviter les fonctionnalités redondantes.
- Conserver les décisions techniques détaillées dans les documents adaptés.
- Utiliser cette roadmap comme référence pour les prochaines phases.
