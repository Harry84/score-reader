"""Match results posted by another game's server (the Spacers faction war),
not read from screenshots. Same tables and the same player Elo as everything
else: one rating per pilot, per campaign and match_type, recomputed from
match history. Player AI are counted in the response but get no player_stats row,
so they never enter Elo (and cannot collide with a human's name).

The two war sides map onto the schema's two factions: side 0 = IMPERIAL,
side 1 = REBEL. That is only the storage encoding; it has nothing to do with
the war's own factions.
"""

import hashlib

from stats.player_elo import GENERAL, recompute_player_elo

SIDE_FACTIONS = {0: "IMPERIAL", 1: "REBEL"}
DEFAULT_MATCH_TYPE = "pickup"   # the ladder the war's Elo lives on; see the endpoint's match_type


class InvalidResult(ValueError):
    pass


def _is_ai(p):
    return bool(p.get("playerAi", p.get("bot")))   # "bot" is the pre-rename spelling


def flew_well(p):
    return p["kills"] + 0.5 * p["assists"] + p["capDamage"] / 20000 - p["deaths"]


def _player_hash(name):
    return hashlib.sha256(name.encode()).hexdigest()[:16]


def _validate(result):
    for key in ("matchId", "sides", "pilots"):
        if key not in result:
            raise InvalidResult(f"missing {key}")
    sides = result["sides"]
    if len(sides) != 2 or set(sides.values()) != {0, 1}:
        raise InvalidResult("sides must map two factions to sides 0 and 1")
    winner = result.get("winner")
    if winner is not None and winner not in sides:
        raise InvalidResult(f"winner {winner!r} is not one of the sides")
    seen = set()
    for p in result["pilots"]:
        if p.get("faction") not in sides:
            raise InvalidResult(f"pilot {p.get('id')!r} has an unknown faction")
        for k in ("name", "kills", "assists", "deaths", "capDamage"):
            if k not in p:
                raise InvalidResult(f"pilot {p.get('id')!r} missing {k}")
        if not _is_ai(p):
            if p["name"] in seen:
                raise InvalidResult(f"pilot name {p['name']!r} appears twice")
            seen.add(p["name"])


def _get_or_create_player(cur, name):
    cur.execute("SELECT id FROM players WHERE name = %s", (name,))
    row = cur.fetchone()
    if row:
        return row[0]
    cur.execute("INSERT INTO players (name, player_hash) VALUES (%s, %s) RETURNING id",
                (name, _player_hash(name)))
    return cur.fetchone()[0]


def _summary(pg_conn, match_id, duplicate, player_ai):
    with pg_conn.cursor() as cur:
        cur.execute("SELECT external_id, winner, match_type, campaign_id FROM matches WHERE id = %s", (match_id,))
        external_id, winner, match_type, campaign_id = cur.fetchone()
        cur.execute(
            """SELECT p.name, ps.faction, ps.flew_well, h.old_rating, h.new_rating
               FROM player_stats ps JOIN players p ON p.id = ps.player_id
               LEFT JOIN player_elo_history h ON h.match_id = ps.match_id AND h.player_id = ps.player_id
                    AND h.role = %s
               WHERE ps.match_id = %s ORDER BY p.name""", (GENERAL, match_id))
        pilots = [{"name": n, "side": 0 if f == "IMPERIAL" else 1,
                   "flewWell": float(fw) if fw is not None else None,
                   "oldElo": float(o) if o is not None else None,
                   "newElo": float(nw) if nw is not None else None}
                  for n, f, fw, o, nw in cur.fetchall()]
    return {"match_id": match_id, "matchId": external_id, "duplicate": duplicate, "winner": winner,
            "match_type": match_type, "campaign_id": campaign_id, "rated": pilots, "player_ai_skipped": player_ai}


def record_external_match(pg_conn, result, campaign_id, match_type=DEFAULT_MATCH_TYPE):
    """Store a Spacers result and update player Elo. Idempotent on result['matchId']."""
    _validate(result)
    with pg_conn.cursor() as cur:
        cur.execute("SELECT id FROM matches WHERE campaign_id = %s AND external_id = %s",
                    (campaign_id, result["matchId"]))
        row = cur.fetchone()
    player_ai = sum(1 for p in result["pilots"] if _is_ai(p))
    if row:
        return _summary(pg_conn, row[0], True, player_ai)

    sides = result["sides"]
    winner = SIDE_FACTIONS[sides[result["winner"]]] if result.get("winner") else None
    with pg_conn.cursor() as cur:
        cur.execute("""INSERT INTO matches (winner, match_type, campaign_id, turn_id, external_id,
                                            external_mode, duration_sec, match_date)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, now())) RETURNING id""",
                    (winner, match_type, campaign_id, result["matchId"], result["matchId"],
                     result.get("mode"), result.get("durationSec"), result.get("startedAt")))
        match_id = cur.fetchone()[0]
        for p in result["pilots"]:
            if _is_ai(p):
                continue
            pid = _get_or_create_player(cur, p["name"])
            cur.execute("""INSERT INTO player_stats (match_id, player_id, player_name, player_hash, faction,
                               kills, deaths, assists, cap_ship_damage, miner_kills, flew_well, is_subbing)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false)""",
                        (match_id, pid, p["name"], _player_hash(p["name"]), SIDE_FACTIONS[sides[p["faction"]]],
                         p["kills"], p["deaths"], p["assists"], p["capDamage"], p.get("minerKills", 0),
                         round(flew_well(p), 3)))
    pg_conn.commit()
    recompute_player_elo(pg_conn, campaign_id, match_type)
    return _summary(pg_conn, match_id, False, player_ai)


def lookup_elo(pg_conn, campaign_id, match_type, names):
    """{name: rating or None} on the general ladder: what a game server asks when pilots join."""
    out = {n: None for n in names}
    if not names:
        return out
    with pg_conn.cursor() as cur:
        cur.execute("""SELECT p.name, e.rating FROM player_elo_ratings e JOIN players p ON p.id = e.player_id
                       WHERE e.campaign_id = %s AND e.match_type = %s AND e.role = %s AND p.name = ANY(%s)""",
                    (campaign_id, match_type, GENERAL, list(names)))
        for n, r in cur.fetchall():
            out[n] = float(r)
    return out
