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
2. Activer MQTT vers le broker existant, par exemple
   `mqtt: {enabled: true, host: 127.0.0.1, user: …, password: …}`.
3. Installer l'intégration **Frigate** par HACS avec l'URL
   `http://127.0.0.1:5005` (port interne ; HA partage le réseau host). Elle
   crée les entités caméra, les capteurs d'objets et les événements.
4. Régler zones, objets suivis et notifications dans Frigate et HA.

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
- rien n'est jamais modifié ni supprimé dans Frigate ;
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
services > Netvue Local > Configurer**, puis cocher les téléphones. Sans
téléphone coché, rien n'est envoyé ; le choix s'applique sans redémarrage.

La notification porte le nom de la caméra, les objets détectés (en anglais,
comme dans Frigate) et la capture de l'alerte, servie par l'intégration
Frigate. Sont envoyées les nouvelles alertes et les détections que Frigate
promeut ensuite en alerte, une seule notification par alerte ; pas les
simples détections.

Une caméra est reconnue par son nom dans Frigate : celui que Netvue Local lui
a donné, ou celui sous lequel il l'a trouvée en lisant le flux du pont (pour
une source go2rtc, le nom du flux go2rtc) ; renommer ensuite la caméra dans
HA ne coupe pas ses alertes. Une caméra dont ce nom n'est pas connu (proposée
par une version antérieure, Frigate absent, nom déjà pris) est reconnue par le
nom tiré de celui de HA (`Entrée` → `entree`).

Prérequis et limites :

- l'intégration MQTT de HA, sur le broker où Frigate publie, avec le préfixe
  de sujets par défaut `frigate`. Sans elle, le formulaire **Configurer**
  l'indique, et le journal HA avertit au chargement si des téléphones sont
  cochés ; recharger Netvue Local après avoir installé MQTT ;
- une caméra renommée dans Frigate après coup ne reçoit plus d'alertes ;
- toucher la notification ouvre l'application, pas une page précise.

## Mesures et limites

Mesure locale (une caméra, scène calme, essai de 150 s) : 5 images/s
analysées, environ 10 ms par inférence, 5 à 9 % d'un cœur et 1,1 Go de
mémoire. La limite du service est de 3 Go, caches en mémoire compris : la
relever si plusieurs caméras la saturent. Les enregistrements occupent le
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
