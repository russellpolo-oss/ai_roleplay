"""Ollama-compatible function-calling tool definitions.

Six LLM-facing tools. Definitions are kept separate from the implementation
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
                "their recent notes, and obvious carried objects. Hidden and "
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
                "consumption) from the object's category and properties. Attacking "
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
                "inventories (gift, loot, sale, or "
                "free transfer). Omit price for free transfers and looting (no price "
                "check). When price is given it must match the seller's merchant "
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
                        "description": "Name of the current owner (character).",
                    },
                    "destination": {
                        "type": "string",
                        "description": "Name of the recipient (character).",
                    },
                    "price": {
                        "type": "integer",
                        "description": "Optional sale price in gold pieces PER UNIT. Omit for free transfers/looting; when given, must match the seller's merchant price.",
                        "minimum": 0,
                    },
                    "quantity": {
                        "type": "integer",
                        "description": "How many units to transfer, including gold pieces. Defaults to 1.",
                        "minimum": 1,
                        "default": 1,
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
]


def get_tool_definitions() -> list:
    """Return a copy of the six tool definitions for the Ollama chat API."""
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
    }
    return functions.get(name)