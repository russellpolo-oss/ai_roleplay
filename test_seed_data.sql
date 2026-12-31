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
--   locations 1: The Tavern, 2: Town Square, 3: The Store, 4: The Inn,
--             5: Rented Room, 6: Barracks, 7: Thieves' Guild
--   inventory 1: Tavern Inventory, 2: Thorin, 3: Knight, 4: Barmaid,
--             5-8: Town Square, Store, Inn, Rented Room, 9: Shopkeeper,
--             10: Innkeeper, 11: Barracks, 12: Coach,
--             13: Nobleman, 14: Thieves' Guild, 15: Master Thief
--   objects 1-9: Sword, Plate Armor, Dagger, Gold Pieces, Glass of Beer,
--                Empty Glass, Leather Armor, Hands, Potion
--           10-19: shop goods, Room Key, Shop Ledger, Weapon Training,
--                  20: Flyer, 21: Silver Crown, 22: Healing Powder,
--                  23: Theft Training, 24: Signet Ring
--   characters 1: Thorin, 2: Knight, 3: Barmaid, 4: Shopkeeper, 5: Innkeeper,
--              6: Coach, 7: Nobleman, 8: Master Thief
--   missions 1-5
--
-- When adding content, also add it to live_migrations.sql for existing games.
--
-- Locked rooms: an object of category "key" with {"unlocks": "<location>"}
-- locks that location; a character must carry the key to enter. The Innkeeper
-- rents the room by selling its key.
-- Missions: the criteria and rewards are described in missions.py. A mission is
-- offered by its giver, or by an object with {"missions": ["<title>"]} (Flyer).
-- Training: whoever holds an item with {"trains_skills": true} (the Coach)
-- teaches weapon skills for its merchant price per point; see update_skills.
-- {"trains_skills": ["theft"]} (the Master Thief) teaches only what it lists.
-- Succession: townspeople with a post have a personal_name and a starting_state
-- (step 8). If defeated, they are replaced by their child; see succession.py.
-- XP: an NPC's xp is what the player earns by defeating them; the player's is
-- the running total.
-- Buying surplus: whoever holds an item with {"buys_at_percent": N} (the Shop
-- Ledger) buys goods at N percent of their value, rounded down.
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
DELETE FROM character_missions;
DELETE FROM missions;
DELETE FROM character_notes;
DELETE FROM characters;
DELETE FROM objects;
DELETE FROM location_exits;
DELETE FROM locations;
DELETE FROM inventories;
SET FOREIGN_KEY_CHECKS = 1;

-- 1. Locations. Live schema has locations.inventory_id NOT NULL, so the
--    inventory row is inserted first.
INSERT INTO inventories (inventory_id, name) VALUES
  (1, 'Tavern Inventory'),
  (5, 'Town Square Inventory'),
  (6, 'Store Inventory'),
  (7, 'Inn Inventory'),
  (8, 'Rented Room Inventory'),
  (11, 'Barracks Inventory'),
  (14, 'Thieves'' Guild Inventory');
INSERT INTO locations (location_id, name, description, terrain, inventory_id) VALUES
  (1, 'The Tavern',
   'A warm common room with a crackling fireplace, wooden tables, sturdy chairs, and a long bar along the far wall.',
   'indoor', 1),
  (2, 'Town Square',
   'A cobbled square around an old stone well. The tavern, the store, the inn and the barracks all face onto it.',
   'outdoor', 5),
  (3, 'The Store',
   'A cramped shop with shelves to the rafters, smelling of rope, lamp oil and leather. A heavy counter guards the good stock.',
   'indoor', 6),
  (4, 'The Inn',
   'A quiet, well-swept front hall with a reception desk, a row of key hooks and a staircase leading up to the guest room.',
   'indoor', 7),
  (5, 'Rented Room',
   'A small, tidy guest room with a narrow bed, a washstand, and a sturdy chest for a traveler''s belongings.',
   'indoor', 8),
  (6, 'Barracks',
   'A long stone hall with a sawdust floor, racks of practice weapons and a row of battered straw dummies.',
   'indoor', 11),
  (7, 'Thieves'' Guild',
   'A low, candlelit cellar behind an unmarked door. Dummies hung with little bells stand among crates of goods nobody asks about.',
   'indoor', 14);

INSERT INTO location_exits
  (exit_id, source_location_id, direction, destination_location_id, description) VALUES
  (1, 1, 'outside',    2, 'The tavern door opens onto the town square.'),
  (2, 2, 'west',       1, 'A creaking sign marks the tavern door.'),
  (3, 2, 'north',      3, 'A bell hangs over the store''s door.'),
  (4, 2, 'east',       4, 'Lamplight glows in the windows of the inn.'),
  (5, 3, 'outside',    2, 'The shop door leads back to the town square.'),
  (6, 4, 'outside',    2, 'The front door leads back to the town square.'),
  (7, 4, 'upstairs',   5, 'A staircase climbs to the guest room.'),
  (8, 5, 'downstairs', 4, 'The staircase leads back down to the front hall.'),
  (9, 2, 'south',      6, 'The clack of practice swords comes from the barracks.'),
  (10, 6, 'outside',   2, 'The barracks gate leads back to the town square.'),
  (11, 2, 'alley',     7, 'A narrow alley ends at an unmarked door with a peephole.'),
  (12, 7, 'outside',   2, 'The unmarked door opens onto an alley by the town square.');

-- 2. Character inventories (those of the locations were inserted in step 1)
INSERT INTO inventories (inventory_id, name) VALUES
  (2, 'Thorin'),
  (3, 'Knight'),
  (4, 'Barmaid'),
  (9, 'Shopkeeper'),
  (10, 'Innkeeper'),
  (12, 'Coach'),
  (13, 'Nobleman'),
  (15, 'Master Thief');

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
  (9, 'Potion',  'consumable', 'A small stoppered vial of liquid.', 0.5, 5, '{}'),
  -- Shop goods. Thorin starts with 10 GP: the first four are within his means.
  (10, 'Torch',             'supply',     'A pitch-soaked torch.',                   1.0,  1, '{}'),
  (11, 'Rope',              'supply',     'Fifty feet of stout hemp rope.',          5.0,  2, '{}'),
  (12, 'Trail Rations',     'consumable', 'Hard bread, dried meat and an apple.',    1.0,  2, '{"health":2}'),
  (13, 'Club',              'weapon',     'A knotted length of oak.',                3.0,  4, '{"damage":"d4+1"}'),
  (14, 'Elixir of Healing', 'consumable', 'A glowing red draught in cut crystal.',   0.5, 25, '{"health":20}'),
  (15, 'Battle Axe',        'weapon',     'A broad, wicked two-handed axe.',         7.0, 30, '{"hit":1,"damage":"d10+2"}'),
  (16, 'Chain Mail',        'armor',      'A shirt of close-linked steel rings.',   15.0, 40, '{"armor_class":"+5"}'),
  -- What the Innkeeper sells when renting out the room.
  (17, 'Room Key',          'key',        'A brass key to the guest room of the inn.', 0.1, 0, '{"unlocks":"Rented Room"}'),
  -- Marks its holder as a buyer of surplus goods.
  (18, 'Shop Ledger',       'tool',       'The shopkeeper''s record of goods bought.', 1.0, 0, '{"buys_at_percent":50}'),
  -- Marks its holder as a trainer; its merchant price is the fee per point.
  (19, 'Weapon Training',   'service',    'A lesson with a weapon the student owns.', 0.0, 0, '{"trains_skills":true}'),
  -- Mission objects.
  (20, 'Flyer',             'notice',     'A weathered flyer nailed to the post of the well.', 0.0, 0, '{}'),
  (21, 'Silver Crown',      'treasure',   'A slender silver crown set with tiny sapphires.', 1.0, 100, '{}'),
  (22, 'Healing Powder',    'consumable', 'A tiny packet of powder. Dusted on a wound, one''s own or another''s, it restores up to 3 HP.',
   0.1, 3, '{"health":3,"use_on_others":true}'),
  (23, 'Theft Training',    'service',    'A lesson in the art of taking things unnoticed.', 0.0, 0, '{"trains_skills":["theft"]}'),
  (24, 'Signet Ring',       'treasure',   'A heavy gold ring engraved with a noble crest.', 0.1, 40, '{}');

-- 4. Characters
INSERT INTO characters
  (character_id, name, character_type, description, personality,
   location_id, inventory_id, strength, dexterity, hp_current, hp_max,
   level, xp) VALUES
  (1, 'Thorin',  'player', 'A burly adventurer with a taste for tavern company.',
      'Boisterous, friendly',    1, 2, 10, 10, 40, 40, 1, 0),
  (2, 'Knight',  'npc',    'An armored knight brooding in the corner.',
      'Grumpy, guarded',         1, 3, 10, 10, 40, 40, 3, 100),
  (3, 'Barmaid', 'npc',    'A quick-witted barmaid who never spills a drop.',
      'Charming, sharp-tongued', 1, 4, 10, 10, 10, 10, 1, 10),
  (4, 'Shopkeeper', 'npc', 'A stout, balding man in a leather apron, never far from his counter.',
      'Shrewd, fussy, proud of his stock', 3, 9, 10, 10, 15, 15, 1, 10),
  (5, 'Innkeeper', 'npc',  'A tall, silver-haired woman with a ring of keys at her belt.',
      'Courteous, unflappable, discreet', 4, 10, 10, 10, 15, 15, 1, 10),
  (6, 'Coach', 'npc',      'A scarred, broad-shouldered veteran with a wooden practice sword under one arm.',
      'Gruff, demanding, fair', 6, 12, 10, 10, 30, 30, 1, 10),
  (7, 'Nobleman', 'npc',   'A pale young lord in a fine but travel-stained coat, lodging at the inn.',
      'Anxious, formal, easily offended', 4, 13, 10, 10, 10, 10, 1, 10),
  (8, 'Master Thief', 'npc', 'A lean, grey-bearded man in soft boots whose hands are never quite where you last saw them.',
      'Dry, patient, amused by clumsiness', 7, 15, 10, 18, 25, 25, 3, 50);

-- 5. Starting stacks. One object_instances row per stack, so instance ids
--    are deterministic: 1 Gold Pieces (Thorin), 2 Gold Pieces (Knight),
--    3 Dagger, 4 Sword, 5 Plate Armor, 6 Beer (bar stock),
--    7 Leather Armor (Thorin), 8 Potion (healing, Thorin),
--    9 Potion (poison, Thorin).
--    The Barmaid's beer instance (#6) carries the game-rule attribute
--    "generate_on_sale,non-transferable" in properties_override, and so does
--    everything the Shopkeeper (10-16) and Innkeeper (19) sell. Those are the
--    ONLY flagged copies: transfer_item generates fresh, unflagged instances for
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
  (9, 9, '{"health": -5}', 'Poison'),  -- Potion (Thorin)
  (10, 10, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Torch (shop stock)
  (11, 11, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Rope (shop stock)
  (12, 12, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Trail Rations (shop stock)
  (13, 13, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Club (shop stock)
  (14, 14, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Elixir (shop stock)
  (15, 15, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Battle Axe (shop stock)
  (16, 16, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Chain Mail (shop stock)
  (17, 4, NULL, NULL),  -- Gold Pieces (Shopkeeper)
  (19, 17, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Room Key (Innkeeper)
  (20, 4, NULL, NULL),  -- Gold Pieces (Innkeeper)
  (22, 20, '{"flags": "non-transferable", "missions": ["The Missing Crown"]}',
   'REWARD! My silver crown was stolen, I believe by a knight. Return it to me at the inn and be paid handsomely. - A Nobleman'),  -- Flyer (Town Square)
  (23, 21, NULL, NULL),  -- Silver Crown (Knight)
  (24, 22, '{"flags": "generate_on_sale,non-transferable"}', NULL),  -- Healing Powder (shop stock)
  (25, 24, NULL, NULL),  -- Signet Ring (Nobleman)
  (27, 4, NULL, NULL);  -- Gold Pieces (Master Thief)

INSERT INTO object_instances (instance_id, object_id, visibility, properties_override) VALUES
  (18, 18, 'hidden', '{"flags": "non-transferable"}'),  -- Shop Ledger (Shopkeeper)
  (21, 19, 'obvious', '{"flags": "non-transferable"}'),  -- Weapon Training (Coach)
  (26, 23, 'obvious', '{"flags": "non-transferable"}');  -- Theft Training (Master Thief)

INSERT INTO inventory_contents (inventory_id, instance_id, quantity) VALUES
  (2, 1, 10),   -- Thorin: 10 GP
  (2, 3, 1),    -- Thorin: 1 Dagger
  (2, 7, 1),    -- Thorin: 1 Leather Armor
  (2, 8, 1),    -- Thorin: 1 Potion
  (2, 9, 1),    -- Thorin: 1 Poison
  (3, 2, 100),  -- Knight: 100 GP
  (3, 4, 1),    -- Knight: 1 Sword
  (3, 5, 1),    -- Knight: 1 Plate Armor
  (4, 6, 1),    -- Barmaid: 1 beer master-copy (generate_on_sale; never consumed)
  (9, 10, 1),   -- Shopkeeper: master copies of his stock (generate_on_sale)
  (9, 11, 1),
  (9, 12, 1),
  (9, 13, 1),
  (9, 14, 1),
  (9, 15, 1),
  (9, 16, 1),
  (9, 17, 60),  -- Shopkeeper: 60 GP to buy surplus goods with
  (9, 18, 1),   -- Shopkeeper: Shop Ledger
  (10, 19, 1),  -- Innkeeper: Room Key master copy (generate_on_sale)
  (10, 20, 20), -- Innkeeper: 20 GP
  (12, 21, 1),  -- Coach: Weapon Training
  (5, 22, 1),   -- Town Square: Flyer
  (3, 23, 1),   -- Knight: Silver Crown
  (9, 24, 1),   -- Shopkeeper: Healing Powder master copy
  (13, 25, 1),  -- Nobleman: Signet Ring
  (15, 26, 1),  -- Master Thief: Theft Training
  (15, 27, 30); -- Master Thief: 30 GP

-- 6. Merchant prices: the Barmaid sells beer at 1 GP, the Shopkeeper his stock
--    at full value, and the Innkeeper rents the room (sells its key) for 3 GP.
--    The Coach charges 10 GP per point of weapon skill, the Master Thief 10 GP
--    per point of theft.
INSERT INTO merchant_prices (character_id, object_id, price) VALUES
  (3, 5, 1),
  (4, 10, 1),
  (4, 11, 2),
  (4, 12, 2),
  (4, 13, 4),
  (4, 14, 25),
  (4, 15, 30),
  (4, 16, 40),
  (5, 17, 3),
  (6, 19, 10),
  (4, 22, 3),
  (8, 23, 10);

-- 7. Missions
INSERT INTO missions
  (mission_id, title, description, giver_character_id,
   success_criteria, failure_criteria, rewards) VALUES
  (1, 'A Peace Offering',
   'The Barmaid is tired of the Knight''s brooding. Bring him a Glass of Beer, and do not start a brawl.', 3,
   '[{"type": "give_item", "object": "Glass of Beer", "to": "Knight"}]',
   '[{"type": "defeated", "character": "Knight"}]',
   '{"xp": 25, "gold": 5, "objects": ["Trail Rations"]}'),
  (2, 'Blade Work',
   'The Coach wants to see some dedication: train with the Dagger.', 6,
   '[{"type": "skill", "weapon": "Dagger", "level": 1}]',
   NULL,
   '{"xp": 20, "gold": 5}'),
  (3, 'The Missing Crown',
   'A Nobleman staying at the inn has lost his Silver Crown, stolen by a knight. Get it and bring it to him.', NULL,
   '[{"type": "give_item", "object": "Silver Crown", "to": "Nobleman"}]',
   '[{"type": "defeated", "character": "Nobleman"}]',
   '{"xp": 50, "gold": 30}'),
  (4, 'A Quiet Robbery',
   'The Knight has a grudge against the Shopkeeper. Take 20 gold from him, but leave him standing.', 2,
   '[{"type": "take_item", "object": "Gold Pieces", "from": "Shopkeeper", "quantity": 20}]',
   '[{"type": "defeated", "character": "Shopkeeper"}]',
   '{"xp": 40, "objects": ["Elixir of Healing"]}'),
  (5, 'Light Fingers',
   'The Master Thief wants proof of talent: steal the Signet Ring from the Nobleman at the inn and bring it back. No bloodshed.', 8,
   '[{"type": "give_item", "object": "Signet Ring", "to": "Master Thief"}]',
   '[{"type": "defeated", "character": "Nobleman"}]',
   '{"xp": 50, "gold": 30}');

-- 8. Townspeople who are replaced when defeated: their names, whether the
--    successor lost a mother or a father, and a snapshot of everything above to
--    return to. Keep this step last. When changing it or their possessions,
--    update the copy for existing games in live_migrations.sql too.
UPDATE characters SET personal_name = 'Shelia',   starting_state = '{"parent":"mother"}' WHERE character_id = 3;
UPDATE characters SET personal_name = 'Bertram',  starting_state = '{"parent":"father"}' WHERE character_id = 4;
UPDATE characters SET personal_name = 'Rosalind', starting_state = '{"parent":"mother"}' WHERE character_id = 5;
UPDATE characters SET personal_name = 'Gareth',   starting_state = '{"parent":"father"}' WHERE character_id = 6;
UPDATE characters SET personal_name = 'Silas',    starting_state = '{"parent":"father"}' WHERE character_id = 8;

UPDATE characters c SET starting_state = JSON_OBJECT(
  'parent', JSON_VALUE(c.starting_state, '$.parent'),
  'level', c.level, 'xp', c.xp, 'skills', JSON_COMPACT(c.skills),
  'mood', c.mood, 'mood_intensity', c.mood_intensity,
  'items', JSON_COMPACT((
    SELECT JSON_ARRAYAGG(JSON_OBJECT(
      'object', o.name, 'quantity', ic.quantity,
      'custom_name', oi.custom_name, 'condition_value', oi.condition_value,
      'visibility', oi.visibility, 'notes', oi.notes,
      'properties_override', JSON_COMPACT(oi.properties_override))
      ORDER BY oi.instance_id)
    FROM inventory_contents ic JOIN object_instances oi ON oi.instance_id = ic.instance_id
    JOIN objects o ON o.object_id = oi.object_id
    WHERE ic.inventory_id = c.inventory_id)))
WHERE c.starting_state IS NOT NULL;

COMMIT;