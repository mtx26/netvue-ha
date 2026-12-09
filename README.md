# Netvue Bridge

Utiliser des caméras **Netvue** (Vigil) en local, sans cloud, dans **Home
Assistant** et **Frigate** : direct, son, micro, détection et enregistrement.

```text
Caméras Netvue ──(LAN, protocole Netvue)──► Pont Go netvue-bridge
                                             │ RTSP 127.0.0.1:8554 (1080p + son + micro, 360p _sd)
                                             │ API  127.0.0.1:8765 (pilotée par HA)
                       ┌─────────────────────┴──────────────────────┐
                       ▼                                            ▼
     Home Assistant (intégration Netvue Local,            Frigate (détection,
     lecteur natif via son go2rtc, micro)                 enregistrement, relecture)
```

Le pont se comporte comme une caméra IP RTSP standard ; l'intégration
**Netvue Local** ajoute les caméras, expose leur état et fournit le relais
TURN pour l'accès distant.

## Démarrage rapide

1. Dans Portainer, déployer [deployment/go-stack.yaml](deployment/go-stack.yaml)
   avec `NETVUE_NODE` (nœud de HA) et `NETVUE_SOURCE` (IPv4 LAN du nœud).
2. Dans HACS, ajouter le dépôt `https://github.com/mtx26/netvue-ha`
   (catégorie Intégration), installer **Netvue Local**, redémarrer HA.
3. **Paramètres → Appareils et services → Ajouter une intégration → Netvue
   Local** (clé TURN facultative).
4. Sur la page de l'intégration, **Ajouter une caméra** : choisir une caméra
   trouvée sur le LAN ou saisir son IPv4.

Guide détaillé : [Installation](docs/installation.md).

## Documentation

Tout est dans le **[wiki](docs/README.md)** : installation, utilisation dans
Home Assistant, accès distant, Frigate, dépannage, fonctionnement, pont Go,
tests et protocole.

## Sécurité

L'API et le RTSP du pont écoutent sur `127.0.0.1` sans authentification et le
protocole Netvue observé n'est pas chiffré : utiliser un LAN de confiance et ne
jamais exposer ces ports. Les tests synthétiques ne prouvent ni la
compatibilité avec tous les modèles ni la stabilité prolongée.
