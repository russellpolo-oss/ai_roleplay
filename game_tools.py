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
                    "name": obj["label"],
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
                        "name": obj["label"],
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
                "name": obj["label"],
                "carried_by": candidate.get("carrier"),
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


def transfer_item(object, source, destination, price=None, quantity=1):
    """Tool 5: Move a physical object between inventories.

    Moves `quantity` units (default ONE, however many the source holds).
    Supports free transfers, gifts, looting, and paid sales. `price` is PER
    UNIT, so a sale costs price * quantity. "non-transferable" items cannot be
    given away or looted, only purchased if generate_on_sale. Paid sales must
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
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
        return {"success": False, "error": "quantity must be a positive integer."}

    try:
        return entities.database.transaction(
            lambda conn: _transfer_in_txn(
                conn, object, source, destination, price, quantity))
    except entities.database.DatabaseError as exc:
        return {"success": False, "error": str(exc)}


def _transfer_in_txn(conn, object_name, source_name, destination_name, price, quantity):
    src_resolved = entities.resolve_character(source_name)
    if not src_resolved["success"]:
        return src_resolved
    source = src_resolved["character"]

    # The specific item(s) meant, e.g. "Potion #8"; `held` may be several
    # interchangeable copies.
    held = entities.match_objects(
        entities.objects_in_inventory(source["inventory_id"], conn=conn), object_name)
    if not held:
        obj_resolved = entities.resolve_object_definition(object_name)
        if not obj_resolved["success"]:
            return obj_resolved
        return {"success": False, "error": f"{source['name']} does not have '{object_name}'."}
    obj = held[0]

    # Destination can be either a character or a location (room).
    dst_char = entities.resolve_character(destination_name)
    if dst_char["success"]:
        destination = dst_char["character"]
        is_location = False
    else:
        loc_resolved = entities.resolve_location(destination_name, conn=conn)
        if not loc_resolved["success"]:
            return dst_char
        destination = loc_resolved["location"]
        is_location = True

    if not is_location and source["character_id"] == destination["character_id"]:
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

        held_ids = {o["instance_id"] for o in held}
        stacks = [s for s in _held_stacks(cursor, source["inventory_id"], obj["object_id"])
                  if s[0] in held_ids]
        if not stacks:
            return {"success": False, "error": f"{source['name']} does not have '{object_name}'."}

        # generate_on_sale and non-transferable are INSTANCE properties on the
        # holder's copy (object_instances.properties_override). Buying from a
        # generate_on_sale copy creates new items for the buyer; every other
        # transfer moves units the source holds, and never non-transferable ones.
        generated = price is not None and any(
            "generate_on_sale" in flags for _, _, flags in stacks)
        if not generated:
            movable = [s for s in stacks if "non-transferable" not in s[2]]
            available = sum(count for _, count, _ in movable)
            movable_ids = {s[0] for s in movable}
            choices = [o for o in held if o["instance_id"] in movable_ids
                       or o["object_id"] != obj["object_id"]]
            if entities.count_variants(choices) > 1:
                return entities.ambiguous_object_error(source["name"], object_name, choices)
            if not available:
                error = f"{source['name']}'s {obj['name']} cannot be taken or given away."
                if any("generate_on_sale" in flags for _, _, flags in stacks):
                    error += " It can only be purchased: call again with its price."
                return {"success": False, "error": error}
            if quantity > available:
                return {
                    "success": False,
                    "error": (f"{source['name']} has only {available} x {obj['name']} "
                              f"to transfer, not {quantity}."),
                }

        # One piece of armor at a time: the destination must drop whatever
        # armor it holds before taking new armor. Applies to ALL transfers of
        # an armor piece (gift, loot, or purchase), not just free hand-offs.
        category = (obj.get("category") or "").lower()
        if category == "armor":
            if quantity > 1 and not is_location:
                return {
                    "success": False,
                    "error": f"{destination['name']} can carry only one piece of armor at a time.",
                }
            if entities.count_category(conn, destination["inventory_id"], "armor"):
                return {
                    "success": False,
                    "error": (
                        f"{destination['name']} is already wearing armor and can carry only "
                        "one piece at a time. Drop the current armor first, then take this one."
                    ),
                }

        # A price makes it a sale: it must match the seller's merchant price
        # and the buyer must be able to pay for every unit.
        payment = 0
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
                        f"{expected} GP each, not {price} GP."
                    ),
                }
            payment = price * quantity
            buyer_gold = entities.get_quantity(
                destination["inventory_id"], buyer_currency_id, conn=conn)
            if buyer_gold < payment:
                return {
                    "success": False,
                    "error": (
                        f"{destination['name']} cannot afford {quantity} x {obj['name']}: "
                        f"has {buyer_gold} GP, price is {payment} GP."
                    ),
                }

        if generated:
            _generate_item(cursor, destination["inventory_id"], obj["object_id"], quantity)
        elif category == "currency":
            _move_currency(conn, cursor, source["inventory_id"],
                           destination["inventory_id"], obj["object_id"], quantity)
        else:
            _move_units(cursor, movable, source["inventory_id"],
                        destination["inventory_id"], quantity)
        if payment:
            _move_currency(conn, cursor, destination["inventory_id"],
                           source["inventory_id"], buyer_currency_id, payment)
    finally:
        cursor.close()

    result = {
        "success": True,
        "object": obj["name"],
        "from": source["name"],
        "to": destination["name"],
        "quantity_moved": quantity,
        "payment_gp": payment,
    }
    if generated:
        result["generated"] = True
    if payment:
        result["message"] = (
            f"{destination['name']} paid {payment} GP to {source['name']} "
            f"for {quantity} x {obj['name']}."
        )
    else:
        result["message"] = (
            f"Transferred {quantity} x {obj['name']} from {source['name']} to {destination['name']}."
        )
    return result


def _held_stacks(cursor, inventory_id, object_id):
    """Lock and list the holder's stacks of an object as
    (instance_id, quantity, property flags)."""
    rows = database.execute_and_fetch_all(
        cursor,
        "SELECT ic.instance_id, ic.quantity, oi.properties_override "
        "FROM inventory_contents ic "
        "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
        "WHERE ic.inventory_id = %s AND oi.object_id = %s "
        "ORDER BY ic.instance_id FOR UPDATE",
        (inventory_id, object_id),
    )
    return [(instance_id, held, entities.parse_property_flags(entities._parse_json(override)))
            for instance_id, held, override in rows]


def _move_units(cursor, stacks, from_inventory_id, to_inventory_id, quantity):
    """Move `quantity` units out of `stacks`. A whole stack changes hands as
    is; part of one is split off into a new instance with the same attributes.
    Caller must already have checked that the stacks hold enough."""
    for instance_id, held, _ in stacks:
        if quantity <= 0:
            break
        take = min(held, quantity)
        quantity -= take
        if take == held:
            cursor.execute(
                "UPDATE inventory_contents SET inventory_id = %s "
                "WHERE inventory_id = %s AND instance_id = %s",
                (to_inventory_id, from_inventory_id, instance_id),
            )
            continue
        cursor.execute(
            "INSERT INTO object_instances (object_id, custom_name, condition_value, "
            "visibility, properties_override, notes) "
            "SELECT object_id, custom_name, condition_value, visibility, "
            "properties_override, notes FROM object_instances WHERE instance_id = %s",
            (instance_id,),
        )
        cursor.execute(
            "INSERT INTO inventory_contents (inventory_id, instance_id, quantity) "
            "VALUES (%s, %s, %s)",
            (to_inventory_id, cursor.lastrowid, take),
        )
        cursor.execute(
            "UPDATE inventory_contents SET quantity = quantity - %s "
            "WHERE inventory_id = %s AND instance_id = %s",
            (take, from_inventory_id, instance_id),
        )


def _move_currency(conn, cursor, from_inventory_id, to_inventory_id, currency_id, amount):
    """Move `amount` of a currency. Each inventory keeps its own single stack.
    Caller must already have validated the funds."""
    from_qty = entities.get_quantity(from_inventory_id, currency_id, conn=conn)
    to_qty = entities.get_quantity(to_inventory_id, currency_id, conn=conn)
    _set_object_quantity(cursor, from_inventory_id, currency_id, from_qty - amount)
    _set_object_quantity(cursor, to_inventory_id, currency_id, to_qty + amount)


def _generate_item(cursor, buyer_inventory_id, object_id, quantity):
    """Create `quantity` new units for the buyer of a generate_on_sale item
    (e.g. the Barmaid's beer). They come from the object DEFINITION only: none
    of the seller's instance attributes are copied, and the seller's own copy
    is not touched."""
    cursor.execute(
        "INSERT INTO object_instances (object_id, condition_value, visibility) "
        "VALUES (%s, 100, 'obvious')",
        (object_id,),
    )
    cursor.execute(
        "INSERT INTO inventory_contents (inventory_id, instance_id, quantity) "
        "VALUES (%s, %s, %s)",
        (buyer_inventory_id, cursor.lastrowid, quantity),
    )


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
        "WHERE ic.inventory_id = %s AND oi.object_id = %s ORDER BY ic.instance_id",
        (inventory_id, object_id),
    )
    if rows:
        instance_id = rows[0][0]
        # Collapse any extra stacks: `quantity` is the total for the object.
        for (extra_id,) in rows[1:]:
            cursor.execute(
                "DELETE FROM inventory_contents WHERE inventory_id = %s AND instance_id = %s",
                (inventory_id, extra_id),
            )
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

def combat(character=None, action="attack", weapon=None, target=None):
    """Tool 6: Resolve ONE character's move in the current location's fight.

    The LLM calls this once per character move. action:
      'attack'    — strike with `weapon` (an object name, or 'fists' for
                    unarmed). Any object the actor carries works as an improvised
                    weapon at half damage. `target` defaults to the actor's
                    opponent.
      'defend'    — brace; the next blow against this character is halved.
      'flee'      — this character runs; the fight ends.
      'surrender' — this character yields; the fight ends.
    Omit `character` to act as whoever's turn it is. A battle summary is
    written to both combatants' notes when the fight ends.
    """
    return mechanics.combat_move(character=character, action=action,
                                 weapon=weapon, target=target)