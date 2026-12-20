"""Ollama-compatible function-calling tool definitions.

Exactly five LLM-facing tools. Definitions are kept separate from the
implementation in game_tools.py.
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
                "consumption) from the object's category and properties. Unsupported "
                "uses return a clear explanation."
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
                "free transfer). Paid sales must match the seller's merchant price; "
                "buyer funds are validated and payment moves to the seller. Runs in "
                "one database transaction."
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
                        "description": "Optional sale price in gold pieces. Must match the seller's merchant price.",
                        "minimum": 0,
                    },
                },
                "required": ["object", "source", "destination"],
            },
        },
    },
]


def get_tool_definitions() -> list:
    """Return a copy of the five tool definitions for the Ollama chat API."""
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
    }
    return functions.get(name)