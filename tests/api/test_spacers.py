import copy

from db.migrate_runner import apply_schema

RESULT = {
    "matchId": "m-1", "mode": "faction-war", "startedAt": "2026-12-16T20:00:00Z",
    "durationSec": 612, "winner": "imperium", "sides": {"imperium": 0, "remnant": 1},
    "pilots": [
        {"id": "p1", "name": "Ash", "faction": "imperium", "playerAi": False, "kills": 7, "assists": 3,
         "deaths": 2, "capDamage": 15400, "minerKills": 4},
        {"id": "p2", "name": "Bex", "faction": "remnant", "playerAi": False, "kills": 1, "assists": 0,
         "deaths": 5, "capDamage": 0, "minerKills": 0},
        {"id": "p3", "name": "AI-7", "faction": "remnant", "playerAi": True, "kills": 9, "assists": 0,
         "deaths": 0, "capDamage": 0},
    ],
}


def _post(client, headers, result=RESULT, **params):
    return client.post("/matches/spacers", json=result, headers=headers, params=params)


def test_requires_api_key(pg_conn, client):
    apply_schema(pg_conn)
    assert client.post("/matches/spacers", json=RESULT).status_code == 401
    assert client.get("/elo/players/lookup", params={"names": "Ash"}).status_code == 401


def test_records_match_and_updates_elo_without_player_ai(pg_conn, client, campaign_headers):
    apply_schema(pg_conn)
    r = _post(client, campaign_headers)
    assert r.status_code == 200
    body = r.json()
    assert body["duplicate"] is False and body["winner"] == "IMPERIAL" and body["player_ai_skipped"] == 1
    rated = {p["name"]: p for p in body["rated"]}
    assert set(rated) == {"Ash", "Bex"}                      # the player AI is not in Elo
    assert rated["Ash"]["flewWell"] == 7 + 1.5 + 0.77 - 2   # server recomputes flewWell
    assert rated["Ash"]["newElo"] > 1000 > rated["Bex"]["newElo"]
    with pg_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM player_stats")
        assert cur.fetchone()[0] == 2
        cur.execute("SELECT duration_sec, external_mode FROM matches")
        assert cur.fetchone() == (612, "faction-war")


def test_repeat_post_is_idempotent(pg_conn, client, campaign_headers):
    apply_schema(pg_conn)
    first = _post(client, campaign_headers).json()
    second = _post(client, campaign_headers).json()
    assert second["duplicate"] is True and second["match_id"] == first["match_id"]
    with pg_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM matches")
        assert cur.fetchone()[0] == 1
        cur.execute("SELECT matches_played FROM player_elo_ratings WHERE role = 'general' AND rank = 1")
        assert cur.fetchone()[0] == 1


def test_elo_carries_across_matches_and_lookup(pg_conn, client, campaign_headers):
    apply_schema(pg_conn)
    _post(client, campaign_headers)
    second = copy.deepcopy(RESULT)
    second["matchId"] = "m-2"
    _post(client, campaign_headers, second)
    look = client.get("/elo/players/lookup", params={"names": "Ash,Bex,Nobody"}, headers=campaign_headers).json()
    assert look["Nobody"] is None and look["Ash"] > 1030 and look["Bex"] < 970
    ladder = client.get("/elo/players", params={"campaign_id": "spacers", "match_type": "pickup"},
                        headers=campaign_headers).json()
    assert [p["name"] for p in ladder] == ["Ash", "Bex"] and ladder[0]["matches_played"] == 2


def test_existing_player_keeps_one_rating(pg_conn, client, campaign_headers):
    apply_schema(pg_conn)
    with pg_conn.cursor() as cur:
        cur.execute("INSERT INTO players (name, player_hash) VALUES ('Ash', 'x')")
    pg_conn.commit()
    _post(client, campaign_headers)
    with pg_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM players WHERE name = 'Ash'")
        assert cur.fetchone()[0] == 1


def test_bad_results_rejected(pg_conn, client, campaign_headers):
    apply_schema(pg_conn)
    bad = copy.deepcopy(RESULT)
    bad["winner"] = "pirates"
    assert _post(client, campaign_headers, bad).status_code == 422
    bad = copy.deepcopy(RESULT)
    del bad["pilots"]
    assert _post(client, campaign_headers, bad).status_code == 422


def test_no_winner_updates_no_elo(pg_conn, client, campaign_headers):
    apply_schema(pg_conn)
    r = copy.deepcopy(RESULT)
    r["winner"] = None
    body = _post(client, campaign_headers, r).json()
    assert body["winner"] is None
    assert all(p["newElo"] is None for p in body["rated"])


def test_malformed_results_are_422_not_500(pg_conn, client, campaign_headers):
    apply_schema(pg_conn)

    def with_(path, value):
        bad = copy.deepcopy(RESULT)
        target = bad
        for k in path[:-1]:
            target = target[k]
        target[path[-1]] = value
        return bad

    cases = [
        with_(["matchId"], ""), with_(["matchId"], 7), with_(["sides"], ["imperium", "remnant"]),
        with_(["sides"], {"imperium": True, "remnant": False}), with_(["pilots"], {"p1": {}}),
        with_(["pilots"], ["not a pilot"]), with_(["pilots", 0, "kills"], "7"), with_(["pilots", 0, "kills"], -1),
        with_(["pilots", 0, "capDamage"], "lots"), with_(["pilots", 0, "name"], ""),
        with_(["pilots", 0, "name"], ["Ash"]), with_(["pilots", 0, "minerKills"], 1.5),
        with_(["startedAt"], "yesterday"), with_(["durationSec"], "612"), with_(["winner"], ["imperium"]),
    ]
    for bad in cases:
        assert _post(client, campaign_headers, bad).status_code == 422, bad
    assert client.post("/matches/spacers", json=[RESULT], headers=campaign_headers).status_code == 422
    with pg_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM matches")
        assert cur.fetchone()[0] == 0


def test_racing_repeat_post_comes_back_as_duplicate(pg_conn, client, campaign_headers, monkeypatch):
    """Two posts of one matchId at once: the loser hits the unique index and answers as the repeat."""
    from stats import external_matches

    apply_schema(pg_conn)
    first = _post(client, campaign_headers).json()
    real_find = external_matches._find_match
    calls = []

    def find_misses_once(*args):
        calls.append(args)
        return None if len(calls) == 1 else real_find(*args)

    monkeypatch.setattr(external_matches, "_find_match", find_misses_once)
    r = _post(client, campaign_headers)
    assert r.status_code == 200
    assert r.json()["duplicate"] is True and r.json()["match_id"] == first["match_id"]
    with pg_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM matches")
        assert cur.fetchone()[0] == 1


def test_result_from_the_war_mock_server_is_accepted(pg_conn, client, campaign_headers):
    """A result exactly as the DTA war mock (spacers_war/server.py, GET /war/result) produced it: 24 pilots,
    16 humans and 8 player AI."""
    import json
    import pathlib

    apply_schema(pg_conn)
    result = json.loads((pathlib.Path(__file__).parent / "fixtures" / "spacers_mock_result.json").read_text())
    body = _post(client, campaign_headers, result).json()
    assert body["duplicate"] is False and body["player_ai_skipped"] == 8 and len(body["rated"]) == 16
    assert all(p["newElo"] is not None for p in body["rated"])
