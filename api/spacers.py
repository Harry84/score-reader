"""Spacers faction-war routes: the game server posts its match result here
(contract: Spacers docs/contracts/faction-war-state.md section 3) and looks
pilots' Elo up when they join. Same campaign API key as the read routes."""

from fastapi import APIRouter, Body, Depends, HTTPException

from api.auth import require_campaign_api_key
from api.dependencies import get_pg_conn
from stats.external_matches import DEFAULT_MATCH_TYPE, InvalidResult, lookup_elo, record_external_match

router = APIRouter(dependencies=[Depends(require_campaign_api_key)])


@router.post("/matches/spacers")
def post_spacers_match(
    result: dict = Body(...),
    campaign_id: str = "spacers",
    match_type: str = DEFAULT_MATCH_TYPE,
    pg_conn=Depends(get_pg_conn),
):
    try:
        return record_external_match(pg_conn, result, campaign_id, match_type)
    except InvalidResult as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/elo/players/lookup")
def lookup_player_elo(
    names: str,
    campaign_id: str = "spacers",
    match_type: str = DEFAULT_MATCH_TYPE,
    pg_conn=Depends(get_pg_conn),
):
    """names: comma-separated pilot names -> {name: rating or null}. The vs-ai ladder is campaign_id=<campaign>-vs-ai
    (e.g. spacers-vs-ai), where player AI are named ai:<faction>:<callsign>."""
    wanted = [n.strip() for n in names.split(",") if n.strip()]
    return lookup_elo(pg_conn, campaign_id, match_type, wanted)
