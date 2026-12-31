-- test_seed_structure.sql
--
-- Explicit structure for the TEST database (rpg_game_test), matching the live
-- database (rpg_game) DDL. The validate harness compares information_schema
-- between the two; this file is the source of truth for what live must also
-- have. Keep in sync with live_schema.sql (captured SHOW CREATE TABLE dump).
--
-- DROP order matters because of circular foreign keys, so FK checks are
-- disabled for the duration.

START TRANSACTION;

SET FOREIGN_KEY_CHECKS = 0;

DROP TABLE IF EXISTS character_missions;
DROP TABLE IF EXISTS missions;
DROP TABLE IF EXISTS character_notes;
DROP TABLE IF EXISTS characters;
DROP TABLE IF EXISTS merchant_prices;
DROP TABLE IF EXISTS location_exits;
DROP TABLE IF EXISTS inventory_contents;
DROP TABLE IF EXISTS object_instances;
DROP TABLE IF EXISTS objects;
DROP TABLE IF EXISTS locations;
DROP TABLE IF EXISTS inventories;

CREATE TABLE inventories (
  inventory_id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  name varchar(100) NOT NULL,
  PRIMARY KEY (inventory_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE locations (
  location_id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  name varchar(150) NOT NULL,
  description text DEFAULT NULL,
  terrain varchar(100) DEFAULT NULL,
  inventory_id bigint(20) unsigned NOT NULL,
  PRIMARY KEY (location_id),
  UNIQUE KEY inventory_id (inventory_id),
  CONSTRAINT fk_location_inventory FOREIGN KEY (inventory_id) REFERENCES inventories (inventory_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE objects (
  object_id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  name varchar(150) NOT NULL,
  category varchar(50) NOT NULL,
  description text DEFAULT NULL,
  weight decimal(8,2) DEFAULT 0.00,
  value int(11) DEFAULT 0,
  properties longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(properties)),
  PRIMARY KEY (object_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE object_instances (
  instance_id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  object_id bigint(20) unsigned NOT NULL,
  custom_name varchar(150) DEFAULT NULL,
  condition_value int(11) DEFAULT 100,
  visibility enum('obvious','inspect','hidden') NOT NULL DEFAULT 'obvious',
  properties_override longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(properties_override)),
  notes text DEFAULT NULL,
  contents_inventory_id bigint(20) unsigned DEFAULT NULL,
  PRIMARY KEY (instance_id),
  UNIQUE KEY contents_inventory_id (contents_inventory_id),
  KEY fk_instance_object (object_id),
  CONSTRAINT fk_instance_contents FOREIGN KEY (contents_inventory_id) REFERENCES inventories (inventory_id),
  CONSTRAINT fk_instance_object FOREIGN KEY (object_id) REFERENCES objects (object_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE inventory_contents (
  inventory_id bigint(20) unsigned NOT NULL,
  instance_id bigint(20) unsigned NOT NULL,
  quantity int(10) unsigned NOT NULL DEFAULT 1,
  PRIMARY KEY (inventory_id, instance_id),
  CONSTRAINT chk_quantity CHECK (quantity > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE location_exits (
  exit_id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  source_location_id bigint(20) unsigned NOT NULL,
  direction varchar(50) NOT NULL,
  destination_location_id bigint(20) unsigned NOT NULL,
  description text DEFAULT NULL,
  PRIMARY KEY (exit_id),
  UNIQUE KEY uq_location_direction (source_location_id, direction),
  KEY fk_exit_destination (destination_location_id),
  CONSTRAINT fk_exit_destination FOREIGN KEY (destination_location_id) REFERENCES locations (location_id),
  CONSTRAINT fk_exit_source FOREIGN KEY (source_location_id) REFERENCES locations (location_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE characters (
  character_id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  name varchar(150) NOT NULL,
  character_type enum('player','npc','monster') NOT NULL DEFAULT 'npc',
  description text DEFAULT NULL,
  personality text DEFAULT NULL,
  location_id bigint(20) unsigned NOT NULL,
  inventory_id bigint(20) unsigned NOT NULL,
  strength int(11) NOT NULL DEFAULT 10,
  dexterity int(11) NOT NULL DEFAULT 10,
  constitution int(11) NOT NULL DEFAULT 10,
  intelligence int(11) NOT NULL DEFAULT 10,
  wisdom int(11) NOT NULL DEFAULT 10,
  charisma int(11) NOT NULL DEFAULT 10,
  hp_current int(11) NOT NULL DEFAULT 10,
  hp_max int(11) NOT NULL DEFAULT 10,
  status varchar(50) NOT NULL DEFAULT 'active',
  mood varchar(150) DEFAULT NULL,
  mood_intensity tinyint(3) unsigned NOT NULL DEFAULT 1,
  level int(11) NOT NULL DEFAULT 1,
  xp int(11) NOT NULL DEFAULT 0,
  skills longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(skills)),
  personal_name varchar(100) DEFAULT NULL,
  generation int(11) NOT NULL DEFAULT 1,
  starting_state longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(starting_state)),
  PRIMARY KEY (character_id),
  UNIQUE KEY inventory_id (inventory_id),
  KEY fk_character_location (location_id),
  CONSTRAINT fk_character_inventory FOREIGN KEY (inventory_id) REFERENCES inventories (inventory_id),
  CONSTRAINT fk_character_location FOREIGN KEY (location_id) REFERENCES locations (location_id),
  CONSTRAINT chk_mood_intensity CHECK (mood_intensity between 1 and 10),
  CONSTRAINT chk_character_hp CHECK (hp_current >= 0 and hp_max >= 0 and hp_current <= hp_max)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE merchant_prices (
  character_id bigint(20) unsigned NOT NULL,
  object_id bigint(20) unsigned NOT NULL,
  price int(10) unsigned NOT NULL,
  PRIMARY KEY (character_id, object_id),
  KEY object_id (object_id),
  CONSTRAINT merchant_prices_ibfk_1 FOREIGN KEY (character_id) REFERENCES characters (character_id),
  CONSTRAINT merchant_prices_ibfk_2 FOREIGN KEY (object_id) REFERENCES objects (object_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE character_notes (
  note_id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  character_id bigint(20) unsigned NOT NULL,
  created_at timestamp NOT NULL DEFAULT current_timestamp(),
  source varchar(50) DEFAULT 'interact',
  note text NOT NULL,
  PRIMARY KEY (note_id),
  KEY idx_character_notes (character_id, created_at),
  CONSTRAINT fk_note_character FOREIGN KEY (character_id) REFERENCES characters (character_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE missions (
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

CREATE TABLE character_missions (
  character_id bigint(20) unsigned NOT NULL,
  mission_id bigint(20) unsigned NOT NULL,
  status enum('known','active','completed','failed') NOT NULL DEFAULT 'known',
  progress longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(progress)),
  PRIMARY KEY (character_id, mission_id),
  KEY fk_character_mission (mission_id),
  CONSTRAINT fk_mission_character FOREIGN KEY (character_id) REFERENCES characters (character_id) ON DELETE CASCADE,
  CONSTRAINT fk_character_mission FOREIGN KEY (mission_id) REFERENCES missions (mission_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SET FOREIGN_KEY_CHECKS = 1;

COMMIT;