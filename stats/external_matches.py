"""Match results posted by another game's server (the Spacers faction war),
not read from screenshots. Same tables and the same player Elo as everything
else: one rating per pilot, per campaign and match_type, recomputed from
match history. Player AI are counted in the response but get no player_stats row,
so they never enter Elo (and cannot collide with a human's name).

Two ladders that never mix (Spacers D205):
- "pvp" (the campaign_id itself, e.g. spacers): a match with a human pilot on each side. Humans only; player AI
  are counted in the response but get no player_stats row.
- "vs-ai" (campaign_id + "-vs-ai"): a match with humans on one side only and player AI filling the squads (a solo
  match). Everyone is rated, the player AI as persistent pilots named ai:<faction>:<callsign>, so beating the same
  stand-ins over and over lowers them and the human gains less each time. Same Elo (team average, K 32).
A match with humans on both sides never touches the vs-ai ladder, and a solo match never touches the pvp one.
flewWell is stored and returned but is not part of the Elo (the team result is).

The two war sides map onto the schema's two factions: side 0 = IMPERIAL,
side 1 = REBEL. That is only the storage encoding; it has nothing to do with
the war's own factions.
"""

import hashlib
from datetime import datetime

import psycopg2

from stats.player_elo import GENERAL, recompute_player_elo

SIDE_FACTIONS = {0: "IMPERIAL", 1: "REBEL"}
DEFAULT_MATCH_TYPE = "pickup"   # the ladder the war's Elo lives on; see the endpoint's match_type
VS_AI_SUFFIX = "-vs-ai"
AI_PREFIX = "ai:"


class InvalidResult(ValueError):
    pass


def _is_ai(p):
    return bool(p.get("playerAi", p.get("bot")))   # "bot" is the pre-rename spelling


def ai_key(p):
    """A player AI pilot's persistent name on the vs-ai ladder."""
    return f"{AI_PREFIX}{p['faction']}:{p['name']}"


def ladder_of(result):
    """'pvp' (humans on both sides) or 'vs-ai' (humans on one side, player AI in the squads)."""
    pilots = result["pilots"]
    human_sides = {p["faction"] for p in pilots if not _is_ai(p)}
    if len(human_sides) >= 2:
        return "pvp"
    if human_sides and any(_is_ai(p) for p in pilots):
        return "vs-ai"
    return "pvp"


def scope_of(campaign_id, ladder):
    return campaign_id + VS_AI_SUFFIX if ladder == "vs-ai" else campaign_id


def flew_well(p):
    return p["kills"] + 0.5 * p["assists"] + p["capDamage"] / 20000 - p["deaths"]


def _player_hash(name):
    return hashlib.sha256(name.encode()).hexdigest()[:16]


MAX_ID_LEN = 200
MAX_NAME_LEN = 100
MAX_PILOTS = 64
COUNT_FIELDS = ("kills", "assists", "deaths")


def _is_count(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 and v == v and v != float("inf")


def _parse_started_at(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidResult("startedAt must be an ISO 8601 string")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise InvalidResult(f"startedAt {value!r} is not an ISO 8601 time")
    return value


def _validate(result):
    """Shape and type checks, so a bad post is a 422 and never a 500 or a half-written match."""
    if not isinstance(result, dict):
        raise InvalidResult("the result must be a JSON object")
    for key in ("matchId", "sides", "pilots"):
        if key not in result:
            raise InvalidResult(f"missing {key}")
    match_id = result["matchId"]
    if not isinstance(match_id, str) or not match_id.strip() or len(match_id) > MAX_ID_LEN:
        raise InvalidResult(f"matchId must be a non-empty string of at most {MAX_ID_LEN} characters")
    sides = result["sides"]
    if (not isinstance(sides, dict) or len(sides) != 2 or not all(isinstance(k, str) for k in sides)
            or not all(_is_count(v) for v in sides.values()) or set(sides.values()) != {0, 1}):
        raise InvalidResult("sides must map two factions to sides 0 and 1")
    winner = result.get("winner")
    if winner is not None and (not isinstance(winner, str) or winner not in sides):
        raise InvalidResult(f"winner {winner!r} is not one of the sides")
    duration = result.get("durationSec")
    if duration is not None and not _is_count(duration):
        raise InvalidResult("durationSec must be a whole number of seconds")
    if result.get("mode") is not None and not isinstance(result["mode"], str):
        raise InvalidResult("mode must be a string")
    _parse_started_at(result.get("startedAt"))
    pilots = result["pilots"]
    if not isinstance(pilots, list) or len(pilots) > MAX_PILOTS:
        raise InvalidResult(f"pilots must be a list of at most {MAX_PILOTS}")
    seen = set()
    for p in pilots:
        if not isinstance(p, dict):
            raise InvalidResult("each pilot must be an object")
        if not isinstance(p.get("faction"), str) or p["faction"] not in sides:
            raise InvalidResult(f"pilot {p.get('id')!r} has an unknown faction")
        for k in ("name",) + COUNT_FIELDS + ("capDamage",):
            if k not in p:
                raise InvalidResult(f"pilot {p.get('id')!r} missing {k}")
        name = p["name"]
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME_LEN:
            raise InvalidResult(f"pilot {p.get('id')!r} needs a name of 1 to {MAX_NAME_LEN} characters")
        for k in COUNT_FIELDS:
            if not _is_count(p[k]):
                raise InvalidResult(f"pilot {name!r}: {k} must be a whole number of at least 0")
        if p.get("minerKills") is not None and not _is_count(p["minerKills"]):
            raise InvalidResult(f"pilot {name!r}: minerKills must be a whole number of at least 0")
        if not _is_number(p["capDamage"]):
            raise InvalidResult(f"pilot {name!r}: capDamage must be a number of at least 0")
        if not _is_ai(p):
            if name.startswith(AI_PREFIX):
                raise InvalidResult(f"pilot name {name!r}: '{AI_PREFIX}' names are kept for player AI")
            if name in seen:
                raise InvalidResult(f"pilot name {name!r} appears twice")
            seen.add(name)
    if ladder_of(result) == "vs-ai":
        keys = [ai_key(p) for p in pilots if _is_ai(p)]
        if len(keys) != len(set(keys)):
            raise InvalidResult("two player AI of one faction share a callsign")


def _get_or_create_player(cur, name):
    cur.execute("SELECT id FROM players WHERE name = %s", (name,))
    row = cur.fetchone()
    if row:
        return row[0]
    cur.execute("INSERT INTO players (name, player_hash) VALUES (%s, %s) RETURNING id",
                (name, _player_hash(name)))
    return cur.fetchone()[0]


def _summary(pg_conn, match_id, duplicate, player_ai, ladder="pvp"):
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
            "match_type": match_type, "campaign_id": campaign_id, "rated": pilots, "ladder": ladder,
            "player_ai_skipped": player_ai if ladder == "pvp" else 0}


def _find_match(pg_conn, campaign_id, external_id):
    with pg_conn.cursor() as cur:
        cur.execute("SELECT id FROM matches WHERE campaign_id = %s AND external_id = %s", (campaign_id, external_id))
        row = cur.fetchone()
    return row[0] if row else None


def record_external_match(pg_conn, result, campaign_id, match_type=DEFAULT_MATCH_TYPE):
    """Store a Spacers result and update player Elo. Idempotent on result['matchId']."""
    _validate(result)
    ladder = ladder_of(result)
    campaign_id = scope_of(campaign_id, ladder)
    existing = _find_match(pg_conn, campaign_id, result["matchId"])
    player_ai = sum(1 for p in result["pilots"] if _is_ai(p))
    if existing is not None:
        return _summary(pg_conn, existing, True, player_ai, ladder)

    sides = result["sides"]
    winner = SIDE_FACTIONS[sides[result["winner"]]] if result.get("winner") else None
    for attempt in (1, 2):
        try:
            match_id = _insert_match(pg_conn, result, sides, winner, campaign_id, match_type, ladder == "vs-ai")
            break
        except psycopg2.errors.UniqueViolation:
            # A concurrent post won a race: either the same matchId (so this one is the repeat) or a new
            # pilot's players row (so the retry finds it).
            pg_conn.rollback()
            existing = _find_match(pg_conn, campaign_id, result["matchId"])
            if existing is not None:
                return _summary(pg_conn, existing, True, player_ai, ladder)
            if attempt == 2:
                raise
        except Exception:
            pg_conn.rollback()
            raise
    recompute_player_elo(pg_conn, campaign_id, match_type)
    return _summary(pg_conn, match_id, False, player_ai, ladder)


def _insert_match(pg_conn, result, sides, winner, campaign_id, match_type, rate_ai=False):
    """The match row and its rated pilots' rows (humans; on the vs-ai ladder the player AI too), in one transaction."""
    with pg_conn.cursor() as cur:
        cur.execute("""INSERT INTO matches (winner, match_type, campaign_id, turn_id, external_id,
                                            external_mode, duration_sec, match_date)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, now())) RETURNING id""",
                    (winner, match_type, campaign_id, result["matchId"], result["matchId"],
                     result.get("mode"), result.get("durationSec"), result.get("startedAt")))
        match_id = cur.fetchone()[0]
        for p in result["pilots"]:
            if _is_ai(p) and not rate_ai:
                continue
            p = dict(p, name=ai_key(p)) if _is_ai(p) else p
            pid = _get_or_create_player(cur, p["name"])
            cur.execute("""INSERT INTO player_stats (match_id, player_id, player_name, player_hash, faction,
                               kills, deaths, assists, cap_ship_damage, miner_kills, flew_well, is_subbing)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false)""",
                        (match_id, pid, p["name"], _player_hash(p["name"]), SIDE_FACTIONS[sides[p["faction"]]],
                         p["kills"], p["deaths"], p["assists"], p["capDamage"], p.get("minerKills") or 0,
                         round(flew_well(p), 3)))
    pg_conn.commit()
    return match_id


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
