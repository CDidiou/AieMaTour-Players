"""Les serveurs de jeu connus.

Ils viennent aujourd'hui de la configuration ; une base de données (étape 6)
remplacera cette classe sans toucher à l'API.
"""

from __future__ import annotations

from collections.abc import Iterable

from aiematour_joueurs.config import Instance


class Annuaire:
    def __init__(self, serveurs: Iterable[Instance]) -> None:
        self._serveurs = {s.instance_id: s for s in serveurs}

    def pour_invite(self) -> list[Instance]:
        return [s for s in self._serveurs.values() if s.invites_acceptes]

    def trouver(self, instance_id: str) -> Instance | None:
        return self._serveurs.get(instance_id)
