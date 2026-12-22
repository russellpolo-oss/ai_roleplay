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
                "attack — no item needed) opens turn-based combat; use the combat "
                "tool afterwards. Unsupported uses return a clear explanation."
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
                        "description": "Name of the object being used.",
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
                "Move a physical object between inventories (gift, loot, sale, or "
                "free transfer). Omit price for free transfers and looting (no price "
                "check). When price is given it must match the seller's merchant "
                "price; buyer funds are validated and payment moves to the seller. A "
                "character can only carry ONE piece of armor: existing armor must be "
                "transferred away first. Runs in one database transaction."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "object": {
                        "type": "string",
                        "description": "Name of the object to transfer.",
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
                        "description": "Optional sale price in gold pieces. Omit for free transfers/looting; when given, must match the seller's merchant price.",
                        "minimum": 0,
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
                "Track turn-based combat in the current location. A weapon attack "
                "(or an unarmed 'fists' attack) via use_object opens combat and the "
                "defender acts first. Call with action='next_turn' to resolve the "
                "character whose turn it is (they attack; damage is computed by the "
                "system) and receive whose turn it is now. Call with "
                "action='surrender'/'flee' plus a character name to end the fight, "
                "or action='end' for a draw. Combat also ends automatically when a "
                "combatant is knocked out. A battle summary is saved to the "
                "combatants' notes when it ends."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": "One of: 'next_turn' (resolve the current character's turn), 'surrender', 'flee', 'end'.",
                        "enum": ["next_turn", "surrender", "flee", "end"],
                    },
                    "character": {
                        "type": "string",
                        "description": "Character name. Required for action='surrender' or 'flee'; ignored otherwise.",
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