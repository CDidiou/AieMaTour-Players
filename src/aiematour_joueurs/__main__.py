"""Commandes ``aiematour-joueurs`` : servir (par défaut) ou créer les clés."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import uvicorn

from aiematour_joueurs import cles
from aiematour_joueurs.annuaire import Annuaire
from aiematour_joueurs.api import creer_application
from aiematour_joueurs.config import Config, ErreurConfig, charger
from aiematour_joueurs.limites import LimiteParAdresse
from aiematour_joueurs.tickets import Emetteur

logger = logging.getLogger("aiematour_joueurs")

CONFIG_PAR_DEFAUT = "config/joueurs.yaml"
DOSSIER_PUBLIC = "cles_publiques"


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    analyseur = argparse.ArgumentParser(prog="aiematour-joueurs")
    analyseur.add_argument(
        "--config",
        type=Path,
        default=Path(os.environ.get("AIEMATOUR_JOUEURS_CONFIG", CONFIG_PAR_DEFAUT)),
    )
    analyseur.add_argument(
        "commande", nargs="?", choices=["servir", "generer-cle"], default="servir"
    )
    return analyseur.parse_args(argv)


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
    app = creer_application(
        Annuaire(config.serveurs),
        Emetteur(privee.stem, cle),
        LimiteParAdresse(config.tickets.invites_par_10_min),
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
        else:
            _servir(config)
    except (ErreurConfig, ValueError) as erreur:
        sys.exit(str(erreur))


if __name__ == "__main__":
    main()
