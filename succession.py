"""Succession: a defeated townsperson is replaced by their child.

Townspeople who hold a post (the Barmaid, Shopkeeper, Innkeeper, Coach and
Master Thief) have a personal name and a `starting_state`, a JSON snapshot taken by
test_seed_data.sql. When the player enters a location where one of them lies
defeated, the next generation takes over: everything returns to the starting
state except the generation ("Shelia" becomes "Shelia the 2nd") and one note,
the memory of replacing their mother or father.

This happens inside move_character's transaction. The LLM is only told the
outcome. Characters without a starting_state (Knight, Nobleman) stay defeated.
"""

import json

import entities


def replace_defeated(conn, location_id):
    """Replace every defeated townsperson in a location. Returns one message
    per newcomer."""
    rows = entities._fetch(
        conn,
        "SELECT character_id, starting_state FROM characters "
        "WHERE location_id = %s AND hp_current <= 0 AND starting_state IS NOT NULL "
        "FOR UPDATE", (location_id,))
    states = {character_id: json.loads(state) for character_id, state in rows}
    return [
        _replace(conn, char, states[char["character_id"]])
        for char in entities.characters_in_location(location_id, conn=conn)
        if char["character_id"] in states
    ]


def _replace(conn, char, start):
    generation = char["generation"] + 1
    newcomer = entities.personal_name(char["base_name"], generation)
    parent = f"{start['parent']}, {char['personal_name']}"
    character_id, inventory_id = char["character_id"], char["inventory_id"]

    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE characters SET generation = %s, hp_current = hp_max, status = 'active', "
            "mood = %s, mood_intensity = %s, level = %s, xp = %s, skills = %s "
            "WHERE character_id = %s",
            (generation, start["mood"], start["mood_intensity"], start["level"], start["xp"],
             json.dumps(start["skills"]) if start["skills"] else None, character_id))

        # The old notes were the parent's memories.
        cursor.execute("DELETE FROM character_notes WHERE character_id = %s", (character_id,))
        cursor.execute(
            "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
            (character_id, entities.LINEAGE_SOURCE,
             f"I am {newcomer}. I had to take over as {char['name']} from my {parent}, "
             "who was struck down here."))

        # Whatever the parent still held goes; the starting possessions return.
        cursor.execute(
            "DELETE oi, ic FROM inventory_contents ic "
            "JOIN object_instances oi ON oi.instance_id = ic.instance_id "
            "WHERE ic.inventory_id = %s", (inventory_id,))
        for item in start["items"]:
            override = item["properties_override"]
            cursor.execute(
                "INSERT INTO object_instances (object_id, custom_name, condition_value, "
                "visibility, properties_override, notes) "
                "SELECT object_id, %s, %s, %s, %s, %s FROM objects WHERE name = %s",
                (item["custom_name"], item["condition_value"], item["visibility"],
                 json.dumps(override) if override else None, item["notes"], item["object"]))
            cursor.execute(
                "INSERT INTO inventory_contents (inventory_id, instance_id, quantity) "
                "VALUES (%s, %s, %s)", (inventory_id, cursor.lastrowid, item["quantity"]))
    finally:
        cursor.close()
    return f"{newcomer} has taken over as {char['name']} from their {parent}."
