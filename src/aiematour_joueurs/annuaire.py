"""Les serveurs de jeu connus, et qui peut les voir.

Ils viennent de la configuration.
"""

from __future__ import annotations

from collections.abc import Iterable

from aiematour_joueurs.comptes import Compte
from aiematour_joueurs.config import Instance


def autorise(instance: Instance, compte: Compte | None) -> bool:
    """``compte`` à ``None`` : un invité."""
    if compte is None:
        return instance.invites_acceptes
    return (
        instance.comptes_autorises is None
        or compte.identifiant in instance.comptes_autorises
    )


class Annuaire:
    def __init__(self, serveurs: Iterable[Instance]) -> None:
        self._serveurs = {s.instance_id: s for s in serveurs}

    def pour(self, compte: Compte | None) -> list[Instance]:
        return [s for s in self._serveurs.values() if autorise(s, compte)]

    def trouver(self, instance_id: str) -> Instance | None:
        return self._serveurs.get(instance_id)
