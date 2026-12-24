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

-- Missions, and each character's progress in them.
CREATE TABLE IF NOT EXISTS missions (
  mission_id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  title varchar(150) NOT NULL,
  description text DEFAULT NULL,
  giver_character_id bigint(20) unsigned DEFAULT NULL,
  success_criteria longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL CHECK (json_valid(success_criteria)),
  failure_criteria longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(failure_criteria)),
  rewards longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(rewards)),
  PRIMARY KEY (mission_id),
  UNIQUE KEY uq_mission_title (title),
  KEY fk_mission_giver (giver_character_id),
  CONSTRAINT fk_mission_giver FOREIGN KEY (giver_character_id) REFERENCES characters (character_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS character_missions (
  character_id bigint(20) unsigned NOT NULL,
  mission_id bigint(20) unsigned NOT NULL,
  status enum('known','active','completed','failed') NOT NULL DEFAULT 'known',
  progress longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(progress)),
  PRIMARY KEY (character_id, mission_id),
  KEY fk_character_mission (mission_id),
  CONSTRAINT fk_mission_character FOREIGN KEY (character_id) REFERENCES characters (character_id) ON DELETE CASCADE,
  CONSTRAINT fk_character_mission FOREIGN KEY (mission_id) REFERENCES missions (mission_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
