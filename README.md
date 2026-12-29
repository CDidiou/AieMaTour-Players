# AieMaTour-Players

Serveur de joueurs d'AieMaTour. Tout client passe par lui : il y obtient la liste des serveurs de jeu et un **ticket**, qu'il présente ensuite au serveur de jeu. Pour l'instant : mode invité seulement (les comptes viendront plus tard).

L'API et le format des tickets sont décrits dans [`contrat/`](contrat/README.md).

## Première installation

Il faut [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run aiematour-joueurs generer-cle
```

La commande crée :

- `secrets/cle.pem` : la clé **privée**, qui signe les tickets. Elle reste sur cette machine et n'est pas versionnée ; la sauvegarder à part.
- `cles_publiques/cle.pem` : la clé **publique**, à copier dans le dossier `config/cles/` de chaque serveur de jeu.

Puis, dans `config/joueurs.yaml`, mettre l'adresse de votre serveur de jeu telle que les joueurs la voient (par exemple `ws://192.168.1.20:8765`). `instance_id` doit être celui du serveur de jeu (`identity.instance_id`).

## Lancement

```bash
uv run aiematour-joueurs
```

Il écoute sur le port 8780. Vérification : <http://127.0.0.1:8780/v1/sante>. Dans le client, l'adresse à saisir est `http://<cette-machine>:8780`.

## HTTPS

`http://` convient au développement sur le réseau local seulement. Pour un accès depuis Internet, placer un proxy HTTPS devant, sur la même machine, par exemple Caddy :

```text
joueurs.example.org {
    reverse_proxy 127.0.0.1:8780
}
```

et mettre `reseau.ecoute: 127.0.0.1`. L'adresse des joueurs (`X-Forwarded-For`) n'est crue que si elle vient de ce proxy local.

## Limites actuelles

- 20 tickets invités par adresse et par tranche de 10 minutes, comptés en mémoire (remis à zéro au redémarrage).
- La liste des serveurs de jeu est dans la configuration : la modifier demande un redémarrage.

## Tests

```bash
uv run pytest
uv run ruff check src tests
uv run mypy
```
