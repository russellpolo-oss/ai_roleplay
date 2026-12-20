-- test_seed_data.sql
--
-- The known starting dataset for BOTH databases (live rpg_game and test
-- rpg_game_test). rebuild_test_db.py executes this file on the test db, and
-- promote_test_data.py executes it on the live db, so the two stay identical.
--
-- Every step begins with a DELETE of the ids this file owns, so running this
-- file on a database with pre-existing rows is a clean replace (and running it
-- twice is idempotent). AUTO_INCREMENT tables get their ids pinned explicitly,
-- so ids are deterministic in both databases:
--   location 1: The Tavern
--   inventory 1: Tavern Inventory, 2: Thorin, 3: Knight, 4: Barmaid
--   objects 1-5: Sword, Plate Armor, Dagger, Gold Pieces, Glass of Beer
--   characters 1: Thorin, 2: Knight, 3: Barmaid
--
-- The Barmaid's beer instance carries the game-rule attribute
-- "generate_on_sale,non-transferable" in object_instances.properties_override.
-- It is the rule template that tells transfer_item "beer bought from the
-- Barmaid is generated fresh for the buyer". Generated instances carry no flag,
-- so gifting a purchased beer is an ordinary move.

START TRANSACTION;

-- 0. Clear the tables this dataset owns (child tables first). The live db may
--    hold extra rows (from earlier gameplay) that reference the ids this file
--    re-creates, so clear dependents before parents.
DELETE FROM inventory_contents WHERE inventory_id IN (1, 2, 3, 4);
DELETE FROM object_instances WHERE object_id IN (1, 2, 3, 4, 5);
DELETE FROM object_instances WHERE instance_id IN (1, 2, 3, 4, 5, 6);
DELETE FROM merchant_prices WHERE character_id IN (1, 2, 3);
DELETE FROM character_notes WHERE character_id IN (1, 2, 3);
DELETE FROM characters WHERE character_id IN (1, 2, 3);
DELETE FROM objects WHERE object_id IN (1, 2, 3, 4, 5);
DELETE FROM locations WHERE inventory_id IN (1, 2, 3, 4);
DELETE FROM location_exits WHERE source_location_id = 1 OR destination_location_id = 1;
DELETE FROM locations WHERE location_id = 1;
DELETE FROM inventories WHERE inventory_id IN (1, 2, 3, 4);

-- 1. Location. Live schema has locations.inventory_id NOT NULL, so the
--    inventory row is inserted first.
INSERT INTO inventories (inventory_id, name) VALUES (1, 'Tavern Inventory');
INSERT INTO locations (location_id, name, description, terrain, inventory_id) VALUES
  (1, 'The Tavern',
   'A warm common room with a crackling fireplace, wooden tables, sturdy chairs, and a long bar along the far wall.',
   'indoor', 1);

-- 2. Inventories (id 1 for the Tavern was inserted in step 1)
INSERT INTO inventories (inventory_id, name) VALUES
  (2, 'Thorin'),
  (3, 'Knight'),
  (4, 'Barmaid');

-- 3. Object definitions (id pinned so live and test match). The definitions
--    stay clean: game-rule attributes like generate_on_sale live on the
--    INSTANCE that the Barmaid holds (step 5), not on the definition.
INSERT INTO objects (object_id, name, category, description, weight, value, properties) VALUES
  (1, 'Sword',        'weapon',    'A well-made steel sword.',            3.0,  10, '{}'),
  (2, 'Plate Armor',  'armor',     'Heavy but dependable plate armor.',  20.0,  50, '{}'),
  (3, 'Dagger',       'weapon',    'A simple iron dagger.',               1.0,   2, '{}'),
  (4, 'Gold Pieces',  'currency',  'Standard coin of the realm.',         0.0,   1, '{}'),
  (5, 'Glass of Beer','consumable','A frothy mug of local beer.',         1.0,   1, '{"consumable": true}');

-- 4. Characters
INSERT INTO characters
  (character_id, name, character_type, description, personality,
   location_id, inventory_id) VALUES
  (1, 'Thorin',  'player', 'A burly adventurer with a taste for tavern company.',
      'Boisterous, friendly',    1, 2),
  (2, 'Knight',  'npc',    'An armored knight brooding in the corner.',
      'Grumpy, guarded',         1, 3),
  (3, 'Barmaid', 'npc',    'A quick-witted barmaid who never spills a drop.',
      'Charming, sharp-tongued', 1, 4);

-- 5. Starting stacks. One object_instances row per stack, so instance ids
--    are deterministic: 1 Gold Pieces (Thorin), 2 Gold Pieces (Knight),
--    3 Dagger, 4 Sword, 5 Plate Armor, 6 Beer (bar stock).
--    The Barmaid's beer instance (#6) carries the game-rule attribute
--    "generate_on_sale,non-transferable" in properties_override. That is the
--    ONLY flagged copy: transfer_item generates fresh, unflagged instances for
--    buyers, so purchased beer behaves like an ordinary item when gifted.
INSERT INTO object_instances (instance_id, object_id, properties_override) VALUES
  (1, 4, NULL),  -- Gold Pieces (Thorin)
  (2, 4, NULL),  -- Gold Pieces (Knight)
  (3, 3, NULL),  -- Dagger
  (4, 1, NULL),  -- Sword
  (5, 2, NULL),  -- Plate Armor
  (6, 5, '{"flags": "generate_on_sale,non-transferable"}');  -- Beer (bar stock)

INSERT INTO inventory_contents (inventory_id, instance_id, quantity) VALUES
  (2, 1, 10),   -- Thorin: 10 GP
  (2, 3, 1),    -- Thorin: 1 Dagger
  (3, 2, 100),  -- Knight: 100 GP
  (3, 4, 1),    -- Knight: 1 Sword
  (3, 5, 1),    -- Knight: 1 Plate Armor
  (1, 6, 10);   -- Tavern Inventory: 10 beer master-glasses (merchant stock)

-- 6. Merchant prices: the Barmaid sells beer at 1 GP.
INSERT INTO merchant_prices (character_id, object_id, price) VALUES
  (3, 5, 1);

COMMIT;