# Netvue Local pour Home Assistant

L'intégration conserve les entrées HA et pilote le pont Go ; seul le pont
effectue découverte LAN, login et réception vidéo.

## Installation

- Pont Go sur le même nœud et réseau host que HA : flux RTSP du pont
  `127.0.0.1:8554`, API `127.0.0.1:8765`.
- L'IPv4 de `NETVUE_SOURCE` doit couvrir le réseau des caméras.
- Ne publiez pas ces ports : API sans authentification distincte.

Dans HACS, ajouter `https://github.com/mtx26/netvue-ha` comme dépôt
personnalisé de catégorie **Intégration**, installer **Netvue Local**, puis
redémarrer Home Assistant. Le dépôt doit être public.

Suivre le [guide Portainer](../../deployment/go-portainer.md) pour installer le
pont Go et Frigate.

## Ajouter et gérer une caméra

Dans **Paramètres → Appareils et services → Ajouter une intégration**, choisir
**Netvue Local**. Choisir **Rechercher des caméras** pour demander au pont une
découverte LAN (à utiliser uniquement avec autorisation), puis sélectionner
une adresse et saisir un nom. Une liste vide ou une erreur permet de réessayer
ou de passer à la saisie manuelle ; celle-ci est également proposée dès le
début et après une recherche. Les adresses déjà configurées sont refusées.
La découverte ne démarre pas de session ; la création de l'entrée le fait.

La découverte exige un pont prenant en charge `POST /api/v1/discovery` sans
corps, avec réponse JSON `{"cameras":[{"host":"192.168.x.y"}]}` ; une liste
vide est valide et une erreur HTTP est signalée. Si cette API est absente,
utiliser la saisie manuelle. L'intégration génère le nom et l'URL RTSP ; elle
ne demande ni URL, port ni identifiants :

```text
192.168.10.2 → netvue_192_168_10_2
             → rtsp://127.0.0.1:8554/netvue_192_168_10_2
```

Cette opération démarre une session caméra. Une entrée HA restaurée peut
également être réconciliée dès qu'un gestionnaire répond : voir les
[précautions de déploiement](../../deployment/go-portainer.md) avant tout
essai ou redémarrage. HA ne parle pas le protocole Netvue.

Une session et un superviseur Go sont gérés par entrée ; le nombre maximal
n'est pas fixé et la capacité dépend des ressources et des caméras. Le
registre Go est volatil, HA restaure ses entrées. L'entité caméra lit via HA
Stream ; le capteur binaire indique la disponibilité SDP RTSP/H.264. Le
capteur **Session** expose l'état du superviseur et une catégorie d'erreur
non sensible ; le bouton **Redémarrer la session** est disponible en état
arrêté ou en échec et ne garantit pas la disponibilité immédiate du flux. Une session
supervisée peut reconnecter, sans exposer dans HA la cause de chaque erreur
transitoire.

Les capteurs **Images par seconde**, **Débit vidéo** (kbit/s reçus de la
caméra) et **Résolution** décrivent le flux principal. Sans vidéo, la cadence
et le débit valent 0 et la résolution est indisponible ; le débit est aussi
indisponible avec un pont antérieur à 0.4.2. Sous 3 images/s, la caméra
n'envoie que des images-clés. L'intégration exige Home Assistant 2026.11. Le niveau Wi-Fi annoncé par la caméra
n'est pas exposé : son unité est inconnue et les caméras testées annoncent 0.

Le micro du lecteur natif (Labs **Two-way audio**, Home Assistant 2026.11 ou
plus, ouvert en HTTPS) passe par le go2rtc de HA et le backchannel RTSP du
pont.

### Détection d'objets : Frigate

L'intégration ne fait pas de détection d'objets (ni IA, ni zones, ni
déclencheurs, ni notifications d'événements). Utiliser
[Frigate](https://docs.frigate.video/) et son
[intégration Home Assistant](https://docs.frigate.video/integrations/home-assistant),
installés à part, avec comme source le flux RTSP publié par le pont.
Les anciennes entités IA et de zones et les anciennes options IA d'une entrée
existante sont supprimées au chargement.

### Enregistrement et relecture : Frigate

L'intégration n'enregistre pas : ni enregistrement manuel ou continu, ni frise
de relecture, ni vidéos protégées, ni médiathèque HA. Frigate enregistre le
flux RTSP du pont ; relecture, clips et exports passent par Frigate et son
intégration Home Assistant, ou par la carte
[Advanced Camera Card](https://github.com/dermotduffy/advanced-camera-card)
pour une chronologie dans un tableau de bord.
Depuis la version 0.4.1, l'intégration supprime au chargement les anciennes
entités d'IA, de zones et d'enregistrement d'une entrée existante, ainsi que
l'historique des événements IA. Les anciens réglages de conservation et de
stockage sont ignorés ; l'intégration ne migre ni ne supprime les
enregistrements déjà écrits.

### Métadonnées locales et diagnostic

Si le pont les fournit, la fiche appareil indique le fabricant **Netvue**, le
numéro de série et le firmware. Aucun modèle n'est inféré. La série n'est pas
un identifiant : deux entrées avec une même série restent des appareils séparés.
Les identifiants existants des appareils et des entités sont conservés.

Les métadonnées sont facultatives, y compris avec un ancien pont. Les mises à
jour du coordinator actualisent le firmware sans recréer les entités ni
redémarrer le flux. Si une réponse omet la série ou le firmware, le registre
conserve la dernière valeur connue.

Le capteur **Diagnostic** existant regroupe les attributs facultatifs
`connection_port`, `wifi_ssid`, `wifi_signal_level` (entier brut **sans unité
connue**) et `capabilities` (`audio`, `flip`, `light`, `sd_card`). Une capacité
absente ou nulle est inconnue, pas fausse ; seules les valeurs booléennes
connues sont exposées. À chaque réponse valide, les valeurs facultatives absentes
sont effacées des attributs de diagnostic; série et firmware conservent leur
dernière valeur non vide. Une absence de réponse ne purge pas le dernier état
connu. Aucune entité supplémentaire ni requête cloud n'est ajoutée, et
l'intégration ne journalise pas ces métadonnées.

### Miniature de caméra

HA demande une image JPEG de 80 × 80 pixels pour le badge à côté du nom.
L'intégration y inscrit l'image complète, sans déformation, sur fond noir ;
les marges protègent aussi les badges arrondis. Ce traitement s'applique à
toute demande explicite de 80 × 80, pas uniquement à ce badge. Les autres
captures ne sont pas rendues carrées et HA peut les réduire proportionnellement.
Le flux vidéo principal n'est pas modifié.

### Carte Lovelace `netvue-camera-card`

L'intégration sert la carte `netvue-camera-card` (dossier `frontend/`, sans
étape de build) et l'ajoute automatiquement aux modules JS de Home Assistant,
y compris si `frontend` se charge après l'intégration. Ajoutez-la à un tableau
de bord :

```yaml
type: custom:netvue-camera-card
entity: camera.ma_camera
name: Entrée   # facultatif
```

La version 0.2.2 corrige le plantage `Illegal invocation` du lecteur. La
version 0.2.3 ajoute le plein écran et deux cartes Lovelace complémentaires.
La version 0.2.4 corrige l'ajout de la synthèse d'état sans configuration :
elle détecte les entités Netvue liées au même appareil.
La version 0.2.5 ajoute les éditeurs visuels des trois cartes.
La version 0.2.6 versionne aussi le chemin des modules importés afin d'éviter
qu'un ancien fichier JavaScript reste en cache après une mise à jour.
La version 0.2.7 remplace les emojis des contrôles par des icônes SVG
uniformes et place le microphone, le son puis le plein écran dans cet ordre.
La version 0.2.8 corrige la sortie du plein écran et ajoute des flèches pour
parcourir les caméras du mur sans quitter le plein écran.
Le bouton plein écran permet de revenir au tableau de bord avec Échap ou en
appuyant de nouveau sur le bouton. Il est désactivé si le navigateur ne prend
pas cette fonction en charge.

Après mise à jour, redémarrez Home Assistant puis rechargez complètement la
page du tableau de bord si l'ancienne version reste en cache.

Les trois cartes peuvent être ajoutées et configurées depuis l'éditeur visuel
de Home Assistant, sans saisir de YAML : choix d'une caméra pour le lecteur,
sélection multiple pour le mur et pour la synthèse d'état. Le YAML reste
disponible pour les réglages avancés.

La vidéo, le son de la caméra et le micro passent par le **go2rtc intégré à
Home Assistant**, à partir du `stream_source` RTSP de l'entité, avec les
commandes WebSocket natives (`camera/webrtc/offer`, `camera/webrtc/candidate`,
`camera/webrtc/get_client_config`) ; l'intégration n'enregistre aucun
fournisseur WebRTC ni commande WebSocket et ajoute seulement les serveurs TURN
du pont à la configuration ICE (transmise par HA au navigateur et à go2rtc).
go2rtc doit être actif : il l'est avec `default_config:` (configuration par
défaut) ou une section `go2rtc:` ; sans lui, la carte n'a ni image ni micro et
réessaie jusqu'à ce qu'il soit prêt. Le push-to-talk utilise la même connexion
WebRTC que la vidéo (voir « Signalisation WebRTC »). La vidéo démarre seule,
en sourdine si le navigateur l'exige. Le micro est relâché dès que le bouton,
la page, la fenêtre ou la connexion se ferme. Le navigateur demande
l'autorisation du micro ; HTTPS est requis hors de `localhost`.

La caméra déclare aussi la capacité native HA `two_way_audio` : le lecteur
natif offre le micro avec la préversion Labs et en HTTPS. RTSP et
`stream_source` restent disponibles pour les intégrations externes. Les anciennes options
`webrtc_enabled` et `experimental_talkback` sont retirées silencieusement des
entrées existantes.

### Mur multi-caméras `netvue-camera-wall-card`

Le mur affiche plusieurs lecteurs `netvue-camera-card` dans une grille qui
s'adapte à la largeur disponible :

```yaml
type: custom:netvue-camera-wall-card
entities:
  - camera.entree
  - camera.garage
```

Chaque caméra ouvre son propre lecteur WebRTC et conserve les commandes audio,
micro et plein écran. En plein écran, les flèches latérales parcourent les
caméras dans l'ordre de la liste, avec retour au début ou à la fin.
Afficher plusieurs flux simultanément augmente
l'utilisation du réseau et des ressources ; limiter la liste aux caméras à
surveiller en même temps.

### Synthèse d'état `netvue-camera-status-card`

La synthèse regroupe la disponibilité, la session et, facultativement, le
diagnostic de chaque caméra. Les identifiants ci-dessous sont des exemples :
remplacez-les par les entités réellement créées dans Home Assistant.

```yaml
type: custom:netvue-camera-status-card
cameras:
  - camera: camera.entree
    unavailable: binary_sensor.entree_camera_indisponible
    session: sensor.entree_etat_de_la_session
    diagnostic: sensor.entree_diagnostic_camera
```

`camera` et `unavailable` sont requis ; `session` et `diagnostic` sont
facultatifs. Le compteur « disponibles » repose sur le capteur
**Caméra indisponible**. Sans bloc `cameras`, la carte tente de retrouver
automatiquement les entités liées à chaque caméra Netvue.

La caméra Netvue est traitée en **demi-duplex** : le son de la caméra est
coupé pendant que l'on parle. Plusieurs spectateurs peuvent regarder en même
temps ; le pont n'accepte qu'un locuteur à la fois. En cas de
coupure, la carte se reconnecte (1 s, 2 s, 4 s, 3 tentatives) puis affiche un
bouton « Réessayer ».

Le pont reçoit le microphone en Opus sur le backchannel RTSP, le convertit en
AAC-LC/ADTS et l'envoie sur la session Netvue supervisée, jamais une seconde
session caméra ; FFmpeg est nécessaire. Il ouvre la parole au premier paquet
audio et la referme après 1 s de silence. **Non validé sur matériel** : la
restitution par le haut-parleur de la caméra n'a jamais été confirmée ; seuls
des essais synthétiques et des tests de la carte avec faux navigateur existent.

La commande Go expérimentale `talk` lit un fichier AAC préencodé dans une
session distincte et bornée ; elle ne fait pas partie du parcours HA et ne doit
pas être lancée en parallèle de la session supervisée.

### Signalisation WebRTC

Le pont se comporte comme une caméra IP standard : il sert
`rtsp://127.0.0.1:8554/<stream_name>` (le `stream_source` de l'entité) avec un
backchannel RTSP ONVIF en Opus. Le micro du navigateur emprunte la même
connexion WebRTC que la vidéo ; le go2rtc de HA le relaie nativement vers ce
backchannel. L'intégration n'a donc aucune signalisation propre : plus de
commandes `netvue_local/talk/*` ni de route `/api/v1/cameras/{host}/webrtc/…`
sur le pont. Seule `GET /api/v1/webrtc/ice` reste utilisée, pour les serveurs
TURN.

Avec un relais [Cloudflare TURN configuré](../../deployment/go-portainer.md#4-facultatif--utiliser-le-micro-à-distance-avec-cloudflare-turn),
l'entité ajoute ses identifiants temporaires à la configuration ICE et les
rafraîchit tant qu'elle existe : HA les transmet au navigateur et à go2rtc,
pour la vidéo comme pour le micro. Saisis dans les Paramètres globaux, la clé
et le jeton API TURN sont gardés dans le stockage privé de HA (jamais exposés
ni journalisés) et renvoyés au pont, qui ne les garde qu'en mémoire, au
démarrage de HA et après chaque redémarrage du pont. Les versions antérieures
ne gardaient pas le jeton dans HA : après la mise à jour, ressaisissez-le une
fois dans les Paramètres globaux. Les tests sont synthétiques : ils ne
prouvent ni l'acceptation du talkback par la caméra ni la restitution audio
réelle.

Le paquet officiel
[HA 2026.11.2](https://github.com/home-assistant/core/blob/2026.11.2/pyproject.toml)
requiert Python **3.14.2 minimum**, et non 3.13.2.

L'entité **Caméra indisponible** passe à `on` quand le flux RTSP/H.264 n'est
pas disponible ; elle sert directement de déclencheur à une automatisation
ou une notification HA. Pour limiter les faux positifs, configurez le
déclencheur d'état sur `on` avec un délai (par exemple deux minutes). L'entité
**Diagnostic caméra** distingue notamment une panne du gestionnaire, un refus
d'authentification, une erreur de connexion et un flux interrompu. Son attribut
`details` conserve le diagnostic technique utile aux journaux ; l'état de la
session reste disponible séparément.

La configuration n'exige que la découverte (ou une adresse IPv4 saisie) et un
nom. L'intégration génère l'URL RTSP et crée les entités automatiquement.

Le nom affiché se modifie depuis l'appareil/l'entité ; les options de
l'intégration changent l'IPv4, arrêtent l'ancien flux et démarrent le nouveau.
La suppression de l'intégration arrête et retire la session. Une ancienne
entrée sans nom géré ou avec URL personnalisée est refusée, jamais convertie
ou réécrite automatiquement.

## Dépannage et erreurs de cycle de vie

- **Gestionnaire absent** : vérifier service `netvue-bridge` `1/1`, réseau
  partagé et écoute `127.0.0.1:8765`. HA réessaie l'entrée.
- **Pas de flux** : vérifier le flux RTSP du pont `127.0.0.1:8554`, état de session et
  journaux du pont ; pour un échec définitif, consulter `error`, corriger la
  cause puis reprendre explicitement.
- Au déchargement, HA retire les plateformes avant de supprimer la session.
  En cas d'échec, il tente de restaurer les plateformes ; le pont conserve
  session/état si leur retrait échoue. Une suppression échouée peut nécessiter
  un redémarrage HA. Si la réponse est incertaine, le coordinator ne recrée
  pas automatiquement une session manquante pendant cette exécution ; il
  faut confirmer la suppression avant toute nouvelle configuration. Cette
  protection en mémoire n'est pas un budget persistant.
- Si la création n'a pas reçu de réponse, cette caméra est bloquée pour
  nouvelles créations, reprises et suppressions durant cette exécution :
  une requête précédente peut encore aboutir. Un redémarrage ne dissipe pas ce
  doute : vérifier les producteurs et la session avant toute action.
- L'API est joignable par les processus du même réseau host. Les tests
  synthétiques n'utilisent aucune caméra réelle et ne prouvent ni compatibilité
  des autres modèles ni disponibilité prolongée.
