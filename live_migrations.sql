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

-- Succession: names and starting states of the townspeople (see succession.py).
-- They are filled in at the end of this file, and match what the snapshot in
-- test_seed_data.sql produces (validate_tools.py checks this).
ALTER TABLE characters
  ADD COLUMN IF NOT EXISTS personal_name varchar(100) DEFAULT NULL,
  ADD COLUMN IF NOT EXISTS generation int(11) NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS starting_state longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(starting_state));

-- New content for games already in progress, matching test_seed_data.sql: the
-- Healing Powder, the Thieves' Guild with its Master Thief, his mission and the
-- Signet Ring. Added once, when the guild does not exist yet. Ids are not
-- pinned because items generated during play may already use them.
SET @new = NOT EXISTS (SELECT 1 FROM locations WHERE name = 'Thieves'' Guild');

INSERT INTO objects (name, category, description, weight, value, properties)
  SELECT 'Healing Powder', 'consumable',
    'A tiny packet of powder. Dusted on a wound, one''s own or another''s, it restores up to 3 HP.',
    0.10, 3, '{"health":3,"use_on_others":true}' FROM DUAL WHERE @new;

INSERT INTO objects (name, category, description, weight, value, properties)
  SELECT 'Theft Training', 'service',
    'A lesson in the art of taking things unnoticed.',
    0.00, 0, '{"trains_skills":["theft"]}' FROM DUAL WHERE @new;

INSERT INTO objects (name, category, description, weight, value, properties)
  SELECT 'Signet Ring', 'treasure',
    'A heavy gold ring engraved with a noble crest.',
    0.10, 40, '{}' FROM DUAL WHERE @new;

INSERT INTO inventories (name) SELECT 'Thieves'' Guild Inventory' FROM DUAL WHERE @new;
SET @guild_inventory = LAST_INSERT_ID();
INSERT INTO locations (name, description, terrain, inventory_id)
  SELECT 'Thieves'' Guild',
    'A low, candlelit cellar behind an unmarked door. Dummies hung with little bells stand among crates of goods nobody asks about.',
    'indoor', @guild_inventory FROM DUAL WHERE @new;
SET @guild = LAST_INSERT_ID();

INSERT INTO location_exits (source_location_id, direction, destination_location_id, description)
  SELECT location_id, 'alley', @guild, 'A narrow alley ends at an unmarked door with a peephole.'
  FROM locations WHERE name = 'Town Square' AND @new;
INSERT INTO location_exits (source_location_id, direction, destination_location_id, description)
  SELECT @guild, 'outside', location_id, 'The unmarked door opens onto an alley by the town square.'
  FROM locations WHERE name = 'Town Square' AND @new;

INSERT INTO inventories (name) SELECT 'Master Thief' FROM DUAL WHERE @new;
SET @thief_inventory = LAST_INSERT_ID();
INSERT INTO characters (name, character_type, description, personality, location_id, inventory_id,
    strength, dexterity, hp_current, hp_max, level, xp)
  SELECT 'Master Thief', 'npc',
    'A lean, grey-bearded man in soft boots whose hands are never quite where you last saw them.',
    'Dry, patient, amused by clumsiness', @guild, @thief_inventory,
    10, 18, 25, 25, 3, 50 FROM DUAL WHERE @new;

INSERT INTO object_instances (object_id, properties_override)
  SELECT object_id, '{"flags": "generate_on_sale,non-transferable"}' FROM objects WHERE name = 'Healing Powder' AND @new;
SET @item = LAST_INSERT_ID();
INSERT INTO inventory_contents (inventory_id, instance_id, quantity)
  SELECT inventory_id, @item, 1 FROM characters WHERE name = 'Shopkeeper' AND @new;

INSERT INTO object_instances (object_id, properties_override)
  SELECT object_id, NULL FROM objects WHERE name = 'Signet Ring' AND @new;
SET @item = LAST_INSERT_ID();
INSERT INTO inventory_contents (inventory_id, instance_id, quantity)
  SELECT inventory_id, @item, 1 FROM characters WHERE name = 'Nobleman' AND @new;

INSERT INTO object_instances (object_id, properties_override)
  SELECT object_id, '{"flags": "non-transferable"}' FROM objects WHERE name = 'Theft Training' AND @new;
SET @item = LAST_INSERT_ID();
INSERT INTO inventory_contents (inventory_id, instance_id, quantity)
  SELECT inventory_id, @item, 1 FROM characters WHERE name = 'Master Thief' AND @new;

INSERT INTO object_instances (object_id, properties_override)
  SELECT object_id, NULL FROM objects WHERE name = 'Gold Pieces' AND @new;
SET @item = LAST_INSERT_ID();
INSERT INTO inventory_contents (inventory_id, instance_id, quantity)
  SELECT inventory_id, @item, 30 FROM characters WHERE name = 'Master Thief' AND @new;

INSERT INTO merchant_prices (character_id, object_id, price)
  SELECT c.character_id, o.object_id, 3 FROM characters c JOIN objects o
  WHERE c.name = 'Shopkeeper' AND o.name = 'Healing Powder' AND @new;

INSERT INTO merchant_prices (character_id, object_id, price)
  SELECT c.character_id, o.object_id, 10 FROM characters c JOIN objects o
  WHERE c.name = 'Master Thief' AND o.name = 'Theft Training' AND @new;

INSERT INTO missions (title, description, giver_character_id, success_criteria, failure_criteria, rewards)
  SELECT 'Light Fingers',
    'The Master Thief wants proof of talent: steal the Signet Ring from the Nobleman at the inn and bring it back. No bloodshed.',
    character_id,
    '[{"type": "give_item", "object": "Signet Ring", "to": "Master Thief"}]',
    '[{"type": "defeated", "character": "Nobleman"}]',
    '{"xp": 50, "gold": 30}'
  FROM characters WHERE name = 'Master Thief' AND @new;

-- Names and starting states of the townspeople; keep this after new content. @new also
-- replaces the snapshots of games from before the guild (other stock and format).

UPDATE characters SET personal_name = 'Shelia', starting_state =
  '{"parent": "mother", "level": 1, "xp": 10, "skills": null, "mood": null, "mood_intensity": 1, "items": [{"object": "Glass of Beer", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}}]}'
  WHERE name = 'Barmaid' AND (starting_state IS NULL OR @new);

UPDATE characters SET personal_name = 'Bertram', starting_state =
  '{"parent": "father", "level": 1, "xp": 10, "skills": null, "mood": null, "mood_intensity": 1, "items": [{"object": "Torch", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}},{"object": "Rope", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}},{"object": "Trail Rations", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}},{"object": "Club", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}},{"object": "Elixir of Healing", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}},{"object": "Battle Axe", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}},{"object": "Chain Mail", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}},{"object": "Gold Pieces", "quantity": 60, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": null},{"object": "Shop Ledger", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "hidden", "notes": null, "properties_override": {"flags": "non-transferable"}},{"object": "Healing Powder", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}}]}'
  WHERE name = 'Shopkeeper' AND (starting_state IS NULL OR @new);

UPDATE characters SET personal_name = 'Rosalind', starting_state =
  '{"parent": "mother", "level": 1, "xp": 10, "skills": null, "mood": null, "mood_intensity": 1, "items": [{"object": "Room Key", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "generate_on_sale,non-transferable"}},{"object": "Gold Pieces", "quantity": 20, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": null}]}'
  WHERE name = 'Innkeeper' AND (starting_state IS NULL OR @new);

UPDATE characters SET personal_name = 'Gareth', starting_state =
  '{"parent": "father", "level": 1, "xp": 10, "skills": null, "mood": null, "mood_intensity": 1, "items": [{"object": "Weapon Training", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "non-transferable"}}]}'
  WHERE name = 'Coach' AND (starting_state IS NULL OR @new);

UPDATE characters SET personal_name = 'Silas', starting_state =
  '{"parent": "father", "level": 3, "xp": 50, "skills": null, "mood": null, "mood_intensity": 1, "items": [{"object": "Theft Training", "quantity": 1, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": {"flags": "non-transferable"}},{"object": "Gold Pieces", "quantity": 30, "custom_name": null, "condition_value": 100, "visibility": "obvious", "notes": null, "properties_override": null}]}'
  WHERE name = 'Master Thief' AND (starting_state IS NULL OR @new);
