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

### Détection d'objets : Frigate

L'intégration ne fait pas de détection d'objets (ni IA, ni zones, ni
déclencheurs, ni notifications d'événements). Utiliser
[Frigate](https://docs.frigate.video/) et son
[intégration Home Assistant](https://docs.frigate.video/integrations/home-assistant),
installés à part, avec comme source le flux RTSP publié par le pont.
Si l'intégration Frigate est installée avec l'URL interne de Frigate, chaque
caméra Netvue lui est proposée une fois et ajoutée si Frigate ne lit pas
encore son flux ; rien n'y est modifié ni supprimé (détail :
`deployment/go-portainer.md`, § 5).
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

### Lecteur et micro

Le lecteur est celui de Home Assistant (carte **Image**, **Entité** ou boîte de
dialogue de l'entité caméra) : vidéo, son et micro passent par le **go2rtc
intégré à HA**, à partir du `stream_source` RTSP de l'entité. go2rtc doit être
actif : il l'est avec `default_config:` ou une section `go2rtc:`.

Pour le micro, activer **Paramètres → Système → Labs → Two-way audio**
(HA 2026.11 ou plus) et ouvrir HA en HTTPS. La caméra est en **demi-duplex** :
son micro est coupé pendant que l'on parle. Plusieurs spectateurs peuvent
regarder en même temps ; le pont n'accepte qu'un locuteur à la fois, ouvre la
parole après 200 ms de voix et la referme après 1 s de silence. Un micro coupé
dans le navigateur (bouton micro d'Advanced Camera Card pendant un appel)
continue d'envoyer une même trame de silence : le pont la reconnaît, et la
caméra repasse en écoute.

Le pont reçoit le micro en Opus sur le backchannel RTSP, le convertit en
AAC-LC/ADTS (FFmpeg) et l'envoie sur la session Netvue supervisée, jamais une
seconde session caméra. Validé en réel en décembre 2026 : son audible sur le
haut-parleur, depuis le navigateur et l'iPhone.

Les cartes maison `netvue-camera-card`, `netvue-camera-wall-card`,
`netvue-camera-status-card` et le panneau de réglages ont été retirés en 0.5.0
([archive](../../archive/ha-cards/README.md)) : remplacer les cartes
`custom:netvue-*` des tableaux de bord par des cartes caméra de HA. Les
réglages caméra et TURN sont dans **Configurer**.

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
fois dans les Paramètres globaux.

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
