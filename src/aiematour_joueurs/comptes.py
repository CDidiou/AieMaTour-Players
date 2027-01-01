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
from datetime import date
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

DUREE_SESSION_S = 90 * 24 * 3600
MOT_DE_PASSE_MIN, MOT_DE_PASSE_MAX = 8, 128
CODE_INVITATION_MIN, CODE_INVITATION_MAX = 6, 64
EMAIL_MAX = 254
MAJORITE = 18  # ans ; en dessous, pas de selfie
IDENTIFIANT = re.compile(r"[a-z0-9._-]{3,32}")
# Contrôle de forme seulement : aucun message n'est envoyé par ce serveur.
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# Ni 0/O ni 1/I/L : le code se dicte et se recopie sur un téléphone.
_ALPHABET_CODE = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_CODE = "code_invitation"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS comptes (
    compte_id TEXT PRIMARY KEY,
    identifiant TEXT NOT NULL UNIQUE,
    pseudo TEXT NOT NULL,
    pseudo_cle TEXT NOT NULL UNIQUE,
    mot_de_passe TEXT NOT NULL,
    actif INTEGER NOT NULL DEFAULT 1,
    email TEXT,
    naissance TEXT
);
CREATE TABLE IF NOT EXISTS reglages (
    cle TEXT PRIMARY KEY,
    valeur TEXT NOT NULL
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
    email: str | None = None
    naissance: date | None = None  # inconnue : le joueur est traité comme mineur


def majeur(naissance: date | None, aujourd_hui: date) -> bool:
    if naissance is None:
        return False
    anniversaire_passe = (aujourd_hui.month, aujourd_hui.day) >= (
        naissance.month,
        naissance.day,
    )
    return aujourd_hui.year - naissance.year - (not anniversaire_passe) >= MAJORITE


def _naissance(naissance: date | None) -> str | None:
    if naissance is None:
        return None
    if not date(1900, 1, 1) <= naissance <= date.today():
        raise ErreurCompte("Date de naissance incorrecte.")
    return naissance.isoformat()


def _date(texte: str | None) -> date | None:
    return date.fromisoformat(texte) if texte else None


def normaliser(identifiant: str) -> str:
    """Les majuscules et les espaces autour ne comptent pas."""
    return identifiant.strip().lower()


def _empreinte(session: str) -> str:
    return hashlib.sha256(session.encode()).hexdigest()


def _adresse(email: str | None) -> str | None:
    """Adresse nettoyée ; ``None`` pour aucune."""
    email = (email or "").strip()
    if not email:
        return None
    if len(email) > EMAIL_MAX or not email.isprintable() or not EMAIL.fullmatch(email):
        raise ErreurCompte("Adresse e-mail incorrecte.")
    return email


def _code_normalise(code: str) -> str:
    """Les majuscules et les espaces autour ne comptent pas."""
    return code.strip().casefold()


def generer_code() -> str:
    return "".join(secrets.choice(_ALPHABET_CODE) for _ in range(8))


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
            # Base créée avant l'adresse e-mail.
            colonnes = [c[1] for c in base.execute("PRAGMA table_info(comptes)")]
            if "email" not in colonnes:
                base.execute("ALTER TABLE comptes ADD COLUMN email TEXT")
            if "naissance" not in colonnes:
                base.execute("ALTER TABLE comptes ADD COLUMN naissance TEXT")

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

    def ajouter(
        self,
        identifiant: str,
        pseudo: str,
        mot_de_passe: str,
        email: str | None = None,
        naissance: date | None = None,
    ) -> Compte:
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
        compte = Compte(
            secrets.token_hex(16),
            identifiant,
            pseudo,
            True,
            _adresse(email),
            naissance,
        )
        jour = _naissance(naissance)
        try:
            with self._base() as base:
                base.execute(
                    "INSERT INTO comptes (compte_id, identifiant, pseudo, pseudo_cle, "
                    "mot_de_passe, actif, email, naissance) "
                    "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                    (
                        compte.compte_id,
                        identifiant,
                        pseudo,
                        pseudo.casefold(),
                        self._hacheur.hash(mot_de_passe),
                        compte.email,
                        jour,
                    ),
                )
        except sqlite3.IntegrityError:
            raise ErreurCompte("Cet identifiant ou ce pseudo existe déjà.") from None
        return compte

    def lister(self) -> list[Compte]:
        with self._base() as base:
            lignes = base.execute(
                "SELECT compte_id, identifiant, pseudo, actif, email, naissance "
                "FROM comptes ORDER BY identifiant"
            ).fetchall()
        return [Compte(i, n, p, bool(a), e, _date(d)) for i, n, p, a, e, d in lignes]

    def trouver(self, identifiant: str) -> Compte:
        cherche = normaliser(identifiant)
        for compte in self.lister():
            if compte.identifiant == cherche:
                return compte
        raise ErreurCompte(f"Compte inconnu : {identifiant}")

    def corriger_naissance(self, identifiant: str, naissance: date) -> None:
        """Réservé à l'administrateur : le joueur ne déclare sa date qu'une fois."""
        jour = _naissance(naissance)
        with self._base() as base:
            base.execute(
                "UPDATE comptes SET naissance = ? WHERE compte_id = ?",
                (jour, self._compte_id(base, identifiant)),
            )

    def declarer_naissance(self, compte_id: str, naissance: date) -> bool:
        """``False`` si une date est déjà enregistrée."""
        jour = _naissance(naissance)
        with self._base() as base:
            return (
                base.execute(
                    "UPDATE comptes SET naissance = ? "
                    "WHERE compte_id = ? AND naissance IS NULL",
                    (jour, compte_id),
                ).rowcount
                == 1
            )

    def changer_mot_de_passe(self, identifiant: str, mot_de_passe: str) -> None:
        """Ferme aussi les sessions : l'ancien mot de passe a pu fuir."""
        _verifier_mot_de_passe(mot_de_passe)
        self._modifier(identifiant, "mot_de_passe", self._hacheur.hash(mot_de_passe))

    def activer(self, identifiant: str, actif: bool) -> None:
        self._modifier(identifiant, "actif", int(actif))

    def deconnecter(self, identifiant: str) -> None:
        with self._base() as base:
            self._fermer_sessions(base, self._compte_id(base, identifiant))

    def definir_code(self, code: str) -> None:
        """Code d'invitation demandé à l'inscription ; l'ancien ne vaut plus."""
        code = _code_normalise(code)
        if not CODE_INVITATION_MIN <= len(code) <= CODE_INVITATION_MAX:
            raise ErreurCompte(
                f"Le code doit avoir de {CODE_INVITATION_MIN} "
                f"à {CODE_INVITATION_MAX} caractères."
            )
        with self._base() as base:
            base.execute(
                "INSERT INTO reglages VALUES (?, ?) "
                "ON CONFLICT (cle) DO UPDATE SET valeur = excluded.valeur",
                (_CODE, self._hacheur.hash(code)),
            )

    def code_defini(self) -> bool:
        with self._base() as base:
            return (
                base.execute(
                    "SELECT 1 FROM reglages WHERE cle = ?", (_CODE,)
                ).fetchone()
                is not None
            )

    # --- Par le joueur -----------------------------------------------------

    def code_valide(self, code: str) -> bool:
        """Sans code défini par l'administrateur, aucun n'est accepté."""
        with self._base() as base:
            ligne = base.execute(
                "SELECT valeur FROM reglages WHERE cle = ?", (_CODE,)
            ).fetchone()
        if ligne is None:
            return False
        try:
            return self._hacheur.verify(ligne[0], _code_normalise(code))
        except (Argon2Error, InvalidHashError):
            return False

    def changer_son_mot_de_passe(
        self, compte_id: str, ancien: str, nouveau: str, session: str
    ) -> bool:
        """``False`` si l'ancien est faux. Ferme les autres sessions."""
        _verifier_mot_de_passe(nouveau)
        with self._base() as base:
            ligne = base.execute(
                "SELECT mot_de_passe FROM comptes WHERE compte_id = ?", (compte_id,)
            ).fetchone()
        try:
            self._hacheur.verify(ligne[0] if ligne else self._leurre, ancien)
        except (Argon2Error, InvalidHashError):
            return False
        if ligne is None:
            return False
        empreinte = self._hacheur.hash(nouveau)
        with self._base() as base:
            # Rien si le mot de passe a été changé entre-temps.
            modifie = base.execute(
                "UPDATE comptes SET mot_de_passe = ? "
                "WHERE compte_id = ? AND mot_de_passe = ?",
                (empreinte, compte_id, ligne[0]),
            )
            if modifie.rowcount != 1:
                return False
            base.execute(
                "DELETE FROM sessions WHERE compte_id = ? AND empreinte != ?",
                (compte_id, _empreinte(session)),
            )
        return True

    def definir_email(self, compte_id: str, email: str | None) -> None:
        """``None`` ou vide : l'adresse est retirée."""
        adresse = _adresse(email)
        with self._base() as base:
            base.execute(
                "UPDATE comptes SET email = ? WHERE compte_id = ?",
                (adresse, compte_id),
            )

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
                "SELECT compte_id, identifiant, pseudo, actif, mot_de_passe, email, "
                "naissance "
                "FROM comptes WHERE identifiant = ?",
                (normaliser(identifiant),),
            ).fetchone()
        try:
            self._hacheur.verify(ligne[4] if ligne else self._leurre, mot_de_passe)
        except (Argon2Error, InvalidHashError):
            return None
        if ligne is None or not ligne[3]:
            return None
        compte = Compte(ligne[0], ligne[1], ligne[2], True, ligne[5], _date(ligne[6]))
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
                "SELECT c.compte_id, c.identifiant, c.pseudo, c.email, c.naissance "
                "FROM sessions s "
                "JOIN comptes c USING (compte_id) "
                "WHERE s.empreinte = ? AND s.expire_a > ? AND c.actif = 1",
                (_empreinte(session), int(self._horloge())),
            ).fetchone()
        if ligne is None:
            return None
        return Compte(ligne[0], ligne[1], ligne[2], True, ligne[3], _date(ligne[4]))

    def fermer_session(self, session: str) -> None:
        with self._base() as base:
            base.execute(
                "DELETE FROM sessions WHERE empreinte = ?", (_empreinte(session),)
            )
