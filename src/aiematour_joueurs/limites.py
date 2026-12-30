"""Limite de demandes par adresse, sur une fenêtre glissante (en mémoire)."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable


class LimiteParAdresse:
    def __init__(
        self,
        maximum: int,
        fenetre_s: float = 600.0,
        *,
        horloge: Callable[[], float] = time.monotonic,
    ) -> None:
        self.maximum = maximum
        self.fenetre_s = fenetre_s
        self._horloge = horloge
        self._demandes: dict[str, deque[float]] = {}
        self._prochain_menage = 0.0

    def autoriser(self, adresse: str) -> bool:
        """Compte la demande si elle est acceptée."""
        maintenant = self._horloge()
        self._menage(maintenant)
        dates = self._demandes.setdefault(adresse, deque())
        while dates and dates[0] <= maintenant - self.fenetre_s:
            dates.popleft()
        if len(dates) >= self.maximum:
            return False
        dates.append(maintenant)
        return True

    def rendre(self, adresse: str) -> None:
        """Décompte la dernière demande : elle a réussi, ce n'était pas un essai."""
        dates = self._demandes.get(adresse)
        if dates:
            dates.pop()

    def _menage(self, maintenant: float) -> None:
        """Oublie de temps en temps les adresses qui ne demandent plus rien."""
        if maintenant < self._prochain_menage:
            return
        self._prochain_menage = maintenant + self.fenetre_s
        limite = maintenant - self.fenetre_s
        self._demandes = {
            a: d for a, d in self._demandes.items() if d and d[-1] > limite
        }
