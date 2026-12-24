-- Captured from live rpg_game

-- live DDL for `character_notes`
CREATE TABLE `character_notes` (
  `note_id` bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `character_id` bigint(20) unsigned NOT NULL,
  `created_at` timestamp NOT NULL DEFAULT current_timestamp(),
  `source` varchar(50) DEFAULT 'interact',
  `note` text NOT NULL,
  PRIMARY KEY (`note_id`),
  KEY `idx_character_notes` (`character_id`,`created_at`),
  CONSTRAINT `fk_note_character` FOREIGN KEY (`character_id`) REFERENCES `characters` (`character_id`) ON DELETE CASCADE
) ENGINE=InnoDB AUTO_INCREMENT=28 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `characters`
CREATE TABLE `characters` (
  `character_id` bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `name` varchar(150) NOT NULL,
  `character_type` enum('player','npc','monster') NOT NULL DEFAULT 'npc',
  `description` text DEFAULT NULL,
  `personality` text DEFAULT NULL,
  `location_id` bigint(20) unsigned NOT NULL,
  `inventory_id` bigint(20) unsigned NOT NULL,
  `strength` int(11) NOT NULL DEFAULT 10,
  `dexterity` int(11) NOT NULL DEFAULT 10,
  `constitution` int(11) NOT NULL DEFAULT 10,
  `intelligence` int(11) NOT NULL DEFAULT 10,
  `wisdom` int(11) NOT NULL DEFAULT 10,
  `charisma` int(11) NOT NULL DEFAULT 10,
  `hp_current` int(11) NOT NULL DEFAULT 10,
  `hp_max` int(11) NOT NULL DEFAULT 10,
  `status` varchar(50) NOT NULL DEFAULT 'active',
  `mood` varchar(150) DEFAULT NULL,
  `mood_intensity` tinyint(3) unsigned NOT NULL DEFAULT 1,
  `level` int(11) NOT NULL DEFAULT 1,
  `xp` int(11) NOT NULL DEFAULT 0,
  `skills` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(`skills`)),
  PRIMARY KEY (`character_id`),
  UNIQUE KEY `inventory_id` (`inventory_id`),
  KEY `fk_character_location` (`location_id`),
  CONSTRAINT `fk_character_inventory` FOREIGN KEY (`inventory_id`) REFERENCES `inventories` (`inventory_id`),
  CONSTRAINT `fk_character_location` FOREIGN KEY (`location_id`) REFERENCES `locations` (`location_id`),
  CONSTRAINT `chk_mood_intensity` CHECK (`mood_intensity` between 1 and 10),
  CONSTRAINT `chk_character_hp` CHECK (`hp_current` >= 0 and `hp_max` >= 0 and `hp_current` <= `hp_max`)
) ENGINE=InnoDB AUTO_INCREMENT=4 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `inventories`
CREATE TABLE `inventories` (
  `inventory_id` bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `name` varchar(100) NOT NULL,
  PRIMARY KEY (`inventory_id`)
) ENGINE=InnoDB AUTO_INCREMENT=5 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `inventory_contents`
CREATE TABLE `inventory_contents` (
  `inventory_id` bigint(20) unsigned NOT NULL,
  `instance_id` bigint(20) unsigned NOT NULL,
  `quantity` int(10) unsigned NOT NULL DEFAULT 1,
  PRIMARY KEY (`inventory_id`,`instance_id`),
  UNIQUE KEY `uq_instance_location` (`instance_id`),
  CONSTRAINT `fk_content_instance` FOREIGN KEY (`instance_id`) REFERENCES `object_instances` (`instance_id`),
  CONSTRAINT `fk_content_inventory` FOREIGN KEY (`inventory_id`) REFERENCES `inventories` (`inventory_id`),
  CONSTRAINT `chk_quantity` CHECK (`quantity` > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `location_exits`
CREATE TABLE `location_exits` (
  `exit_id` bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `source_location_id` bigint(20) unsigned NOT NULL,
  `direction` varchar(50) NOT NULL,
  `destination_location_id` bigint(20) unsigned NOT NULL,
  `description` text DEFAULT NULL,
  PRIMARY KEY (`exit_id`),
  UNIQUE KEY `uq_location_direction` (`source_location_id`,`direction`),
  KEY `fk_exit_destination` (`destination_location_id`),
  CONSTRAINT `fk_exit_destination` FOREIGN KEY (`destination_location_id`) REFERENCES `locations` (`location_id`),
  CONSTRAINT `fk_exit_source` FOREIGN KEY (`source_location_id`) REFERENCES `locations` (`location_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `locations`
CREATE TABLE `locations` (
  `location_id` bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `name` varchar(150) NOT NULL,
  `description` text DEFAULT NULL,
  `terrain` varchar(100) DEFAULT NULL,
  `inventory_id` bigint(20) unsigned NOT NULL,
  PRIMARY KEY (`location_id`),
  UNIQUE KEY `inventory_id` (`inventory_id`),
  CONSTRAINT `fk_location_inventory` FOREIGN KEY (`inventory_id`) REFERENCES `inventories` (`inventory_id`)
) ENGINE=InnoDB AUTO_INCREMENT=2 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `merchant_prices`
CREATE TABLE `merchant_prices` (
  `character_id` bigint(20) unsigned NOT NULL,
  `object_id` bigint(20) unsigned NOT NULL,
  `price` int(10) unsigned NOT NULL,
  PRIMARY KEY (`character_id`,`object_id`),
  KEY `object_id` (`object_id`),
  CONSTRAINT `merchant_prices_ibfk_1` FOREIGN KEY (`character_id`) REFERENCES `characters` (`character_id`),
  CONSTRAINT `merchant_prices_ibfk_2` FOREIGN KEY (`object_id`) REFERENCES `objects` (`object_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `object_instances`
CREATE TABLE `object_instances` (
  `instance_id` bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `object_id` bigint(20) unsigned NOT NULL,
  `custom_name` varchar(150) DEFAULT NULL,
  `condition_value` int(11) DEFAULT 100,
  `visibility` enum('obvious','inspect','hidden') NOT NULL DEFAULT 'obvious',
  `properties_override` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(`properties_override`)),
  `notes` text DEFAULT NULL,
  `contents_inventory_id` bigint(20) unsigned DEFAULT NULL,
  PRIMARY KEY (`instance_id`),
  UNIQUE KEY `contents_inventory_id` (`contents_inventory_id`),
  KEY `fk_instance_object` (`object_id`),
  CONSTRAINT `fk_instance_contents` FOREIGN KEY (`contents_inventory_id`) REFERENCES `inventories` (`inventory_id`),
  CONSTRAINT `fk_instance_object` FOREIGN KEY (`object_id`) REFERENCES `objects` (`object_id`)
) ENGINE=InnoDB AUTO_INCREMENT=24 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `objects`
CREATE TABLE `objects` (
  `object_id` bigint(20) unsigned NOT NULL AUTO_INCREMENT,
  `name` varchar(150) NOT NULL,
  `category` varchar(50) NOT NULL,
  `description` text DEFAULT NULL,
  `weight` decimal(8,2) DEFAULT 0.00,
  `value` int(11) DEFAULT 0,
  `properties` longtext CHARACTER SET utf8mb4 COLLATE utf8mb4_bin DEFAULT NULL CHECK (json_valid(`properties`)),
  PRIMARY KEY (`object_id`)
) ENGINE=InnoDB AUTO_INCREMENT=6 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- live DDL for `missions`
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

-- live DDL for `character_missions`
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
