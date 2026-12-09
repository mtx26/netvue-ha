# Wiki Netvue Bridge

Accueil de la documentation : par où commencer selon ce que vous voulez
faire. **Netvue Bridge** rend des caméras Netvue (Vigil) utilisables
localement, sans cloud, dans Home Assistant et Frigate.

## Utilisateur

| Page | Pour… |
|---|---|
| [Installation](./installation.md) | Déployer la stack Portainer, installer Netvue Local par HACS, ajouter les caméras, mettre à jour |
| [Utilisation dans Home Assistant](./home-assistant.md) | Gérer les caméras, comprendre les entités et le diagnostic, regarder et parler, créer une alerte |
| [Accès distant (TURN)](./acces-distant.md) | Utiliser le micro et la vidéo hors du domicile avec Cloudflare TURN |
| [Frigate](./frigate.md) | Détection d'objets, enregistrement et relecture |
| [Dépannage](./depannage.md) | Trouver la cause d'un problème à partir du symptôme, lire les journaux |

## Développeur

| Page | Pour… |
|---|---|
| [Fonctionnement](./fonctionnement.md) | Comprendre l'architecture, le cycle de vie d'une caméra, la vidéo, le son et le micro, la sécurité |
| [Pont Go](./bridge.md) | Commandes `serve`/`run`/`test`/`talk`, API HTTP, serveur RTSP, limites vidéo |
| [Tests et développement](./testing.md) | Compiler, lancer les tests Go et HA (y compris avec Docker), simulateur, CI |
| [Roadmap](./roadmap.md) | Ce qui est fait, testé, validé en réel ou à faire |
| [Schémas UML](../uml/README.md) | Diagrammes d'architecture et de séquence |
| [AGENTS.md](../AGENTS.md) | Règles de contribution communes |

Les rapports détaillés de chaque phase sont dans [findings/](../findings/).

## Référence protocole

| Page | Contenu |
|---|---|
| [Protocole LAN Netvue](./netvue-protocol.md) | Faits établis, preuves et limites du protocole |
| [Spécification du client LAN](./netvue-lan-client-spec.md) | De quoi reconstruire un client : enveloppe, découverte, login, LIVE, médias, micro |
| [Connexions et reconnexions](./netvue-connections-and-reconnection.md) | Délais, chien de garde, reconnexions, TURN |
| [Observations historiques](./observations.md) | Constats initiaux sur les caméras et pistes non démontrées |

Ces pages distinguent ce qui est confirmé par l'analyse de l'application,
observé sur une caméra réelle, choisi par l'implémentation Go ou seulement
supposé.

## Glossaire

| Terme | Sens |
|---|---|
| Pont | Le programme Go `netvue-bridge`, seul à parler le protocole Netvue ; il sert chaque caméra en RTSP comme une caméra IP |
| Session | Connexion supervisée du pont à une caméra (découverte, login, LIVE) ; chaque caméra en a deux |
| Flux principal | `rtsp://127.0.0.1:8554/netvue_…` : 1080p, son, micro |
| Sous-flux `_sd` | `…_sd` : 360p sans son, lu par Frigate pour la détection |
| Backchannel | Voie retour RTSP (norme ONVIF) par laquelle un lecteur envoie le micro à la caméra |
| go2rtc | Serveur média intégré à Home Assistant (et à Frigate) qui lit le RTSP et le sert au navigateur en WebRTC |
| TURN | Relais réseau (ici Cloudflare) qui transporte le média WebRTC quand le navigateur ne peut pas joindre directement le serveur |
| Frigate | NVR open source : détection d'objets, enregistrement, relecture |
| Entrée Netvue Bridge | L'unique entrée de configuration de l'intégration dans HA ; chaque caméra en est une sous-entrée |
