# Installer Netvue Bridge

## Prérequis

- Un nœud Swarm Linux/amd64 sur le LAN, avec Home Assistant dans le même réseau
  host.
- Les ports locaux `8554` (RTSP du pont) et `8765` (API) disponibles, ainsi que
  ceux de Frigate (§ 5).
- Dépôt GitHub public pour installer l'intégration avec HACS.
- Image `ghcr.io/mtx26/netvue-bridge-go` publique pour que Portainer la
  télécharge sans authentification.

La stack lance le pont Go et Frigate. L'API et le RTSP du pont écoutent sur
`127.0.0.1`, en TCP, sans authentification distincte ; les processus partageant
le réseau host peuvent y accéder.

## 1. Ajouter la stack

Dans Portainer, ouvrir **Swarm → Stacks → Add stack → Web editor** et coller
le contenu de [go-stack.yaml](./go-stack.yaml).

| Variable | Valeur |
|---|---|
| `NETVUE_NODE` | Nom du nœud Swarm qui héberge HA |
| `NETVUE_SOURCE` | IPv4 LAN locale de ce nœud |
| `NETVUE_BRIDGE_IMAGE` | Facultatif : tag ou digest Go à la place de `latest` |
| `NETVUE_FRIGATE_IMAGE` | Facultatif : image Frigate ; par défaut Frigate 0.18.4 épinglé par son empreinte |

Le paquet GHCR du pont doit être public ou accessible au registre configuré
dans Portainer.

Les paramètres TURN se configurent dans **Home Assistant → Paramètres →
Appareils et services → Netvue → Configurer**.

Le nom du nœud figure dans Portainer ; l'IPv4 est visible avec `ip -4 address`
sur le serveur. Cliquer sur **Deploy the stack**. Aucun port publié
supplémentaire n'est nécessaire.

## 2. Installer Netvue Local avec HACS

Dans Home Assistant, ouvrir **HACS → Intégrations → ⋮ → Dépôts personnalisés**.
Ajouter `https://github.com/mtx26/netvue-ha` avec la catégorie **Intégration**,
puis installer **Netvue Local** et redémarrer Home Assistant.

## 3. Ajouter une caméra

Dans Home Assistant, choisir **Paramètres → Appareils et services → Ajouter
une intégration → Netvue Local**, puis saisir le nom et l'IPv4 de la caméra.
La session démarre immédiatement. Vérifier l'image, le capteur RTSP et le
capteur de session. Le bouton de reprise lance une nouvelle tentative.

Le [guide Netvue Local](../custom_components/netvue_local/README.md) décrit
les entités et le dépannage.

## 4. Facultatif : utiliser le micro à distance avec Cloudflare TURN

Garde ton URL HTTPS et ton tunnel Cloudflare actuels. Le tunnel transporte
Home Assistant et la signalisation WebRTC. **Cloudflare Realtime TURN**,
un service distinct, relaie l'image, le son et le micro (servis par le go2rtc
de Home Assistant) quand le navigateur ne peut pas le joindre directement. Rien à changer dans le DNS, rien
à installer sur le téléphone, aucun port à ouvrir sur la box. Le RTSP et
l'API du pont restent sur `127.0.0.1`.

1. Dans le [tableau de bord Cloudflare Realtime](https://dash.cloudflare.com/?to=/:account/calls),
   crée une [clé TURN](https://developers.cloudflare.com/realtime/turn/generate-credentials/).
   Si le lien ouvre **Serverless SFU**, sélectionne **TURN** dans la
   navigation Realtime : **ne crée pas d'application SFU** pour Netvue.
   Récupère l'**ID de la clé TURN** et le **jeton API généré pour cette
   même clé**. L'App ID et l'App Secret d'une application SFU ne
   fonctionnent pas, même s'ils ressemblent aux valeurs TURN. N'utilise
   pas non plus l'ID ou le jeton de Cloudflare Tunnel, ni un jeton API
   Cloudflare générique.
2. Mets à jour la stack Portainer avec le [`go-stack.yaml`](./go-stack.yaml)
   sans entrer l'identifiant ni le jeton TURN dans Portainer. Ouvre ensuite
   **Paramètres → Appareils et services → Netvue → Configurer**.
   Active TURN, saisit l'**ID de la clé** et le **jeton API** dans les champs
   masqués Home Assistant.

   Une seule clé suffit pour toutes les caméras. Ne colle pas le jeton dans
   le YAML, Git, des logs ou une capture d'écran. Home Assistant garde le
   secret côté serveur avec le pont et ne transmet que des identifiants
   temporaires au navigateur.
3. Mets aussi à jour **Netvue Local** dans HACS. Redémarre Home Assistant
   après la mise à jour ; si l'intégration était déjà à jour, recharge son
   entrée. Active **Paramètres → Système → Labs → Two-way audio** pour le
   micro du lecteur natif.
4. Sur ton téléphone, coupe le Wi-Fi et ouvre **la même URL HTTPS Home
   Assistant** en 4G/5G. Ouvre la caméra, active le micro du lecteur et
   autorise le micro. Vérifie que le son est audible sur le haut-parleur de la
   caméra. L'activité TURN du tableau de bord Cloudflare ou le type
   `relay` du couple ICE sélectionné dans les diagnostics WebRTC du
   navigateur confirme l'usage du relais.

**Dépannage.** Le pont doit joindre `rtc.live.cloudflare.com` en HTTPS
(TCP 443) pour obtenir les identifiants. Home Assistant (son go2rtc) et le
navigateur doivent pouvoir joindre `turn.cloudflare.com` en UDP 3478 ou en TURN/TLS sur TCP 443. Ces
connexions sont sortantes. Une erreur `Cloudflare API HTTP 404` peut
indiquer que Cloudflare ne trouve pas la clé TURN. Vérifie que l'ID
correspond à une clé encore présente dans **Realtime → TURN** et que
le jeton vient de cette même clé. Si tu n'as plus le bon jeton, crée une
nouvelle clé TURN et saisis son ID et son jeton dans les **Paramètres
globaux** de Netvue Local. Pour `401` ou `403`, vérifie aussi le couple
ID/jeton. Un
échec TURN n'arrête pas le flux RTSP : le direct reste possible sur le
LAN.

Un seul spectateur à la fois peut parler : le micro d'un autre est ignoré tant
que le premier n'a pas fait de pause d'une seconde. Appuyer sur le micro ne
recrée jamais la session.

Home Assistant garde l'ID et le jeton dans son stockage privé et les renvoie
au pont à chaque démarrage de celui-ci ; le pont ne les écrit pas sur disque.

**Retrait et coût.** Pour revenir au comportement local, désactive TURN dans
les **Paramètres globaux** de Netvue Local.
La [tarification Realtime](https://developers.cloudflare.com/realtime/sfu/platform/pricing/)
annonce 1 000 Go sortants par mois offerts, partagés entre TURN et SFU,
puis 0,05 $ US/Go. Une lecture WebRTC directe sur le LAN ne consomme
pas ce quota.

## 5. Détection et enregistrement par événements avec Frigate

La stack lance [Frigate](https://docs.frigate.video/) sur le même nœud, en
réseau host. Il lit les flux du pont : le sous-flux 360p pour la détection,
le flux 1080p pour l'enregistrement. Il ne crée aucune session caméra.

Au premier démarrage, `frigate-init` écrit une configuration de départ dans le
volume `frigate-config` (jamais réécrite ensuite) :

- ports déplacés pour cohabiter avec le pont : API interne
  `127.0.0.1:5005`, API go2rtc `127.0.0.1:1984`, RTSP de son go2rtc
  `127.0.0.1:8564` ; seuls `8971` (HTTPS avec identifiants) et `8555`
  (média WebRTC) sont joignables depuis le LAN ;
- détection OpenVINO sur le processeur, sans accélérateur ;
- conservation : pas d'enregistrement continu, mouvements 3 jours, alertes,
  détections et captures 10 jours ;
- MQTT désactivé, aucune caméra.

1. Ouvrir `https://<nœud>:8971`. Le mot de passe de l'utilisateur `admin`
   figure dans les journaux du service `frigate` au premier démarrage.
2. Pour Home Assistant, activer MQTT vers le Mosquitto existant
   (`mqtt: {enabled: true, host: 127.0.0.1, user: …, password: …}`), puis
   installer l'intégration **Frigate** par HACS avec l'URL
   `http://127.0.0.1:5005` (port interne, HA partage le réseau host). Elle
   crée les entités caméra, les capteurs d'objets et les événements.
3. Netvue Local propose alors à Frigate, une seule fois, chaque caméra qu'il
   charge, d'après l'assistant « Add Camera » de Frigate : nom tiré de celui
   de la caméra dans HA (`Entrée` → `entree`, nom affiché `Entrée`),
   détection sur le sous-flux `_sd` (640×360, 5 i/s ; si
   `NETVUE_SUB_STREAM=0`, corriger l'entrée de détection dans Frigate),
   enregistrement du flux principal avec son, flux go2rtc pour le direct et
   le micro (voie retour sur une connexion à part, son converti en Opus).
   Pour les caméras déjà présentes dans HA, recharger Netvue Local. Une
   caméra dont Frigate lit déjà le flux, sous n'importe quel nom, est laissée
   telle quelle ; une caméra retirée ensuite de Frigate n'y revient pas ; un
   nom déjà pris dans Frigate n'est jamais écrasé (avertissement dans les
   journaux HA). Le son du direct et le micro de Frigate n'arrivent qu'à son
   prochain redémarrage. Une URL d'intégration authentifiée (port 8971) est
   refusée : l'ajout se fait alors par l'assistant de Frigate.
4. Les zones, objets suivis et notifications se règlent dans Frigate et dans
   les automatisations HA.

Mesure locale sur ce serveur (caméra 2, scène calme) : 5 images/s analysées,
environ 10 ms par inférence, 5 à 9 % d'un cœur et 1,1 Go de mémoire. La
limite du service est de 3 Go, caches en mémoire compris : la relever si
plusieurs caméras la saturent. Les enregistrements Frigate occupent le volume
`frigate-media` ; régler leur conservation dans Frigate selon le disque.

## Versions et vérification

Le [workflow GitHub](../.github/workflows/ci.yml) teste Go et HA,
puis publie l'image `latest` et le tag `sha-<commit>` sur `main`. HACS suit la
branche par défaut, ou une release GitHub si elle existe. L'accès GHCR depuis
Portainer et l'installation réelle restent à vérifier.

**Passage au pont « caméra RTSP » et à Frigate (phase 73).** Le pont sert
désormais les flux sur `127.0.0.1:8554` ; Frigate remplace le service IA
`netvue-ai`, MediaMTX et l'enregistrement maison. Mettre à jour ensemble la
stack et l'intégration HA (HACS), puis recharger les entrées Netvue : une
ancienne intégration utilise des routes WebRTC, IA et d'enregistrement que le
pont n'a plus. Au démarrage, le pont attend jusqu'à 30 s que l'ancien MediaMTX
libère le port 8554.

Portainer ne supprime pas les services retirés du fichier, sauf avec l'option
**Prune services** : l'activer au déploiement, ou supprimer à la main les
services `mediamtx`, `recordings-init`, `protected-recordings-init`,
`netvue-ai` et `netvue-ai-init`. Sinon l'ancien MediaMTX garde le port 8554 et
le pont ne démarre pas, et l'ancienne IA continue de tourner.

Les volumes de l'ancienne stack ne sont plus utilisés mais restent sur le
nœud : `recordings` (enregistrements et vidéos maison, et l'ancien fichier de
réglages `.netvue-settings.json`, qui contient le jeton TURN en clair),
`recordings-protected` (vidéos protégées) et `netvue-ai-config` (zones et
règles de l'IA maison). Les supprimer efface définitivement ces données ;
récupérer d'abord les vidéos à garder. Si le volume `recordings` est gardé,
envisager de changer de clé TURN.

Après la mise à jour, si TURN était activé, ressaisir une fois le jeton dans
les **Paramètres globaux** de Netvue Local : l'ancienne version le laissait au
pont, qui ne le garde plus. Retirer aussi des tableaux de bord les cartes
`custom:netvue-protected-card`, qui n'existent plus. Au chargement de chaque
caméra, l'intégration supprime ses anciennes entités (IA, zones,
enregistrement) et l'historique des événements IA ; les automatisations qui
utilisaient les déclencheurs, conditions ou événements IA de Netvue Local
doivent être refaites avec Frigate.

Frigate remplace le contrôle de santé de son image, qui interroge le port 5000
déplacé : sans cela, Swarm l'arrête toutes les cinq minutes.

`latest` évolue à chaque publication mais ne met pas à jour une stack déjà
déployée. Pour figer la version, utiliser le digest indiqué dans le résumé du
lancement comme `NETVUE_BRIDGE_IMAGE`.

Sans déploiement, vérifier le rendu du YAML depuis la racine du dépôt :

```sh
NETVUE_NODE=validation-node \
NETVUE_SOURCE=192.0.2.10 \
docker stack config -c deployment/go-stack.yaml
```

Cette commande vérifie l'interpolation, pas l'accès au registre ni le
démarrage des services.
