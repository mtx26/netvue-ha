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
- un nom déjà pris dans Frigate n'est jamais écrasé ;
- si l'IPv4 d'une caméra change (⋮ → **Reconfigurer**, ou suivi
  automatique), son flux du pont garde son nom : Frigate et ses alertes n'ont
  rien à changer ;
- à la mise à jour depuis une version antérieure à 0.18, une caméra dont
  Frigate lisait encore l'ancienne adresse (changement pas encore suivi) prend
  le nom de ce flux, sauf s'il est celui d'une autre caméra ;
- renommer une caméra dans HA (**Reconfigurer**, ou page de l'appareil)
  change son nom affiché dans Frigate (`friendly_name`, appliqué sans
  redémarrage) ; son nom Frigate, qui désigne ses enregistrements, ses
  entités et ses alertes, ne change pas ;
- rien d'autre n'est jamais modifié ni supprimé dans Frigate ;
- une URL authentifiée (port 8971) est refusée : donner à l'intégration
  Frigate l'URL du port interne, ou ajouter la caméra avec l'assistant de
  Frigate ;
- une caméra refusée (nom pris, port authentifié…) a une réparation HA
  **_Caméra_ non ajoutée à Frigate**, retirée une fois la caméra dans Frigate ;
  refusée, ou Frigate injoignable, elle est réessayée à chaque chargement de
  Netvue Local ;
- le son du direct et le micro de Frigate n'arrivent qu'à son prochain
  redémarrage ;
- si le sous-flux est désactivé sur le pont (`NETVUE_SUB_STREAM=0`), corriger
  l'entrée de détection dans Frigate.

Pour des caméras déjà présentes dans HA avant l'installation de Frigate,
recharger Netvue Local.

Les caméras ajoutées ainsi ont deux masques de mouvement, sur l'horloge (en
haut à gauche) et le logo Netvue (en haut à droite) : ils changent l'image
chaque seconde, et Frigate les prendrait pour du mouvement.

### Zones et fausses détections

Sans zone, tout ce que voit la caméra peut donner une alerte : une voiture
dans la rue, un voisin, une voiture garée redétectée chaque fois qu'on passe
devant. Dans Frigate, **Paramètres > Masques et zones**, dessiner une zone sur
le terrain seulement, puis la rendre obligatoire pour les alertes, les
détections, les captures et les descriptions de l'IA :

```yaml
cameras:
  entree:
    zones:
      terrain:
        coordinates: 0.16,0.49,0.355,0.475,0.355,0.517,0.778,0.651,0.634,0.738,0.634,1,0.17,1
    review:
      alerts:
        required_zones: [terrain]
      detections:
        required_zones: [terrain]
    snapshots:
      required_zones: [terrain]
    objects:
      genai:
        required_zones: [terrain]
```

Une zone ne limite pas la détection : Frigate suit les objets dans toute
l'image. Avec les seules alertes limitées, un passant dans la rue devient une
détection, avec une capture et un appel à l'IA pour sa description.
Avec les quatre réglages, il n'apparaît plus que dans **Explorer** ; Netvue
Local ne notifie de toute façon que les alertes (sauf objets choisis). Une zone peut ne compter que certains
objets (`objects: [car]`) : par exemple une zone au portail pour les
voitures, que les voitures garées n'atteignent pas, et une zone sur la cour
pour les personnes. Frigate refuse une zone du même nom qu'une caméra.

En infrarouge par brouillard, le modèle gratuit de Frigate a pris une voiture
entière pour une personne, et son coffre ouvert pour une autre voiture. Un
filtre de taille (`objects.filters.person.max_area`) écarterait la voiture
(40 à 53 % de l'image), mais une vraie personne près de la caméra en couvrait
déjà 27 % : il risquerait de la manquer. Mieux vaut laisser l'IA retirer ces
alertes (voir plus bas) : une série de fausses détections ne sonne qu'une fois.

YOLOv9 (`s` et `t`, 320×320, OpenVINO sur CPU) a été comparé au modèle
gratuit sur 229 objets réels des caméras : pas plus de vraies personnes
trouvées ni de fausses écartées, pour 60 à 100 ms par image au lieu de 13 ms
sur un Ryzen 3 5400U. Le modèle par défaut est gardé.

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
| **Objets** | Toute revue où Frigate voit l'un de ces objets, alerte ou simple détection ; seuls ces objets sont décrits par l'IA | Les alertes Frigate (personne ou voiture par défaut), y compris une détection promue ensuite en alerte ; l'IA décrit tous les objets suivis |
| **De** / **À** | Alertes dans cette plage, par exemple la nuit, en heure locale ; `22:00` → `07:00` passe minuit, l'heure de fin est exclue. Donner les deux heures ou aucune | Toute la journée |
| **Hors de ces heures, quand la maison est vide** | En dehors de la plage, alertes aussi quand aucune personne de HA n'est dans la zone Maison (localisation des téléphones ; état inconnu = maison vide, pour ne rien manquer). Exemple : plage `21:00` → `08:00` et option cochée = la nuit toujours, le jour seulement en l'absence de tous | Désactivé |
| **Délai entre deux alertes** | Minutes sans détection du même objet, toutes caméras confondues, avant une nouvelle alerte : une personne qui passe devant le garage puis le jardin, ou qui travaille une heure au garage, donne une seule alerte, mais une voiture pendant ce temps est notifiée. Une revue part si l'un de ses objets n'a pas été vu depuis le délai | `0`, sans délai |
| **Attente de la description de l'IA** | Secondes pendant lesquelles une alerte ne montrant que des personnes attend la description de l'IA de Frigate : elle sonne avec la description, ou pas du tout si l'IA ne voit personne. Sans description à temps (IA en panne, personne immobile), elle part quand même. `30` convient avec Gemini | `0`, alerte immédiate |
| **Page ouverte en touchant une alerte** | Liste : **Vidéo de l'alerte**, ou un tableau de bord, ouvert sur sa première vue ; une carte Advanced Camera Card qui montre les caméras Frigate y ouvre la caméra de l'alerte sur sa dernière revue. Une autre page de HA peut être saisie, où `{camera}` devient le nom de la caméra dans Frigate | La vidéo de l'alerte |

### Ordre des vérifications

Chaque revue Frigate reçue par MQTT passe ces étapes dans l'ordre ; la
première qui échoue arrête tout, sans notification :

1. **Téléphones** : au moins un coché, et l'intégration MQTT configurée.
2. **Heure et présence** : dans la plage **De** / **À** ; sinon, option
   **quand la maison est vide** cochée et personne dans la zone Maison.
3. **Objets** : un objet choisi est vu ; sans objet choisi, la revue est une
   alerte Frigate.
4. **Caméra** : une caméra Netvue, parmi les **Caméras** cochées.
5. **Première fois** : la revue n'a pas déjà été notifiée.
6. **Délai** : l'un des objets de la revue (parmi les **Objets** choisis,
   s'il y en a) n'a été vu par aucune caméra
   depuis le **Délai entre deux alertes**. Chaque revue qui passe les étapes
   1 à 4, notifiée ou non, renouvelle l'heure de ses objets : une activité
   continue ne donne qu'une alerte. Une revue où l'IA n'a vu personne ne
   compte plus. Cette mémoire repart de zéro au redémarrage de HA.
7. **Attente de l'IA** : une revue ne montrant que des personnes (parmi les
   **Objets** choisis, s'il y en a) attend la description, au plus l'**Attente de la description de l'IA** ; sans elle,
   la notification part à la fin de l'attente. Un autre objet qui rejoint la
   revue la fait partir aussitôt.

La description IA d'une personne arrive ensuite (10 à 30 s). C'est une
réponse JSON (voir [Descriptions par IA](#descriptions-par-ia-facultatif)) :
seule sa phrase, `description`, est affichée, précédée de « Livraison : »
pour une livraison ; le verdict de l'objet (`person` pour une personne,
voir plus bas pour un autre type) et `delivery` décident :

- la phrase va toujours dans le **journal** de HA, même sans téléphone ;
- l'alerte en attente **sonne** avec ce texte ; l'alerte déjà envoyée le
  prend **sans sonner** ;
- si `delivery` est vrai, le téléphone **sonne**, une fois par alerte, même
  si les étapes 2, 3, 5 ou 6 avaient retenu l'alerte ; seules les étapes 1 et
  4 s'appliquent ;
- si `person` est faux, la détection était fausse, quand l'alerte ne montre
  que des personnes et que l'IA n'a vu personne sur aucune d'elles : l'alerte
  en attente n'est **pas envoyée**, celle déjà envoyée est **retirée** des
  téléphones, et la revue ne compte plus pour le délai. Une personne que l'IA
  voit ensuite dans la même revue (même dans un objet déjà décrit), ou un
  autre objet choisi qui la rejoint, la fait sonner ; la description d'un
  objet d'un autre type n'y change rien. Rien ne va au journal. Un objet où l'IA a vu
  une personne une fois n'est plus retiré, même si sa description suivante
  (fin du suivi) dit le contraire.
- dans Frigate (Netvue Local 0.20.0 ou plus), même sans téléphone, l'objet
  suivi dont le verdict est faux reçoit la **sous-étiquette** `fausse alerte`
  (`false alarm` si HA est en anglais), visible dans **Explorer** ; une
  description suivante qui le voit la retire, et elle ne revient plus. Rien n'est supprimé : un tableau de bord peut masquer les vidéos de
  ces objets d'après l'étiquette, et la retirer à la main (Explorer, objet
  suivi, **Modifier la sous-étiquette**, champ vide) les fait réapparaître.
  Seuls les objets suivis sont fiables : Frigate ne recopie l'étiquette dans
  une **revue** que si elle est déjà close, ce qui est rarement le cas à la
  description de fin de suivi, et ne l'en retire pas ensuite. La mémoire des
  objets décrits repart de zéro au redémarrage de HA et au rechargement de
  Netvue Local (options, caméra ajoutée) : une étiquette posée avant n'est
  plus retirée seule. Frigate injoignable ou objet inconnu : un
  avertissement dans le journal HA, sans étiquette ni nouvel essai.

Seuls de vrais booléens comptent : un champ absent ou mal formé ne retire
rien et ne fait pas sonner de livraison ; une livraison n'est jamais retirée,
même avec `person` faux. Une description en texte simple (fournisseur ou
prompt sans la réponse JSON) est affichée telle quelle, sans livraison ni
retrait.

Le verdict sur un objet est le champ qui porte le nom de son type dans
Frigate : `person` pour une personne, `car` pour une voiture. Netvue Local
(0.21.0 ou plus) lit ce type dans les messages `frigate/events`, car la
description ne le donne pas, et met ces champs dans la réponse des objets
choisis (voir [Descriptions par IA](#descriptions-par-ia-facultatif)). Un objet
sans ce champ dans la réponse n'a pas de verdict : sa phrase est affichée, il
n'est ni retiré ni étiqueté. Son type n'est inconnu que si HA ou Netvue Local
redémarre entre le dernier message de Frigate sur l'objet et sa description
(quelques secondes) ; il n'a alors pas de verdict non plus, même une fausse
personne. Une alerte de personnes n'est décidée que par ses personnes, quoi
que l'IA dise de ses autres objets, et même si l'un d'eux n'est jamais décrit.

Une caméra dont le flux reste coupé **5 minutes** est aussi notifiée
(« Caméra hors ligne »), à toute heure, puis son retour, sans son ; une seule
fois par coupure, même si Netvue Local est rechargé entre-temps (cette mémoire
repart de zéro au redémarrage de HA). Les **Caméras** cochées s'appliquent ;
les heures, la présence et le délai non.

Le parcours complet, de la détection Frigate au téléphone :

```mermaid
flowchart TD
  subgraph FR["Frigate"]
    A1["Flux _sd du pont, 5 i/s"] --> A2{"Objet suivi ?<br/>person, car, dog, cat"}
    A2 -- non --> Z0(["Ignoré"])
    A2 -- oui --> A3["Objet suivi, ajouté à une revue"]
    A3 --> A4{"Gravité de la revue"}
    A4 -- "person ou car" --> A5["alerte"]
    A4 -- "autre objet" --> A6["détection"]
    A5 & A6 --> A7[/"MQTT frigate/reviews<br/>new, update, end"/]
    A3 -- "person : 10 mises à jour" --> G1["Gemini répond en JSON<br/>person, delivery, description"]
    G1 --> A8[/"MQTT frigate/tracked_object_update"/]
  end

  subgraph RV["Netvue Local : revue reçue"]
    A7 --> R1{"① Un téléphone coché ?"}
    R1 -- non --> S1(["Rien"])
    R1 -- oui --> R2{"② Heure dans la plage De / À ?<br/>vide = toute la journée"}
    R2 -- oui --> R4
    R2 -- non --> R3{"Option maison vide cochée<br/>et personne dans la zone Maison ?<br/>inconnu = vide"}
    R3 -- non --> S1
    R3 -- oui --> R4{"Message valide,<br/>type new ou update ?"}
    R4 -- "non, ou end" --> S1
    R4 -- oui --> R5{"③ Objets choisis ?"}
    R5 -- oui --> R6{"Un objet choisi vu ?<br/>suffixe -verified ignoré"}
    R5 -- "non, vide" --> R7{"Gravité = alerte ?"}
    R6 -- non --> S1
    R7 -- non --> S1
    R6 -- oui --> R8
    R7 -- oui --> R8{"④ Caméra Netvue,<br/>reconnue par son nom Frigate ?"}
    R8 -- non --> S1
    R8 -- oui --> R9{"Parmi les Caméras cochées ?<br/>vide = toutes"}
    R9 -- non --> S1
    R9 -- oui --> RH["Note l'heure de ses objets"]
    RH --> R10{"⑤ Revue déjà notifiée ?"}
    R10 -- oui --> R13
    R10 -- non --> R11{"⑥ Un objet de la revue non vu<br/>depuis le délai, toutes caméras ?"}
    R11 -- non --> S1
    R11 -- oui --> R14{"⑦ Que des personnes<br/>et attente de l'IA ?"}
    R14 -- non --> R12["🔔 Notification<br/>titre : caméra · texte : objets<br/>photo : 1er objet · tag : revue"]
    R14 -- oui --> R15["En attente de la description"]
    R15 -- "fin de l'attente, ou autre objet" --> R12
    R15 --> R13
    R12 --> R13["Mémorise objets → revue<br/>100 dernières revues"]
  end

  subgraph DS["Netvue Local : description reçue"]
    A8 --> D1{"Type description, caméra Netvue,<br/>texte non vide ou verdict faux ?<br/>(verdict : champ du type de l'objet,<br/>lu dans frigate/events)"}
    D1 -- non --> S2(["Rien"])
    D1 -- oui --> DL["Sous-étiquette de l'objet dans Frigate :<br/>fausse alerte si verdict faux et objet jamais vu,<br/>retirée si l'IA le voit ensuite"]
    D1 -- oui --> DN{"verdict faux ?"}
    DN -- oui --> DN1{"Alerte de personnes seules,<br/>aucune vue par l'IA ?"}
    DN1 -- non --> S2
    DN1 -- oui --> DN2["Attente annulée, ou notification<br/>retirée (clear_notification)<br/>ne compte plus pour le délai"]
    DN -- non --> D2["Journal de HA<br/>(la phrase seule)"]
    D2 --> D3{"① Un téléphone coché ?"}
    D3 -- non --> S2
    D3 -- oui --> D4["tag = revue notifiée de l'objet,<br/>sinon l'objet lui-même"]
    D4 --> D5{"delivery vrai<br/>et ce tag n'a pas encore sonné ?"}
    D5 -- oui --> D6{"Notification déjà envoyée<br/>pour ce tag ?"}
    D5 -- non --> D7{"Alerte envoyée ou en attente<br/>pour ce tag ?"}
    D7 -- non --> S2
    D7 -- "oui, déjà sonné" --> D8["Texte remplacé, sans son"]
    D7 -- "oui, en attente" --> D9
    D6 -- oui --> D9["🔔 Avec ce texte, sonne"]
    D6 -- non --> D10{"④ Parmi les Caméras cochées ?"}
    D10 -- non --> S2
    D10 -- oui --> D11["🔔 Nouvelle notification Livraison<br/>photo de l'objet, sonne"]
  end

  R12 & D8 & D9 & D11 --> P1["Envoi à chaque téléphone coché<br/>même tag = remplace la précédente<br/>échec d'un téléphone : avertissement, les autres reçoivent"]
```

Un objet n'est vu que si Frigate le suit (`objects.track`). Les caméras que
Netvue Local ajoute à Frigate suivent `person`, `car`, `dog` et `cat` ; pour
une caméra ajoutée avant, ou un autre objet, l'ajouter dans l'éditeur de
configuration de Frigate ; pour n'être alerté que des personnes, choisir
`person` dans **Objets**, ou ne suivre que `person` dans Frigate. Le modèle
de détection gratuit de Frigate ne connaît
pas les colis ni les livreurs : il faut un modèle
[Frigate+](https://frigate.video/plus/) (`package`, `amazon`, `ups`,
`fedex`, `dhl`…), puis saisir le nom de l'objet dans **Objets**.

Une caméra est reconnue par son nom dans Frigate : celui que Netvue Local lui
a donné, ou celui sous lequel il l'a trouvée en lisant le flux du pont (pour
une source go2rtc, le nom du flux go2rtc) ; renommer ensuite la caméra dans
HA ne coupe pas ses alertes, qui prennent son nouveau nom. À chaque démarrage
de Frigate (message MQTT `frigate/available`, aussi reçu à chaque chargement de
Netvue Local), Netvue Local retrouve chaque caméra par le flux du pont qu'elle
lit : une caméra renommée dans Frigate, ce qui le redémarre, garde ses
alertes. Il donne aussi à chacune, dans Frigate, le nom qu'elle a dans HA :
un nom affiché changé dans Frigate seul est remplacé par celui de HA. Frigate s'annonce avant que son API réponde : Netvue Local réessaie
pendant une minute. Une caméra dont ce nom n'est pas connu (proposée
par une version antérieure, Frigate absent, nom déjà pris) est reconnue par le
nom tiré de celui de HA (`Entrée` → `entree`).

Prérequis et limites :

- l'intégration MQTT de HA, sur le broker où Frigate publie, avec le préfixe
  de sujets par défaut `frigate` (voir [MQTT](#mqtt)). Sans elle, le
  formulaire **Configurer** l'indique, et le journal HA avertit au chargement
  si des téléphones sont cochés ; recharger Netvue Local après avoir
  installé MQTT ;
- la carte Advanced Camera Card ouvre la dernière revue de la caméra, pas
  forcément celle de la notification si une autre a suivi.

### Descriptions par IA (facultatif)

Frigate peut faire décrire et vérifier chaque objet choisi (option **Objets**,
par défaut tous ceux qu'il suit) par une IA générative ; Netvue Local met
alors cette description dans la notification : elle sonne avec, si l'alerte
attendait l'IA (**Attente de la description de l'IA**), sinon elle remplace le
texte déjà reçu (« person ») sans faire sonner une deuxième fois. La
description arrive après quelques secondes de mouvement, une fois par
objet. Les images envoyées à l'IA quittent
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
       send_triggers:
         # À la fin du suivi : un passage court (moins de 10 images en
         # mouvement) n'est jamais décrit sans elle. Une personne qui reste est
         # décrite dès 10 images, puis à sa sortie ; ce second texte remplace
         # le premier sans faire sonner.
         tracked_object_end: true
         after_significant_updates: 10
   ```

Netvue Local (**0.21.0** ou plus) règle le reste d'après l'option **Objets**
des alertes : les objets choisis, ou tous ceux que Frigate suit sur les
caméras Netvue si aucun n'est choisi. À chaque chargement de l'intégration, à
chaque démarrage de Frigate et dès que l'option **Objets** change, il écrit
dans Frigate, seulement si quelque chose change :

- `objects.genai.objects` : ces objets, seuls décrits par l'IA ;
- `response_mime_type` et `response_json_schema` du fournisseur : une réponse
  JSON avec un booléen obligatoire par objet, du nom de son type (`person`,
  `car`, `dog`, `cat`…), puis `delivery` (un livreur ou un facteur apporte un
  colis ou du courrier) et `description` (la phrase affichée) ;
- `objects.genai.prompt` : un seul prompt, où Frigate met le type de l'objet
  décrit à la place de `{label}`, avec une ligne par objet qui définit son
  booléen. Les règles de la personne (pièges de nuit, livraison, style de la
  phrase) sont celles du prompt réglé sur les caméras réelles (texte dans
  `custom_components/netvue_local/frigate.py`). Les `object_prompts`, que
  Frigate préférerait, sont supprimés.

Frigate applique ces réglages sans redémarrer (vérifié sur un Frigate 0.18.4
jetable, en écoutant ce qu'il publie à ses processus : fournisseur rechargé
avec le nouveau schéma, caméras recevant les nouveaux objets et le nouveau
prompt). Ce sont des réglages globaux : une caméra qui fixe elle-même
`objects.genai.objects`, `prompt` ou `object_prompts` garde ses valeurs.
Modifier ces champs à la main ne sert à rien, Netvue Local les rétablit ; un
refus de Frigate est signalé dans le journal HA.

Netvue Local ne règle qu'un fournisseur Gemini au rôle `descriptions` (la
réponse JSON est une option de Gemini), et seulement si une caméra Netvue a
`objects.genai.enabled`. Si ce fournisseur sert aussi le chat (rôle `chat`)
ou si une caméra a des résumés de revue (`review.genai`), il le laisse tel
quel et le signale dans le journal HA : la réponse JSON les casserait.

Netvue Local décide avec les booléens, jamais d'après la phrase. Dans
**Explorer**, Frigate montre la réponse JSON, et la recherche par texte
l'indexe telle quelle. Son éditeur de description ne change que Frigate : la
version 0.18.4 ne publie pas le texte modifié sur MQTT, et Netvue Local ne le
voit pas. Seul le prompt des personnes a été réglé et validé sur les caméras
réelles ; les lignes des autres objets n'ont pas été essayées avec Gemini.

Le flux HD n'améliore pas nettement les descriptions : Frigate découpe la
personne dans les images de détection, et c'est le flou de mouvement, pas la
définition, qui limite les détails. Détecter sur le flux HD en 1280×720 donne
en revanche des captures de notification plus nettes et voit les objets plus
petits. Mesuré : décoder le flux HD coûte 8 % d'un cœur par caméra contre 1 %
pour le sous-flux, et environ 30 Mo de `/dev/shm` par caméra (256 Mo dans la
stack) :

```yaml
cameras:
  garage:
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:8554/netvue_ab12cd34
          roles: [detect, record]
    detect:
      width: 1280
      height: 720
```

Une caméra réglée en « SD seulement » n'a pas de flux HD : elle reste en
640×360.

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

Chaque objet décrit coûte une requête, de l'ordre d'un dixième de centime
avec `gemini-3.5-flash-lite`. **Objets** vide fait décrire tous les objets
suivis (personne, voiture, chien et chat sur une caméra ajoutée par Netvue
Local) : une requête par voiture qui se gare ou chat qui passe. N'y choisir
que la personne limite les descriptions aux personnes, mais aussi les
alertes. Quand Google est surchargé (erreur 503), Frigate
réessaie jusqu'à trois fois ; si la description manque malgré tout, l'alerte
part à la fin de l'attente, sans elle. Les descriptions apparaissent aussi dans Frigate
(**Explorer**).

**Livraisons** : une réponse avec `delivery` vrai (un livreur ou un facteur
apporte ou dépose un colis ou du courrier, selon le prompt) fait
sonner les téléphones (voir [l'ordre des vérifications](#ordre-des-vérifications)).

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
