# Accès distant : micro et vidéo avec Cloudflare TURN

Cette page explique comment regarder et parler hors du domicile (4G/5G) avec
le relais **Cloudflare Realtime TURN**. Sur le LAN, rien de tout cela n'est
nécessaire.

## Principe

L'URL HTTPS de Home Assistant (par exemple un tunnel Cloudflare existant)
transporte l'interface et la signalisation WebRTC. Le relais TURN, service
distinct, transporte l'image, le son et le micro quand le navigateur ne peut
pas joindre directement le go2rtc de Home Assistant. Rien à changer dans le
DNS, rien à installer sur le téléphone, aucun port à ouvrir sur la box ; le
RTSP et l'API du pont restent sur `127.0.0.1`.

Le pont obtient auprès de Cloudflare des identifiants temporaires (valables
1 h, renouvelés 15 min avant expiration) ; l'entité caméra les ajoute à la
configuration ICE que HA transmet au navigateur et à go2rtc. La clé et le
jeton ne quittent jamais le serveur.

**État :** implémenté et testé hors ligne ; l'usage réel à distance par le
relais reste à valider.

## 1. Créer une clé TURN

1. Ouvrir le [tableau de bord Cloudflare Realtime](https://dash.cloudflare.com/?to=/:account/calls)
   et créer une [clé TURN](https://developers.cloudflare.com/realtime/turn/generate-credentials/).
   Si la page ouvre **Serverless SFU**, choisir **TURN** dans la navigation
   Realtime : **ne pas créer d'application SFU**.
2. Noter l'**ID de la clé TURN** et le **jeton API généré pour cette même
   clé**.

Ne conviennent pas : l'App ID et l'App Secret d'une application SFU (même
s'ils ressemblent), l'ID ou le jeton d'un Cloudflare Tunnel, un jeton API
Cloudflare générique. Une seule clé suffit pour toutes les caméras.

## 2. La saisir dans Home Assistant

- À l'installation : dans le formulaire de l'intégration (voir
  [Installation](./installation.md)).
- Plus tard : ⋮ de l'entrée **Netvue Bridge** → **Reconfigurer**. Laisser le
  jeton vide conserve le jeton enregistré.

Le formulaire vérifie que le pont accepte la clé et que Cloudflare délivre des
identifiants. Le jeton est stocké dans l'entrée de configuration HA, jamais
affiché ni journalisé ; HA le renvoie au pont à chaque démarrage et après un
redémarrage du pont, qui ne le garde qu'en mémoire. Les variables
`NETVUE_CLOUDFLARE_TURN_*` du pont sont écrasées par cette configuration : ne
rien mettre dans Portainer, le YAML, Git, des journaux ou des captures
d'écran.

## 3. Tester

1. Activer **Paramètres → Système → Labs → Two-way audio**.
2. Sur le téléphone, couper le Wi-Fi et ouvrir **la même URL HTTPS** de Home
   Assistant en 4G/5G.
3. Ouvrir la caméra, activer le micro, parler : le son doit sortir du
   haut-parleur de la caméra.
4. L'activité TURN du tableau de bord Cloudflare, ou le type `relay` de la
   paire ICE retenue dans les diagnostics WebRTC du navigateur, confirme que
   le relais sert.

## Dépannage

Connexions nécessaires, toutes sortantes :

- le pont vers `rtc.live.cloudflare.com` en HTTPS (TCP 443) pour obtenir les
  identifiants ;
- Home Assistant (son go2rtc) et le navigateur vers `turn.cloudflare.com` en
  UDP 3478 ou TURN/TLS sur TCP 443.

| Symptôme | Cause probable | Solution |
|---|---|---|
| Le formulaire refuse la clé | ID au mauvais format, ou un seul des deux champs rempli | Saisir l'ID et le jeton de la même clé |
| `Cloudflare API HTTP 404` dans le journal du pont | Clé introuvable | Vérifier que l'ID correspond à une clé encore présente dans **Realtime → TURN** ; sinon créer une nouvelle clé et saisir son ID et son jeton |
| `401` ou `403` | Couple ID/jeton incorrect | Ressaisir le jeton de cette clé ; s'il est perdu, créer une nouvelle clé |
| Direct possible sur le LAN mais pas à distance | Relais non utilisé ou bloqué | Vérifier les connexions sortantes ci-dessus et le type `relay` |

Un échec TURN n'arrête pas le flux RTSP : le direct reste possible sur le LAN.

## Coût et retrait

La [tarification Realtime](https://developers.cloudflare.com/realtime/sfu/platform/pricing/)
annonce 1 000 Go sortants offerts par mois, partagés entre TURN et SFU, puis
0,05 $ US/Go. Une lecture directe sur le LAN ne consomme pas ce quota.

Pour revenir au mode local : ⋮ de l'entrée Netvue Bridge → **Reconfigurer**,
vider l'**ID de la clé TURN**.

## Voir aussi

- [Utilisation dans Home Assistant](./home-assistant.md)
- [Dépannage](./depannage.md)
- [Délais TURN et HTTP](./netvue-connections-and-reconnection.md#turn-et-http)
