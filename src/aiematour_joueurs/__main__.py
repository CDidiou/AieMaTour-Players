"""Commandes ``aiematour-joueurs`` : servir (par défaut), clés, comptes, résultats
et thèmes."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from aiematour_joueurs import cles
from aiematour_joueurs.annuaire import Annuaire
from aiematour_joueurs.api import creer_application
from aiematour_joueurs.comptes import DepotComptes, ErreurCompte, generer_code
from aiematour_joueurs.config import Config, ErreurConfig, charger
from aiematour_joueurs.limites import LimiteParAdresse
from aiematour_joueurs.resultats import JournalResultats
from aiematour_joueurs.themes import DepotThemes
from aiematour_joueurs.tickets import Emetteur

logger = logging.getLogger("aiematour_joueurs")

CONFIG_PAR_DEFAUT = "config/joueurs.yaml"
DOSSIER_PUBLIC = "cles_publiques"
ESSAIS_PAR_MINUTE = 5


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    analyseur = argparse.ArgumentParser(prog="aiematour-joueurs")
    analyseur.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("AIEMATOUR_JOUEURS_CONFIG", CONFIG_PAR_DEFAUT)),
    )
    commandes = analyseur.add_subparsers(dest="commande")
    commandes.add_parser("servir", help="lancer le serveur (par défaut)")
    commandes.add_parser("generer-cle", help="créer la clé de signature")
    compte = commandes.add_parser("compte", help="gérer les comptes")
    actions = compte.add_subparsers(dest="action", required=True)
    ajouter = actions.add_parser("ajouter", help="créer un compte")
    ajouter.add_argument("identifiant")
    ajouter.add_argument("--pseudo", help="nom affiché en jeu (sinon l'identifiant)")
    actions.add_parser("lister", help="lister les comptes")
    for nom, aide in (
        ("mot-de-passe", "changer le mot de passe et fermer les sessions"),
        ("desactiver", "interdire le compte et fermer les sessions"),
        ("activer", "rétablir un compte désactivé"),
        ("deconnecter", "fermer les sessions"),
    ):
        actions.add_parser(nom, help=aide).add_argument("identifiant")
    inscription = commandes.add_parser("inscription", help="inscription des joueurs")
    actions = inscription.add_subparsers(dest="action", required=True)
    actions.add_parser("code", help="changer le code d'invitation").add_argument(
        "code", nargs="?", help="absent : un code est tiré au hasard"
    )
    theme = commandes.add_parser("theme", help="thèmes des serveurs de jeu")
    actions = theme.add_subparsers(dest="action", required=True)
    publier = actions.add_parser("publier", help="publier un dossier de thème")
    publier.add_argument("instance")
    publier.add_argument("dossier", type=Path)
    publier.add_argument("--id", help="identifiant (sinon le nom du dossier)")
    actions.add_parser("lister", help="lister les thèmes proposés").add_argument(
        "instance", nargs="?"
    )
    retirer = actions.add_parser("retirer", help="ne plus proposer un thème")
    retirer.add_argument("instance")
    retirer.add_argument("theme")
    resultats = commandes.add_parser("resultats", help="journal des duels")
    actions = resultats.add_subparsers(dest="action", required=True)
    actions.add_parser("lister", help="lister les résultats").add_argument(
        "instance", nargs="?"
    )
    annuler = actions.add_parser("annuler", help="annuler les résultats d'une instance")
    annuler.add_argument("instance")
    annuler.add_argument(
        "--depuis",
        required=True,
        type=_jour,
        help="AAAA-MM-JJ (UTC) : reçus depuis ce jour inclus",
    )
    return analyseur.parse_args(argv)


def _jour(texte: str) -> int:
    """Minuit UTC de ce jour, en secondes Unix."""
    try:
        return int(datetime.strptime(texte, "%Y-%m-%d").replace(tzinfo=UTC).timestamp())
    except ValueError:
        raise argparse.ArgumentTypeError("date attendue : AAAA-MM-JJ") from None


def _resultats(config: Config, arguments: argparse.Namespace) -> None:
    journal = JournalResultats(Path(config.donnees.base))
    if arguments.action == "annuler":
        nombre = journal.annuler(arguments.instance, arguments.depuis)
        print(f"{nombre} résultat(s) annulé(s). Les statistiques en tiennent compte.")
        return
    noms = {c.compte_id: c.identifiant for c in _depot(config).lister()}
    for instance, partie, recu, fin, un, deux, vainqueur, annule in journal.lister(
        arguments.instance
    ):
        date = datetime.fromtimestamp(recu, UTC).strftime("%Y-%m-%d %H:%M")
        gagnant = noms.get(vainqueur, vainqueur) if vainqueur else "-"
        print(
            f"{date}  {instance}  {partie[:8]}  {fin:<15}  "
            f"{noms.get(un, un)} / {noms.get(deux, deux)}  vainqueur : {gagnant}"
            f"{'  [annulé]' if annule else ''}"
        )


def _depot(config: Config) -> DepotComptes:
    return DepotComptes(Path(config.donnees.base))


def _cles_instances(config: Config) -> dict[str, Ed25519PublicKey]:
    """Clé publique de chaque serveur de jeu qui transmet des résultats."""
    trouvees: dict[str, Ed25519PublicKey] = {}
    for serveur in config.serveurs:
        if serveur.cle_publique is None:
            logger.warning(
                "%s n'a pas de cle_publique : ses résultats seront refusés.",
                serveur.instance_id,
            )
            continue
        try:
            trouvees[serveur.instance_id] = cles.charger_publique(
                Path(serveur.cle_publique)
            )
        except OSError as erreur:
            raise ErreurConfig(
                f"Clé publique de {serveur.instance_id} illisible : {erreur}"
            ) from erreur
    return trouvees


def _demander_mot_de_passe() -> str:
    """Saisi sans écho ; la variable d'environnement sert aux scripts et aux tests."""
    impose = os.environ.get("AIEMATOUR_MOT_DE_PASSE")
    if impose is not None:
        return impose
    mot_de_passe = getpass.getpass("Mot de passe : ")
    if getpass.getpass("Encore une fois : ") != mot_de_passe:
        raise ErreurCompte("Les deux saisies diffèrent : rien n'a été modifié.")
    return mot_de_passe


def _compte(config: Config, arguments: argparse.Namespace) -> None:
    depot = DepotComptes(Path(config.donnees.base))
    match arguments.action:
        case "ajouter":
            pseudo = arguments.pseudo or arguments.identifiant
            compte = depot.ajouter(
                arguments.identifiant, pseudo, _demander_mot_de_passe()
            )
            print(f"Compte créé : {compte.identifiant} (pseudo « {compte.pseudo} »)")
        case "lister":
            for compte in depot.lister():
                etat = "" if compte.actif else "  [désactivé]"
                email = f"  <{compte.email}>" if compte.email else ""
                print(f"{compte.identifiant:<32} {compte.pseudo}{email}{etat}")
        case "mot-de-passe":
            depot.changer_mot_de_passe(arguments.identifiant, _demander_mot_de_passe())
            print("Mot de passe changé, sessions fermées.")
        case "desactiver" | "activer":
            depot.activer(arguments.identifiant, arguments.action == "activer")
            print("Fait.")
        case "deconnecter":
            depot.deconnecter(arguments.identifiant)
            print("Sessions fermées.")


def _inscription(config: Config, arguments: argparse.Namespace) -> None:
    code = arguments.code or generer_code()
    _depot(config).definir_code(code)
    print(f"Code d'invitation : {code}")
    if not config.inscription.autorisee:
        print("L'inscription reste fermée : « inscription.autorisee: true ».")


def _theme(config: Config, arguments: argparse.Namespace) -> None:
    depot = DepotThemes(Path(config.donnees.themes))
    instances = [s.instance_id for s in config.serveurs]
    instance = arguments.instance
    if instance is not None and instance not in instances:
        raise ErreurConfig(f"Serveur de jeu inconnu : {instance}")
    match arguments.action:
        case "publier":
            identifiant = arguments.id or arguments.dossier.resolve().name
            numero, nouveau = depot.publier(instance, identifiant, arguments.dossier)
            etat = "publié" if nouveau else "déjà à jour"
            print(f"{identifiant} : {etat} (publication {numero}) sur {instance}")
        case "lister":
            for serveur in [instance] if instance else instances:
                for theme in depot.catalogue(serveur):
                    print(
                        f"{serveur:<16} {theme['id']:<16} publication "
                        f"{theme['publication']:<3} {theme['taille'] // 1024} Kio  "
                        f"{theme['nom']}"
                    )
        case "retirer":
            if not depot.retirer(instance, arguments.theme):
                raise ErreurConfig(f"Thème non proposé : {arguments.theme}")
            print("Thème retiré.")


def _generer(config: Config) -> None:
    privee = Path(config.tickets.cle_privee)
    try:
        publique = cles.generer(privee, Path(DOSSIER_PUBLIC))
    except FileExistsError:
        raise ErreurConfig(f"{privee} existe déjà : rien n'a été modifié.") from None
    print(f"Clé privée   : {privee} (à ne jamais partager)")
    print(f"Clé publique : {publique} (à copier dans config/cles/ du serveur de jeu)")


def _servir(config: Config) -> None:
    privee = Path(config.tickets.cle_privee)
    try:
        cle = cles.charger_privee(privee)
    except FileNotFoundError:
        raise ErreurConfig(
            f"Clé privée absente ({privee}) : lancez d'abord "
            "« aiematour-joueurs generer-cle »."
        ) from None
    if not config.serveurs:
        logger.warning("Aucun serveur de jeu dans la configuration.")
    comptes = _depot(config)
    if config.inscription.autorisee and not comptes.code_defini():
        logger.warning(
            "Inscription autorisée sans code d'invitation : elle sera refusée. "
            "Lancez « aiematour-joueurs inscription code »."
        )
    app = creer_application(
        Annuaire(config.serveurs),
        Emetteur(privee.stem, cle),
        LimiteParAdresse(config.tickets.invites_par_10_min),
        comptes,
        LimiteParAdresse(ESSAIS_PAR_MINUTE, 60.0),
        JournalResultats(Path(config.donnees.base)),
        _cles_instances(config),
        config.versions,
        LimiteParAdresse(ESSAIS_PAR_MINUTE, 60.0),
        config.inscription.autorisee,
        DepotThemes(Path(config.donnees.themes)),
    )
    uvicorn.run(
        app,
        host=config.reseau.ecoute,
        port=config.reseau.port,
        # L'adresse relayée est traitée par ``api.adresse_client``.
        proxy_headers=False,
        log_config=None,
        access_log=False,
    )


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    arguments = _arguments(argv)
    try:
        config = charger(arguments.config)
        if arguments.commande == "generer-cle":
            _generer(config)
        elif arguments.commande == "compte":
            _compte(config, arguments)
        elif arguments.commande == "resultats":
            _resultats(config, arguments)
        elif arguments.commande == "inscription":
            _inscription(config, arguments)
        elif arguments.commande == "theme":
            _theme(config, arguments)
        else:
            _servir(config)
    except (ErreurConfig, ValueError) as erreur:
        sys.exit(str(erreur))


if __name__ == "__main__":
    main()
