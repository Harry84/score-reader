# Spacers stats: local dev database

The Spacers game posts match results (`POST /matches/spacers`) and reads pilots' Elo (`GET /elo/players/lookup`)
here. Until the service is hosted, it runs on one machine against a database of its own, **`spacers_stats_dev`**,
in a Postgres container of its own. It never touches the live `squadrons` database or its server (docker
compose, port 55432). `db/spacers_dev.py` prints its target database before every command, and refuses `squadrons`
and port 55432.

## One-time setup

```bash
# 1. The database: its own container, volume and port (127.0.0.1:55433)
docker run -d --name spacers-stats-dev -e POSTGRES_USER=spacers -e POSTGRES_PASSWORD=spacers-dev \
  -e POSTGRES_DB=spacers_stats_dev -p 127.0.0.1:55433:5432 -v spacers_stats_dev_data:/var/lib/postgresql/data \
  --restart unless-stopped postgres:16
docker exec spacers-stats-dev psql -U spacers -d spacers_stats_dev -c "CREATE DATABASE spacers_stats_test"

# 2. Settings: never .env (that one points at the live database)
cp spacers-dev.env.example .env.spacers-dev

# 3. Schema: migrations 0001..0016 (0016 adds the external-match columns)
python -m db.spacers_dev migrate
```

Nothing is seeded: every pilot starts at the default rating (1000) on the `campaign_id=spacers`,
`match_type=pickup` ladder.

## Run

```bash
python -m db.spacers_dev serve            # http://127.0.0.1:8031, X-API-Key: spacers-dev-key
python -m db.spacers_dev check            # print the target database and stop
```

The game finds it by default (`-spacers-stats http://127.0.0.1:8031`; `-spacers-stats off` turns stats off;
`-spacers-stats-key` for another key). If the service is not running, the game queues results in its profile folder
(`stats-queue/`) and sends them on the next launch.

## Tests

```bash
# Spacers routes on the throwaway test database (it is wiped per test)
TEST_DATABASE_URL=postgresql://spacers:spacers-dev@localhost:55433/spacers_stats_test CAMPAIGN_API_KEY=spacers-dev-key \
  python -m pytest tests/api/test_spacers.py
# A posted match changes Elo in spacers_stats_dev itself (own campaign scope, deleted again afterwards)
CAMPAIGN_API_KEY=spacers-dev-key python -m pytest tests/test_spacers_dev_db.py -s
```

## Two ladders (Spacers D205)

- **pvp** (`campaign_id=spacers`): a match with a human pilot on each side. Humans only; player AI are left out.
- **vs-ai** (`campaign_id=spacers-vs-ai`): a match with humans on one side only and player AI in the squads (a
  solo match). Everyone is rated, the player AI as persistent pilots named `ai:<faction>:<callsign>`. Beat the same
  stand-ins again and again and they drop, so you gain less.
- They never mix: a pvp match (even with AI filling the squads) leaves vs-ai alone, and a solo match leaves pvp
  alone. Same Elo for both (team average, K 32, start 1000). `flewWell` is stored but is not part of the Elo.
- The reply to a post says which: `"ladder": "pvp" | "vs-ai"`, and `campaign_id` names the scope it went to.
