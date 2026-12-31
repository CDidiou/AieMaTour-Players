"""Trace des tickets de compte, journal des résultats et statistiques (SQLite).

Les statistiques sont calculées à la demande à partir du journal : aucun
compteur. Un résultat annulé reste dans le journal, avec sa date d'annulation.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

AUDIENCE = "aiematour-joueurs"
TOLERANCE_S = 30

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    compte_id TEXT NOT NULL,
    instance_id TEXT NOT NULL,
    emis_a INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS tickets_compte ON tickets (compte_id, instance_id);
CREATE TABLE IF NOT EXISTS resultats (
    instance_id TEXT NOT NULL,
    partie_id TEXT NOT NULL,
    recu_a INTEGER NOT NULL,
    termine_a INTEGER NOT NULL,
    duree_ticks INTEGER NOT NULL,
    fin TEXT NOT NULL,
    compte_1 TEXT NOT NULL,
    compte_2 TEXT NOT NULL,
    vainqueur TEXT,
    interrompu TEXT,
    annule_a INTEGER,
    PRIMARY KEY (instance_id, partie_id)
);
CREATE INDEX IF NOT EXISTS resultats_compte_1 ON resultats (compte_1);
CREATE INDEX IF NOT EXISTS resultats_compte_2 ON resultats (compte_2);
"""

_STATISTIQUES = """
SELECT
    COALESCE(SUM(fin <> 'interruption' AND vainqueur IS :compte), 0),
    COALESCE(SUM(fin <> 'interruption' AND vainqueur IS NOT NULL
                 AND vainqueur <> :compte), 0),
    COALESCE(SUM(fin <> 'interruption' AND vainqueur IS NULL), 0),
    COALESCE(SUM(fin = 'interruption' AND interrompu IS :compte), 0)
FROM resultats
WHERE (compte_1 = :compte OR compte_2 = :compte) AND annule_a IS NULL
"""

_HEXA_32 = re.compile(r"[0-9a-f]{32}")
_CHAMPS = {
    "iss", "aud", "partie_id", "termine_a", "duree_ticks",
    "fin", "joueurs", "vainqueur", "interrompu",
}  # fmt: skip


class ResultatRefuse(Exception):
    """``statut`` et ``code`` sont ceux de la réponse HTTP."""

    def __init__(self, statut: int, code: str, message: str) -> None:
        super().__init__(code)
        self.statut = statut
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Resultat:
    instance_id: str
    partie_id: str
    termine_a: int
    duree_ticks: int
    fin: str
    comptes: tuple[str, str]
    vainqueur: str | None
    interrompu: str | None


def verifier(jeton: str, cles: Mapping[str, Ed25519PublicKey]) -> Resultat:
    """Vérifie la signature puis le contenu ; lève ``ResultatRefuse``."""
    try:
        instance_id = jwt.get_unverified_header(jeton).get("kid")
        cle = cles.get(instance_id) if isinstance(instance_id, str) else None
        if instance_id is None or cle is None:
            raise _non_signe()
        # Seule la signature est vérifiée ici ; le contenu l'est ci-dessous.
        champs = jwt.decode(
            jeton,
            cle,
            algorithms=["EdDSA"],
            options={
                "verify_aud": False,
                "verify_exp": False,
                "verify_iat": False,
                "verify_nbf": False,
                "verify_iss": False,
                "verify_sub": False,
                "verify_jti": False,
            },
        )
    except (jwt.PyJWTError, TypeError) as erreur:
        raise _non_signe() from erreur
    if not _conforme(champs) or champs["iss"] != instance_id:
        raise ResultatRefuse(400, "requete_invalide", "Résultat mal formé.")
    premier, second = champs["joueurs"]
    return Resultat(
        instance_id,
        champs["partie_id"],
        champs["termine_a"],
        champs["duree_ticks"],
        champs["fin"],
        (premier, second),
        champs["vainqueur"],
        champs["interrompu"],
    )


def _non_signe() -> ResultatRefuse:
    return ResultatRefuse(401, "signature_invalide", "Instance ou signature inconnue.")


def _entier(valeur: object) -> bool:
    return type(valeur) is int and 0 <= valeur < 2**53


def _conforme(champs: dict) -> bool:
    """Équivalent de ``resultat.schema.json``, plus l'appartenance aux joueurs."""
    if set(champs) != _CHAMPS or champs["aud"] != AUDIENCE:
        return False
    joueurs = champs["joueurs"]
    if not (
        isinstance(joueurs, list)
        and len(joueurs) == 2
        and all(isinstance(j, str) and _HEXA_32.fullmatch(j) for j in joueurs)
        and joueurs[0] != joueurs[1]
    ):
        return False
    partie_id = champs["partie_id"]
    if not (isinstance(partie_id, str) and _HEXA_32.fullmatch(partie_id)):
        return False
    if not (_entier(champs["termine_a"]) and _entier(champs["duree_ticks"])):
        return False
    fin, vainqueur, interrompu = (
        champs["fin"],
        champs["vainqueur"],
        champs["interrompu"],
    )
    if fin == "interruption":
        return vainqueur is None and interrompu in joueurs
    if interrompu is not None:
        return False
    if fin == "abandon":
        return vainqueur in joueurs
    return fin == "tours_detruites" and (vainqueur is None or vainqueur in joueurs)


class JournalResultats:
    def __init__(
        self, chemin: Path, *, horloge: Callable[[], float] = time.time
    ) -> None:
        self._chemin = chemin
        self._horloge = horloge
        chemin.parent.mkdir(parents=True, exist_ok=True)
        with self._base() as base:
            base.executescript(_SCHEMA)

    @contextmanager
    def _base(self) -> Iterator[sqlite3.Connection]:
        base = sqlite3.connect(self._chemin, timeout=10)
        try:
            with base:
                yield base
        finally:
            base.close()

    def tracer_ticket(self, compte_id: str, instance_id: str) -> None:
        with self._base() as base:
            base.execute(
                "INSERT INTO tickets VALUES (?, ?, ?)",
                (compte_id, instance_id, int(self._horloge())),
            )

    def enregistrer(self, resultat: Resultat) -> bool:
        """``False`` s'il était déjà connu ; lève ``ResultatRefuse`` sans ticket."""
        cle = (resultat.instance_id, resultat.partie_id)
        with self._base() as base:
            connu = "SELECT 1 FROM resultats WHERE instance_id = ? AND partie_id = ?"
            if base.execute(connu, cle).fetchone():
                return False
            for compte_id in resultat.comptes:
                ticket = base.execute(
                    "SELECT 1 FROM tickets WHERE compte_id = ? AND instance_id = ? "
                    "AND emis_a <= ? LIMIT 1",
                    (compte_id, resultat.instance_id, resultat.termine_a + TOLERANCE_S),
                ).fetchone()
                if ticket is None:
                    raise ResultatRefuse(
                        422,
                        "resultat_refuse",
                        "Un joueur n'a reçu aucun ticket pour cette instance.",
                    )
            # « OR IGNORE » : deux envois simultanés du même résultat.
            ajout = base.execute(
                "INSERT OR IGNORE INTO resultats VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    *cle,
                    int(self._horloge()),
                    resultat.termine_a,
                    resultat.duree_ticks,
                    resultat.fin,
                    *resultat.comptes,
                    resultat.vainqueur,
                    resultat.interrompu,
                ),
            )
            return ajout.rowcount == 1

    def statistiques(self, compte_id: str) -> dict[str, int]:
        with self._base() as base:
            ligne = base.execute(_STATISTIQUES, {"compte": compte_id}).fetchone()
        noms = ("victoires", "defaites", "egalites", "interruptions")
        return dict(zip(noms, ligne, strict=True))

    # --- Administration ----------------------------------------------------

    def lister(self, instance_id: str | None = None) -> list[tuple]:
        """(instance, partie, reçu, fin, compte 1, compte 2, vainqueur, annulé)."""
        with self._base() as base:
            return base.execute(
                "SELECT instance_id, partie_id, recu_a, fin, compte_1, compte_2, "
                "vainqueur, annule_a FROM resultats "
                "WHERE ? IS NULL OR instance_id = ? ORDER BY recu_a",
                (instance_id, instance_id),
            ).fetchall()

    def annuler(self, instance_id: str, depuis: int) -> int:
        """Annule les résultats de cette instance *reçus* depuis ``depuis``.

        La date de réception est celle du serveur de joueurs : une instance
        abusive ne peut pas la choisir. Rend le nombre de résultats annulés.
        """
        with self._base() as base:
            return base.execute(
                "UPDATE resultats SET annule_a = ? "
                "WHERE instance_id = ? AND recu_a >= ? AND annule_a IS NULL",
                (int(self._horloge()), instance_id, depuis),
            ).rowcount
