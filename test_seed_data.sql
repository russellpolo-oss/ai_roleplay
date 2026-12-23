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
--   objects 1-9: Sword, Plate Armor, Dagger, Gold Pieces, Glass of Beer,
--                Empty Glass, Leather Armor, Hands, Potion
--   characters 1: Thorin, 2: Knight, 3: Barmaid
--
-- The Barmaid's beer instance carries the game-rule attribute
-- "generate_on_sale,non-transferable" in object_instances.properties_override.
-- It is the rule template that tells transfer_item "beer bought from the
-- Barmaid is generated fresh for the buyer". Generated instances carry no flag,
-- so gifting a purchased beer is an ordinary move. "non-transferable" means her
-- own beer cannot be given away, looted or drunk, only purchased.
--
-- Glass of Beer is a consumable with property {"becomes": "Empty Glass"}:
-- drinking it transforms the instance into an Empty Glass the drinker carries.
-- Potion is a consumable with no "becomes", so using it removes it. How much it
-- heals is set per instance: {"health": 5} in properties_override (negative is
-- poison). Thorin holds one of each, so the tools must tell them apart.
-- Leather Armor gives Thorin a second armor piece so the one-armor-at-a-time
-- rule can be tested (he must give one up before taking another).

START TRANSACTION;

-- 0. Clear everything the seed owns. Wipe whole tables rather than id lists so
--    leftover live rows from earlier gameplay (extra characters, locations,
--    instances pointing at seeded rows) cannot break the FK ordering below.
SET FOREIGN_KEY_CHECKS = 0;
DELETE FROM inventory_contents;
DELETE FROM object_instances;
DELETE FROM merchant_prices;
DELETE FROM character_notes;
DELETE FROM characters;
DELETE FROM objects;
DELETE FROM location_exits;
DELETE FROM locations;
DELETE FROM inventories;
SET FOREIGN_KEY_CHECKS = 1;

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
  (1, 'Sword',        'weapon',    'A well-made steel sword.',              3.0,  10, '{"hit":2,"damage":"d8+1"}'),
  (2, 'Plate Armor',  'armor',     'Heavy but dependable plate armor.',    20.0,  50, '{"armor_class":"+6"}'),
  (3, 'Dagger',       'weapon',    'A simple iron dagger.',                 1.0,   2, '{"hit":1,"damage":"d6"}'),
  (4, 'Gold Pieces',  'currency',  'Standard coin of the realm.',           0.0,   1, '{}'),
  (5, 'Glass of Beer','consumable','A frothy mug of local beer.',           1.0,   1, '{"consumable": true, "becomes": "Empty Glass"}'),
  (6, 'Empty Glass',  'container', 'An emptied mug — the ghost of a good beer.', 0.5, 0, '{}'),
  (7, 'Leather Armor', 'armor',    'Boiled leather jerkin, worn by Thorin.', 8.0,  15, '{"armor_class":"+3"}'),
  (8, 'Hands',   'weapon',    'Fists.',    1.0, 1.0, '{"hit":-1,"damage":"d4+0","intrinsic":true}'),
  (9, 'Potion',  'consumable', 'A small stoppered vial of liquid.', 0.5, 5, '{}');

-- 4. Characters
INSERT INTO characters
  (character_id, name, character_type, description, personality,
   location_id, inventory_id, strength, dexterity, hp_current, hp_max) VALUES
  (1, 'Thorin',  'player', 'A burly adventurer with a taste for tavern company.',
      'Boisterous, friendly',    1, 2, 10, 10, 40, 40),
  (2, 'Knight',  'npc',    'An armored knight brooding in the corner.',
      'Grumpy, guarded',         1, 3, 10, 10, 40, 40),
  (3, 'Barmaid', 'npc',    'A quick-witted barmaid who never spills a drop.',
      'Charming, sharp-tongued', 1, 4, 10, 10, 10, 10);

-- 5. Starting stacks. One object_instances row per stack, so instance ids
--    are deterministic: 1 Gold Pieces (Thorin), 2 Gold Pieces (Knight),
--    3 Dagger, 4 Sword, 5 Plate Armor, 6 Beer (bar stock),
--    7 Leather Armor (Thorin), 8 Potion (healing, Thorin),
--    9 Potion (poison, Thorin).
--    The Barmaid's beer instance (#6) carries the game-rule attribute
--    "generate_on_sale,non-transferable" in properties_override. That is the
--    ONLY flagged copy: transfer_item generates fresh, unflagged instances for
--    buyers, so purchased beer behaves like an ordinary item when gifted.
INSERT INTO object_instances (instance_id, object_id, properties_override, notes) VALUES
  (1, 4, NULL, NULL),  -- Gold Pieces (Thorin)
  (2, 4, NULL, NULL),  -- Gold Pieces (Knight)
  (3, 3, NULL, NULL),  -- Dagger
  (4, 1, NULL, NULL),  -- Sword
  (5, 2, NULL, NULL),  -- Plate Armor
  (6, 5, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Beer (bar stock)
  (7, 7, NULL, NULL),  -- Leather Armor (Thorin)
  (8, 9, '{"health": 5}', 'Healing potion'),  -- Potion (Thorin)
  (9, 9, '{"health": -5}', 'Poison');  -- Potion (Thorin)

INSERT INTO inventory_contents (inventory_id, instance_id, quantity) VALUES
  (2, 1, 10),   -- Thorin: 10 GP
  (2, 3, 1),    -- Thorin: 1 Dagger
  (2, 7, 1),    -- Thorin: 1 Leather Armor
  (2, 8, 1),    -- Thorin: 1 Potion
  (2, 9, 1),    -- Thorin: 1 Poison
  (3, 2, 100),  -- Knight: 100 GP
  (3, 4, 1),    -- Knight: 1 Sword
  (3, 5, 1),    -- Knight: 1 Plate Armor
  (4, 6, 1);    -- Barmaid: 1 beer master-copy (generate_on_sale; never consumed)

-- 6. Merchant prices: the Barmaid sells beer at 1 GP.
INSERT INTO merchant_prices (character_id, object_id, price) VALUES
  (3, 5, 1);

COMMIT;