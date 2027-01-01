"""Ce que montre le Mode amusant d'un serveur de jeu, droits vérifiés à l'instant.

Un représentant (portrait d'un joueur, accepté et autorisé) passe avant l'image
publiée à la main par l'administrateur.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from aiematour_joueurs.annuaire import autorise
from aiematour_joueurs.comptes import Compte, DepotComptes, majeur
from aiematour_joueurs.config import Instance
from aiematour_joueurs.portraits import DepotPortraits
from aiematour_joueurs.selfies import DepotSelfies
from aiematour_joueurs.themes import PERSONNAGES


def representants(
    comptes: DepotComptes, selfies: DepotSelfies, instance: Instance
) -> dict[str, tuple[Compte, dict]]:
    """Personnage -> (compte, portrait) : comptes actifs, majeurs et admis ici."""
    actifs = {
        c.compte_id: c
        for c in comptes.lister()
        if c.actif and majeur(c.naissance, date.today()) and autorise(instance, c)
    }
    return {
        r["personnage"]: (actifs[r["compte_id"]], r)
        for r in selfies.representants(instance.instance_id)
        if r["compte_id"] in actifs
    }


def composition(
    comptes: DepotComptes,
    selfies: DepotSelfies,
    portraits: DepotPortraits,
    instance: Instance,
) -> list[tuple[dict, Path]]:
    """(entrée distribuée au client, fichier), dans l'ordre des personnages."""
    instance_id = instance.instance_id
    manuels = {p["personnage"]: p for p in portraits.composition(instance_id)}
    joueurs = representants(comptes, selfies, instance)
    resultat = []
    for personnage in PERSONNAGES:
        if personnage in joueurs:
            portrait = joueurs[personnage][1]
            chemin = selfies.fichier(portrait["sha256"])
        elif personnage in manuels:
            portrait = manuels[personnage]
            trouve = portraits.fichier(instance_id, portrait["sha256"])
            if trouve is None:
                continue
            chemin = trouve
        else:
            continue
        entree = {
            "personnage": personnage,
            "format": "webp",
            "taille": portrait["taille"],
            "sha256": portrait["sha256"],
        }
        resultat.append((entree, chemin))
    return resultat
