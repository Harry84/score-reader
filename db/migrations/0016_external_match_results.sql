-- Matches posted by another game's server (Spacers faction war) rather than
-- read from screenshots. external_id is that game's own match id: unique per
-- campaign, so a repeated post is idempotent. mode/duration/started_at are
-- the result's own descriptors; the per-pilot extras sit on player_stats.
ALTER TABLE matches ADD COLUMN external_id TEXT;
ALTER TABLE matches ADD COLUMN external_mode TEXT;
ALTER TABLE matches ADD COLUMN duration_sec INTEGER;
CREATE UNIQUE INDEX idx_matches_campaign_external_id ON matches (campaign_id, external_id)
    WHERE external_id IS NOT NULL;

ALTER TABLE player_stats ADD COLUMN miner_kills INTEGER;
ALTER TABLE player_stats ADD COLUMN flew_well NUMERIC;
