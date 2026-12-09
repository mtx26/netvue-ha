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
| 🧪 | Métadonnées LAN | Série, firmware, capacités, SSID et niveau de signal exposés et testés hors ligne ; présence réelle des champs et compatibilité d'autres modèles à vérifier |
| 💡 | Informations appareil supplémentaires | Étudier modèle, version matérielle, MAC, IP Wi-Fi/Ethernet, propriétaire et état cloud ; sources et faisabilité locale à vérifier, sans dépendance cloud obligatoire |
| 🧪 | Configurateur Home Assistant | Pages Caméra et Paramètres globaux (TURN). Les caméras restent sélectionnables sans entité disponible ; tests synthétiques validés. Essai sur l’installation réelle nécessaire |
| 🔄 | Reprise réseau multi-caméra | Supervision Go et reprise testées synthétiquement ; signalisation ICE et détection de blocage vidéo corrigées. Reprise TCP validée une fois sur Entrée ; validation navigateur réelle, pertes Wi-Fi, tests HA complets, charge et déploiement restent à consolider ([phase 69](../findings/phase69-fiabilite-connexion.md)) |
| 🧪 | Fluidité après congestion | Le pont détecte les images-clés seules, renvoie le `Q3` et expose la cadence (`frame_rate`). Testé hors ligne ; sur les deux caméras en local, retour à 12 i/s en 2,6 à 12,5 s après une congestion de 15 s (objectif de 10 s non tenu dans un essai : silence vidéo de la caméra). Déploiement et mesure sur 48 h (moins de 5 % des segments sous 3 i/s) à faire ([phase 72](../findings/phase72-fluidite-congestion.md)) |
| 🧪 | Qualité HD et sous-flux SD | Deux sessions par caméra : flux principal 1080p, sous-flux 360p `_sd` lu par Frigate. Testé hors ligne ; deux sessions réelles simultanées validées en local, congestion comprise. Déploiement, charge CPU, disque et Wi-Fi à mesurer ; miniatures HA sur le sous-flux à faire ([phase 73](../findings/phase73-nouvelle-architecture.md)) |
| 🧪 | Pont = caméra IP standard | Le pont sert ses flux en RTSP (8554) avec backchannel ONVIF pour le micro ; direct et micro par le go2rtc de HA ; Frigate lit ces flux pour la détection et l'enregistrement ; WebRTC du pont, MediaMTX et enregistrement maison archivés. Testé hors ligne de bout en bout ; déployé le 08/12. Sur caméra réelle : flux HD et SD connectés, son émis par le backchannel RTSP entendu sur le haut-parleur (micro de la caméra coupé pendant la parole, en alternat). À valider dans un vrai navigateur, sur iPhone et à distance ([phase 73](../findings/phase73-nouvelle-architecture.md)) |
## 2. Audio

| État | Fonctionnalité | Objectif |
|---|---|---|
| ✅ | Talkback natif Home Assistant | La caméra déclare `two_way_audio` : avec la préversion Labs de HA 2026.11 et en HTTPS, le lecteur natif offre le micro, relayé par le go2rtc de HA vers le backchannel RTSP du pont. Validé en réel le 09/12 dans le navigateur et sur iPhone ; cartes et panneau maison archivés en 0.5.0 ([archive](../archive/ha-cards/README.md)). La caméra annonce une parole en alternat (`canTalk` sans `canTwoWay`) ([phase 73](../findings/phase73-nouvelle-architecture.md)) |

## 3. Détection, enregistrement et relecture

| État | Fonctionnalité | Objectif |
|---|---|---|
| 🧪 | Frigate | Frigate remplace l'IA et l'enregistrement maison (archivés dans `archive/ai/` et `archive/nvr/`) : détection sur le sous-flux `_sd`, enregistrement et relecture par événements sur le flux principal, exports, captures, intégration HA par MQTT (Mosquitto existant). Service et configuration de départ dans la stack ; essai local borné sur caméra réelle (5 i/s, ~10 ms par inférence OpenVINO, 5–9 % d'un cœur). Déployé le 08/12 (garage, jardin). Netvue Local propose chaque caméra à Frigate une fois par son API, d'après l'assistant de Frigate (testé hors ligne contre une fausse API et un Frigate 0.18.4 jetable, pas encore en production). Micro de la carte par le go2rtc de Frigate à valider ; zones et notifications à régler dans Frigate ([phase 73](../findings/phase73-nouvelle-architecture.md)) |

## 4. Expérience utilisateur

| État | Fonctionnalité | Objectif |
|---|---|---|
| ⬜ | Dashboard | Centraliser les informations |
| 💡 | Refaire le readme | Mettre à jour le fichier README avec les informations actuelles sur le projet et les fonctionnalités implémentées |
| 💡 | Mettre à jour la documentation | Refaire tous les fichiers de documentation pour refléter les informations actuelles sur le projet et les fonctionnalités implémentées |
| 💡 | Vérification du changement d'heure | S'assurer que le système gère correctement les changements d'heure et que les événements et statistiques sont correctement horodatés |
|    | pouvoir zommer                                   |                                                                                                                                      |
|    | probleme de fleche en mode plein ecrant en mode paysage                                                                                                                                                                                          |                                                                                                                                      |
|    | rearange le block de camere pour quil se mettre un a coté de lautre si y'a la place mais 2 max par ligne                                                                                                                                                                                                                                                  |                                                                                                                                      |
|    |                                                                                                                                                                                                                                                                                                                                                           |                                                                                                                                      |

## Règles de suivi

- Mettre à jour les états après chaque développement.
- Distinguer implémentation et validation réelle.
- Ajouter une fonctionnalité lorsqu'un nouveau besoin apparaît.
- Éviter les fonctionnalités redondantes.
- Conserver les décisions techniques détaillées dans les documents adaptés.
- Utiliser cette roadmap comme référence pour les prochaines phases.
