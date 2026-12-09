# Détection et enregistrement avec Frigate

Cette page décrit le rôle de [Frigate](https://docs.frigate.video/) dans la
stack : détection d'objets, enregistrement par événements et relecture.
Netvue Local ne fait rien de cela lui-même.

## Rôle

La stack lance Frigate sur le même nœud, en réseau host. Il lit les flux du
pont — le sous-flux 360p `_sd` pour la détection, le flux 1080p pour
l'enregistrement — sans créer de session caméra supplémentaire. Zones, objets
suivis, relecture, clips et exports se règlent dans Frigate ; Netvue Local
peut envoyer les alertes sur les téléphones (voir
[Alertes sur les téléphones](#alertes-sur-les-téléphones)).

## Configuration de départ

Au premier démarrage, le service `frigate-init` écrit une configuration dans
le volume `frigate-config`, **jamais réécrite ensuite** (on la modifie dans
l'éditeur de Frigate) :

| Réglage | Valeur |
|---|---|
| API interne | `127.0.0.1:5005` (5000 est souvent pris) |
| API go2rtc de Frigate | `127.0.0.1:1984` |
| RTSP du go2rtc de Frigate | `127.0.0.1:8564` (8554 est le pont) |
| Joignables depuis le LAN | `8971` (HTTPS avec identifiants) et `8555` (média WebRTC) seulement |
| Détecteur | OpenVINO sur le processeur, sans accélérateur |
| Conservation | Pas d'enregistrement continu ; mouvements 3 jours ; alertes, détections et captures 10 jours |
| MQTT | Désactivé |
| Caméras | Aucune |

Frigate attend cette configuration avant de démarrer : ses valeurs par défaut
prendraient le port 8554 du pont. Son contrôle de santé est remplacé pour
interroger le port 5005, sans quoi Swarm l'arrêterait toutes les cinq minutes.

## Mise en route

1. Ouvrir `https://<nœud>:8971`. Le mot de passe de l'utilisateur `admin`
   figure dans les journaux du service `frigate` au premier démarrage.
2. Brancher MQTT : étapes 1 à 3 de [MQTT](#mqtt).
3. Installer l'intégration **Frigate** par HACS avec l'URL
   `http://127.0.0.1:5005` (port interne ; HA partage le réseau host). Elle
   crée les entités caméra, les capteurs d'objets et les événements.
4. Régler zones, objets suivis et notifications dans Frigate et HA ; pour les
   alertes sur les téléphones, étape 4 de [MQTT](#mqtt).

## MQTT

Frigate publie ses événements sur MQTT ; l'intégration Frigate et les alertes
de Netvue Local les reçoivent par l'intégration MQTT de HA. La stack ne
fournit **pas** de broker et sa configuration de départ désactive MQTT. Avec
un broker déjà en place, passer à l'étape 2.

1. **Broker** : dans Portainer, déployer une seconde stack, par exemple
   `mosquitto` (port local `1883` libre sur le nœud) :

   ```yaml
   version: "3.8"
   services:
     mosquitto:
       image: eclipse-mosquitto:2
       networks: [host]
       # Boucle locale seulement : HA et Frigate tournent sur ce nœud.
       command:
         - sh
         - -ec
         - |
           printf 'listener 1883 127.0.0.1\nallow_anonymous true\n' > /tmp/mosquitto.conf
           exec mosquitto -c /tmp/mosquitto.conf
       deploy:
         placement:
           constraints:
             - node.hostname == <NETVUE_NODE>
   networks:
     host:
       external: true
       name: host
   ```

   Remplacer `<NETVUE_NODE>` par le nœud de la stack Netvue. Sans
   identifiants, comme l'API interne de Frigate (`127.0.0.1:5005`) : le
   broker n'est pas joignable depuis le LAN.
2. **Frigate** : dans son éditeur de configuration, remplacer
   `mqtt: enabled: false` par le bloc ci-dessous, puis enregistrer et
   redémarrer. Garder le port `1883` et le préfixe `frigate` par défaut.

   ```yaml
   mqtt:
     enabled: true
     host: 127.0.0.1
   ```

   Un broker protégé demande `user:` et
   `password: "{FRIGATE_MQTT_PASSWORD}"` ; Frigate lit cette valeur dans le
   secret Docker `FRIGATE_MQTT_PASSWORD`, à ajouter au service `frigate`.
3. **Home Assistant** : **Paramètres > Appareils et services > Ajouter une
   intégration > MQTT**, broker `127.0.0.1`, port `1883`, sans identifiants
   (ou ceux du broker).
4. **Alertes** : une fois l'intégration Frigate installée, choisir les
   téléphones dans les options de Netvue Local (voir
   [Alertes sur les téléphones](#alertes-sur-les-téléphones)).

## Ajout automatique des caméras

Quand l'intégration Frigate est installée avec son URL interne, Netvue Local
propose **une seule fois** chaque caméra à Frigate, comme le ferait
l'assistant « Add Camera » de Frigate :

- nom tiré de celui de la caméra dans HA (`Entrée` → `entree`, nom affiché
  `Entrée`) ;
- détection sur le sous-flux `_sd` (640×360, 5 images/s) ;
- enregistrement du flux principal avec le son ;
- flux go2rtc pour le direct et le micro (voie retour sur une connexion à
  part, son converti en Opus).

Règles :

- une caméra dont Frigate lit déjà le flux, sous n'importe quel nom, est
  laissée telle quelle ;
- les caméras sont proposées l'une après l'autre, et l'intégration Frigate
  n'est rechargée qu'une fois si l'une d'elles a été ajoutée ;
- une caméra retirée ensuite de Frigate n'y revient pas ;
- un nom déjà pris dans Frigate n'est jamais écrasé (avertissement dans le
  journal HA) ;
- si l'IPv4 d'une caméra change (⋮ → **Reconfigurer**), sa caméra Frigate et
  son flux go2rtc passent sur le nouveau flux du pont, à chaud et sous le même
  nom (alertes inchangées) ; Frigate injoignable : réessayé au chargement
  suivant ;
- renommer une caméra dans HA garde son nom dans Frigate et ses alertes ;
- rien d'autre n'est jamais modifié ni supprimé dans Frigate ;
- une URL authentifiée (port 8971) est refusée : ajouter alors la caméra avec
  l'assistant de Frigate ;
- le son du direct et le micro de Frigate n'arrivent qu'à son prochain
  redémarrage ;
- si le sous-flux est désactivé sur le pont (`NETVUE_SUB_STREAM=0`), corriger
  l'entrée de détection dans Frigate.

Pour des caméras déjà présentes dans HA avant l'installation de Frigate,
recharger Netvue Local.

## Alertes sur les téléphones

Netvue Local peut envoyer chaque alerte Frigate d'une caméra Netvue aux
téléphones qui ont l'application Home Assistant : **Paramètres > Appareils et
services > Netvue Local > Configurer** (« Alertes sur les téléphones »), puis
cocher les **Téléphones**. Sans téléphone coché, rien n'est envoyé ; le choix
s'applique sans redémarrage.

La notification porte le nom de la caméra, les objets détectés (en anglais,
comme dans Frigate) et la capture de l'alerte, servie par l'intégration
Frigate. Une revue Frigate n'est notifiée qu'une fois, la première fois
qu'elle répond aux réglages ci-dessous.

Les autres champs du même formulaire limitent les alertes envoyées, pour
tous les téléphones cochés :

| Champ | Effet | Vide |
|---|---|---|
| **Caméras** | Seules ces caméras envoient des alertes | Toutes les caméras |
| **Objets** | Toute revue où Frigate voit l'un de ces objets, alerte ou simple détection | Les alertes Frigate (personne ou voiture par défaut), y compris une détection promue ensuite en alerte |
| **De** / **À** | Alertes seulement dans cette plage, en heure locale ; `22:00` → `07:00` passe minuit, l'heure de fin est exclue. Donner les deux heures ou aucune | Toute la journée |
| **Délai entre deux alertes** | Minutes sans nouvelle notification d'une caméra après un envoi | `0`, sans délai |

Un objet n'est vu que si Frigate le suit (`objects.track`). Les caméras que
Netvue Local ajoute à Frigate suivent `person`, `car`, `dog` et `cat` ; pour
une caméra ajoutée avant, ou un autre objet, l'ajouter dans l'éditeur de
configuration de Frigate. Le modèle de détection gratuit de Frigate ne connaît
pas les colis ni les livreurs : il faut un modèle
[Frigate+](https://frigate.video/plus/) (`package`, `amazon`, `ups`,
`fedex`, `dhl`…), puis saisir le nom de l'objet dans **Objets**.

Une caméra est reconnue par son nom dans Frigate : celui que Netvue Local lui
a donné, ou celui sous lequel il l'a trouvée en lisant le flux du pont (pour
une source go2rtc, le nom du flux go2rtc) ; renommer ensuite la caméra dans
HA ne coupe pas ses alertes. Une caméra dont ce nom n'est pas connu (proposée
par une version antérieure, Frigate absent, nom déjà pris) est reconnue par le
nom tiré de celui de HA (`Entrée` → `entree`).

Prérequis et limites :

- l'intégration MQTT de HA, sur le broker où Frigate publie, avec le préfixe
  de sujets par défaut `frigate` (voir [MQTT](#mqtt)). Sans elle, le
  formulaire **Configurer** l'indique, et le journal HA avertit au chargement
  si des téléphones sont cochés ; recharger Netvue Local après avoir
  installé MQTT ;
- une caméra renommée dans Frigate après coup ne reçoit plus d'alertes ;
- toucher la notification ouvre l'application, pas une page précise.

### Descriptions par IA (facultatif)

Frigate peut faire décrire chaque personne par une IA générative ; Netvue
Local remplace alors le texte de la notification déjà reçue (« person ») par
cette description, sans faire sonner le téléphone une deuxième fois. La
description arrive après quelques secondes de mouvement, puis à nouveau,
complétée, quand la personne est partie. Les images envoyées à l'IA quittent
le réseau local si le fournisseur est dans le cloud.

Avec Google Gemini :

1. Créer une clé sur [Google AI Studio](https://aistudio.google.com/apikey)
   et activer la facturation du projet : l'offre gratuite limite trop les
   requêtes pour Frigate, et Google peut y utiliser les images.
2. Dans Portainer, **Secrets > Add secret** : nom `FRIGATE_GEMINI_API_KEY`,
   valeur la clé. Frigate lit seul les secrets dont le nom commence par
   `FRIGATE_` ; la clé n'apparaît ni dans la configuration ni dans
   l'environnement.
3. Donner ce secret au service `frigate` de la stack, puis la mettre à jour :

   ```yaml
   services:
     frigate:
       secrets:
         - FRIGATE_GEMINI_API_KEY
   secrets:
     FRIGATE_GEMINI_API_KEY:
       external: true
   ```

   Il n'est pas dans `deployment/go-stack.yaml`, qui ne démarrerait plus sans
   ce secret : le rajouter après chaque reprise du fichier.
4. Dans l'éditeur de configuration de Frigate, ajouter :

   ```yaml
   genai:
     gemini:
       provider: gemini
       api_key: "{FRIGATE_GEMINI_API_KEY}"
       # gemini-2.5-flash est refusé aux nouveaux comptes. Mesuré dans Frigate :
       # 4 s par description avec flash-lite et une réflexion « low » (chien et
       # objets portés vus), 40 s avec gemini-3.5-flash, sans gain net.
       model: gemini-3.5-flash-lite
       roles: [descriptions]
       runtime_options:
         thinking_config:
           thinking_level: low
   objects:
     genai:
       enabled: true
       objects: [person]
       send_triggers:
         # Première description après 10 images en mouvement, sans attendre
         # que la personne parte.
         after_significant_updates: 10
       object_prompts:
         person: >-
           Ces images montrent une personne filmée par une caméra de maison.
           En une ou deux phrases en français, décris précisément ce qu'elle
           fait, et mentionne ce qui l'accompagne seulement si c'est visible :
           animal (chien, chat…), objet porté ou déposé (sac, carton, colis,
           outil), vélo ou véhicule. Ne dis rien de ce qui est absent, ne
           décris pas ses vêtements et n'invente rien que les images ne
           montrent pas. Commence par « Livraison : » seulement si un colis,
           ou une tenue de livreur ou de facteur, est clairement visible.
   ```

Le flux HD n'améliore pas nettement les descriptions : Frigate découpe la
personne dans les images de détection (sous-flux 640×360), et c'est le flou de
mouvement, pas la définition, qui limite les détails. Mesuré sur le garage :
décoder le flux HD coûte 7 % d'un cœur contre 1 % pour le sous-flux, et la
détection en 1080p demanderait environ 60 Mo de `/dev/shm` par caméra (256 Mo
dans la stack) ; à réserver aux objets lointains ou petits.

Chaque description entre aussi dans le **journal** de Home Assistant, sur
l'entité caméra, même sans téléphone choisi : **Journal**, ou l'historique de
la caméra.

Pour retrouver un passage par sa description (« colis »), activer la
recherche par texte de Frigate, calculée sur le serveur : ajouter

```yaml
semantic_search:
  enabled: true
  model_size: small
  # true une seule fois pour indexer les passages déjà enregistrés.
  reindex: true
```

puis, après le redémarrage, remettre `reindex: false`. La recherche se fait
dans **Explorer**. Le modèle (jina-clip-v1, téléchargé au premier démarrage)
occupe environ 1,5 Go de mémoire.

Chaque personne coûte deux requêtes, de l'ordre d'un dixième de centime avec
`gemini-3.5-flash-lite`. Quand Google est surchargé (erreur 503), la
description peut manquer : l'alerte, elle, est déjà partie. Les descriptions apparaissent aussi dans Frigate
(**Explorer**). Seules les alertes déjà notifiées sont mises à jour : une
description ne contourne ni la plage horaire ni le délai entre deux alertes.

## Mesures et limites

Mesure locale (une caméra, scène calme, essai de 150 s) : 5 images/s
analysées, environ 10 ms par inférence, 5 à 9 % d'un cœur et 1,1 Go de
mémoire. La limite du service est de 4 Go, caches en mémoire compris ; la
recherche par texte ajoute environ 1,5 Go. La relever si plusieurs caméras la
saturent. Les enregistrements occupent le
volume `frigate-media` ; régler leur conservation selon le disque.

Déployé en production depuis le 8 décembre 2026. Restent à valider en réel :
détection d'un objet réel et enregistrement observés, ajout automatique des
caméras en production, micro par le go2rtc de Frigate. Si la caméra refuse la
seconde session (sous-flux), le pont la retente chaque minute et Frigate n'a
pas de flux de détection entre-temps.

## Voir aussi

- [Installation](./installation.md)
- [Fonctionnement](./fonctionnement.md)
- [Dépannage](./depannage.md)
- [Documentation Frigate](https://docs.frigate.video/) et son
  [intégration Home Assistant](https://docs.frigate.video/integrations/home-assistant)
