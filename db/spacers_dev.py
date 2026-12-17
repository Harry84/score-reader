"""Spacers stats, local dev: its own database (spacers_stats_dev) on its own Postgres, never the live one.

The Spacers game posts match results and reads Elo here while it is played on one machine, before the stats
service is hosted. Settings come from .env.spacers-dev (copy spacers-dev.env.example), never from .env, and every
command prints its target database and refuses `squadrons` and the live server's port.

    python -m db.spacers_dev check              print the target and stop
    python -m db.spacers_dev migrate            apply db/migrations (0001..0016) to spacers_stats_dev
    python -m db.spacers_dev serve [--port 8031] run the API against it (POST /matches/spacers, GET /elo/players/lookup)

The database itself is a docker container of its own (see docs/spacers-stats-dev.md).
"""

import argparse
import os
import sys

from dotenv import dotenv_values
from psycopg2.extensions import parse_dsn

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENV = os.path.join(ROOT, ".env.spacers-dev")
DEFAULT_PORT = 8031
LIVE_DB = "squadrons"
LIVE_PORTS = {"55432"}          # the live stats server (docker compose); the dev one is its own container


class Refused(SystemExit):
    pass


def target(url):
    """(dbname, host, port) of a connection string, refusing the live database."""
    if not url:
        raise Refused("no DATABASE_URL in the dev env file")
    dsn = parse_dsn(url)
    name, host, port = dsn.get("dbname", ""), dsn.get("host", ""), str(dsn.get("port", "5432"))
    if not name or name == LIVE_DB:
        raise Refused(f"refusing database {name!r}: the dev tools never touch the live '{LIVE_DB}' database")
    if port in LIVE_PORTS:
        raise Refused(f"refusing port {port}: that is the live stats server")
    return name, host, port


def load(env_file):
    if not os.path.isfile(env_file):
        raise Refused(f"no {env_file}: copy spacers-dev.env.example to .env.spacers-dev")
    values = dotenv_values(env_file)
    url = values.get("DATABASE_URL")
    name, host, port = target(url)
    print(f"target database: {name} on {host}:{port} (not '{LIVE_DB}')", flush=True)
    # These win over anything .env would add later (api/main.py calls load_dotenv, which never overrides).
    os.environ["DATABASE_URL"] = url
    os.environ["CAMPAIGN_API_KEY"] = values.get("CAMPAIGN_API_KEY") or "spacers-dev-key"
    return url


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["check", "migrate", "serve"])
    ap.add_argument("--env-file", default=DEFAULT_ENV)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args(argv)
    url = load(args.env_file)
    if args.command == "check":
        return
    if args.command == "migrate":
        import psycopg2
        from db.migrate_runner import apply_schema
        conn = psycopg2.connect(url)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database()")
                actual = cur.fetchone()[0]
            if actual == LIVE_DB:
                raise Refused(f"connected to '{actual}': refusing")
            print(f"applying migrations to {actual}...", flush=True)
            apply_schema(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT filename FROM schema_migrations ORDER BY filename")
                done = [r[0] for r in cur.fetchall()]
            print(f"schema up to date: {len(done)} migrations, last {done[-1] if done else 'none'}")
        finally:
            conn.close()
        return
    import uvicorn
    sys.path.insert(0, ROOT)
    print(f"Spacers stats (dev) on http://127.0.0.1:{args.port}", flush=True)
    uvicorn.run("api.main:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
