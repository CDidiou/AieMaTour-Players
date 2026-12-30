"""Comptes et sessions, dans une base SQLite.

Seul module qui connaît la base : en changer ne touche ni l'API ni les commandes.
Les mots de passe sont hachés (Argon2) ; des sessions, seule l'empreinte est
gardée, de sorte qu'une copie de la base ne permet pas de se connecter.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

DUREE_SESSION_S = 90 * 24 * 3600
MOT_DE_PASSE_MIN, MOT_DE_PASSE_MAX = 4, 128
IDENTIFIANT = re.compile(r"[a-z0-9._-]{3,32}")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS comptes (
    compte_id TEXT PRIMARY KEY,
    identifiant TEXT NOT NULL UNIQUE,
    pseudo TEXT NOT NULL,
    pseudo_cle TEXT NOT NULL UNIQUE,
    mot_de_passe TEXT NOT NULL,
    actif INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sessions (
    empreinte TEXT PRIMARY KEY,
    compte_id TEXT NOT NULL REFERENCES comptes(compte_id) ON DELETE CASCADE,
    expire_a INTEGER NOT NULL
);
"""


class ErreurCompte(ValueError):
    """Demande impossible ; le message est destiné à l'administrateur."""


@dataclass(frozen=True, slots=True)
class Compte:
    compte_id: str
    identifiant: str
    pseudo: str
    actif: bool


def normaliser(identifiant: str) -> str:
    """Les majuscules et les espaces autour ne comptent pas."""
    return identifiant.strip().lower()


def _empreinte(session: str) -> str:
    return hashlib.sha256(session.encode()).hexdigest()


def _verifier_mot_de_passe(mot_de_passe: str) -> None:
    if not MOT_DE_PASSE_MIN <= len(mot_de_passe) <= MOT_DE_PASSE_MAX:
        raise ErreurCompte(
            f"Le mot de passe doit avoir de {MOT_DE_PASSE_MIN} "
            f"à {MOT_DE_PASSE_MAX} caractères."
        )


class DepotComptes:
    def __init__(
        self,
        chemin: Path,
        *,
        horloge: Callable[[], float] = time.time,
        hacheur: PasswordHasher | None = None,
    ) -> None:
        self._chemin = chemin
        self._horloge = horloge
        self._hacheur = hacheur or PasswordHasher()
        # Vérifié pour un identifiant inconnu : la réponse prend le même temps.
        self._leurre = self._hacheur.hash(secrets.token_urlsafe())
        chemin.parent.mkdir(parents=True, exist_ok=True)
        with self._base() as base:
            base.executescript(_SCHEMA)

    @contextmanager
    def _base(self) -> Iterator[sqlite3.Connection]:
        # Une connexion par opération : l'API appelle depuis plusieurs fils, et
        # les commandes d'administration écrivent pendant que le serveur tourne.
        base = sqlite3.connect(self._chemin, timeout=10)
        try:
            base.execute("PRAGMA foreign_keys = ON")
            with base:  # valide, ou annule en cas d'erreur
                yield base
        finally:
            base.close()

    # --- Administration ----------------------------------------------------

    def ajouter(self, identifiant: str, pseudo: str, mot_de_passe: str) -> Compte:
        identifiant, pseudo = normaliser(identifiant), pseudo.strip()
        if not IDENTIFIANT.fullmatch(identifiant):
            raise ErreurCompte(
                "Identifiant : 3 à 32 caractères parmi a-z, 0-9, « . », « _ », « - »."
            )
        if not 1 <= len(pseudo) <= 32 or not pseudo.isprintable():
            raise ErreurCompte("Pseudo : 1 à 32 caractères affichables.")
        if pseudo.casefold().startswith(("invité", "invite")):
            raise ErreurCompte("Un pseudo ne peut pas commencer par « Invité ».")
        _verifier_mot_de_passe(mot_de_passe)
        compte = Compte(secrets.token_hex(16), identifiant, pseudo, actif=True)
        try:
            with self._base() as base:
                base.execute(
                    "INSERT INTO comptes VALUES (?, ?, ?, ?, ?, 1)",
                    (
                        compte.compte_id,
                        identifiant,
                        pseudo,
                        pseudo.casefold(),
                        self._hacheur.hash(mot_de_passe),
                    ),
                )
        except sqlite3.IntegrityError:
            raise ErreurCompte("Cet identifiant ou ce pseudo existe déjà.") from None
        return compte

    def lister(self) -> list[Compte]:
        with self._base() as base:
            lignes = base.execute(
                "SELECT compte_id, identifiant, pseudo, actif FROM comptes "
                "ORDER BY identifiant"
            ).fetchall()
        return [Compte(i, n, p, bool(a)) for i, n, p, a in lignes]

    def changer_mot_de_passe(self, identifiant: str, mot_de_passe: str) -> None:
        """Ferme aussi les sessions : l'ancien mot de passe a pu fuir."""
        _verifier_mot_de_passe(mot_de_passe)
        self._modifier(identifiant, "mot_de_passe", self._hacheur.hash(mot_de_passe))

    def activer(self, identifiant: str, actif: bool) -> None:
        self._modifier(identifiant, "actif", int(actif))

    def deconnecter(self, identifiant: str) -> None:
        with self._base() as base:
            self._fermer_sessions(base, self._compte_id(base, identifiant))

    def _modifier(self, identifiant: str, colonne: str, valeur: object) -> None:
        with self._base() as base:
            compte_id = self._compte_id(base, identifiant)
            base.execute(  # « colonne » vient de ce module, jamais de l'extérieur
                f"UPDATE comptes SET {colonne} = ? WHERE compte_id = ?",
                (valeur, compte_id),
            )
            self._fermer_sessions(base, compte_id)

    def _compte_id(self, base: sqlite3.Connection, identifiant: str) -> str:
        ligne = base.execute(
            "SELECT compte_id FROM comptes WHERE identifiant = ?",
            (normaliser(identifiant),),
        ).fetchone()
        if ligne is None:
            raise ErreurCompte(f"Compte inconnu : {identifiant}")
        return str(ligne[0])

    @staticmethod
    def _fermer_sessions(base: sqlite3.Connection, compte_id: str) -> None:
        base.execute("DELETE FROM sessions WHERE compte_id = ?", (compte_id,))

    # --- Sessions ----------------------------------------------------------

    def ouvrir_session(
        self, identifiant: str, mot_de_passe: str
    ) -> tuple[str, int, Compte] | None:
        """(session, expiration Unix, compte), ou ``None`` si refusé."""
        with self._base() as base:
            ligne = base.execute(
                "SELECT compte_id, identifiant, pseudo, actif, mot_de_passe "
                "FROM comptes WHERE identifiant = ?",
                (normaliser(identifiant),),
            ).fetchone()
        try:
            self._hacheur.verify(ligne[4] if ligne else self._leurre, mot_de_passe)
        except (Argon2Error, InvalidHashError):
            return None
        if ligne is None or not ligne[3]:
            return None
        compte = Compte(ligne[0], ligne[1], ligne[2], actif=True)
        session = secrets.token_urlsafe(32)
        expire_a = int(self._horloge()) + DUREE_SESSION_S
        with self._base() as base:
            base.execute(
                "DELETE FROM sessions WHERE expire_a <= ?", (int(self._horloge()),)
            )
            # Rien si le compte a été désactivé ou son mot de passe changé entre-temps.
            ajout = base.execute(
                "INSERT INTO sessions SELECT ?, compte_id, ? FROM comptes "
                "WHERE compte_id = ? AND actif = 1 AND mot_de_passe = ?",
                (_empreinte(session), expire_a, compte.compte_id, ligne[4]),
            )
            if ajout.rowcount != 1:
                return None
        return session, expire_a, compte

    def compte_de_session(self, session: str) -> Compte | None:
        with self._base() as base:
            ligne = base.execute(
                "SELECT c.compte_id, c.identifiant, c.pseudo FROM sessions s "
                "JOIN comptes c USING (compte_id) "
                "WHERE s.empreinte = ? AND s.expire_a > ? AND c.actif = 1",
                (_empreinte(session), int(self._horloge())),
            ).fetchone()
        if ligne is None:
            return None
        return Compte(ligne[0], ligne[1], ligne[2], actif=True)

    def fermer_session(self, session: str) -> None:
        with self._base() as base:
            base.execute(
                "DELETE FROM sessions WHERE empreinte = ?", (_empreinte(session),)
            )
