"""Versions minimales acceptées du client et des serveurs de jeu.

Seuls les trois nombres « majeure.mineure.correctif » comptent : un suffixe
(« b0 », « -rc1 ») est ignoré.
"""

from __future__ import annotations

import re

EN_TETE_CLIENT = "x-aiematour-version"
FORMAT_MINIMUM = r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$"

_VERSION = re.compile(r"^(?:godot-)?([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})")


def suffisante(annoncee: str | None, minimum: str) -> bool:
    """Une version absente ou illisible est tenue pour trop ancienne."""
    lue = _VERSION.match(annoncee or "")
    if lue is None:
        return False
    return tuple(map(int, lue.groups())) >= tuple(map(int, minimum.split(".")))
