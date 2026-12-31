"""Configuration (fichier YAML) ; les chemins sont relatifs au dossier de lancement."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

IDENTIFIANT_INSTANCE = r"^[a-z0-9-]{3,32}$"


class ErreurConfig(Exception):
    """Configuration absente ou incorrecte."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Reseau(_Strict):
    ecoute: str = "0.0.0.0"
    port: int = Field(default=8780, ge=0, le=65535)


class Tickets(_Strict):
    # Le nom du fichier sans « .pem » est le « kid » placé dans les tickets.
    cle_privee: str = "secrets/cle.pem"
    invites_par_10_min: int = Field(default=20, ge=1)


class Donnees(_Strict):
    # Comptes et sessions ; relatif au dossier de lancement.
    base: str = Field(default="donnees/joueurs.db", min_length=1)


class Instance(_Strict):
    instance_id: str = Field(pattern=IDENTIFIANT_INSTANCE)
    nom: str = Field(min_length=1, max_length=64)
    # À essayer dans l'ordre par le client.
    adresses: list[Annotated[str, Field(pattern=r"^wss?://\S+$")]] = Field(min_length=1)
    invites_acceptes: bool = True
    code_invite_requis: bool = True
    # Instance privée : les seuls identifiants admis. Absent : tous les comptes.
    comptes_autorises: list[str] | None = None
    # Clé publique (PEM) qui vérifie les résultats de cette instance. Absente :
    # ses résultats sont refusés.
    cle_publique: str | None = Field(default=None, min_length=1)

    @field_validator("comptes_autorises")
    @classmethod
    def identifiants_normalises(cls, noms: list[str] | None) -> list[str] | None:
        return None if noms is None else [n.strip().lower() for n in noms]

    @model_validator(mode="after")
    def privee_sans_invites(self) -> Instance:
        # Sinon un compte non autorisé n'aurait qu'à entrer en invité.
        if self.comptes_autorises is not None and self.invites_acceptes:
            raise ValueError(
                f"{self.instance_id} : une instance privée (comptes_autorises) "
                "doit avoir « invites_acceptes: false »"
            )
        return self


class Config(_Strict):
    reseau: Reseau = Reseau()
    tickets: Tickets = Tickets()
    donnees: Donnees = Donnees()
    serveurs: list[Instance] = []

    @model_validator(mode="after")
    def identifiants_uniques(self) -> Config:
        ids = [s.instance_id for s in self.serveurs]
        if len(ids) != len(set(ids)):
            raise ValueError("deux serveurs ont le même instance_id")
        return self


def charger(chemin: Path) -> Config:
    try:
        contenu = yaml.safe_load(chemin.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as erreur:
        raise ErreurConfig(f"Lecture de {chemin} impossible : {erreur}") from erreur
    try:
        return Config.model_validate(contenu or {})
    except ValidationError as erreur:
        raise ErreurConfig(f"{chemin} est incorrect : {erreur}") from erreur
