# Contrat du serveur de joueurs (1.5)

Ce dossier est le seul lien entre ce serveur, le serveur de jeu et le client. Il est **écrit à la main** et la référence est ici ; le dépôt `aiematour` en garde une copie (`contracts/joueurs/`) pour ses tests.

| Fichier | Contenu |
| --- | --- |
| `api.yaml` | API HTTPS du serveur de joueurs (OpenAPI 3.1) |
| `ticket.schema.json` | contenu d'un ticket |
| `resultat.schema.json` | contenu d'un résultat de duel |
| `exemples/` | clé publique d'exemple et tickets signés, valides et refusés |

## Ticket

Un JWT compact signé en Ed25519 : en-tête `{"alg": "EdDSA", "typ": "JWT", "kid": "..."}`. Le client le transmet sans le lire. Durée : 120 s.

## Versions

Le client annonce sa version par l'en-tête `X-AieMaTour-Version` ; trop ancien ou sans en-tête, il reçoit 426 `client_trop_ancien` avec un message à afficher. La réponse d'un ticket donne `version_min_serveur` : le client compare la version annoncée par `welcome` et n'utilise pas un serveur de jeu plus ancien. Seuls les trois nombres sont comparés.

## Thèmes

`GET /v1/instances/{instance_id}/themes` liste les thèmes d'un serveur de jeu ; chaque publication a un manifeste immuable, dont les fichiers se téléchargent par leur empreinte (`GET /v1/fichiers/{sha256}`). Le client vérifie la taille et l'empreinte avant tout usage. Le manifeste ne contient que des identifiants logiques, jamais de chemin. Une ressource facultative absente d'un thème est prise dans le thème classique du client.

## Portraits du Mode amusant

`GET /v1/instances/{instance_id}/portraits` dit si le serveur de jeu propose le mode et donne la composition actuelle ; `…/portraits/{sha256}` en télécharge un. Mêmes droits que pour un ticket, mais **jamais pour un invité**. Le client efface les portraits qui ne sont plus dans la composition, et tous à la déconnexion.

Les routes `/v1/moi/…` du mode amusant portent l'échange des selfies : un compte majeur envoie sa photo (avec la version du texte de consentement donnée par `GET /v1/moi/amusant`), reçoit plus tard des propositions, les accepte ou les refuse, puis autorise leur diffusion serveur de jeu par serveur de jeu. `DELETE /v1/moi/selfie` efface tout.

## Vérification par le serveur de jeu

Dans cet ordre, la première règle non respectée donne le code d'erreur.

| Règle | Code |
| --- | --- |
| Format JWT, `alg` égal à `EdDSA` (aucun autre), `kid` connu, signature exacte, `iss` et contenu conformes au schéma | `ticket_invalide` |
| `aud` égal à l'identifiant de l'instance | `ticket_autre_instance` |
| `exp` non dépassé et `iat` pas dans le futur, avec 30 s de tolérance ; `iat` non antérieur au démarrage de l'instance | `ticket_expire` |
| `jti` jamais utilisé | `ticket_deja_utilise` |

Un ticket n'est consommé que si la connexion est acceptée : après un code d'accès faux, le même ticket resert.

## Exemples

Dans `exemples/tickets.json`, chaque cas donne l'heure à simuler (`horloge`, secondes Unix) et l'erreur attendue (`null` : accepté). La clé privée des exemples n'a pas été conservée ; les tests qui signent des tickets créent leur propre clé.

## Résultats de duel

Le serveur de jeu les envoie par `POST /v1/resultats` (voir `api.yaml`) : un JWT compact signé en Ed25519, en-tête `{"alg": "EdDSA", "typ": "JWT", "kid": "<instance_id>"}`, contenu décrit par `resultat.schema.json`.

Le serveur de joueurs vérifie, dans cet ordre :

| Règle | Réponse |
| --- | --- |
| Instance connue, avec une clé publique, et signature exacte | 401 `signature_invalide` |
| Contenu conforme au schéma, `iss` égal au `kid`, vainqueur et compte coupé parmi les joueurs | 400 `requete_invalide` |
| Couple `(instance_id, partie_id)` déjà connu | 200 `deja_enregistre` |
| Chacun des deux comptes a reçu un ticket pour cette instance avant la fin de la partie (30 s de tolérance) | 422 `resultat_refuse` |

Seuls les duels entre deux comptes différents sont envoyés.

`exemples/resultats.json` donne des résultats signés avec la réponse attendue ; la clé publique est `exemples/cle_instance.pem` (instance `maison`) et la clé privée n'a pas été conservée.
