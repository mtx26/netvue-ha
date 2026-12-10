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
| 🧪 | Configurateur Home Assistant | Configuration native 0.6.0 : une entrée Netvue Bridge (clé et jeton TURN saisis à l'installation, vérifiés auprès du pont et de Cloudflare, modifiables par Reconfigurer), caméras en sous-entrées (recherche LAN ou IPv4, reconfiguration, suppression), HA source de vérité pour le pont, diagnostics, migration automatique des entrées par caméra. Implémenté et testé hors ligne ; essai sur l'installation réelle (migration de garage et jardin) à faire ([phase 74](../findings/phase74-config-native-ha-et-wiki.md)) |
| 🔄 | Reprise réseau multi-caméra | Supervision Go et reprise testées synthétiquement ; détection de blocage vidéo corrigée. Reprise TCP validée une fois sur Entrée ; pertes Wi-Fi, tests HA complets et charge restent à consolider ([phase 69](../findings/phase69-fiabilite-connexion.md)) |
| 🧪 | Fluidité après congestion | Le pont détecte les images-clés seules, renvoie le `Q3` et expose la cadence (`frame_rate`). Testé hors ligne ; sur les deux caméras en local, retour à 12 i/s en 2,6 à 12,5 s après une congestion de 15 s (objectif de 10 s non tenu dans un essai : silence vidéo de la caméra). Déploiement et mesure sur 48 h (moins de 5 % des segments sous 3 i/s) à faire ([phase 72](../findings/phase72-fluidite-congestion.md)) |
| 🧪 | Qualité HD et sous-flux SD | Deux sessions par caméra : flux principal 1080p, sous-flux 360p `_sd` lu par Frigate. Testé hors ligne ; deux sessions réelles simultanées validées en local, congestion comprise. État du sous-flux exposé (statut du pont, capteur « Détection Frigate indisponible ») ; une session en échec et le sous-flux sont relancés chaque minute ; le pont garde ses caméras et les relance à son redémarrage, et Swarm le relance sans limite avec contrôle de santé (testé hors ligne). Charge CPU, disque et Wi-Fi à mesurer ; qualité « SD seulement » par caméra pour un Wi-Fi faible : une session 360p servie sous les deux noms (testé hors ligne) ; miniatures HA sur le sous-flux à faire ([phase 73](../findings/phase73-nouvelle-architecture.md)) |
| ✅ | Pont = caméra IP standard | Le pont sert ses flux en RTSP (8554) avec backchannel ONVIF pour le micro ; direct et micro par le go2rtc de HA ; Frigate lit ces flux ; WebRTC du pont, MediaMTX et enregistrement maison archivés. Déployé le 08/12 ; flux HD et SD connectés sur caméra réelle ; accès distant par TURN validé en 4G le 09/12 (vidéo et micro) ([phase 73](../findings/phase73-nouvelle-architecture.md)) |

## 2. Audio

| État | Fonctionnalité | Objectif |
|---|---|---|
| ✅ | Talkback natif Home Assistant | La caméra déclare `two_way_audio` : avec la préversion Labs de HA 2026.11 et en HTTPS, le lecteur natif offre le micro, relayé par le go2rtc de HA vers le backchannel RTSP du pont. Validé en réel le 09/12 dans le navigateur et sur iPhone, sur le LAN et en 4G par TURN ; son entendu sur le haut-parleur, micro de la caméra coupé pendant la parole ; cartes et panneau maison archivés en 0.5.0 ([archive](../archive/ha-cards/README.md)). La caméra annonce une parole en alternat (`canTalk` sans `canTwoWay`) ([phase 73](../findings/phase73-nouvelle-architecture.md)) |

## 3. Détection, enregistrement et relecture

| État | Fonctionnalité | Objectif |
|---|---|---|
| 🧪 | Frigate | Frigate remplace l'IA et l'enregistrement maison (archivés dans `archive/ai/` et `archive/nvr/`) : détection sur le sous-flux `_sd`, enregistrement et relecture par événements sur le flux principal, exports, captures, intégration HA par MQTT (Mosquitto existant). Service et configuration de départ dans la stack ; essai local borné sur caméra réelle (5 i/s, ~10 ms par inférence OpenVINO, 5–9 % d'un cœur). Déployé le 08/12 (garage, jardin). Netvue Local propose chaque caméra à Frigate une fois par son API, l'une après l'autre avec un seul rechargement, d'après l'assistant de Frigate (testé hors ligne contre une fausse API et un Frigate 0.18.4 jetable, pas encore en production). Micro de la carte par le go2rtc de Frigate à valider ; alertes, nouvelles ou promues depuis une détection, envoyées aux téléphones choisis dans les options du pont, filtrées par caméra, objet, plage horaire (ou maison vide hors plage) et délai entre deux alertes du même objet toutes caméras, livraisons repérées par la description IA et toujours sonnées, texte remplacé par la description de l'IA générative de Frigate si elle est configurée, caméras reconnues par leur nom réel dans Frigate, absence de MQTT signalée dans les options et le journal (testé hors ligne, à valider en réel) ; zones à régler dans Frigate ([phase 73](../findings/phase73-nouvelle-architecture.md)) |

## 4. Expérience utilisateur

| État | Fonctionnalité | Objectif |
|---|---|---|
| ⬜ | Dashboard | Centraliser les informations |
| 🧪 | Refaire le readme | README réécrit (présentation, schéma, démarrage rapide, lien vers le wiki) ; relecture par l'utilisateur à faire |
| 🧪 | Mettre à jour la documentation | Wiki dans `docs/` (accueil, installation, utilisation HA, accès distant, Frigate, dépannage, fonctionnement, pont, tests) ; guides redondants fusionnés. Copie vers le wiki GitHub et relecture par l'utilisateur à faire |
| 💡 | Vérification du changement d'heure | S'assurer que le système gère correctement les changements d'heure et que les événements et statistiques sont correctement horodatés |
| 💡 | Zoom | Pouvoir zoomer dans l'image de la caméra |
| 💡 | Flèches en plein écran paysage | Corriger le problème de flèche en mode plein écran en orientation paysage |
| 💡 | Disposition des caméras | Placer les blocs caméra côte à côte quand la place le permet, deux par ligne au maximum |

## Règles de suivi

- Mettre à jour les états après chaque développement.
- Distinguer implémentation et validation réelle.
- Ajouter une fonctionnalité lorsqu'un nouveau besoin apparaît.
- Éviter les fonctionnalités redondantes.
- Conserver les décisions techniques détaillées dans les documents adaptés.
- Utiliser cette roadmap comme référence pour les prochaines phases.
