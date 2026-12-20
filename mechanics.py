"""Mechanical rules for object use: damage, healing, consumption.

The LLM decides *intent*; this module decides *outcomes*. Damage and healing
amounts are always calculated here, never supplied by the LLM.
"""

import database
import entities

# Damage rule: base weapon damage scales with the wielder's Strength.
# Adjust this constant to change all weapon damage.
WEAPON_DAMAGE_PER_STRENGTH = 1  # damage = strength * this


def _damage_for_wielder(character: dict) -> int:
    return max(1, int(character.get("strength", 10)) * WEAPON_DAMAGE_PER_STRENGTH)


def use_object_on_target(character_name: str, object_name: str, target_name: str):
    """Apply a mechanical effect of using `object_name` by `character_name`
    on `target_name` ('self' allowed). Runs in one transaction.

    Returns a structured result dict; never raises raw SQL errors.
    """
    for check in (
        entities.validate_identifier(character_name, "character"),
        entities.validate_identifier(object_name, "object"),
        entities.validate_identifier(target_name, "target"),
    ):
        if not check["success"]:
            return check

    def _apply(conn):
        resolved_char = entities.resolve_character(character_name)
        if not resolved_char.get("success"):
            return resolved_char
        character = resolved_char["character"]

        resolved_obj = entities.resolve_object_definition(object_name)
        if not resolved_obj.get("success"):
            return resolved_obj
        obj = resolved_obj["object"]

        # Ownership validation: the character must possess the object.
        quantity = entities.get_quantity(character["inventory_id"], obj["object_id"], conn=conn)
        if quantity < 1:
            return {
                "success": False,
                "error": f"{character['name']} does not have '{object_name}'.",
            }

        category = (obj.get("category") or "").lower()
        props = obj.get("properties") or {}

        if category == "weapon":
            return _use_weapon(conn, character, obj, target_name)
        if category in ("potion", "consumable") or props.get("consumable"):
            return _use_consumable(conn, character, obj, target_name)
        return {
            "success": False,
            "error": (
                f"Using '{object_name}' (category '{category}') has no supported "
                "mechanical effect yet."
            ),
        }

    try:
        return entities.database.transaction(_apply)
    except entities.database.DatabaseError as exc:
        return {"success": False, "error": str(exc)}


def _use_weapon(conn, character, weapon, target_name):
    if target_name.strip().lower() == "self":
        return {
            "success": False,
            "error": "A weapon cannot be used on yourself.",
        }
    resolved = entities.resolve_character(target_name)
    if not resolved.get("success"):
        return resolved
    target = resolved["character"]

    damage = _damage_for_wielder(character)
    new_hp = max(0, target["hp_current"] - damage)
    defeated = new_hp == 0

    cursor = conn.cursor()
    try:
        # Lock the target row to avoid concurrent HP writes. Consume the
        # locking read immediately (connector: no unread result sets).
        database.execute_and_fetch_all(
            cursor,
            "SELECT hp_current FROM characters WHERE character_id = %s FOR UPDATE",
            (target["character_id"],),
        )
        cursor.execute(
            "UPDATE characters SET hp_current = %s, status = %s WHERE character_id = %s",
            (new_hp, "defeated" if defeated else "active", target["character_id"]),
        )
        cursor.execute(
            "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
            (
                target["character_id"],
                "combat",
                f"Took {damage} damage from {character['name']}'s {weapon['name']}. "
                f"HP {target['hp_current']} -> {new_hp}.",
            ),
        )
    finally:
        cursor.close()

    return {
        "success": True,
        "effect": "attack",
        "weapon": weapon["name"],
        "target": target["name"],
        "damage": damage,
        "target_hp_current": new_hp,
        "target_hp_max": target["hp_max"],
        "target_defeated": defeated,
        "message": f"{character['name']} attacks {target['name']} with a {weapon['name']} for {damage} damage.",
    }


def _use_consumable(conn, character, obj, target_name):
    if target_name.strip().lower() not in ("self", character["name"]):
        return {
            "success": False,
            "error": f"'{obj['name']}' can only be used on self right now.",
        }

    # Healing potions heal a fixed, Python-defined amount.
    heal_amount = int(obj.get("properties", {}).get("heal", 0) or 0)
    if heal_amount <= 0:
        # Default rule: a plain consumable restores 5 HP.
        heal_amount = 5
    new_hp = min(character["hp_max"], character["hp_current"] + heal_amount)
    healed = new_hp - character["hp_current"]

    cursor = conn.cursor()
    try:
        database.execute_and_fetch_all(
            cursor,
            "SELECT hp_current, hp_max FROM characters WHERE character_id = %s FOR UPDATE",
            (character["character_id"],),
        )
        cursor.execute(
            "UPDATE characters SET hp_current = %s WHERE character_id = %s",
            (new_hp, character["character_id"]),
        )
        # Consume one unit of the quantity.
        _consume_quantity(conn, character["inventory_id"], obj["object_id"])
        cursor.execute(
            "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
            (
                character["character_id"],
                "consumed",
                f"Consumed {obj['name']}. HP {character['hp_current']} -> {new_hp}.",
            ),
        )
    finally:
        cursor.close()

    return {
        "success": True,
        "effect": "consume",
        "object": obj["name"],
        "healed": healed,
        "hp_current": new_hp,
        "hp_max": character["hp_max"],
        "message": f"{character['name']} consumes {obj['name']} and recovers {healed} HP.",
    }


def _consume_quantity(conn, inventory_id, object_id):
    """Decrement quantity by one for an object definition in an inventory.

    Sums across ALL instances of the object in that inventory (generated goods
    like purchased beer create fresh instance rows), decrementing the instance
    that holds the quantity; deletes the row when it reaches zero.
    """
    cursor = conn.cursor()
    try:
        rows = database.execute_and_fetch_all(
            cursor,
            "SELECT ic.instance_id, ic.quantity FROM inventory_contents ic "
            "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
            "WHERE ic.inventory_id = %s AND oi.object_id = %s FOR UPDATE",
            (inventory_id, object_id),
        )
        target = None
        for instance_id, quantity in rows:
            if quantity >= 1:
                target = (instance_id, quantity)
                break
        if target is None:
            return
        instance_id, quantity = target
        if quantity <= 1:
            cursor.execute(
                "DELETE FROM inventory_contents WHERE inventory_id = %s AND instance_id = %s",
                (inventory_id, instance_id),
            )
        else:
            cursor.execute(
                "UPDATE inventory_contents SET quantity = %s WHERE inventory_id = %s "
                "AND instance_id = %s",
                (quantity - 1, inventory_id, instance_id),
            )
    finally:
        cursor.close()