"""Mechanical rules for object use: damage, healing, consumption, combat.

The LLM decides *intent*; this module decides *outcomes*. Damage and healing
amounts are always calculated here, never supplied by the LLM.

Combat is turn-based and tracked in the active location's inventory via the
"__combat__" pseudo-object:
  * The first attack (use_object) opens combat and applies the hit; the
    defender acts first.
  * Each combat() call resolves ONE character's move (attack with any object,
    defend, flee, or surrender) and advances the persisted turn. The fight
    ends when a combatant surrenders, flees, or is knocked out; a battle
    summary is saved to both combatants' notes.
"""

import database
import entities

# Damage rule: base weapon damage scales with the wielder's Strength.
# Adjust this constant to change all weapon damage.
WEAPON_DAMAGE_PER_STRENGTH = 1  # damage = strength * this

# Unarmed ("fists") combat: damage scales with Strength, accuracy with
# Dexterity. Tuned so a pair of 10/10 characters connect about half the time.
UNARMED_DAMAGE_PER_STRENGTH = 1   # damage = strength * this
UNARMED_HIT_BASE = 0.35           # base hit chance
UNARMED_HIT_PER_DEXTERITY = 0.03  # + this per point of dexterity above 10

# Combat state is tracked as a pseudo-object in the active location's
# inventory. One fight per location is enough for Phase 1.
COMBAT_TRACKER_NAME = "__combat__"
COMBAT_TRACKER_CATEGORY = "__combat__"
COMBAT_TRACKER_DESCRIPTION = "Internal combat-state marker. Never shown to players."
FLEES = "fled"
DEAD = "dead"
UNCONSCIOUS = "unconscious"
SURRENDERED = "surrendered"

# Pseudo-weapon names accepted by use_object for unarmed attacks. They are
# not inventory objects: hit chance comes from Dexterity, damage from Strength.
UNARMED_NAMES = ("fists", "hands", "unarmed attack")


def _damage_for_wielder(character: dict) -> int:
    return max(1, int(character.get("strength", 10)) * WEAPON_DAMAGE_PER_STRENGTH)


def _unarmed_roll(character: dict):
    """Resolve an unarmed (fists) attack: hit chance from Dexterity, damage
    from Strength. Returns (hit: bool, damage: int)."""
    import random
    dex = int(character.get("dexterity", 10))
    hit_chance = UNARMED_HIT_BASE + max(0, dex - 10) * UNARMED_HIT_PER_DEXTERITY
    hit = random.random() < hit_chance
    damage = max(1, int(character.get("strength", 10)) * UNARMED_DAMAGE_PER_STRENGTH)
    return hit, damage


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

        # Unarmed attacks ("fists"/"hands"/"unarmed attack") are pseudo-weapons:
        # no inventory object required, outcomes computed from character stats.
        if object_name.strip().lower() in UNARMED_NAMES:
            return _use_unarmed(conn, character, target_name)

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
        if category == "armor" and obj.get("equipped"):
            return {
                "success": False,
                "error": (
                    f"'{obj['name']}' is armor: it protects while equipped, it is "
                    "not something to use on a target."
                ),
            }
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
    """A weapon attack on another character: apply the hit, then ENTER COMBAT
    MODE. Combat is turn-based: subsequent combat() calls report whose turn it
    is until a combatant surrenders, is knocked out, dies, or flees."""
    if target_name.strip().lower() == "self":
        return {
            "success": False,
            "error": "A weapon cannot be used on yourself.",
        }
    resolved = entities.resolve_character(target_name)
    if not resolved.get("success"):
        return resolved
    target = resolved["character"]
    if target["character_id"] == character["character_id"]:
        return {"success": False, "error": "A weapon cannot be used on yourself."}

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
            (new_hp, _status_for(new_hp), target["character_id"]),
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
        _note_all_combatants(conn, character["name"], weapon["name"], target["name"], damage)
        state = _set_combat_active(conn, character, target, weapon["name"])
    finally:
        cursor.close()

    already = (state or {}).get("already_open")
    turn = (state or {}).get("turn")
    if defeated:
        return {
            "success": True,
            "effect": "attack",
            "weapon": weapon["name"],
            "attacker": character["name"],
            "target": target["name"],
            "damage": damage,
            "target_hp_current": new_hp,
            "target_hp_max": target["hp_max"],
            "target_defeated": True,
            "combat": _combat_status_dict(character["name"], target["name"], ended=True),
            "message": (
                f"{character['name']} attacks {target['name']} with a {weapon['name']} "
                f"for {damage} damage — {target['name']} is defeated."
            ),
        }
    if already:
        opening = ""
    else:
        opening = f" Combat begins — {turn}'s turn."
    return {
        "success": True,
        "effect": "attack",
        "weapon": weapon["name"],
        "attacker": character["name"],
        "target": target["name"],
        "damage": damage,
        "target_hp_current": new_hp,
        "target_hp_max": target["hp_max"],
        "target_defeated": False,
        "combat": _combat_status_dict(character["name"], target["name"], ended=False),
        "message": (
            f"{character['name']} attacks {target['name']} with a {weapon['name']} "
            f"for {damage} damage.{opening}"
        ),
    }


def _status_for(hp_current):
    return "defeated" if hp_current == 0 else "active"


def _note_all_combatants(conn, attacker_name, weapon_name, target_name, damage):
    """Record the opening blow in both combatants' notes."""
    cursor = conn.cursor()
    try:
        rows = database.execute_and_fetch_all(
            cursor,
            "SELECT character_id, name FROM characters "
            "WHERE name IN (%s, %s) AND status <> 'dead'",
            (attacker_name, target_name),
        )
        for character_id, name in rows:
            cursor.execute(
                "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
                (
                    character_id,
                    "combat",
                    f"Combat began in the current location: {attacker_name} attacked "
                    f"{target_name} with a {weapon_name} for {damage} damage.",
                ),
            )
    finally:
        cursor.close()


def _use_unarmed(conn, character, target_name):
    """Unarmed (fists/hands) attack: roll hit chance from Dexterity and
    damage from Strength, then enter combat mode exactly like a weapon attack."""
    if target_name.strip().lower() == "self":
        return {"success": False, "error": "A character cannot attack themselves unarmed."}
    resolved = entities.resolve_character(target_name)
    if not resolved.get("success"):
        return resolved
    target = resolved["character"]
    if target["character_id"] == character["character_id"]:
        return {"success": False, "error": "A character cannot attack themselves unarmed."}

    hit, damage = _unarmed_roll(character)
    if not hit:
        _note_all_combatants(conn, character["name"], "fists", target["name"], 0)
        state = _set_combat_active(conn, character, target, "fists")
        already = (state or {}).get("already_open")
        opening = "" if already else f" Combat begins — {target['name']}'s turn."
        return {
            "success": True,
            "effect": "attack",
            "weapon": "fists",
            "attacker": character["name"],
            "target": target["name"],
            "hit": False,
            "damage": 0,
            "target_hp_current": target["hp_current"],
            "target_hp_max": target["hp_max"],
            "target_defeated": False,
            "combat": _combat_status_dict(character["name"], target["name"], ended=False),
            "message": (
                f"{character['name']} swings {character['name']}'s fists at {target['name']} "
                f"but misses.{opening}"
            ),
        }

    new_hp = max(0, target["hp_current"] - damage)
    defeated = new_hp == 0
    cursor = conn.cursor()
    try:
        database.execute_and_fetch_all(
            cursor,
            "SELECT hp_current FROM characters WHERE character_id = %s FOR UPDATE",
            (target["character_id"],),
        )
        cursor.execute(
            "UPDATE characters SET hp_current = %s, status = %s WHERE character_id = %s",
            (new_hp, _status_for(new_hp), target["character_id"]),
        )
        cursor.execute(
            "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
            (
                target["character_id"],
                "combat",
                f"Took {damage} damage from {character['name']}'s fists. "
                f"HP {target['hp_current']} -> {new_hp}.",
            ),
        )
    finally:
        cursor.close()
    _note_all_combatants(conn, character["name"], "fists", target["name"], damage)
    state = _set_combat_active(conn, character, target, "fists")
    already = (state or {}).get("already_open")
    opening = "" if already else f" Combat begins — {target['name']}'s turn."

    if defeated:
        return {
            "success": True,
            "effect": "attack",
            "weapon": "fists",
            "attacker": character["name"],
            "target": target["name"],
            "hit": True,
            "damage": damage,
            "target_hp_current": new_hp,
            "target_hp_max": target["hp_max"],
            "target_defeated": True,
            "combat": _combat_status_dict(character["name"], target["name"], ended=True),
            "message": (
                f"{character['name']} knocks {target['name']} out with a brutal punch for "
                f"{damage} damage — {target['name']} is defeated."
            ),
        }
    return {
        "success": True,
        "effect": "attack",
        "weapon": "fists",
        "attacker": character["name"],
        "target": target["name"],
        "hit": True,
        "damage": damage,
        "target_hp_current": new_hp,
        "target_hp_max": target["hp_max"],
        "target_defeated": False,
        "combat": _combat_status_dict(character["name"], target["name"], ended=False),
        "message": (
            f"{character['name']} lands a punch on {target['name']} for {damage} damage."
            f"{opening}"
        ),
    }


def _combat_status_dict(attacker, target, ended):
    return {
        "in_combat": not ended,
        "turn": None if ended else target,
        "ended": ended,
    }


def _use_consumable(conn, character, obj, target_name):
    if target_name.strip().lower() not in ("self", character["name"]):
        return {
            "success": False,
            "error": f"'{obj['name']}' can only be used on self right now.",
        }

    cursor = conn.cursor()
    try:
        database.execute_and_fetch_all(
            cursor,
            "SELECT hp_current, hp_max FROM characters WHERE character_id = %s FOR UPDATE",
            (character["character_id"],),
        )

        # Transformation consumable (e.g. Glass of Beer): drinking removes the
        # item entirely and leaves the object named by its "becomes" property
        # (an Empty Glass) in the drinker's inventory. No healing involved.
        becomes = str(obj.get("properties", {}).get("becomes", "") or "").strip()
        if becomes:
            quantity = entities.get_quantity(
                character["inventory_id"], obj["object_id"], conn=conn)
            if quantity < 1:
                return {"success": False, "error": f"{character['name']} does not have '{obj['name']}'."}
            transformed = _transform_consumed(conn, cursor, character, obj, becomes)
            return transformed

        # Healing potions heal a fixed, Python-defined amount.
        heal_amount = int(obj.get("properties", {}).get("heal", 0) or 0)
        if heal_amount <= 0:
            # Default rule: a plain consumable restores 5 HP.
            heal_amount = 5
        new_hp = min(character["hp_max"], character["hp_current"] + heal_amount)
        healed = new_hp - character["hp_current"]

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


def _transform_consumed(conn, cursor, character, obj, becomes_name):
    """Consume one unit of the object definition and ADD the transformed
    object (by definition name) to the character's inventory."""
    transformed = entities.resolve_object_definition(becomes_name, conn=conn)
    if not transformed.get("success"):
        return transformed  # definition misconfigured: fail cleanly

    quantity = entities.get_quantity(
        character["inventory_id"], obj["object_id"], conn=conn)
    if quantity < 1:
        return {"success": False, "error": f"{character['name']} does not have '{obj['name']}'."}

    # Remove exactly one unit of the consumed definition...
    _consume_quantity(conn, character["inventory_id"], obj["object_id"])
    # ...and add the transformed item.
    dest_inst = _add_to_inventory(cursor, character["inventory_id"], transformed["object"]["object_id"])

    cursor.execute(
        "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
        (
            character["character_id"],
            "consumed",
            f"Consumed {obj['name']}; left holding a {transformed['object']['name']}.",
        ),
    )
    return {
        "success": True,
        "effect": "consume",
        "object": obj["name"],
        "became": transformed["object"]["name"],
        "message": (
            f"{character['name']} drains the {obj['name']} and is left holding an "
            f"{transformed['object']['name']}."
        ),
    }


def _add_to_inventory(cursor, inventory_id, object_id):
    """Add one unit of an object definition to an inventory, reusing any
    existing instance row or creating a fresh one. Returns the instance id."""
    rows = database.execute_and_fetch_all(
        cursor,
        "SELECT ic.instance_id FROM inventory_contents ic "
        "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
        "WHERE ic.inventory_id = %s AND oi.object_id = %s",
        (inventory_id, object_id),
    )
    if rows:
        instance_id = rows[0][0]
        cursor.execute(
            "UPDATE inventory_contents SET quantity = quantity + 1 "
            "WHERE inventory_id = %s AND instance_id = %s",
            (inventory_id, instance_id),
        )
        return instance_id
    cursor.execute(
        "INSERT INTO object_instances (object_id, condition_value, visibility) "
        "VALUES (%s, 100, 'obvious')",
        (object_id,),
    )
    new_instance = cursor.lastrowid
    cursor.execute(
        "INSERT INTO inventory_contents (inventory_id, instance_id, quantity) "
        "VALUES (%s, %s, 1)",
        (inventory_id, new_instance),
    )
    return new_instance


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


# ---------------------------------------------------------------------------
# Combat mode (turn-based)
# ---------------------------------------------------------------------------

def _combat_marker_object_id(conn=None):
    """Resolve the hidden '__combat__' object definition, creating it if the
    database is missing one (or collapsing accidental duplicates).

    Pass `conn` to use an existing transaction connection: doing the lookup on
    a SECOND connection while one holds an open transaction makes MariaDB's
    foreign-key checks read the shared-locked objects row and fail with
    HA_ERR_RECORD_CHANGED (errno 1020) — everything touching the marker must
    go through one connection."""
    if conn is not None:
        obj = entities.resolve_object_definition(COMBAT_TRACKER_NAME, conn=conn)
    else:
        obj = entities.resolve_object_definition(COMBAT_TRACKER_NAME)
    if obj.get("success"):
        return obj["object"]["object_id"]
    # resolve_object_definition reports BOTH "not found" and "duplicate" as
    # failure; the duplicate case is collapsed to one definition, the
    # not-found case creates one.
    if "Multiple object definitions" in obj.get("error", ""):
        cursor = conn.cursor() if conn is not None else None
        own_conn = None
        try:
            if cursor is None:
                own_conn = database.get_connection()
                cursor = own_conn.cursor()
            cursor.execute(
                "DELETE FROM objects WHERE object_id NOT IN ("
                "SELECT object_id FROM (SELECT MIN(object_id) AS object_id "
                "FROM objects WHERE name = %s) keep) AND name = %s",
                (COMBAT_TRACKER_NAME, COMBAT_TRACKER_NAME))
            cursor.close()
            if own_conn is not None:
                own_conn.commit()
            obj = entities.resolve_object_definition(COMBAT_TRACKER_NAME, conn=conn)
            if obj.get("success"):
                return obj["object"]["object_id"]
        finally:
            if own_conn is not None:
                own_conn.close()
    if conn is not None:
        cursor = conn.cursor()
        try:
            cursor.execute(
                "INSERT INTO objects (name, category, description, weight, value, properties) "
                "VALUES (%s, %s, %s, 0, 0, '{}')",
                (COMBAT_TRACKER_NAME, COMBAT_TRACKER_CATEGORY,
                 COMBAT_TRACKER_DESCRIPTION))
            return cursor.lastrowid
        finally:
            cursor.close()
    return _ensure_combat_tracker_definition()


def _combat_marker_instance(conn, inventory_id, object_id):
    """Fetch (or create) the hidden '__combat__' marker instance held in the
    given inventory — one fight per location. Returns the instance_id.

    All reads and writes go through the caller's connection: creating the
    marker from a second connection while one holds an open transaction on
    the same tables provokes MariaDB HA_ERR_RECORD_CHANGED (errno 1020)."""
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT oi.instance_id, oi.properties_override FROM object_instances oi "
            "JOIN inventory_contents ic ON ic.instance_id = oi.instance_id "
            "WHERE oi.object_id = %s AND ic.inventory_id = %s LIMIT 1",
            (object_id, inventory_id))
        row = cursor.fetchone()
        if row:
            return row[0]
        # No marker held in this inventory. Under MariaDB's default
        # REPEATABLE READ isolation, a consistent-snapshot read establishes
        # the transaction's read view and subsequent plain INSERTs on the
        # same table can then fail with HA_ERR_RECORD_CHANGED (errno 1020).
        # A locking read (FOR SHARE) reads the CURRENT state instead, which
        # keeps the following INSERT legal.
        # MariaDB spells locking reads "LOCK IN SHARE MODE" (it does not
        # support MySQL 8's FOR SHARE syntax).
        cursor.execute(
            "SELECT instance_id FROM object_instances "
            "WHERE object_id = %s LOCK IN SHARE MODE", (object_id,))
        cursor.fetchall()
        cursor.execute(
            "SELECT instance_id FROM inventory_contents WHERE inventory_id = %s "
            "LOCK IN SHARE MODE", (inventory_id,))
        cursor.fetchall()
        cursor.execute(
            "INSERT INTO object_instances (object_id, condition_value, visibility) "
            "VALUES (%s, 100, 'hidden')", (object_id,))
        instance_id = cursor.lastrowid
        # inventory_contents has CHECK (quantity > 0); the fight-open flag
        # lives in the quantity value as 1 (open) vs 0-with-no-row (closed).
        cursor.execute(
            "INSERT INTO inventory_contents (inventory_id, instance_id, quantity) "
            "VALUES (%s, %s, 1)",
            (inventory_id, instance_id))
        return instance_id
    finally:
        cursor.close()


def _ensure_combat_tracker_definition():
    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO objects (name, category, description, weight, value, properties) "
            "VALUES (%s, %s, %s, 0, 0, '{}')",
            (COMBAT_TRACKER_NAME, COMBAT_TRACKER_CATEGORY, COMBAT_TRACKER_DESCRIPTION))
        object_id = cursor.lastrowid
        cursor.close()
        conn.commit()
        return object_id
    finally:
        conn.close()


def _combat_marker_state(conn, marker_instance_id):
    """Decode the fight state from the marker: quantity encodes the phase
    (0 = no fight, 1 = fight open) and properties_override holds the JSON."""
    row = entities._fetch(
        conn,
        "SELECT ic.quantity, oi.properties_override FROM inventory_contents ic "
        "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
        "WHERE oi.instance_id = %s", (marker_instance_id,))
    if not row or not row[0][0]:
        return None
    override = row[0][1]
    if isinstance(override, str) and override.strip():
        try:
            import json as _json
            parsed = _json.loads(override)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return None


def _write_combat_marker(conn, state):
    """Persist fight state for the current location using one connection.
    state=None closes the fight (marker row removed); otherwise the marker
    row is ensured and its properties_override holds the JSON, with
    inventory_contents.quantity = 1 encoding 'fight open' (the row's
    presence alone signals open, per the quantity > 0 CHECK)."""
    import json as _json
    # resolve_location(name=None) ignores conn and reads the player's location
    # on the shared connection; the inventory_id it returns is still valid for
    # the txn connection (locations are not rewritten mid-fight).
    loc = entities.resolve_location()
    if not loc.get("success"):
        return
    object_id = _combat_marker_object_id(conn=conn)
    inventory_id = loc["location"]["inventory_id"]
    if state is None:
        cursor = conn.cursor()
        try:
            cursor.execute(
                "DELETE FROM inventory_contents WHERE inventory_id = %s "
                "AND instance_id IN (SELECT instance_id FROM object_instances "
                "WHERE object_id = %s)",
                (inventory_id, object_id))
        finally:
            cursor.close()
        return
    instance_id = _combat_marker_instance(conn, inventory_id, object_id)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE object_instances SET properties_override = %s "
            "WHERE instance_id = %s",
            (_json.dumps(state), instance_id))
        cursor.execute(
            "UPDATE inventory_contents SET quantity = 1 "
            "WHERE inventory_id = %s AND instance_id = %s",
            (inventory_id, instance_id))
    finally:
        cursor.close()


def _set_combat_active(conn, character, target, weapon_name):
    """Mark the active location's fight as open. The first attack opens the
    fight and hands the turn to the DEFENDER (the attacker just struck). If a
    fight is already open, its state is preserved (turn order untouched) and
    the result carries 'already_open' so callers don't re-announce the start."""
    # resolve_location(name=None) resolves the active player's location via the
    # shared connection and ignores the conn parameter; passing the txn conn
    # would make the subsequent marker lookup fail (the marker was written on
    # that conn, so the shared read cannot see it).
    loc = entities.resolve_location()
    if not loc.get("success"):
        return None
    object_id = _combat_marker_object_id(conn=conn)
    instance_id = _combat_marker_instance(conn, loc["location"]["inventory_id"], object_id)
    existing = _combat_marker_state(conn, instance_id)
    if existing and existing.get("fight") == "active":
        return {"already_open": True, **existing}
    state = {
        "fight": "active",
        "attacker": character["name"],
        "defender": target["name"],
        "attacker_id": character["character_id"],
        "defender_id": target["character_id"],
        "turn": target["name"],
        "weapon": weapon_name,
    }
    _write_combat_marker(conn, state)
    return state


def _read_combat_state_txn(conn):
    """Read the fight state using an existing transaction connection."""
    loc = entities.resolve_location()
    if not loc.get("success"):
        return None
    object_id = _combat_marker_object_id(conn=conn)
    marker = _combat_marker_instance(conn, loc["location"]["inventory_id"], object_id)
    return _combat_marker_state(conn, marker)


def _read_combat_state():
    # resolve_location(name=None) resolves the active player's location via
    # the shared connection; it cannot be given a transaction conn, so the
    # location lookup happens on the default connection and the marker read
    # inside the transaction reuses that inventory_id.
    loc = entities.resolve_location()
    if not loc.get("success"):
        return None

    def _op(conn):
        object_id = _combat_marker_object_id(conn=conn)
        marker = _combat_marker_instance(conn, loc["location"]["inventory_id"], object_id)
        return _combat_marker_state(conn, marker)

    try:
        return database.transaction(_op)
    except database.DatabaseError:
        return None


def combat_status():
    """Current fight state (or a clear 'no fight' message)."""
    state = _read_combat_state()
    if state is None:
        return {"success": True, "in_combat": False,
                "message": "No combat is taking place in the current location."}
    return {"success": True, "in_combat": True, **state}


class _CombatEnded(Exception):
    """Raised inside a transaction to roll it back when combat is already over."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _character_name_by_id(character_id):
    rows = database.fetch_all(
        "SELECT name FROM characters WHERE character_id = %s", (character_id,))
    return rows[0][0] if rows else "?"


def _opponent_id(state, actor_id):
    return (state["defender_id"] if actor_id == state["attacker_id"]
            else state["attacker_id"])


def combat_move(character=None, action="attack", weapon=None, target=None):
    """Resolve ONE character's combat move. The LLM calls this once per move;
    the engine resolves the outcome and advances the turn.

    action:
      'attack'    — strike the target with `weapon` (object name, or 'fists'
                    for unarmed). Any inventory object can be used as an
                    improvised weapon; weapons get full Strength damage.
      'defend'    — brace for the next blow; incoming damage is halved
                    (rounded up) until the defender's next move.
      'flee'      — this character runs from the fight; it ends.
      'surrender' — this character yields; it ends.

    `target` defaults to the acting character's opponent in the fight. When
    the actor was NOT the character whose turn it was, the engine reports the
    mismatch (the LLM should keep moves in turn order) but still resolves the
    move mechanically."""
    if not isinstance(action, str) or not action.strip():
        return {"success": False, "error": "action must be a non-empty string."}
    action = action.strip().lower()
    if action not in ("attack", "defend", "flee", "surrender"):
        return {"success": False,
                "error": "Unknown combat action. Use 'attack', 'defend', 'flee', or 'surrender'."}

    def _op(conn):
        state = _read_combat_state_txn(conn)
        if not state or state.get("fight") != "active":
            raise _CombatEnded("No active combat in the current location.")

        actor_id, actor_name, actor = _resolve_actor(conn, character, state)
        other_id = _opponent_id(state, actor_id)
        other_name = _character_name_by_id(other_id)
        in_turn = (state.get("turn") or "").strip().lower() == actor_name.strip().lower()

        if action in ("flee", "surrender"):
            won_text = ("fled the battle" if action == "flee"
                        else "surrendered to the victor")
            _close_state(state, f"{actor_name} {won_text}", conn)
            _summary(conn, actor_id, other_id, f"{actor_name} {won_text}",
                     actor_won=False)
            return {"success": True, "in_combat": False,
                    "message": f"Combat ended: {actor_name} {won_text}. "
                               f"Victor: {other_name}."}

        if action == "defend":
            state["defending"] = actor_name
            _set_turn_state(state, other_name, conn)
            _note(conn, actor_id, f"{actor_name} braces for the next attack (defending).")
            return {"success": True, "in_combat": True, "turn": other_name,
                    "message": (f"{actor_name} takes a defensive stance. "
                                f"The turn passes to {other_name}.")}

        # --- attack ---
        if not weapon:
            raise _CombatEnded("action='attack' requires a weapon (object name or 'fists').")
        target_name = target or other_name
        target_resolved = entities.resolve_character(target_name, conn=conn)
        if not target_resolved.get("success"):
            raise database.DatabaseError(target_resolved["error"])
        target_char = target_resolved["character"]
        if target_char["character_id"] == actor_id:
            raise _CombatEnded("A character cannot attack themselves in combat.")

        result = _resolve_attack(conn, state, actor, weapon.strip(), target_char)
        if not result.get("success"):
            return result
        if result.get("target_defeated"):
            _close_state(state, f"{target_char['name']} was defeated", conn)
            _summary(conn, actor_id, target_char["character_id"],
                     f"{target_char['name']} was defeated by {actor['name']}",
                     actor_won=True)
            return {"success": True, "in_combat": False, "turn": None,
                    "message": result["message"] + " Combat ends."}

        previous_turn = (state.get("turn") or "").strip()
        state["turn"] = other_name
        _write_combat_marker(conn, state)
        payload = {
            "success": True,
            "in_combat": True,
            "turn": other_name,
            "effect": "attack",
            "weapon": result["weapon"],
            "damage": result.get("damage", 0),
            "target_hp_current": result.get("target_hp_current"),
            "target_defeated": False,
            "message": result["message"],
        }
        if not in_turn:
            payload["out_of_turn"] = True
            payload["message"] += f" (Note: it was {previous_turn}'s turn.)"
        return payload

    try:
        return database.transaction(_op)
    except _CombatEnded as exc:
        return {"success": False, "error": exc.message}
    except database.DatabaseError as exc:
        return {"success": False, "error": str(exc)}


def _resolve_actor(conn, character, state):
    """Resolve the acting character. With an explicit name, use it; otherwise
    the character whose turn it is (per the persisted fight state)."""
    name = character or state.get("turn")
    if not name:
        raise database.DatabaseError("No character specified and no turn in the fight state.")
    resolved = entities.resolve_character(name, conn=conn)
    if not resolved.get("success"):
        raise database.DatabaseError(resolved["error"])
    c = resolved["character"]
    return c["character_id"], c["name"], c


def _resolve_attack(conn, state, actor, weapon_name, target):
    """Resolve one attack from `actor` to `target`. Handles weapons (full
    Strength damage, always hits), fists (Dexterity hit roll), and improvised
    objects (improvised: always hits, reduced damage). Applies defending
    halving, HP updates, and notes. Returns a use_object-style result dict."""
    target_id = target["character_id"]
    lowered = weapon_name.lower()
    notes = []

    if lowered in UNARMED_NAMES:
        hit, damage = _unarmed_roll(actor)
        label = "fists"
    else:
        obj_res = entities.resolve_object_definition(weapon_name, conn=conn)
        if not obj_res.get("success"):
            raise database.DatabaseError(obj_res["error"])
        obj = obj_res["object"]
        category = (obj.get("category") or "").lower()
        if category == "weapon":
            hit, damage, label = True, _damage_for_wielder(actor), obj["name"]
        else:
            # Improvised weapon: throwing a glass, bludgeoning with armor...
            hit = True
            damage = max(1, _damage_for_wielder(actor) // 2)
            label = obj["name"]

    defending = (state.get("defending") or "").strip().lower()
    is_defending_target = defending == target["name"].strip().lower()
    if is_defending_target and damage:
        damage = (damage + 1) // 2
        notes.append("defending halved the damage")

    if not hit:
        _note(conn, target_id, f"{actor['name']} attacked with {label} but missed.")
        return {
            "success": True, "effect": "attack", "weapon": label,
            "hit": False, "damage": 0,
            "target_hp_current": target["hp_current"],
            "target_hp_max": target["hp_max"], "target_defeated": False,
            "message": (f"{actor['name']} attacks {target['name']} with {label} "
                        f"but misses."),
        }

    new_hp = _apply_hp_txn(conn, target_id, damage)
    hp_note = (f"Took {damage} damage from {actor['name']}'s {label}. "
               f"HP -> {new_hp}.")
    if notes:
        hp_note += " (" + "; ".join(notes) + ")"
    _note(conn, target_id, hp_note)
    # A landed attack ends the defender's stance: clear 'defending' from the
    # persisted marker state (the caller re-persists turn order afterwards).
    if is_defending_target:
        import json as _json
        state.pop("defending", None)
        loc = entities.resolve_location(conn=conn)
        if loc.get("success"):
            object_id = _combat_marker_object_id(conn=conn)
            marker_id = _combat_marker_instance(
                conn, loc["location"]["inventory_id"], object_id)
            cursor = conn.cursor()
            try:
                cursor.execute(
                    "UPDATE object_instances SET properties_override = %s "
                    "WHERE instance_id = %s",
                    (_json.dumps(state), marker_id))
            finally:
                cursor.close()

    return {
        "success": True, "effect": "attack", "weapon": label,
        "hit": True, "damage": damage,
        "target_hp_current": new_hp,
        "target_hp_max": target["hp_max"],
        "target_defeated": new_hp == 0,
        "message": (f"{actor['name']} attacks {target['name']} with {label} "
                    f"for {damage} damage (HP {new_hp})."),
    }


def combat_flee(character_name):
    """The named character flees the fight, ending it."""
    return combat_move(character=character_name, action="flee")


def combat_surrender(character_name):
    """The named character surrenders, ending the fight."""
    return combat_move(character=character_name, action="surrender")


# --- combat helpers ------------------------------------------------------

def _close_state(state, reason, conn):
    state["fight"] = "ended"
    state["end_reason"] = reason
    # Clear the persisted marker so subsequent reads see no active fight.
    _write_combat_marker(conn, None)


def _set_turn_state(state, new_turn, conn):
    """Record the next actor in the fight state AND persist it to the marker.
    The in-memory mutation alone is not enough: the marker's properties_override
    is the only durable record of whose turn it is, and without the write-back
    every combat call would re-resolve the same character."""
    state["turn"] = new_turn
    _write_combat_marker(conn, state)


def _apply_hp_txn(conn, character_id, damage):
    rows = entities._fetch(
        conn,
        "SELECT hp_current FROM characters WHERE character_id = %s FOR UPDATE",
        (character_id,))
    if not rows:
        raise database.DatabaseError(f"Character {character_id} not found.")
    new_hp = max(0, rows[0][0] - damage)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE characters SET hp_current = %s, status = %s WHERE character_id = %s",
            (new_hp, _status_for(new_hp), character_id))
    finally:
        cursor.close()
    return new_hp


def _note(conn, character_id, note):
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
            (character_id, "combat", note))
    finally:
        cursor.close()


def _summary(conn, actor_id, other_id, reason, actor_won=None):
    for cid in {actor_id, other_id}:
        won_text = ""
        if actor_won is not None:
            won = (actor_id == cid) == bool(actor_won)
            won_text = " (victor)" if won else " (defeated)"
        _note(conn, cid, f"Combat ended: {reason}{won_text}.")