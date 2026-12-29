"""API HTTP (``contrat/api.yaml``), en mode invité uniquement."""

from __future__ import annotations

import ipaddress
import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from aiematour_joueurs.annuaire import Annuaire
from aiematour_joueurs.config import IDENTIFIANT_INSTANCE
from aiematour_joueurs.limites import LimiteParAdresse
from aiematour_joueurs.tickets import Emetteur

logger = logging.getLogger(__name__)


class Refus(Exception):
    def __init__(self, statut: int, code: str, message: str) -> None:
        super().__init__(code)
        self.statut = statut
        self.code = code
        self.message = message


class DemandeTicket(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    instance_id: str = Field(pattern=IDENTIFIANT_INSTANCE)


def adresse_client(request: Request) -> str:
    """Adresse du joueur.

    ``X-Forwarded-For`` n'est cru que s'il vient de cette machine (le proxy
    inverse, Caddy en développement) : on en prend la dernière adresse, celle
    qu'il a lui-même ajoutée.
    """
    directe = request.client.host if request.client else ""
    relayee = request.headers.get("x-forwarded-for")
    if relayee and _est_cette_machine(directe):
        return relayee.rsplit(",", 1)[-1].strip()
    return directe


def _est_cette_machine(adresse: str) -> bool:
    try:
        return ipaddress.ip_address(adresse).is_loopback
    except ValueError:
        return False


def sans_session(request: Request) -> None:
    """Les comptes n'existent pas encore : aucune session ne peut être valide.

    Refuser évite qu'un client croie jouer avec son compte en étant invité.
    """
    if "authorization" in request.headers:
        raise Refus(401, "session_invalide", "Session invalide.")


def _erreur(statut: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"code": code, "message": message}, status_code=statut)


def creer_application(
    annuaire: Annuaire, emetteur: Emetteur, limite: LimiteParAdresse
) -> FastAPI:
    app = FastAPI(title="AieMaTour - serveur de joueurs", openapi_url=None)

    @app.exception_handler(Refus)
    async def refuser(_: Request, refus: Refus) -> JSONResponse:
        return _erreur(refus.statut, refus.code, refus.message)

    @app.exception_handler(RequestValidationError)
    async def mal_formee(_: Request, __: RequestValidationError) -> JSONResponse:
        return _erreur(400, "requete_invalide", "Demande mal formée.")

    @app.get("/v1/sante")
    async def sante() -> dict[str, str]:
        return {"etat": "ok"}

    @app.get("/v1/serveurs", dependencies=[Depends(sans_session)])
    async def serveurs() -> dict[str, list[dict]]:
        return {"serveurs": [s.model_dump() for s in annuaire.pour_invite()]}

    @app.post("/v1/tickets", dependencies=[Depends(sans_session)])
    async def tickets(
        demande: DemandeTicket, adresse: Annotated[str, Depends(adresse_client)]
    ) -> dict[str, object]:
        instance = annuaire.trouver(demande.instance_id)
        if instance is None:
            raise Refus(404, "instance_inconnue", "Ce serveur de jeu est inconnu.")
        if not instance.invites_acceptes:
            raise Refus(403, "invites_refuses", "Ce serveur refuse les invités.")
        if not limite.autoriser(adresse):
            raise Refus(429, "trop_de_demandes", "Trop de demandes, patientez.")
        ticket, expire_a = emetteur.invite(instance.instance_id)
        logger.info("Ticket invité pour %s (%s)", instance.instance_id, adresse)
        date = datetime.fromtimestamp(expire_a, UTC)
        return {
            "ticket": ticket,
            "expire_le": date.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "adresses": instance.adresses,
        }

    return app
