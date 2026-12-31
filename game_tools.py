"""The ten LLM-facing game tools.

These are the only functions the LLM may call (via tool_definitions.py).
Each returns a structured dict: {'success': bool, ...data or 'error': str}.
Raw SQL errors never escape; everything is translated to friendly messages.
"""

import json

import database
import entities
from mechanics import use_object_on_target
import mechanics
import missions
import succession


class _Refused(Exception):
    """Undoes the transaction of a tool call that was refused."""

    def __init__(self, result):
        super().__init__(result.get("error"))
        self.result = result


def _run_tool(operation, transfer=False):
    """Run a world-changing tool in one transaction and judge the active
    missions afterwards. A refused call leaves no trace."""
    def _op(conn):
        result = operation(conn)
        if not result.get("success"):
            raise _Refused(result)
        return missions.track(conn, result, transfer=transfer)

    try:
        return database.transaction(_op)
    except _Refused as refused:
        return refused.result
    except database.DatabaseError as exc:
        return {"success": False, "error": str(exc)}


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
            "personal_name": char["personal_name"],
            "character_type": char["character_type"],
            "description": char["description"],
            "personality": char["personality"],
            "mood": char["mood"],
            "mood_intensity": char["mood_intensity"],
            "hp_current": char["hp_current"],
            "hp_max": char["hp_max"],
            "status": char["status"],
            "level": char["level"],
            "xp": char["xp"],
            "dexterity": char["dexterity"],
            "skills": char["skills"],
            "carried_objects": _carried_views(char, carried),
            "recent_notes": entities.character_notes(char["character_id"], limit=5),
        })
        if char["name"] == entities.ACTIVE_PLAYER:
            player, player_objects = char, carried

    # NPCs with missions to offer, and merchants who buy surplus goods: what
    # they would pay the player.
    for char, view in zip(characters, character_views):
        if char["hp_current"] > 0:
            offered = missions.offered_by_character(
                char["character_id"], player["character_id"])
            if offered:
                view["offers_missions"] = offered
        percent = entities.buying_percent(char["inventory_id"])
        if percent:
            offers = [
                {"name": obj["label"], "price": entities.buying_offer(obj, percent)}
                for obj in player_objects
            ]
            view["will_buy_from_player"] = [o for o in offers if o["price"] > 0]

    exits = []
    for way in entities.exits_from(location["location_id"]):
        view = {"direction": way["direction"], "destination": way["destination"],
                "description": way["description"]}
        if way["key"]:
            view["requires"] = way["key"]
            view["locked"] = not entities.holds_key(player["inventory_id"], way["destination"])
        exits.append(view)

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
        "exits": exits,
    }


def _carried_views(char, objects):
    """How a character's possessions are shown, with prices for shop stock."""
    prices = entities.merchant_prices(char["character_id"])
    views = []
    for obj in objects:
        view = {"name": obj["label"], "category": obj["category"], "quantity": obj["quantity"]}
        if obj["object_id"] in prices:
            view["price"] = prices[obj["object_id"]]
        if "generate_on_sale" in entities.parse_property_flags(obj["properties_override"]):
            view["unlimited_stock"] = True
        views.append(view)
    return views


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
                "personal_name": char["personal_name"],
                "character_type": char["character_type"],
                "description": char["description"],
                "personality": char["personality"],
                "mood": char["mood"],
                "mood_intensity": char["mood_intensity"],
                "hp_current": char["hp_current"],
                "hp_max": char["hp_max"],
                "status": char["status"],
                "level": char["level"],
                "xp": char["xp"],
                "dexterity": char["dexterity"],
                "skills": char["skills"],
                "visible_equipment": _carried_views(char, [
                    obj for obj in carried if obj["visibility"] in ("obvious", "inspect")]),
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
            if missions.titles_on_object(obj):
                results[-1]["missions"] = missions.titles_on_object(obj)
            price = "carrier_id" in candidate and entities.merchant_price(
                candidate["carrier_id"], obj["object_id"])
            if price:
                results[-1]["price"] = price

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
    return _run_tool(lambda conn: use_object_on_target(character, object, target))


def transfer_item(object, source, destination, price=None, quantity=1, steal=False,
                  gift=False):
    """Tool 5: Move a physical object between inventories.

    `source` and `destination` are characters, or one of them the location
    they are in (dropping an item / picking it up). Both must be in the same
    place. A merchant who buys surplus goods pays a discounted price.

    Moves `quantity` units (default ONE, however many the source holds).
    Supports free transfers, gifts, looting, and paid sales. `price` is PER
    UNIT, so a sale costs price * quantity. "non-transferable" items cannot be
    given away or looted, only purchased if generate_on_sale. Paid sales must
    match the seller's merchant_prices entry; the buyer's funds are validated;
    payment moves to the seller. The whole operation runs in one transaction
    with row locks; any failure rolls everything back.

    A living NPC cannot be looted: their belongings leave for free only with
    gift=True (the NPC willingly gives or puts down the item) or by theft.
    Items lying in the room can always be picked up.
    With steal=True the destination tries to steal from a living source. The
    dice decide (mechanics.attempt_theft), and the result's "theft" is
    "stolen", "failed" or "discovered"; the last opens combat.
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
    if not isinstance(steal, bool):
        return {"success": False, "error": "steal must be true or false."}
    if not isinstance(gift, bool):
        return {"success": False, "error": "gift must be true or false."}
    if steal and price:
        return {"success": False, "error": "A theft has no price: omit it."}
    if gift and (steal or price):
        return {"success": False, "error": "A gift is neither stolen nor paid for."}

    return _run_tool(lambda conn: _transfer_in_txn(
        conn, object, source, destination, None if steal or gift else price, quantity, steal, gift),
        transfer=True)


def _theft_problem(conn, source, destination, from_location, to_location):
    """Why `destination` cannot even try to steal from `source`, or None."""
    if from_location or to_location:
        return "Only a character can steal, and only from another character."
    if destination["hp_current"] <= 0:
        return f"{destination['name']} is defeated and cannot steal."
    if source["hp_current"] <= 0:
        return f"{source['name']} is defeated: loot them instead, without steal."
    if mechanics._active_fight(conn):
        return "Nobody can steal during a fight."
    return None


def _transfer_in_txn(conn, object_name, source_name, destination_name, price, quantity,
                     steal=False, gift=False):
    parties = _resolve_parties(conn, source_name, destination_name)
    if not parties["success"]:
        return parties
    source, destination = parties["source"], parties["destination"]
    from_location, is_location = parties["from_location"], parties["to_location"]
    if price is not None and (from_location or is_location):
        return {"success": False, "error": "A location cannot buy or sell: omit the price."}
    if steal:
        problem = _theft_problem(conn, source, destination, from_location, is_location)
        if problem:
            return {"success": False, "error": problem}

    # The specific item(s) meant, e.g. "Potion #8"; `held` may be several
    # interchangeable copies.
    held = entities.match_objects(
        [o for o in entities.objects_in_inventory(source["inventory_id"], conn=conn)
         if not (from_location and o["visibility"] == "hidden")], object_name)
    if not held:
        obj_resolved = entities.resolve_object_definition(object_name)
        if not obj_resolved["success"]:
            return obj_resolved
        return {"success": False, "error": f"{source['name']} does not have '{object_name}'."}
    obj = held[0]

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
                elif obj["properties"].get("trains_skills"):
                    error += " Call update_skills to train: it also pays the trainer."
                return {"success": False, "error": error}
            if quantity > available:
                return {
                    "success": False,
                    "error": (f"{source['name']} has only {available} x {obj['name']} "
                              f"to transfer, not {quantity}."),
                }

        # Only the defeated can be looted. This also covers making a living NPC
        # drop an item for someone else to pick up. Gifts must be declared, and
        # nobody gives presents in the middle of a fight.
        if (price is None and not steal and not from_location
                and source["name"] != entities.ACTIVE_PLAYER and source["hp_current"] > 0):
            if not gift:
                return {
                    "success": False,
                    "error": (f"{source['name']} is not defeated, so their belongings cannot be "
                              "taken. To attempt a theft, call again with steal=true. Only if "
                              f"{source['name']} willingly gives it away, use gift=true."),
                }
            if mechanics._active_fight(conn):
                return {"success": False,
                        "error": f"{source['name']} gives nothing away during a fight."}

        # One piece of armor at a time: the destination must drop whatever
        # armor it holds before taking new armor. Applies to ALL transfers of
        # an armor piece (gift, loot, or purchase), not just free hand-offs.
        # Rooms and merchants who buy goods can hold any number.
        category = (obj.get("category") or "").lower()
        buying_percent = None if is_location else entities.buying_percent(
            destination["inventory_id"], conn=conn)
        if category == "armor" and not is_location and not buying_percent:
            if quantity > 1:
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

        # A price makes it a sale: it must match the seller's merchant price,
        # or the offer of a merchant who buys surplus goods, and the buyer must
        # be able to pay for every unit.
        payment = 0
        if price is not None:
            expected = entities.merchant_price(source["character_id"], obj["object_id"], conn=conn)
            quote = f"{source['name']} sells '{object_name}' for"
            if expected is None and buying_percent:
                expected = entities.buying_offer(obj, buying_percent)
                quote = f"{destination['name']} pays"
                if expected < 1:
                    return {
                        "success": False,
                        "error": f"{destination['name']} is not interested in buying '{object_name}'.",
                    }
            if expected is None:
                return {
                    "success": False,
                    "error": f"{source['name']} does not sell '{object_name}'; a price cannot be charged.",
                }
            if price != expected:
                return {
                    "success": False,
                    "error": (
                        f"Price mismatch: {quote} {expected} GP each, not {price} GP."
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

        theft = None
        if steal:
            theft = mechanics.attempt_theft(conn, destination, source, obj["name"])
            if theft["outcome"] != "stolen":
                return _failed_theft(theft, obj, source, destination)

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
    if gift:
        result["gift"] = True
    if theft:
        result.update(theft=theft["outcome"], rolls=theft["rolls"], message=(
            f"{destination['name']} steals {quantity} x {obj['name']} from "
            f"{source['name']}, who notices nothing."))
    elif payment:
        result["message"] = (
            f"{destination['name']} paid {payment} GP to {source['name']} "
            f"for {quantity} x {obj['name']}."
        )
    else:
        result["message"] = (
            f"Transferred {quantity} x {obj['name']} from {source['name']} to {destination['name']}."
        )
    return result


def _failed_theft(theft, obj, source, destination):
    """Tool result for a theft that moved nothing. It is a "success" because
    the attempt took place, and a fight it started must be saved."""
    thief, victim = destination["name"], source["name"]
    result = {
        "success": True, "theft": theft["outcome"], "rolls": theft["rolls"],
        "object": obj["name"], "from": victim, "to": thief,
        "quantity_moved": 0, "payment_gp": 0,
    }
    if theft["outcome"] == "discovered":
        result["combat"] = mechanics._combat_status_dict(thief, victim, ended=False)
        result["message"] = (f"{victim} catches {thief} trying to steal {obj['name']}! Nothing "
                             f"is stolen. Combat begins, and it is {victim}'s turn.")
    else:
        result["message"] = (f"{thief} finds no chance to steal {obj['name']}. Nothing is "
                             f"stolen, and {victim} notices nothing.")
    return result


# Ways to say "the room we are in" as a transfer source or destination.
HERE = ("here", "room", "the room", "floor", "the floor", "ground", "the ground")


def _resolve_parties(conn, source_name, destination_name):
    """Resolve both ends of a transfer: two characters in the same place, or
    a character and the location that character is in."""
    def resolve(name):
        """(character, location, error); all None means "here"."""
        if name.strip().lower() in HERE:
            return None, None, None
        location = entities.find_location(name, conn=conn)
        if location:
            return None, location, None
        resolved = entities.resolve_character(name, conn=conn)
        if not resolved["success"]:
            return None, None, resolved
        return resolved["character"], None, None

    src_char, src_loc, error = resolve(source_name)
    if error:
        return error
    dst_char, dst_loc, error = resolve(destination_name)
    if error:
        return error
    if not src_char and not dst_char:
        return {"success": False, "error": "A character must give or take the item."}

    if src_char and dst_char:
        if src_char["character_id"] == dst_char["character_id"]:
            return {"success": False, "error": "Source and destination are the same character."}
        if src_char["location_id"] != dst_char["location_id"]:
            return {"success": False,
                    "error": f"{src_char['name']} and {dst_char['name']} are not in the same place."}
    else:
        character, named = src_char or dst_char, src_loc or dst_loc
        if named and named["location_id"] != character["location_id"]:
            return {"success": False, "error": f"{character['name']} is not in {named['name']}."}
        location = named or entities.location_by_id(character["location_id"], conn=conn)
        src_loc, dst_loc = (None, location) if src_char else (location, None)
    return {
        "success": True,
        "source": src_char or src_loc, "from_location": not src_char,
        "destination": dst_char or dst_loc, "to_location": not dst_char,
    }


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
# Tool 7: movement
# ---------------------------------------------------------------------------

def move_character(character, destination):
    """Tool 7: Move a character through one exit of their current location.

    `destination` is the name of the adjoining location or the direction of
    the exit. Refused if there is no such exit, the way is locked and the
    character has no key, or the character is defeated, in a fight, or a
    merchant (who stays at their post). When the active player moves, the
    result includes the new scene, as get_location returns it, and any
    townsperson lying defeated there has been replaced (see succession.py).
    """
    for check in (
        entities.validate_identifier(character, "character"),
        entities.validate_identifier(destination, "destination"),
    ):
        if not check["success"]:
            return check
    result = _run_tool(lambda conn: _move_in_txn(conn, character, destination))
    if result["success"] and result["character"] == entities.ACTIVE_PLAYER:
        result["scene"] = get_location()
    return result


def _move_in_txn(conn, character_name, destination):
    resolved = entities.resolve_character(character_name, conn=conn)
    if not resolved["success"]:
        return resolved
    char = resolved["character"]
    name = char["name"]

    if char["hp_current"] <= 0:
        return {"success": False, "error": f"{name} is defeated and cannot move."}
    if entities.merchant_prices(char["character_id"], conn=conn):
        return {"success": False, "error": f"{name} is minding the business and will not leave."}
    fight = mechanics._active_fight(conn)
    if fight and char["character_id"] in (fight["attacker_id"], fight["defender_id"]):
        return {
            "success": False,
            "error": (f"{name} is in combat and cannot leave. End the fight first, "
                      "e.g. combat(action='flee')."),
        }

    exits = entities.exits_from(char["location_id"], conn=conn)
    way = next((e for e in exits if entities.same_place(e["destination"], destination)
                or entities.same_place(e["direction"], destination)), None)
    if way is None:
        options = ", ".join(f"{e['destination']} ({e['direction']})" for e in exits)
        return {
            "success": False,
            "error": f"There is no way from here to '{destination}'. Exits: {options or 'none'}.",
        }
    if way["key"] and not entities.holds_key(
            char["inventory_id"], way["destination"], conn=conn):
        return {
            "success": False,
            "error": f"{way['destination']} is locked. {name} needs a {way['key']} to enter.",
        }

    origin = entities.location_by_id(char["location_id"], conn=conn)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE characters SET location_id = %s WHERE character_id = %s",
            (way["location_id"], char["character_id"]))
    finally:
        cursor.close()
    result = {
        "success": True,
        "character": name,
        "from": origin["name"],
        "to": way["destination"],
        "message": f"{name} goes from {origin['name']} to {way['destination']}.",
    }
    if name == entities.ACTIVE_PLAYER:
        newcomers = succession.replace_defeated(conn, way["location_id"])
        if newcomers:
            result["newcomers"] = newcomers
    return result


# ---------------------------------------------------------------------------
# Tools 8 and 9: skills and experience
# ---------------------------------------------------------------------------

MAX_SKILL = 10
THEFT_NAMES = ("theft", "steal", "stealing", "thieving", "theft training")


def _valid_change(change):
    if not isinstance(change, int) or isinstance(change, bool) or change == 0:
        return {"success": False, "error": "change must be a non-zero integer, e.g. 1 or -1."}
    return {"success": True}


def update_skills(character, object, change):
    """Tool 8: Change a character's skill with a weapon, or in theft, by `change`.

    Skills are stored per weapon type, e.g. {"dagger": 1}, from 0 to 10, and
    add to the hit roll. RAISING a skill is training: a trainer (the Coach)
    must be present, the character must have the weapon, and the trainer's fee
    per point is paid in the same transaction. Lowering a skill is free.
    object="theft" is the skill of stealing, taught by the Master Thief.
    """
    for check in (
        entities.validate_identifier(character, "character"),
        entities.validate_identifier(object, "object"),
        _valid_change(change),
    ):
        if not check["success"]:
            return check
    return _run_tool(lambda conn: _update_skills_in_txn(conn, character, object, change))


def _update_skills_in_txn(conn, character_name, object_name, change):
    resolved = entities.resolve_character(character_name, conn=conn)
    if not resolved["success"]:
        return resolved
    char = resolved["character"]
    name = char["name"]

    if entities._normalize(object_name) in THEFT_NAMES:
        weapon_name = mechanics.THEFT_SKILL
    else:
        weapon = mechanics.resolve_weapon(conn, char, object_name, must_hold=change > 0)
        if not weapon["success"]:
            return weapon
        weapon_name = weapon["object"]["name"]
    skill = weapon_name.lower()

    current = int(char["skills"].get(skill, 0))
    new_value = max(0, current + change)
    if new_value > MAX_SKILL:
        return {
            "success": False,
            "error": (f"{name}'s {weapon_name} skill is {current}; the maximum is "
                      f"{MAX_SKILL}, so it cannot rise by {change}."),
        }

    fee, trainer = 0, None
    if change > 0:
        if char["hp_current"] <= 0:
            return {"success": False, "error": f"{name} is defeated and cannot train."}
        if mechanics._active_fight(conn):
            return {"success": False, "error": "Nobody can train during a fight."}
        trainer, price = _find_trainer(conn, char, skill)
        if trainer is None:
            return {"success": False,
                    "error": f"There is nobody here who can train {name} in {weapon_name}."}
        fee = price * change
        gold_id = entities.resolve_currency_instance_id(None, conn=conn)
        gold = entities.get_quantity(char["inventory_id"], gold_id, conn=conn)
        if gold < fee:
            return {
                "success": False,
                "error": (f"{name} cannot afford the training: {trainer['name']} asks "
                          f"{fee} GP and {name} has {gold} GP."),
            }

    skills = {**char["skills"], skill: new_value}
    if new_value == 0:
        del skills[skill]
    cursor = conn.cursor()
    try:
        cursor.execute("UPDATE characters SET skills = %s WHERE character_id = %s",
                       (json.dumps(skills), char["character_id"]))
        if fee:
            _move_currency(conn, cursor, char["inventory_id"],
                           trainer["inventory_id"], gold_id, fee)
    finally:
        cursor.close()

    message = f"{name}'s {weapon_name} skill goes from {current} to {new_value}."
    if trainer:
        message = f"{trainer['name']} trains {name} for {fee} GP. " + message
    return {
        "success": True, "character": name, "skill": skill, "value": new_value,
        "skills": skills, "payment_gp": fee, "message": message,
    }


def _find_trainer(conn, student, skill):
    """(trainer, fee per point) for a trainer in the student's location who is
    able to teach `skill`, or (None, None). An item's "trains_skills" is true
    for every weapon, or a list of other skills such as ["theft"]."""
    def teaches(trains):
        return skill in trains if isinstance(trains, list) else (
            bool(trains) and skill != mechanics.THEFT_SKILL)

    for other in entities.characters_in_location(student["location_id"], conn=conn):
        if other["character_id"] == student["character_id"] or other["hp_current"] <= 0:
            continue
        for obj in entities.objects_in_inventory(other["inventory_id"], conn=conn):
            if teaches(obj["properties"].get("trains_skills")):
                price = entities.merchant_price(
                    other["character_id"], obj["object_id"], conn=conn)
                if price is not None:
                    return other, price
    return None, None


def update_xp(character, change):
    """Tool 9: Add `change` to a character's experience points (never below 0).

    XP for defeating an NPC is awarded automatically by the combat rules; use
    this only for other achievements.
    """
    for check in (entities.validate_identifier(character, "character"), _valid_change(change)):
        if not check["success"]:
            return check

    def _update(conn):
        resolved = entities.resolve_character(character, conn=conn)
        if not resolved["success"]:
            return resolved
        char = resolved["character"]
        total = mechanics._add_xp(conn, char["character_id"], change)
        return {
            "success": True, "character": char["name"], "xp": total,
            "change": total - char["xp"],
            "message": f"{char['name']} goes from {char['xp']} to {total} XP.",
        }

    try:
        return entities.database.transaction(_update)
    except entities.database.DatabaseError as exc:
        return {"success": False, "error": str(exc)}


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
    return _run_tool(lambda conn: mechanics.combat_move(
        character=character, action=action, weapon=weapon, target=target))


# ---------------------------------------------------------------------------
# Tool 10: missions
# ---------------------------------------------------------------------------

MISSION_ACTIONS = ("learn", "accept", "review", "abandon")


def mission(action, name=None, character=entities.ACTIVE_PLAYER):
    """Tool 10: Learn about, accept, review or abandon a mission.

      'learn'   - hear of the mission `name` from an NPC who offers it, or read
                  of it on a flyer; the source must be within reach.
      'accept'  - make a known mission active. Several can be active at once.
      'review'  - requirements, progress and reward of `name`, or of every
                  known mission if `name` is omitted.
      'abandon' - give up an active mission; it can be accepted again.
    Success and failure are judged automatically by the other tools and
    reported as "mission_updates". The LLM cannot decide them.
    """
    if action not in MISSION_ACTIONS:
        return {"success": False, "error": f"action must be one of {', '.join(MISSION_ACTIONS)}."}
    if name or action != "review":
        check = entities.validate_identifier(name, "name")
        if not check["success"]:
            return check
    check = entities.validate_identifier(character, "character")
    if not check["success"]:
        return check
    return _run_tool(lambda conn: missions.act(conn, action, name, character))
