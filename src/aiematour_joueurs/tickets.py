"""Émission des tickets (``contrat/ticket.schema.json``)."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

EMETTEUR = "aiematour-joueurs"
DUREE_S = 120


class Emetteur:
    def __init__(
        self,
        kid: str,
        cle: Ed25519PrivateKey,
        *,
        horloge: Callable[[], float] = time.time,
    ) -> None:
        self._kid = kid
        self._cle = cle
        self._horloge = horloge

    def invite(self, instance_id: str) -> tuple[str, int]:
        """Ticket invité pour une instance, avec son heure d'expiration (Unix)."""
        return self._signer(instance_id, {"sub": secrets.token_hex(16)}, "invite")

    def compte(self, instance_id: str, compte_id: str, pseudo: str) -> tuple[str, int]:
        return self._signer(instance_id, {"sub": compte_id, "pseudo": pseudo}, "compte")

    def _signer(
        self, instance_id: str, joueur: dict[str, str], genre: str
    ) -> tuple[str, int]:
        maintenant = int(self._horloge())
        expire_a = maintenant + DUREE_S
        contenu = {
            "iss": EMETTEUR,
            "aud": instance_id,
            **joueur,
            "type": genre,
            "iat": maintenant,
            "exp": expire_a,
            "jti": secrets.token_hex(16),
        }
        ticket = jwt.encode(
            contenu, self._cle, algorithm="EdDSA", headers={"kid": self._kid}
        )
        return ticket, expire_a
