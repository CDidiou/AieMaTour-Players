"""Commandes ``aiematour-joueurs`` : servir (par défaut), clés, comptes, résultats
et thèmes."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path

import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from aiematour_joueurs import amusant, cles
from aiematour_joueurs.annuaire import Annuaire, autorise
from aiematour_joueurs.api import creer_application
from aiematour_joueurs.comptes import (
    DepotComptes,
    ErreurCompte,
    generer_code,
    majeur,
)
from aiematour_joueurs.config import Config, ErreurConfig, charger
from aiematour_joueurs.limites import LimiteParAdresse
from aiematour_joueurs.portraits import DepotPortraits
from aiematour_joueurs.resultats import JournalResultats
from aiematour_joueurs.selfies import DepotSelfies
from aiematour_joueurs.themes import PERSONNAGES, DepotThemes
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
    ajouter.add_argument("--naissance", type=date.fromisoformat, help="AAAA-MM-JJ")
    naissance = actions.add_parser(
        "naissance", help="enregistrer ou corriger la date de naissance"
    )
    naissance.add_argument("identifiant")
    naissance.add_argument("date", type=date.fromisoformat, help="AAAA-MM-JJ")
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
    historique = actions.add_parser("historique", help="publications d'un thème")
    historique.add_argument("instance")
    historique.add_argument("theme")
    revenir = actions.add_parser("revenir", help="rétablir une publication antérieure")
    revenir.add_argument("instance")
    revenir.add_argument("theme")
    revenir.add_argument(
        "publication", nargs="?", type=int, help="absent : la précédente"
    )
    defaut = actions.add_parser("defaut", help="voir ou changer le thème par défaut")
    defaut.add_argument("instance")
    choix = defaut.add_mutually_exclusive_group()
    choix.add_argument("theme", nargs="?", help="identifiant, ou « classic »")
    choix.add_argument(
        "--oublier", action="store_true", help="revenir à la configuration"
    )
    portraits = commandes.add_parser("portraits", help="portraits du Mode amusant")
    actions = portraits.add_subparsers(dest="action", required=True)
    publier = actions.add_parser("publier", help="remplacer les portraits d'un serveur")
    publier.add_argument("instance")
    publier.add_argument("dossier", type=Path)
    actions.add_parser("lister", help="personnages surchargés").add_argument(
        "instance", nargs="?"
    )
    retirer = actions.add_parser("retirer", help="retirer un portrait, ou tous")
    retirer.add_argument("instance")
    retirer.add_argument("personnage", nargs="?", choices=PERSONNAGES)
    proposer = actions.add_parser(
        "proposer", help="proposer à un joueur les portraits tirés de son selfie"
    )
    proposer.add_argument("identifiant")
    proposer.add_argument("dossier", type=Path)
    designer = actions.add_parser(
        "representant", help="choisir le joueur qui représente un personnage"
    )
    designer.add_argument("instance")
    designer.add_argument("personnage", choices=PERSONNAGES)
    designer.add_argument("identifiant")

    selfies = commandes.add_parser("selfies", help="selfies des joueurs")
    actions = selfies.add_subparsers(dest="action", required=True)
    actions.add_parser("lister", help="photos gardées et portraits de chacun")
    exporter = actions.add_parser("exporter", help="copier une photo pour la traiter")
    exporter.add_argument("identifiant")
    exporter.add_argument("dossier", type=Path)
    actions.add_parser(
        "effacer", help="effacer la photo et les portraits d'un joueur"
    ).add_argument("identifiant")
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
                arguments.identifiant,
                pseudo,
                _demander_mot_de_passe(),
                naissance=arguments.naissance,
            )
            print(f"Compte créé : {compte.identifiant} (pseudo « {compte.pseudo} »)")
        case "lister":
            for compte in depot.lister():
                etat = "" if compte.actif else "  [désactivé]"
                email = f"  <{compte.email}>" if compte.email else ""
                ne = compte.naissance
                jour = f"  né(e) le {ne.isoformat()}" if ne else "  âge inconnu"
                print(f"{compte.identifiant:<32} {compte.pseudo}{email}{etat}{jour}")
        case "naissance":
            depot.corriger_naissance(arguments.identifiant, arguments.date)
            if majeur(arguments.date, date.today()):
                print("Enregistrée : compte majeur.")
                return
            # Un mineur n'a ni selfie ni portrait conservé.
            compte = depot.trouver(arguments.identifiant)
            DepotSelfies(Path(config.donnees.selfies)).effacer(compte.compte_id)
            print("Enregistrée : compte mineur, selfie et portraits effacés.")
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


def _theme_configure(config: Config, instance_id: str) -> str | None:
    return next(
        (s.theme_defaut for s in config.serveurs if s.instance_id == instance_id), None
    )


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
                defaut = depot.defaut(serveur, _theme_configure(config, serveur))
                for theme in depot.catalogue(serveur):
                    marque = "  (par défaut)" if theme["id"] == defaut else ""
                    print(
                        f"{serveur:<16} {theme['id']:<16} publication "
                        f"{theme['publication']:<3} {theme['taille'] // 1024} Kio  "
                        f"{theme['nom']}{marque}"
                    )
        case "historique":
            publications = depot.historique(instance, arguments.theme)
            if not publications:
                raise ErreurConfig(f"Thème jamais publié : {arguments.theme}")
            for p in publications:
                date = datetime.fromtimestamp(p["publie_le"]).strftime("%Y-%m-%d %H:%M")
                etat = "courante" if p["courante"] else "retirée" if p["retire"] else ""
                print(
                    f"{p['publication']:<3} {date}  {p['taille'] // 1024:>5} Kio  "
                    f"{p['nom']:<24} {etat}".rstrip()
                )
        case "revenir":
            source, numero = depot.revenir(
                instance, arguments.theme, arguments.publication
            )
            print(
                f"{arguments.theme} : la publication {numero} reprend la {source}"
                if numero != source
                else f"{arguments.theme} : la publication {source} est déjà courante"
            )
        case "defaut":
            configure = _theme_configure(config, instance)
            if arguments.oublier:
                depot.oublier_defaut(instance)
            elif arguments.theme:
                depot.definir_defaut(instance, arguments.theme)
            print(
                f"Thème par défaut de {instance} : "
                f"{depot.defaut(instance, configure) or 'classic'}"
            )
        case "retirer":
            if not depot.retirer(instance, arguments.theme):
                raise ErreurConfig(f"Thème non proposé : {arguments.theme}")
            print("Thème retiré.")


def _portraits(config: Config, arguments: argparse.Namespace) -> None:
    depot = DepotPortraits(Path(config.donnees.portraits))
    selfies = DepotSelfies(Path(config.donnees.selfies))
    comptes = _depot(config)
    if arguments.action == "proposer":
        compte = comptes.trouver(arguments.identifiant)
        if not majeur(compte.naissance, date.today()):
            raise ErreurConfig("Ce joueur n'est pas déclaré majeur.")
        proposes = selfies.proposer(compte.compte_id, arguments.dossier)
        print(f"Proposés à {compte.identifiant} : {', '.join(proposes)}")
        return
    serveurs = {s.instance_id: s for s in config.serveurs}
    instance = arguments.instance
    if instance is not None and instance not in serveurs:
        raise ErreurConfig(f"Serveur de jeu inconnu : {instance}")
    match arguments.action:
        case "publier":
            publies = depot.publier(instance, arguments.dossier)
            print(f"Portraits publiés sur {instance} : {', '.join(publies)}")
            if not serveurs[instance].mode_amusant:
                print(
                    "Ils ne sont pas encore proposés : mettre « mode_amusant: true » "
                    "dans sa fiche, puis redémarrer."
                )
        case "representant":
            compte = comptes.trouver(arguments.identifiant)
            if not autorise(serveurs[instance], compte):
                raise ErreurConfig("Ce serveur de jeu n'est pas ouvert à ce compte.")
            selfies.designer(instance, arguments.personnage, compte.compte_id)
            print(
                f"{compte.identifiant} représente « {arguments.personnage} » "
                f"sur {instance}."
            )
        case "lister":
            for nom in [instance] if instance else serveurs:
                joueurs = amusant.representants(comptes, selfies, serveurs[nom])
                manuels = {p["personnage"] for p in depot.composition(nom)}
                presents = [
                    f"{p} ({joueurs[p][0].identifiant})" if p in joueurs else p
                    for p in PERSONNAGES
                    if p in joueurs or p in manuels
                ]
                etat = "" if serveurs[nom].mode_amusant else "  (mode non autorisé)"
                print(f"{nom:<16} {', '.join(presents) or 'aucun portrait'}{etat}")
        case "retirer":
            retires = depot.retirer(instance, arguments.personnage)
            retires += selfies.liberer(instance, arguments.personnage)
            if not retires:
                raise ErreurConfig("Aucun portrait à retirer.")
            print("Retiré.")


def _selfies(config: Config, arguments: argparse.Namespace) -> None:
    selfies = DepotSelfies(Path(config.donnees.selfies))
    comptes = _depot(config)
    match arguments.action:
        case "lister":
            photos = {c: fin for c, _, fin in selfies.selfies()}
            for compte in comptes.lister():
                portraits = selfies.portraits(compte.compte_id)
                if compte.compte_id not in photos and not portraits:
                    continue
                fin = photos.get(compte.compte_id)
                photo = (
                    "photo jusqu'au " + date.fromtimestamp(fin).isoformat()
                    if fin
                    else "photo effacée"
                )
                etats = ", ".join(f"{p['personnage']} ({p['etat']})" for p in portraits)
                print(f"{compte.identifiant:<16} {photo:<28} {etats}".rstrip())
        case "exporter":
            compte = comptes.trouver(arguments.identifiant)
            contenu = selfies.photo(compte.compte_id)
            if contenu is None:
                raise ErreurConfig("Pas de selfie en cours de conservation.")
            arguments.dossier.mkdir(parents=True, exist_ok=True)
            cible = arguments.dossier / f"{compte.identifiant}.jpg"
            cible.write_bytes(contenu)
            print(f"{cible} : à supprimer une fois les portraits faits.")
        case "effacer":
            selfies.effacer(comptes.trouver(arguments.identifiant).compte_id)
            print("Photo et portraits effacés.")


def _generer(config: Config) -> None:
    privee = Path(config.tickets.cle_privee)
    try:
        publique = cles.generer(privee, Path(DOSSIER_PUBLIC))
    except FileExistsError:
        raise ErreurConfig(f"{privee} existe déjà : rien n'a été modifié.") from None
    print(f"Clé privée   : {privee} (à ne jamais partager)")
    print(f"Clé publique : {publique} (à copier dans config/cles/ du serveur de jeu)")


def _purger_chaque_heure(selfies: DepotSelfies) -> None:
    while True:
        time.sleep(3600)
        try:
            selfies.purger()
        except Exception:
            logger.exception("Purge des selfies impossible")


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
    selfies = DepotSelfies(Path(config.donnees.selfies))
    # Les photos sont effacées à l'échéance même si personne ne demande rien.
    threading.Thread(target=_purger_chaque_heure, args=(selfies,), daemon=True).start()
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
        DepotPortraits(Path(config.donnees.portraits)),
        selfies,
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
        elif arguments.commande == "portraits":
            _portraits(config, arguments)
        elif arguments.commande == "selfies":
            _selfies(config, arguments)
        else:
            _servir(config)
    except (ErreurConfig, ValueError) as erreur:
        sys.exit(str(erreur))


if __name__ == "__main__":
    main()
