# Utilisation dans Home Assistant

Cette page décrit l'intégration **Netvue Local** au quotidien : gérer les
caméras, lire les entités, regarder et parler, créer une alerte et télécharger
les diagnostics. L'installation est décrite dans [Installation](./installation.md).

## Organisation

L'intégration a **une seule entrée, Netvue Bridge** (le pont). Chaque caméra
est une sous-entrée de cette entrée et possède son propre appareil et ses
entités ; ces appareils sont rattachés à celui du pont, **Netvue Bridge**.
Home Assistant ne parle jamais le protocole Netvue : il pilote l'API locale du
pont, qui fait la découverte, l'authentification et la réception vidéo.

Home Assistant est la **seule source de vérité** : à chaque démarrage, et
après un redémarrage du pont, il renvoie au pont la configuration TURN et la
liste des caméras. Une session présente sur le pont mais absente de HA est
arrêtée. Un seul coordinateur interroge le pont toutes les 30 s
(`GET /api/v1/status`) pour toutes les caméras, puis sonde le flux RTSP de
chacune.

## Gérer les caméras

| Action | Où | Effet |
|---|---|---|
| Ajouter | Page de l'intégration → **Ajouter une caméra** | Recherche LAN par le pont, liste des caméras trouvées non configurées ; saisie libre d'une IPv4 privée possible ; un nom. La session démarre aussitôt |
| Renommer, changer l'IPv4 ou la qualité | ⋮ de la caméra → **Reconfigurer** (renommer aussi depuis la page de l'appareil, dont le nom l'emporte alors) | Le nouveau nom va aux alertes et au nom affiché dans Frigate. Changer l'IPv4 arrête l'ancienne session et démarre la nouvelle, sous le même nom de flux : Frigate n'a rien à changer. Changer la qualité redémarre la session (voir ci-dessous) |
| Supprimer | ⋮ de la caméra → **Supprimer** | Entités et appareil retirés, session du pont arrêtée |
| Modifier ou désactiver TURN | ⋮ de l'entrée Netvue Bridge → **Reconfigurer** | ID de clé vide = TURN désactivé ; jeton vide = jeton enregistré conservé |
| Supprimer l'intégration | ⋮ de l'entrée Netvue Bridge → **Supprimer** | Toutes les sessions du pont sont arrêtées |

Désactiver ou recharger l'intégration **ne coupe pas** les sessions du pont :
Frigate continue de lire les flux.

Le flux est nommé à l'ajout de la caméra d'après son numéro de série, que le
pont lit sur le réseau local : `AB12CD34` donne `netvue_ab12cd34`, servi sur
`rtsp://127.0.0.1:8554/netvue_ab12cd34` (et `…_sd` pour le sous-flux). Une
caméra que la recherche du pont n'a pas trouvée prend le nom de son adresse
(`netvue_192_168_10_2`). Le nom ne change plus ensuite, ni avec l'adresse ni
avec le nom de la caméra. Aucune URL, aucun
port ni identifiant n'est à saisir. Une même adresse, ou un même numéro de
série, ne peut être configuré qu'une fois ; un nom déjà pris reçoit `…_2`.

**Changement d'adresse suivi.** Netvue Local retient le numéro de série que le
pont lit sur chaque caméra. Une caméra qui ne répond plus à son adresse (session
« indisponible »), ou à l'adresse de laquelle répond une autre caméra, est
recherchée sur le réseau local par le pont, au plus une fois toutes les
5 minutes. Trouvée ailleurs, elle y est suivie, comme avec **Reconfigurer** :
même flux, mêmes entités, Frigate n'a rien à changer. Deux caméras qui ont
échangé leurs adresses sont suivies ensemble. Une adresse encore configurée
pour une caméra qui ne bouge pas n'est jamais prise. Le journal de HA
l'indique (avertissement « found at a new address »). Une caméra connue,
trouvée à une nouvelle adresse, n'est pas proposée par **Ajouter une caméra**.
**Reconfigurer** fait réapprendre le numéro de série à l'adresse donnée (autre
caméra, ou caméra remplacée). Le suivi passe par HA : HA arrêté, le pont
continue d'appeler l'ancienne adresse. Un bail DHCP fixe pour chaque caméra
reste conseillé.

**Qualité vidéo** (ajout ou **Reconfigurer**) :

- **HD (1080p)**, par défaut : deux sessions par caméra, le flux principal
  1080p (environ 2 Mbit/s) et le sous-flux 360p `_sd` pour la détection ;
- **SD seulement (360p, Wi-Fi faible)** : une seule session 360p (environ
  0,3 Mbit/s), servie sous les deux noms. Direct, enregistrement et détection
  sont en 360p ; Frigate n'a rien à changer. Pour une caméra qui décroche du
  Wi-Fi en HD : sans vidéo elle reste joignable, avec deux flux elle sature
  sa liaison (voir [Dépannage](depannage.md#caméra-qui-décroche-du-wi-fi)).

La recherche LAN envoie une diffusion UDP sur le réseau de `NETVUE_SOURCE` et
attend 2 s ; elle ne démarre aucune session. Une liste vide ne prouve pas
l'absence de caméra (diffusion filtrée, modèle non pris en charge) : saisir
alors l'adresse.

## Entités d'une caméra

| Entité | Type | Contenu |
|---|---|---|
| Netvue | Caméra | Direct, son et micro par le go2rtc de HA ; image instantanée. Nommée `Salon Netvue` (`camera.salon_netvue`), pour laisser `camera.salon` à la caméra de l'intégration Frigate |
| Caméra indisponible | Capteur binaire (problème) | `on` quand le flux RTSP du pont n'annonce pas de vidéo H.264 : pratique pour les alertes |
| Détection Frigate indisponible | Capteur binaire (problème) | `on` quand le sous-flux `_sd`, sur lequel Frigate détecte, ne reçoit plus d'images ; inconnu sans sous-flux ; en SD seulement, suit le flux unique, qui sert aussi la détection |
| État de la session | Capteur (diagnostic) | `supervising`, `stopping`, `stopped`, `failed` ; attribut `error` en cas d'échec |
| Diagnostic caméra | Capteur (diagnostic) | Cause lisible, voir ci-dessous |
| Images par seconde | Capteur | Cadence publiée du flux principal ; sous 3, images-clés seules |
| Débit vidéo | Capteur | kbit/s reçus de la caméra |
| Résolution | Capteur | Par exemple `1920×1080` ; indisponible avant la première image |
| Redémarrer la session | Bouton (configuration) | Arrête puis relance la session, pour reconnecter la caméra sans attendre ; une session en échec est aussi relancée par le pont chaque minute. Indisponible pendant un arrêt en cours |

Le capteur binaire « Flux RTSP H.264 disponible », inverse exact de
**Caméra indisponible**, a été retiré : il est supprimé des installations
existantes au chargement de l'intégration.

Les miniatures (image demandée à une taille donnée : cartes, badges) sont
prises par le FFmpeg de HA sur le sous-flux 360p `_sd` tant que le pont le dit
connecté, puis réduites par HA : une carte affiche au plus du 640×360. Une
image demandée sans taille (action `camera.snapshot`, notifications) vient du
flux principal, par le go2rtc de HA ; de même toute image sans sous-flux (SD
seulement, `NETVUE_SUB_STREAM=0`, sous-flux coupé). Pour le petit badge 80×80
à côté du nom, l'image entière est inscrite sur fond noir, sans déformation ;
les autres captures ne sont pas modifiées. Sans vidéo, cadence et débit
valent 0. Pendant les reconnexions automatiques,
la session reste `supervising` : c'est le **Diagnostic caméra** qui montre la
reprise.

### États du Diagnostic caméra

| État | Signification |
|---|---|
| Fonctionnement normal | Flux publié |
| Flux vidéo ralenti ou interrompu | Plus de 10 s sans image ; la session reste ouverte |
| Reconnexion en cours | Le pont réessaie (2, 4, 8, 16 puis 30 s) |
| Caméra indisponible, nouvelles tentatives en cours | Trois échecs de suite ; le pont continue |
| Direct refusé par la caméra | La caméra répond par une erreur à la demande de direct (`A=11`), le plus souvent sa limite de sessions ; le pont réessaie. Code dans `last_error` ou `details` |
| Flux vidéo rétabli | Pendant 35 s après une reprise |
| Flux vidéo indisponible | Session active mais pas de flux RTSP H.264 |
| Gestionnaire Netvue indisponible | API du pont injoignable |
| Authentification refusée | Échec définitif : login refusé |
| Connexion à la caméra impossible | Échec définitif de connexion |
| Publication RTSP impossible | Échec définitif côté RTSP |
| Données caméra invalides | Protocole ou H.264 invalide |
| Flux vidéo interrompu ou pas prêt | Échec définitif du flux vidéo |
| Arrêt en cours, Session arrêtée, Échec de la session, État de session inconnu | État de la session |

Attributs : `connection_state`, `reconnection_count`, `last_error`,
`details` (diagnostic technique), et si le
pont les fournit `connection_port`, `wifi_ssid` et `capabilities`
(`audio`, `flip`, `light`, `sd_card` ; une capacité absente est inconnue, pas
fausse). Ces valeurs ne sont pas journalisées. L'heure de la dernière image et
la durée de coupure, qui changent à chaque interrogation, ne sont pas reprises :
l'état n'est écrit dans l'historique que lorsqu'il change (statut du pont pour
les consulter).

Après un échec, le pont relance la session toutes les minutes ; corriger la
cause puis appuyer sur **Redémarrer la session** pour ne pas attendre. Voir
[Dépannage](./depannage.md).

### Fiche appareil

Si le pont les fournit, l'appareil indique le fabricant **Netvue**, le numéro
de série et le firmware ; aucun modèle n'est déduit. Une valeur absente d'une
réponse ne remplace pas la dernière valeur connue. Le numéro de série ne
désigne pas l'appareil (deux caméras de même série restent deux appareils) ;
il nomme son flux et sert à la suivre quand elle change d'adresse (voir plus haut).

## Appareil du pont

L'appareil **Netvue Bridge** porte la version du pont (`dev`, ou le commit de
l'image publiée), mise à jour quand elle change ; pendant une coupure du pont,
la dernière connue reste affichée. Il a une entité :

| Entité | Type | Contenu |
|---|---|---|
| Connectivité | Capteur binaire (connectivité, diagnostic) | `on` quand la dernière lecture de l'API du pont (toutes les 30 s) a réussi ; pratique pour une alerte « pont injoignable » |

## Regarder et parler

Le lecteur est celui de Home Assistant (carte **Image** ou **Entité**, boîte
de dialogue de la caméra) ; vidéo, son et micro passent par le **go2rtc intégré
à HA** à partir du flux RTSP du pont. Pour une chronologie Frigate dans un
tableau de bord, [Advanced Camera Card](https://github.com/dermotduffy/advanced-camera-card)
fonctionne aussi.

Pour le micro :

1. Activer **Paramètres → Système → Labs → Two-way audio** (HA 2026.11 ou plus).
2. Ouvrir Home Assistant en **HTTPS** (le navigateur refuse le micro sinon).
3. Appuyer sur le micro du lecteur et autoriser le navigateur.

Comportement :

- La caméra est en **demi-duplex** : son micro est coupé pendant qu'on parle.
- Plusieurs personnes peuvent regarder en même temps, mais **une seule parle**
  à la fois.
- Le pont ouvre la parole après 200 ms de voix et la referme après 1 s de
  silence ; une parole continue est limitée à 60 s. Un micro coupé dans le
  navigateur (il envoie une trame de silence répétée) est reconnu et rend la
  parole.
- Appuyer sur le micro ne recrée jamais la session caméra ; une erreur de
  parole ne coupe pas la vidéo.

Validé en réel en décembre 2026 : son audible sur le haut-parleur depuis le
navigateur et l'iPhone, sur le LAN puis en 4G par TURN (voir
[Accès distant](./acces-distant.md)).

## Exemple : alerte « caméra indisponible »

Netvue Local notifie déjà les téléphones choisis pour les alertes Frigate quand le flux
reste coupé 5 minutes (voir [Frigate](./frigate.md#ordre-des-vérifications)).
Pour un autre délai ou un autre service, le capteur **Caméra indisponible**
sert directement de déclencheur. Un délai évite les fausses alertes pendant
une reconnexion courte :

```yaml
alias: Alerte caméra Entrée indisponible
triggers:
  - trigger: state
    entity_id: binary_sensor.entree_camera_indisponible
    to: "on"
    for:
      minutes: 2
actions:
  - action: notify.notify
    data:
      title: Caméra Entrée
      message: >-
        Flux indisponible depuis 2 minutes
        ({{ states('sensor.entree_diagnostic_camera') }}).
```

Adapter les `entity_id` à ceux affichés dans la fiche de la caméra.

## Réparations

Dans **Paramètres → Système → Réparations**, seulement ce qui demande une
action ; chaque réparation disparaît d'elle-même une fois le problème réglé :

- **Pont Netvue à mettre à jour** : le pont est plus ancien que l'intégration.
  Mettre à jour la stack (voir [Installation](./installation.md#mettre-à-jour)).
- **_Caméra_ non ajoutée à Frigate** : Frigate a refusé la caméra, voir
  [Ajout automatique des caméras](./frigate.md#ajout-automatique-des-caméras).
- **Clé TURN non reprise** : après la migration depuis une version antérieure
  à 0.6, saisir la clé TURN (⋮ → **Reconfigurer** sur l'entrée Netvue Bridge).

Un pont injoignable n'en crée pas : un redémarrage normal du pont dure de 5 à
40 s, et le capteur **Diagnostic caméra** (**Gestionnaire Netvue
indisponible**) et les alertes « caméra hors ligne » le signalent déjà.

## Diagnostics

Sur l'entrée Netvue Bridge : ⋮ → **Télécharger les diagnostics**. Le fichier
contient la version du pont et, par caméra, l'état de la session, la santé du
flux et les métadonnées, ainsi que l'état de TURN. Si le pont est injoignable, il ne
contient que la liste des caméras configurées. La clé et le jeton TURN, les adresses
IPv4, les numéros de série et les SSID sont masqués. Les messages d'erreur du
pont sont gardés tels quels : les relire avant de partager le fichier.

## Ce que l'intégration ne fait pas

Ni détection d'objets, ni enregistrement, ni relecture : c'est le rôle de
[Frigate](./frigate.md), à qui chaque caméra est proposée automatiquement.
Netvue Local envoie seulement les alertes de Frigate sur les téléphones
choisis (voir [Alertes sur les téléphones](./frigate.md#alertes-sur-les-téléphones)).

## Voir aussi

- [Installation](./installation.md)
- [Accès distant (TURN)](./acces-distant.md)
- [Dépannage](./depannage.md)
- [Fonctionnement](./fonctionnement.md)
