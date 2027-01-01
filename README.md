# AieMaTour-Players

Serveur de joueurs d'AieMaTour. Tout client passe par lui : il y obtient la liste des serveurs de jeu et un **ticket**, qu'il présente ensuite au serveur de jeu. Il gère les comptes, accueille les invités et tient les statistiques des duels à partir des résultats que lui envoient les serveurs de jeu.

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

## Comptes

Ils sont créés par l'administrateur, sur cette machine ; le serveur peut tourner pendant ce temps.

```bash
uv run aiematour-joueurs compte ajouter alice --pseudo Alice   # demande le mot de passe
uv run aiematour-joueurs compte lister
uv run aiematour-joueurs compte mot-de-passe alice             # ferme ses sessions
uv run aiematour-joueurs compte desactiver alice               # ferme ses sessions
uv run aiematour-joueurs compte activer alice
uv run aiematour-joueurs compte deconnecter alice              # ferme ses sessions
```

Identifiant : 3 à 32 caractères (`a-z`, `0-9`, `.`, `_`, `-`). Mot de passe : 8 à 128 caractères (un compte qui en a un plus court ne peut plus se connecter : lui en donner un nouveau). Le pseudo, affiché en jeu, est unique et ne commence pas par « Invité ».

La base est `donnees/joueurs.db` : mots de passe hachés (Argon2) et empreintes des sessions (90 jours). La sauvegarder ; elle n'est pas versionnée.

## Inscription par les joueurs

1. Mettre `inscription.autorisee: true` dans `config/joueurs.yaml`, puis redémarrer.
2. Définir le code d'invitation, à donner aux joueurs (changeable à tout moment, sans redémarrage) :

```bash
uv run aiematour-joueurs inscription code              # tiré au hasard et affiché
uv run aiematour-joueurs inscription code mon-code     # au moins 6 caractères
```

Les joueurs créent ensuite leur compte depuis le client, et peuvent y changer leur mot de passe et leur adresse e-mail facultative. `compte lister` affiche les adresses ; `compte desactiver` écarte un compte.

## Résultats et statistiques

Seuls les duels entre deux comptes différents comptent. Pour qu'un serveur de jeu transmette les siens :

1. sur le serveur de jeu : `uv run aiematour-serveur --generer-cle`, puis remplir la section `results` de `config/serveur.yaml` ;
2. copier la clé publique affichée dans `cles_instances/` ici et l'indiquer dans la fiche du serveur (`cle_publique`) de `config/joueurs.yaml` ;
3. redémarrer les deux serveurs.

Un résultat n'est accepté que si les deux comptes ont reçu un ticket pour ce serveur de jeu. Les tickets délivrés avant cette version ne sont pas tracés : après la mise à jour, les joueurs doivent se reconnecter.

```bash
uv run aiematour-joueurs resultats lister [yoga]
uv run aiematour-joueurs resultats annuler yoga --depuis 2026-12-01
```

L'annulation porte sur les résultats **reçus** depuis ce jour (UTC) et les statistiques sont recalculées. Pour écarter un serveur de jeu, retirer aussi sa fiche.

## Versions minimales

La section `versions` de `config/joueurs.yaml` donne la version minimale du client (`client_min`) et du serveur de jeu (`serveur_jeu_min`). Un client trop ancien reçoit un message de mise à jour ; un serveur de jeu trop ancien est refusé par le client. Avant de relever `client_min`, installer le nouvel export sur les appareils.

## Thèmes

Le thème `classic` est dans le client ; les autres se publient ici, pour un serveur de jeu à la fois. Le serveur peut tourner pendant ce temps.

```bash
uv run aiematour-joueurs theme publier yoga themes/medieval      # nom du dossier = identifiant (--id pour un autre)
uv run aiematour-joueurs theme lister [yoga]
uv run aiematour-joueurs theme retirer yoga medieval
uv run aiematour-joueurs theme historique yoga medieval          # publications, avec leur date
uv run aiematour-joueurs theme revenir yoga medieval             # reprend la précédente
uv run aiematour-joueurs theme revenir yoga medieval 2           # ou celle-ci
uv run aiematour-joueurs theme defaut yoga medieval              # ou classic ; --oublier
```

Pour créer un thème, copier `themes/medieval/` et changer `theme.json` et les images. Les six personnages sont obligatoires ; le reste vient du thème classique. Images de personnage : PNG ou WebP, 256 px et 100 Kio au plus ; thème entier : 8 Mio. Publier de nouveau crée une nouvelle publication, seulement si quelque chose a changé.

`revenir` ne réécrit rien : il crée une nouvelle publication avec le contenu d'une ancienne, que les joueurs reçoivent à leur prochaine connexion au serveur. Il rétablit aussi un thème retiré, avec un numéro.

`theme defaut` choisit, sans redémarrage, le thème des joueurs qui n'ont rien choisi. Il prend le pas sur `theme_defaut` de `config/joueurs.yaml` jusqu'à `--oublier`. Les thèmes publiés sont dans `donnees/themes/` : les sauvegarder avec la base.

## Mode amusant

Les personnages prennent le visage des joueurs. Il est réservé aux **comptes** : un invité ne voit aucun portrait. Mettre `mode_amusant: true` dans la fiche du serveur de `config/joueurs.yaml` et redémarrer ; tout le reste se fait sans redémarrage.

### Âge

Le joueur donne sa date de naissance à l'inscription. Un mineur, ou un compte sans date (créé avant cette version), peut activer le mode mais ne peut pas envoyer de selfie. La date est déclarative : rien ne la vérifie. Le joueur ne la saisit qu'une fois ; pour la corriger :

```bash
uv run aiematour-joueurs compte ajouter alice --naissance 1990-05-04
uv run aiematour-joueurs compte naissance alice 1990-05-04   # mineur : selfie et portraits effacés
```

### Des selfies aux portraits

1. Depuis le client (Compte, « Mon selfie »), un majeur envoie sa photo après avoir accepté qu'elle soit confiée à l'administrateur et à un service d'intelligence artificielle externe.
2. Récupérez-la, et faites-en des portraits à partir des modèles de `portraits/references/` (`golem.png`, `mage.png`, etc. : images carrées, les six ne sont pas obligatoires), dans un dossier **hors de Git**.
3. Proposez-les : le joueur les accepte ou les refuse dans le client.
4. Le joueur autorise ses portraits, serveur de jeu par serveur de jeu.
5. Choisissez qui représente chaque personnage.

```bash
uv run aiematour-joueurs selfies lister
uv run aiematour-joueurs selfies exporter alice chemin/vers/travail   # à supprimer ensuite
uv run aiematour-joueurs portraits proposer alice chemin/vers/alice
uv run aiematour-joueurs portraits representant yoga mage alice
uv run aiematour-joueurs selfies effacer alice                        # photo, portraits, accords
```

La photo est effacée au bout de 90 jours. Les portraits acceptés restent jusqu'à ce que le joueur efface tout (`selfies effacer` fait de même).

### Portraits sans selfie

Vous pouvez aussi publier directement des portraits pour un serveur de jeu ; un représentant passe avant l'image publiée du même personnage.

```bash
uv run aiematour-joueurs portraits publier yoga chemin/vers/famille   # remplace la composition publiée
uv run aiematour-joueurs portraits lister [yoga]
uv run aiematour-joueurs portraits retirer yoga [mage]                # un personnage, ou tous
```

Ce sont des visages : ne publiez que ceux de personnes d'accord (avec un parent pour un enfant). Aucun droit n'est vérifié pour ces images-là.

### Conservation

Les selfies et les portraits sont dans `donnees/selfies/`, les portraits publiés dans `donnees/portraits/`. Deux effacements restent à votre charge : les **sauvegardes** qui contiennent ces dossiers, et les copies que vous avez exportées ou envoyées au service externe. Si le serveur est joignable depuis Internet, les photos ne doivent passer qu'en HTTPS.

## Instance privée

Dans `config/joueurs.yaml`, réserver un serveur de jeu à certains comptes :

```yaml
  - instance_id: famille
    nom: Entre nous
    adresses: [wss://jeu.example.org]
    invites_acceptes: false
    comptes_autorises: [alice, bob]   # identifiants, pas pseudos
```

Les autres ne le voient pas et n'obtiennent pas de ticket pour lui.

## HTTPS

`http://` convient au développement sur le réseau local seulement : mot de passe et session y circulent en clair. Le client refuse d'ailleurs de se connecter à un compte en `http://` hors du réseau local. Pour un accès depuis Internet, placer un proxy HTTPS devant, sur la même machine, par exemple Caddy :

```text
joueurs.example.org {
    reverse_proxy 127.0.0.1:8780
}
```

et mettre `reseau.ecoute: 127.0.0.1`. L'adresse des joueurs (`X-Forwarded-For`) n'est crue que si elle vient de ce proxy local.

## Limites actuelles

- 20 tickets invités par adresse et par tranche de 10 minutes, et 5 mots de passe faux par minute, comptés en mémoire (remis à zéro au redémarrage).
- La liste des serveurs de jeu est dans la configuration : la modifier demande un redémarrage.

## Tests

```bash
uv run pytest
uv run ruff check src tests
uv run mypy
```
