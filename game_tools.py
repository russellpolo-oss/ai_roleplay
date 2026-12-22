"""The six LLM-facing game tools.

These are the only functions the LLM may call (via tool_definitions.py).
Each returns a structured dict: {'success': bool, ...data or 'error': str}.
Raw SQL errors never escape; everything is translated to friendly messages.
"""

import database
import entities
from mechanics import use_object_on_target
import mechanics


def get_location():
    """Tool 1: Describe the active player's current location.

    Returns location name/description, obvious objects in the room, characters
    present with descriptions, personalities, moods and intensity, relevant
    character notes, and obvious carried objects. Hidden and inspect-only
    entities are never revealed.
    """
    resolved = entities.resolve_location()
    if not resolved["success"]:
        return resolved
    location = resolved["location"]

    room_objects = [
        obj for obj in entities.objects_in_inventory(location["inventory_id"])
        if obj["visibility"] == "obvious"
    ]

    characters = entities.characters_in_location(location["location_id"])
    character_views = []
    for char in characters:
        carried = [
            obj for obj in entities.objects_in_inventory(char["inventory_id"])
            if obj["visibility"] == "obvious"
        ]
        character_views.append({
            "name": char["name"],
            "character_type": char["character_type"],
            "description": char["description"],
            "personality": char["personality"],
            "mood": char["mood"],
            "mood_intensity": char["mood_intensity"],
            "hp_current": char["hp_current"],
            "hp_max": char["hp_max"],
            "status": char["status"],
            "carried_objects": [
                {
                    "name": obj.get("custom_name") or obj["name"],
                    "category": obj["category"],
                    "quantity": obj["quantity"],
                }
                for obj in carried
            ],
            "recent_notes": entities.character_notes(char["character_id"], limit=5),
        })

    exits = entities.database.fetch_all(
        "SELECT le.direction, l.name FROM location_exits le "
        "JOIN locations l ON le.destination_location_id = l.location_id "
        "WHERE le.source_location_id = %s",
        (location["location_id"],),
    )

    return {
        "success": True,
        "location": {
            "name": location["name"],
            "description": location["description"],
            "terrain": location["terrain"],
        },
        "objects_in_room": [
            {
                "name": obj.get("custom_name") or obj["name"],
                "category": obj["category"],
                "description": obj["description"],
                "visibility": obj["visibility"],
            }
            for obj in room_objects
        ],
        "characters": character_views,
        "exits": [{"direction": r[0], "destination": r[1]} for r in exits],
    }


def inspect_entity(entity):
    """Tool 2: Inspect a named entity (object or character).

    Resolves the name against the current location's characters, room inventory,
    and character inventories. Returns ambiguity results when multiple
    materially different entities match.
    """
    check = entities.validate_identifier(entity, "entity")
    if not check["success"]:
        return check

    loc = entities.resolve_location()
    if not loc["success"]:
        return loc
    location_id = loc["location"]["location_id"]

    resolved = entities.resolve_entity_at_location(entity, location_id)
    if not resolved["success"]:
        return resolved

    results = []
    for candidate in resolved["matches"]:
        if candidate["kind"] == "character":
            char = candidate["entity"]
            carried = entities.objects_in_inventory(char["inventory_id"])
            results.append({
                "kind": "character",
                "name": char["name"],
                "character_type": char["character_type"],
                "description": char["description"],
                "personality": char["personality"],
                "mood": char["mood"],
                "mood_intensity": char["mood_intensity"],
                "hp_current": char["hp_current"],
                "hp_max": char["hp_max"],
                "status": char["status"],
                "visible_equipment": [
                    {
                        "name": obj.get("custom_name") or obj["name"],
                        "category": obj["category"],
                        "quantity": obj["quantity"],
                        "visibility": obj["visibility"],
                    }
                    for obj in carried
                    if obj["visibility"] in ("obvious", "inspect")
                ],
                "recent_notes": entities.character_notes(char["character_id"], limit=5),
            })
        else:
            obj = candidate["entity"]
            results.append({
                "kind": "object",
                "name": obj.get("custom_name") or obj["name"],
                "category": obj["category"],
                "description": obj["description"],
                "condition_value": obj["condition_value"],
                "visibility": obj["visibility"],
                "quantity": obj["quantity"],
                "properties": obj["properties"],
                "notes": obj["notes"],
            })

    if len(results) == 1:
        return {"success": True, "entity": results[0]}
    return {"success": True, "entities": results}


def interact(npc_identifier, action, new_mood, new_mood_intensity):
    """Tool 3: Roleplay social interaction with an NPC.

    Appends the action to character_notes (MariaDB timestamp) and updates the
    NPC's mood and intensity (1-10). Only touches subjective social state —
    never HP, attributes, inventory, location, personality, or objects.
    """
    for check in (
        entities.validate_identifier(npc_identifier, "npc_identifier"),
        entities.validate_identifier(action, "action"),
    ):
        if not check["success"]:
            return check
    mood_check = entities.validate_mood_intensity(new_mood_intensity)
    if not mood_check["success"]:
        return mood_check
    if not isinstance(new_mood, str) or not new_mood.strip():
        return {"success": False, "error": "new_mood must be a non-empty string."}
    if len(new_mood.strip()) > 150:
        return {"success": False, "error": "new_mood is too long (max 150 chars)."}

    loc = entities.resolve_location()
    if not loc["success"]:
        return loc

    resolved = entities.resolve_character(npc_identifier)
    if not resolved["success"]:
        return resolved
    npc = resolved["character"]

    if npc["location_id"] != loc["location"]["location_id"]:
        return {
            "success": False,
            "error": f"{npc['name']} is not in the current location.",
        }

    def _update(conn):
        cursor = conn.cursor()
        try:
            # Consume the locking read immediately (connector raises
            # "Unread result found" if a SELECT result is left buffered).
            database.execute_and_fetch_all(
                cursor,
                "SELECT character_id FROM characters WHERE character_id = %s FOR UPDATE",
                (npc["character_id"],),
            )
            cursor.execute(
                "UPDATE characters SET mood = %s, mood_intensity = %s "
                "WHERE character_id = %s",
                (new_mood.strip(), new_mood_intensity, npc["character_id"]),
            )
            cursor.execute(
                "INSERT INTO character_notes (character_id, source, note) "
                "VALUES (%s, %s, %s)",
                (npc["character_id"], "interact", action.strip()),
            )
        finally:
            cursor.close()
        return {
            "success": True,
            "npc": npc["name"],
            "mood": new_mood.strip(),
            "mood_intensity": new_mood_intensity,
            "message": f"{npc['name']} is now {new_mood.strip()} (intensity {new_mood_intensity}).",
        }

    try:
        return entities.database.transaction(_update)
    except entities.database.DatabaseError as exc:
        return {"success": False, "error": str(exc)}


def use_object(character, object, target):
    """Tool 4: Use an object a character owns, on a target.

    Python (not the LLM) determines the mechanical effect from the object's
    category and properties. Returns a clear explanation for unsupported uses.
    """
    return use_object_on_target(character, object, target)


def transfer_item(object, source, destination, price=None):
    """Tool 5: Move a physical object between inventories.

    Supports free transfers, gifts, looting, and paid sales. Paid sales must
    match the seller's merchant_prices entry; the buyer's funds are validated;
    payment moves to the seller. The whole operation runs in one transaction
    with row locks; any failure rolls everything back.
    """
    for check in (
        entities.validate_identifier(object, "object"),
        entities.validate_identifier(source, "source"),
        entities.validate_identifier(destination, "destination"),
    ):
        if not check["success"]:
            return check
    if price is not None and (not isinstance(price, int) or isinstance(price, bool) or price < 0):
        return {"success": False, "error": "price must be a non-negative integer or None."}

    try:
        return entities.database.transaction(
            lambda conn: _transfer_in_txn(conn, object, source, destination, price))
    except entities.database.DatabaseError as exc:
        return {"success": False, "error": str(exc)}


def _transfer_in_txn(conn, object_name, source_name, destination_name, price):
    obj_resolved = entities.resolve_object_definition(object_name)
    if not obj_resolved["success"]:
        return obj_resolved
    obj = obj_resolved["object"]

    src_resolved = entities.resolve_character(source_name)
    if not src_resolved["success"]:
        return src_resolved
    source = src_resolved["character"]

    dst_resolved = entities.resolve_character(destination_name)
    if not dst_resolved["success"]:
        return dst_resolved
    destination = dst_resolved["character"]

    if source["character_id"] == destination["character_id"]:
        return {"success": False, "error": "Source and destination are the same character."}

    buyer_currency_id = entities.resolve_currency_instance_id(None)

    cursor = conn.cursor()
    try:
        # Lock both inventory rows to serialize concurrent transfers.
        database.execute_and_fetch_all(
            cursor,
            "SELECT inventory_id FROM inventories WHERE inventory_id IN (%s, %s) FOR UPDATE",
            (source["inventory_id"], destination["inventory_id"]),
        )

        # generate_on_sale is an INSTANCE property on the seller's copy of the
        # item (object_instances.properties_override). A flagged copy is never
        # moved: each purchase generates a fresh, unflagged instance for the
        # buyer, so gifting the purchased item later is an ordinary move.
        generates_on_sale = entities.instance_has_flag(
            conn, source["inventory_id"], obj["object_id"], "generate_on_sale")

        source_qty = entities.get_quantity(source["inventory_id"], obj["object_id"], conn=conn)
        if source_qty < 1 and not generates_on_sale:
            return {"success": False, "error": f"{source['name']} does not have '{object_name}'."}

        # generate_on_sale copies (the Barmaid's flagged beer instance) are
        # NEVER moved. A transfer with an explicit price is a purchase: the
        # seller must have a merchant price and the buyer must be able to
        # afford it. A transfer WITHOUT a price is a free hand-off (looting a
        # corpse, gifting) and needs no merchant check at all.
        generates_on_sale = entities.instance_has_flag(
            conn, source["inventory_id"], obj["object_id"], "generate_on_sale")

        source_qty = entities.get_quantity(source["inventory_id"], obj["object_id"], conn=conn)
        if source_qty < 1 and not generates_on_sale:
            return {"success": False, "error": f"{source['name']} does not have '{object_name}'."}

        if generates_on_sale and price is not None:
            expected = entities.merchant_price(source["character_id"], obj["object_id"], conn=conn)
            if expected is None:
                return {
                    "success": False,
                    "error": f"{source['name']} does not sell '{object_name}'; a price cannot be charged.",
                }
            if price != expected:
                return {
                    "success": False,
                    "error": (
                        f"Price mismatch: {source['name']} sells '{object_name}' for "
                        f"{expected} GP, not {price} GP."
                    ),
                }
            buyer_qty = entities.get_quantity(
                destination["inventory_id"], buyer_currency_id, conn=conn)
            if buyer_qty < price:
                return {
                    "success": False,
                    "error": (
                        f"{destination['name']} cannot afford '{object_name}': "
                        f"has {buyer_qty} GP, price is {price} GP."
                    ),
                }
            generated = _generate_generated_item(
                cursor, source["inventory_id"], destination["inventory_id"], obj["object_id"])
            return {
                "success": True,
                "object": obj["name"],
                "from": source["name"],
                "to": destination["name"],
                "quantity_moved": generated,
                "payment_gp": price,
                "generated": True,
                "message": (
                    f"{destination['name']} bought {generated} x {obj['name']} from "
                    f"{source['name']} for {price} GP. A fresh instance was generated."
                ),
            }

        # One piece of armor at a time: the destination must drop whatever
        # armor it holds before taking new armor. Applies to ALL transfers of
        # an armor piece (gift, loot, or purchase), not just free hand-offs.
        category = (obj.get("category") or "").lower()
        if category == "armor":
            dest_armor = entities.count_category(
                conn, destination["inventory_id"], "armor")
            if dest_armor:
                return {
                    "success": False,
                    "error": (
                        f"{destination['name']} is already wearing armor and can carry only "
                        "one piece at a time. Drop the current armor first, then take this one."
                    ),
                }

        # Validate sale price against merchant_prices when a price is given.
        if price is not None:
            expected = entities.merchant_price(source["character_id"], obj["object_id"], conn=conn)
            if expected is None:
                return {
                    "success": False,
                    "error": f"{source['name']} does not sell '{object_name}'; a price cannot be charged.",
                }
            if price != expected:
                return {
                    "success": False,
                    "error": (
                        f"Price mismatch: {source['name']} sells '{object_name}' for "
                        f"{expected} GP, not {price} GP."
                    ),
                }
            buyer_qty = entities.get_quantity(
                destination["inventory_id"], buyer_currency_id, conn=conn)
            if buyer_qty < price:
                return {
                    "success": False,
                    "error": (
                        f"{destination['name']} cannot afford '{object_name}': "
                        f"has {buyer_qty} GP, price is {price} GP."
                    ),
                }

        # --- Move the physical instance ---
        rows = database.execute_and_fetch_all(
            cursor,
            "SELECT instance_id FROM object_instances WHERE object_id = %s LIMIT 1",
            (obj["object_id"],),
        )
        instance_id = rows[0][0] if rows else None
        if instance_id is None:
            cursor.execute(
                "INSERT INTO object_instances (object_id, condition_value, visibility) "
                "VALUES (%s, 100, 'obvious')",
                (obj["object_id"],),
            )
            instance_id = cursor.lastrowid

        dest_qty = entities.get_quantity(destination["inventory_id"], obj["object_id"], conn=conn)
        _set_quantity(cursor, destination["inventory_id"], instance_id, dest_qty + source_qty)
        _decrement_quantity(cursor, source["inventory_id"], instance_id)

        # --- Move payment for paid sales ---
        payment_moved = 0
        if price is not None and price > 0:
            buyer_qty = entities.get_quantity(
                destination["inventory_id"], buyer_currency_id, conn=conn)
            new_buyer_qty = max(0, buyer_qty - price)
            _set_quantity(cursor, destination["inventory_id"],
                          _currency_instance(cursor, buyer_currency_id), new_buyer_qty)

            seller_qty = entities.get_quantity(source["inventory_id"], buyer_currency_id, conn=conn)
            _set_quantity(cursor, source["inventory_id"],
                          _currency_instance(cursor, buyer_currency_id), seller_qty + price)
            payment_moved = price
    finally:
        cursor.close()

    result = {
        "success": True,
        "object": obj["name"],
        "from": source["name"],
        "to": destination["name"],
        "quantity_moved": source_qty,
        "payment_gp": payment_moved,
    }
    if payment_moved:
        result["message"] = (
            f"{destination['name']} paid {payment_moved} GP to {source['name']} "
            f"for {source_qty} x {obj['name']}."
        )
    else:
        result["message"] = (
            f"Transferred {source_qty} x {obj['name']} from {source['name']} to {destination['name']}."
        )
    return result


def _currency_instance(cursor, object_id):
    """Get the instance row id for the currency object definition."""
    rows = database.execute_and_fetch_all(
        cursor,
        "SELECT instance_id FROM object_instances WHERE object_id = %s LIMIT 1",
        (object_id,),
    )
    return rows[0][0] if rows else None


def _generate_generated_item(cursor, seller_inventory_id, buyer_inventory_id, object_id):
    """Handle a transfer of a generate_on_sale item (e.g. the Barmaid's beer).

    The seller's flagged instance is NEVER moved, consumed, or deleted: it is a
    permanent master copy. Each sale instead generates a brand-new instance with
    NO properties_override in the buyer's inventory (so giving it away later
    behaves like an ordinary transfer), and payment (1 GP of currency) moves to
    the seller. Caller must already have validated price and buyer funds.
    """
    buyer_currency_id = entities.resolve_currency_instance_id(None)

    # --- Create the NEW instance for the buyer (no generate_on_sale) ---------
    cursor.execute(
        "INSERT INTO object_instances (object_id, condition_value, visibility) "
        "VALUES (%s, 100, 'obvious')",
        (object_id,),
    )
    new_instance = cursor.lastrowid
    cursor.execute(
        "INSERT INTO inventory_contents (inventory_id, instance_id, quantity) "
        "VALUES (%s, %s, 1)",
        (buyer_inventory_id, new_instance),
    )

    # --- Move payment ------------------------------------------------------
    cur_inst = _currency_instance(cursor, buyer_currency_id)
    buyer_gold = entities.get_quantity(buyer_inventory_id, buyer_currency_id)
    seller_gold = entities.get_quantity(seller_inventory_id, buyer_currency_id)
    _set_quantity(cursor, buyer_inventory_id, cur_inst, max(0, buyer_gold - 1))
    _set_quantity(cursor, seller_inventory_id, cur_inst, seller_gold + 1)
    return 1


def _set_object_quantity(cursor, inventory_id, object_id, quantity):
    """Set the quantity of an object definition in one inventory.

    inventory_contents has UNIQUE(instance_id): each instance can live in at
    most one inventory. If the inventory already holds this object, the existing
    row is updated (or deleted at quantity 0); otherwise a fresh object_instance
    is created for it. This keeps cross-inventory moves legal under the unique
    constraint.
    """
    rows = database.execute_and_fetch_all(
        cursor,
        "SELECT ic.instance_id FROM inventory_contents ic "
        "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
        "WHERE ic.inventory_id = %s AND oi.object_id = %s",
        (inventory_id, object_id),
    )
    if rows:
        instance_id = rows[0][0]
        if quantity <= 0:
            cursor.execute(
                "DELETE FROM inventory_contents WHERE inventory_id = %s AND instance_id = %s",
                (inventory_id, instance_id),
            )
        else:
            cursor.execute(
                "UPDATE inventory_contents SET quantity = %s "
                "WHERE inventory_id = %s AND instance_id = %s",
                (quantity, inventory_id, instance_id),
            )
        return instance_id
    if quantity <= 0:
        return None
    cursor.execute(
        "INSERT INTO object_instances (object_id, condition_value, visibility) "
        "VALUES (%s, 100, 'obvious')",
        (object_id,),
    )
    new_instance = cursor.lastrowid
    cursor.execute(
        "INSERT INTO inventory_contents (inventory_id, instance_id, quantity) "
        "VALUES (%s, %s, %s)",
        (inventory_id, new_instance, quantity),
    )
    return new_instance


def _set_quantity(cursor, inventory_id, instance_id, quantity):
    if quantity <= 0:
        cursor.execute(
            "DELETE FROM inventory_contents WHERE inventory_id = %s AND instance_id = %s",
            (inventory_id, instance_id),
        )
        return
    # inventory_contents has UNIQUE(instance_id): an instance lives in at most
    # one inventory at a time. Moving quantity to a new inventory must therefore
    # UPDATE the existing row in place rather than INSERT a duplicate.
    rows = database.execute_and_fetch_all(
        cursor,
        "SELECT quantity FROM inventory_contents WHERE inventory_id = %s AND instance_id = %s FOR UPDATE",
        (inventory_id, instance_id),
    )
    if rows:
        cursor.execute(
            "UPDATE inventory_contents SET quantity = %s WHERE inventory_id = %s AND instance_id = %s",
            (quantity, inventory_id, instance_id),
        )
    else:
        cursor.execute(
            "INSERT INTO inventory_contents (inventory_id, instance_id, quantity) VALUES (%s, %s, %s)",
            (inventory_id, instance_id, quantity),
        )


def _decrement_quantity(cursor, inventory_id, instance_id):
    rows = database.execute_and_fetch_all(
        cursor,
        "SELECT quantity FROM inventory_contents WHERE inventory_id = %s AND instance_id = %s FOR UPDATE",
        (inventory_id, instance_id),
    )
    row = rows[0] if rows else None
    if not row:
        return
    if row[0] <= 1:
        cursor.execute(
            "DELETE FROM inventory_contents WHERE inventory_id = %s AND instance_id = %s",
            (inventory_id, instance_id),
        )
    else:
        cursor.execute(
            "UPDATE inventory_contents SET quantity = %s WHERE inventory_id = %s AND instance_id = %s",
            (row[0] - 1, inventory_id, instance_id),
        )


# ---------------------------------------------------------------------------
# Internal helper: beer generation (NOT an LLM-facing tool)
# ---------------------------------------------------------------------------

def sell_beer_to(buyer_name):
    """Internal helper: the Barmaid sells a Glass of Beer.

    Beer is a generate_on_sale commodity: the Barmaid holds ONE permanent,
    flagged master copy that is never consumed — every purchase CREATES A NEW,
    unflagged instance in the buyer's inventory and moves payment to the Barmaid
    per merchant_prices. The purchase itself is just a transfer_item call — the
    generate_on_sale flag on the Barmaid's INSTANCE drives the generation
    behavior. If the buyer cannot afford it, nothing changes.
    """
    seller_resolved = entities.resolve_character("Barmaid")
    if not seller_resolved["success"]:
        return seller_resolved
    seller = seller_resolved["character"]

    buyer_resolved = entities.resolve_character(buyer_name)
    if not buyer_resolved["success"]:
        return buyer_resolved
    buyer = buyer_resolved["character"]
    if buyer["character_id"] == seller["character_id"]:
        return {"success": False, "error": "The Barmaid cannot buy her own beer."}

    return transfer_item("Glass of Beer", "Barmaid", buyer_name, price=1)


# ---------------------------------------------------------------------------
# Tool 6: combat (turn-based fight tracking)
# ---------------------------------------------------------------------------

def combat(action, character=None):
    """Tool 6: Track whose turn it is in the current location's fight.

    action='next_turn' resolves the acting character's move (they attack;
    hit/damage are computed by the system) and returns whose turn it is now.
    action='surrender'/'flee' with a character name ends the fight.
    action='end' closes the fight as a draw. A battle summary is written to
    both combatants' notes when the fight ends.
    """
    if not isinstance(action, str) or not action.strip():
        return {"success": False, "error": "action must be a non-empty string."}
    action = action.strip().lower()

    if action == "next_turn":
        return mechanics.combat_turn()
    if action in ("surrender", "flee", mechanics.SURRENDERED, mechanics.FLEES):
        if not character:
            return {"success": False,
                    "error": f"action='{action}' requires the character name."}
        if action in ("surrender", mechanics.SURRENDERED):
            return mechanics.combat_surrender(character)
        return mechanics.combat_flee(character)
    if action == "end":
        return mechanics.combat_end()
    return {"success": False,
            "error": "Unknown combat action. Use 'next_turn', 'surrender', 'flee', or 'end'."}