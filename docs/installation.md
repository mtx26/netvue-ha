# Installation

Cette page installe la chaîne complète : la stack Portainer (pont Go et
Frigate), l'intégration Home Assistant **Netvue Local** par HACS, puis les
caméras. Compter une quinzaine de minutes.

## 1. Prérequis

- Un nœud Docker Swarm Linux/amd64 sur le LAN des caméras, géré par
  Portainer, qui exécute aussi Home Assistant en **réseau host**.
- Home Assistant **2026.11** ou plus, avec go2rtc actif (c'est le cas avec
  `default_config:`).
- Ports locaux libres sur ce nœud : `8554` (RTSP du pont) et `8765` (API du
  pont), plus ceux de Frigate (voir [Frigate](./frigate.md)).
- Dépôt GitHub `mtx26/netvue-ha` public (HACS) et image
  `ghcr.io/mtx26/netvue-bridge-go` publique (Portainer la télécharge sans
  identifiants).

Aucun compte Netvue ni mot de passe caméra n'est demandé : le pont utilise la
clé que la caméra annonce sur le LAN.

## 2. Déployer la stack dans Portainer

1. **Swarm → Stacks → Add stack → Web editor**, coller le contenu de
   [deployment/go-stack.yaml](../deployment/go-stack.yaml).
2. Renseigner les variables :

   | Variable | Valeur |
   |---|---|
   | `NETVUE_NODE` | Nom du nœud Swarm qui héberge HA (visible dans Portainer) |
   | `NETVUE_SOURCE` | IPv4 LAN de ce nœud (`ip -4 address` sur le serveur), par exemple `192.168.10.10` |
   | `NETVUE_BRIDGE_IMAGE` | Facultatif : tag ou digest du pont à la place de `latest` |
   | `NETVUE_FRIGATE_IMAGE` | Facultatif : image Frigate ; par défaut Frigate 0.18.4 épinglé par son empreinte |

3. **Deploy the stack**. Aucun port publié n'est nécessaire.

La stack lance trois services sur ce nœud, en réseau host :

| Service | Rôle |
|---|---|
| `netvue-bridge` | Pont Go : API `127.0.0.1:8765`, flux RTSP `127.0.0.1:8554` (0,5 CPU, 512 Mo max) |
| `frigate-init` | Écrit une fois la configuration de départ de Frigate |
| `frigate` | Détection et enregistrement (voir [Frigate](./frigate.md)) |

Ne saisissez **aucun** identifiant TURN dans Portainer : ils se règlent dans
Home Assistant, qui les envoie au pont.

## 3. Installer Netvue Local avec HACS

1. **HACS → Intégrations → ⋮ → Dépôts personnalisés** : ajouter
   `https://github.com/mtx26/netvue-ha`, catégorie **Intégration**.
2. Installer **Netvue Local**, puis redémarrer Home Assistant.

## 4. Configurer l'intégration

1. **Paramètres → Appareils et services → Ajouter une intégration → Netvue
   Local**. Une seule entrée **Netvue Bridge** peut exister.
2. Le formulaire propose **ID de la clé TURN** et **Jeton API TURN**.
   Laissez-les vides pour un usage sur le LAN uniquement ; pour le micro et la
   vidéo hors du domicile, voir [Accès distant](./acces-distant.md).
3. À la validation, l'intégration vérifie que le pont répond (sinon :
   « Pont Netvue injoignable ») et, si TURN est renseigné, que les deux champs
   sont remplis, que le pont accepte la clé et que Cloudflare délivre des
   identifiants.

## 5. Ajouter les caméras

Sur la page de l'intégration, cliquer **Ajouter une caméra**. Le formulaire
lance une recherche sur le LAN par le pont et liste les caméras trouvées qui
ne sont pas encore configurées ; on peut aussi taper l'IPv4 privée d'une
caméra. Donner un nom (par exemple « Entrée ») et valider : la session démarre
aussitôt.

Vérifier ensuite l'image de l'entité caméra, le capteur **Caméra indisponible**
(`off`) et le **Diagnostic caméra** (voir
[Utilisation dans Home Assistant](./home-assistant.md)).

## 6. Brancher Frigate

Frigate démarre sans caméra ni MQTT. Suivre sa
[mise en route](./frigate.md#mise-en-route) : broker MQTT, intégration MQTT de
HA, intégration Frigate puis, au choix, alertes sur les téléphones.

## Mettre à jour

- **Pont et Frigate** : `latest` ne met pas à jour une stack déjà déployée.
  Dans Portainer, mettre à jour la stack en activant **Re-pull image**. Pour
  figer une version, utiliser comme `NETVUE_BRIDGE_IMAGE` le digest indiqué
  dans le résumé du workflow de publication.
- **Netvue Local** : mettre à jour dans HACS puis redémarrer Home Assistant.
- Mettre à jour la stack et l'intégration ensemble quand les notes de version
  le demandent.

### Passage à la version 0.6.0 de l'intégration

Avant la 0.6.0, chaque caméra était une entrée séparée et TURN se réglait dans
des « Paramètres globaux ». La migration est **automatique** au premier
démarrage : les anciennes entrées deviennent des caméras de l'entrée Netvue
Bridge, en gardant entités, `entity_id`, historique, tableaux de bord et le
jeton TURN enregistré dans HA. Deux cas demandent une action :

- **Clé TURN fournie au pont par ses variables d'environnement**
  (`NETVUE_CLOUDFLARE_TURN_*`) : HA ne peut pas la relire. Une réparation
  « Clé TURN non reprise » apparaît dans **Paramètres > Réparations** ;
  saisir la clé et le jeton dans **Netvue Bridge > Reconfigurer** la fait
  disparaître.
- **Caméra désactivée** : elle redevient active dans l'entrée Netvue Bridge
  (un avertissement le signale dans le journal). La supprimer si elle ne sert
  plus.

## Versions et vérification

Le [workflow CI](../.github/workflows/ci.yml) teste le Go et l'intégration HA,
puis publie sur `main` l'image `latest` et le tag `sha-<commit>`. HACS suit la
branche par défaut, ou une release GitHub si elle existe.

Pour vérifier le rendu de la stack sans rien déployer, depuis la racine du
dépôt :

```sh
NETVUE_NODE=validation-node \
NETVUE_SOURCE=192.0.2.10 \
docker stack config -c deployment/go-stack.yaml
```

Cette commande vérifie l'interpolation, pas l'accès au registre ni le
démarrage des services.

## Migration depuis l'ancienne stack (avant la phase 73)

À ne lire que si la stack contenait encore MediaMTX ou l'IA maison.

- Mettre à jour ensemble la stack et l'intégration : l'ancienne intégration
  appelle des routes WebRTC, IA et d'enregistrement que le pont n'a plus.
- Portainer ne supprime pas les services retirés du fichier : cocher **Prune
  services** au déploiement, ou supprimer à la main `mediamtx`,
  `recordings-init`, `protected-recordings-init`, `netvue-ai` et
  `netvue-ai-init`. Sinon l'ancien MediaMTX garde le port 8554 et le pont ne
  démarre pas (il attend jusqu'à 30 s que le port se libère).
- Les anciens volumes restent sur le nœud : `recordings` (enregistrements
  maison et ancien fichier `.netvue-settings.json`, qui contient le jeton TURN
  en clair), `recordings-protected` et `netvue-ai-config`. Les supprimer efface
  définitivement ces données : récupérer d'abord les vidéos à garder. Si
  `recordings` est gardé, envisager de changer de clé TURN.
- Retirer des tableaux de bord les cartes `custom:netvue-*`, qui n'existent
  plus, et les remplacer par des cartes caméra de HA. Les automatisations qui
  utilisaient les déclencheurs ou événements IA de Netvue Local sont à refaire
  avec Frigate.

## Voir aussi

- [Utilisation dans Home Assistant](./home-assistant.md)
- [Accès distant (TURN)](./acces-distant.md)
- [Frigate](./frigate.md)
- [Dépannage](./depannage.md)
