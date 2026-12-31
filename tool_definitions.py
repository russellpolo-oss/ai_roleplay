"""Ollama-compatible function-calling tool definitions.

Ten LLM-facing tools. Definitions are kept separate from the implementation
in game_tools.py / mechanics.py.
"""

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "get_location",
            "description": (
                "Get the current location of the active player (Thorin): name, "
                "description, obvious objects in the room, characters present "
                "with descriptions, personalities, moods and mood intensity, "
                "their recent notes, obvious carried objects with shop prices, "
                "what a merchant would pay the player, and exits. Hidden and "
                "inspect-only entities are never revealed."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_entity",
            "description": (
                "Inspect a named entity (object or character) in or around the "
                "current location. Returns description, condition, properties, "
                "and notes for objects; description, personality, mood, intensity, "
                "notes, and visible equipment for characters. Multiple materially "
                "different matches produce an ambiguity result."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "entity": {
                        "type": "string",
                        "description": "Natural-language name of the object or character to inspect.",
                    },
                },
                "required": ["entity"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "interact",
            "description": (
                "Socially interact with an NPC present in the current location. "
                "Records the action in the NPC's notes and updates the NPC's mood "
                "and mood intensity (1-10). Only modifies subjective social state."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "npc_identifier": {
                        "type": "string",
                        "description": "Name of the NPC to interact with (max 100 chars).",
                        "maxLength": 100,
                    },
                    "action": {
                        "type": "string",
                        "description": (
                            "Short description of the social action taken with the NPC. "
                            "MUST be at most 150 characters total. Keep it to one brief "
                            "clause, e.g. 'flirt lightly and buy a drink'."
                        ),
                        "maxLength": 150,
                    },
                    "new_mood": {
                        "type": "string",
                        "description": "The NPC's new mood after this interaction (max 150 chars).",
                        "maxLength": 150,
                    },
                    "new_mood_intensity": {
                        "type": "integer",
                        "description": "Intensity of the new mood, from 1 to 10.",
                        "minimum": 1,
                        "maximum": 10,
                    },
                },
                "required": ["npc_identifier", "action", "new_mood", "new_mood_intensity"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "use_object",
            "description": (
                "Use an object owned by a character, on a target ('self' allowed). "
                "Python calculates all mechanical effects (damage, healing, "
                "consumption) from the object's category and properties. Most "
                "consumables work only on 'self'; Healing Powder also works on "
                "another character. Attacking "
                "another character with a weapon (or with 'fists' for an unarmed "
                "attack — no item needed) opens turn-based combat. Blocked while a "
                "fight is active: use the combat tool for every move then. Attacks roll to hit against the target's armor "
                "class and may miss (see 'hit' in the result). Unsupported uses return a clear explanation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "character": {
                        "type": "string",
                        "description": "Name of the character using the object.",
                    },
                    "object": {
                        "type": "string",
                        "description": "Name of the object being used, exactly as listed (e.g. 'Dagger' or 'Potion #8').",
                    },
                    "target": {
                        "type": "string",
                        "description": "Name of the target character, or 'self'.",
                    },
                },
                "required": ["character", "object", "target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "transfer_item",
            "description": (
                "Move ONE unit of an object (or `quantity` units) between "
                "inventories (gift, loot, sale, theft, or dropping "
                "and picking up items in the room). Omit price for "
                "all but sales. Only a DEFEATED character can be looted: taking "
                "anything from a living NPC without paying requires gift=true if the NPC "
                "willingly gives it, or else steal=true, where "
                "the dice decide whether it is stolen, fails or is discovered, which "
                "starts combat. When price is given it must match the seller's merchant "
                "price; buyer funds are validated and payment moves to the seller. Shop "
                "stock such as the Barmaid's beer cannot be taken for free, only "
                "purchased. A "
                "character can only carry ONE piece of armor: existing armor must be "
                "transferred away first. Runs in one database transaction."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "object": {
                        "type": "string",
                        "description": "Name of the object to transfer, exactly as listed (e.g. 'Dagger' or 'Potion #8').",
                    },
                    "source": {
                        "type": "string",
                        "description": "Name of the current owner: a character, or the current location (or 'here') to pick up an item lying there.",
                    },
                    "destination": {
                        "type": "string",
                        "description": "Name of the recipient: a character, or the current location (or 'here') to drop the item there.",
                    },
                    "price": {
                        "type": "integer",
                        "description": "Optional sale price in gold pieces PER UNIT. Omit for free transfers/looting; when given, must match the seller's price, or the offer of a merchant buying the player's goods.",
                        "minimum": 0,
                    },
                    "quantity": {
                        "type": "integer",
                        "description": "How many units to transfer, including gold pieces. Defaults to 1.",
                        "minimum": 1,
                        "default": 1,
                    },
                    "steal": {
                        "type": "boolean",
                        "description": "True when the destination character secretly tries to steal from the living source character. The outcome is in 'theft': 'stolen', 'failed' or 'discovered'.",
                        "default": False,
                    },
                    "gift": {
                        "type": "boolean",
                        "description": "True when a living NPC, by their own choice, gives the item away or puts it down. Never because the player demands, takes or claims it.",
                        "default": False,
                    },
                },
                "required": ["object", "source", "destination"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "combat",
            "description": (
                "Resolve ONE character's move in the current location's fight. "
                "Call this once per character move, in turn order. The first "
                "attack (via use_object or here) opens the fight and the "
                "DEFENDER acts first. Valid player moves during combat: attack "
                "(with a weapon, fists, or any inventory object as an improvised "
                "weapon), defend (halves the next blow), flee, surrender. Looking "
                "around is a free action that does NOT end the turn; other "
                "non-combat actions should be refused in-fiction ('you don't have "
                "time for that, you are fighting!'). The fight ends when a "
                "combatant flees, surrenders, or is knocked out; a battle summary "
                "is saved to both combatants' notes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "character": {
                        "type": "string",
                        "description": "Character making the move. OMIT to act as whoever's turn it is.",
                    },
                    "action": {
                        "type": "string",
                        "description": "One of: 'attack', 'defend', 'flee', 'surrender'.",
                        "enum": ["attack", "defend", "flee", "surrender"],
                    },
                    "weapon": {
                        "type": "string",
                        "description": "For action='attack': the object used (e.g. 'Dagger', 'fists', or anything else the attacker is carrying).",
                    },
                    "target": {
                        "type": "string",
                        "description": "For action='attack': the character attacked. Defaults to the actor's opponent in the fight.",
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_character",
            "description": (
                "Move a character through one exit of their current location to "
                "the adjoining location. Refused if there is no such exit, the "
                "way is locked and the character lacks the key, or the character "
                "is in combat or defeated. Merchants never leave their post. "
                "When the player moves, the result contains the new scene."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "character": {
                        "type": "string",
                        "description": "Name of the character who moves.",
                    },
                    "destination": {
                        "type": "string",
                        "description": "Name of the adjoining location or direction of the exit, as listed by get_location.",
                    },
                },
                "required": ["character", "destination"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_skills",
            "description": (
                "Change a character's skill (0 to 10) with a weapon, or in "
                "'theft'. The skill is added to their hit or theft rolls. Raising "
                "it is training: a trainer must be present (the Coach for weapons, "
                "the Master Thief for theft), the character must have the "
                "weapon, and this tool also pays the trainer's fee per point, "
                "so do not transfer gold for it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "character": {
                        "type": "string",
                        "description": "Name of the character whose skill changes.",
                    },
                    "object": {
                        "type": "string",
                        "description": "The weapon, e.g. 'Dagger' or 'fists', or 'theft'.",
                    },
                    "change": {
                        "type": "integer",
                        "description": "Points to add (1 for one training) or, if negative, to remove.",
                    },
                },
                "required": ["character", "object", "change"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_xp",
            "description": (
                "Add experience points to a character. XP for defeating an NPC "
                "is awarded automatically (see 'xp_gained' in attack results): "
                "never call this for a defeat, only for other achievements."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "character": {
                        "type": "string",
                        "description": "Name of the character who earns the XP.",
                    },
                    "change": {
                        "type": "integer",
                        "description": "XP to add to the current total.",
                    },
                },
                "required": ["character", "change"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mission",
            "description": (
                "The player's missions. 'learn': an NPC who offers a mission "
                "tells the player, or the player reads it on a flyer. "
                "'accept': the player agrees to a known mission. 'review': "
                "requirements, progress and reward (omit name for all known "
                "missions). 'abandon': give up an active mission. Success, "
                "failure and rewards are decided automatically and reported by "
                "the other tools as 'mission_updates'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": "One of: 'learn', 'accept', 'review', 'abandon'.",
                        "enum": ["learn", "accept", "review", "abandon"],
                    },
                    "name": {
                        "type": "string",
                        "description": "Title of the mission, exactly as listed. Optional for 'review'.",
                    },
                },
                "required": ["action"],
            },
        },
    },
]


def get_tool_definitions() -> list:
    """Return a copy of the ten tool definitions for the Ollama chat API."""
    return [dict(t) for t in TOOL_DEFINITIONS]


# Map tool names to implementations (for local dispatch).
def get_tool_function(name):
    import game_tools

    functions = {
        "get_location": game_tools.get_location,
        "inspect_entity": game_tools.inspect_entity,
        "interact": game_tools.interact,
        "use_object": game_tools.use_object,
        "transfer_item": game_tools.transfer_item,
        "combat": game_tools.combat,
        "move_character": game_tools.move_character,
        "update_skills": game_tools.update_skills,
        "update_xp": game_tools.update_xp,
        "mission": game_tools.mission,
    }
    return functions.get(name)