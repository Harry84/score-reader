"""Spacers results against the real local dev database (spacers_stats_dev, db/spacers_dev.py), not the wiped test
database: a posted match changes Elo there. Runs only when .env.spacers-dev (or SPACERS_STATS_DEV_URL) names it,
refuses the live 'squadrons' database, and works in a campaign scope of its own that it deletes again, so the dev
ladder keeps nothing from it."""

import os
import uuid

import psycopg2
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from api import config
from api.main import app, get_pg_conn

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEV_URL = os.environ.get("SPACERS_STATS_DEV_URL") or dotenv_values(os.path.join(ROOT, ".env.spacers-dev")).get(
    "SPACERS_STATS_DEV_URL")

pytestmark = pytest.mark.skipif(not DEV_URL, reason="no Spacers dev database (.env.spacers-dev)")


@pytest.fixture
def dev():
    conn = psycopg2.connect(DEV_URL)
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        name = cur.fetchone()[0]
    assert name != "squadrons", "refusing the live database"
    print(f"target database: {name}")
    scope = f"spacers-devtest-{uuid.uuid4().hex[:8]}"
    names = [f"{scope}-{k}" for k in ("ash", "bex", "solo")]
    app.dependency_overrides[get_pg_conn] = lambda: conn
    try:
        yield conn, TestClient(app), scope, names
    finally:
        app.dependency_overrides.clear()
        conn.rollback()
        scopes = [scope, scope + "-vs-ai"]
        with conn.cursor() as cur:
            for table in ("player_elo_history", "player_elo_ratings"):
                cur.execute(f"DELETE FROM {table} WHERE campaign_id = ANY(%s)", (scopes,))
            cur.execute("DELETE FROM player_stats WHERE match_id IN (SELECT id FROM matches WHERE campaign_id = ANY(%s))",
                        (scopes,))
            cur.execute("DELETE FROM matches WHERE campaign_id = ANY(%s)", (scopes,))
            cur.execute("DELETE FROM players WHERE name = ANY(%s) OR name LIKE %s", (names, f"ai:%:{scope}%"))
        conn.commit()
        conn.close()


def _result(match_id, pilots, winner="imperium"):
    return {"matchId": match_id, "mode": "faction-war", "startedAt": "2026-12-17T20:00:00Z", "durationSec": 600,
            "winner": winner, "sides": {"imperium": 0, "remnant": 1},
            "pilots": [dict({"id": f"p{i:02d}", "assists": 0, "capDamage": 0, "minerKills": 0}, **p)
                       for i, p in enumerate(pilots, 1)]}


def test_posted_match_updates_elo_in_dev_db(dev):
    conn, client, scope, (ash, bex, _) = dev
    headers = {"X-API-Key": config.CAMPAIGN_API_KEY}
    r = client.post("/matches/spacers", params={"campaign_id": scope}, headers=headers, json=_result("m-dev-1", [
        {"name": ash, "faction": "imperium", "playerAi": False, "kills": 4, "deaths": 1, "playerId": str(uuid.uuid4())},
        {"name": bex, "faction": "remnant", "playerAi": False, "kills": 1, "deaths": 3},
        {"name": "Vex", "faction": "remnant", "playerAi": True, "kills": 2, "deaths": 2},
    ]))
    assert r.status_code == 200, r.text
    rated = {p["name"]: p for p in r.json()["rated"]}
    assert set(rated) == {ash, bex}
    assert rated[ash]["newElo"] > rated[ash]["oldElo"] and rated[bex]["newElo"] < rated[bex]["oldElo"]
    look = client.get("/elo/players/lookup", params={"names": f"{ash},{bex}", "campaign_id": scope},
                      headers=headers).json()
    assert look[ash] == rated[ash]["newElo"] and look[bex] == rated[bex]["newElo"]
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM player_elo_history WHERE campaign_id = %s AND role = 'general'", (scope,))
        assert cur.fetchone()[0] == 2


def test_solo_match_rates_on_the_vs_ai_ladder_only(dev):
    """Humans on one side only (one player and player AI): the vs-ai ladder, never the real one (D205)."""
    conn, client, scope, (_, _, solo) = dev
    headers = {"X-API-Key": config.CAMPAIGN_API_KEY}
    vex = f"{scope}-vex"
    body = client.post("/matches/spacers", params={"campaign_id": scope}, headers=headers, json=_result("m-dev-2", [
        {"name": solo, "faction": "imperium", "playerAi": False, "kills": 6, "deaths": 0},
        {"name": vex, "faction": "remnant", "playerAi": True, "kills": 0, "deaths": 6},
    ])).json()
    assert body["ladder"] == "vs-ai"
    rated = {p["name"]: p for p in body["rated"]}
    assert rated[solo]["newElo"] > rated[solo]["oldElo"] and rated[f"ai:remnant:{vex}"]["newElo"] < 1000
    assert client.get("/elo/players/lookup", params={"names": solo, "campaign_id": scope}, headers=headers).json()[solo] is None
    look = client.get("/elo/players/lookup", params={"names": solo, "campaign_id": scope + "-vs-ai"}, headers=headers).json()
    assert look[solo] == rated[solo]["newElo"]
