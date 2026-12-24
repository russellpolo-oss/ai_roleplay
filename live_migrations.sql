-- live_migrations.sql
--
-- Brings an existing LIVE database up to the structure in
-- test_seed_structure.sql. promote_test_data.py runs this before loading the
-- seed data. Every statement must be safe to run again (IF NOT EXISTS), and
-- columns must be added in the same order as in test_seed_structure.sql.

-- Character progression: level, experience points, weapon skills.
ALTER TABLE characters
  ADD COLUMN IF NOT EXISTS level int(11) NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS xp int(11) NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS skills longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(skills));
