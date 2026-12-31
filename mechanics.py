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

import random
import re

import database
import entities

# Attack rules. To hit: d20 + weapon "hit" + the attacker's skill must be GREATER than the target's
# armor class (base + the "armor_class" of any armor worn). Damage: the weapon's
# "damage" property, "dXX+YY", where either part may be omitted.
HIT_DIE = 20
BASE_ARMOR_CLASS = 5
DEFAULT_DAMAGE_DIE = 6
MIN_HIT_DAMAGE = 1  # a landed hit always hurts, even with a negative modifier

# Theft rules. d20 + the thief's "theft" skill + dexterity bonus must be GREATER
# than THEFT_DIFFICULTY to succeed. The victim notices a total of
# THEFT_NOTICED or less, and always a natural 1; anything between fails unseen.
THEFT_SKILL = "theft"
THEFT_DIFFICULTY = 14
THEFT_NOTICED = 7
HIGH_DEXTERITY = 15  # every point above this adds 1 to the roll

# Combat state is tracked as a pseudo-object in the active location's
# inventory. One fight per location is enough for Phase 1.
COMBAT_TRACKER_NAME = "__combat__"
COMBAT_TRACKER_CATEGORY = "__combat__"
COMBAT_TRACKER_DESCRIPTION = "Internal combat-state marker. Never shown to players."
FLEES = "fled"
DEAD = "dead"
UNCONSCIOUS = "unconscious"
SURRENDERED = "surrendered"

# Other names for the "Hands" weapon. Hands is an ordinary weapon definition
# whose "intrinsic" property means every character always has it.
UNARMED_OBJECT_NAME = "Hands"
UNARMED_ALIASES = ("fists", "unarmed attack")

_DAMAGE_PATTERN = re.compile(r"(?:d([1-9]\d*))?([+-]\d+)?")


def _roll_die(sides: int) -> int:
    return random.randint(1, sides)


def _int_property(props: dict, key: str) -> int:
    """Integer property such as 2, "+6" or "-1"; 0 if missing or malformed."""
    try:
        return int(props.get(key, 0))
    except (TypeError, ValueError):
        return 0


def _parse_damage(spec) -> tuple:
    """Parse "dXX+YY" into (die size, modifier). A missing part (or a
    malformed spec) falls back to the default d6 / +0."""
    text = re.sub(r"\s+", "", str(spec or "")).lower()
    match = _DAMAGE_PATTERN.fullmatch(text)
    if not match:
        return DEFAULT_DAMAGE_DIE, 0
    return int(match.group(1) or DEFAULT_DAMAGE_DIE), int(match.group(2) or 0)


def _armor_class(conn, character: dict) -> int:
    """Base armor class plus worn armor. Carried armor counts as worn; a
    merchant with several pieces wears the best one, never the shop stock."""
    return BASE_ARMOR_CLASS + max((
        _int_property({**item["properties"], **item["properties_override"]}, "armor_class")
        for item in entities.objects_in_inventory(character["inventory_id"], conn=conn)
        if (item["category"] or "").lower() == "armor" and not _non_transferable(item)
    ), default=0)


def _resolve_usable_object(conn, character: dict, name: str) -> dict:
    """Resolve which object the character means by `name` ("Potion #8",
    "Healing potion", "fists"...). It must be in their inventory unless it is
    intrinsic (Hands), which everyone always has. The returned object's
    properties are the definition's, overridden by those of the instance."""
    if name.strip().lower() in UNARMED_ALIASES:
        name = UNARMED_OBJECT_NAME
    held = entities.match_objects(
        entities.objects_in_inventory(character["inventory_id"], conn=conn), name)
    if not held:
        resolved = entities.resolve_object_definition(name, conn=conn)
        if resolved.get("success") and not resolved["object"]["properties"].get("intrinsic"):
            return {"success": False, "error": f"{character['name']} does not have '{name}'."}
        return resolved
    # Bar stock is set aside when an ordinary copy is held as well.
    held = [o for o in held if not _non_transferable(o)] or held
    if entities.count_variants(held) > 1:
        return entities.ambiguous_object_error(character["name"], name, held)
    obj = held[0]
    return {"success": True, "object": {
        **obj, "properties": {**obj["properties"], **obj["properties_override"]}}}


def resolve_weapon(conn, character: dict, name: str, must_hold: bool) -> dict:
    """Resolve a weapon by any name the character could use for it ("fists",
    "Dagger #3"...). Different copies of one weapon type share a skill, so
    they are not ambiguous here."""
    if name.strip().lower() in UNARMED_ALIASES:
        name = UNARMED_OBJECT_NAME
    held = entities.match_objects(
        entities.objects_in_inventory(character["inventory_id"], conn=conn), name)
    if held and len({o["object_id"] for o in held}) == 1:
        obj = held[0]
    else:
        resolved = (_resolve_usable_object(conn, character, name) if must_hold
                    else entities.resolve_object_definition(name, conn=conn))
        if not resolved.get("success"):
            return resolved
        obj = resolved["object"]
    if (obj["category"] or "").lower() != "weapon":
        return {"success": False, "error": f"'{obj['name']}' is not a weapon."}
    return {"success": True, "object": obj}


def _non_transferable(obj: dict) -> bool:
    return "non-transferable" in entities.parse_property_flags(obj["properties_override"])


def _roll_attack(conn, weapon_props: dict, target: dict, skill: int = 0) -> tuple:
    """Roll one attack; `skill` is the attacker's skill with the weapon. Returns (hit, damage, rolls); `rolls` is the
    breakdown reported in tool results. Damage is 0 on a miss."""
    hit_roll = _roll_die(HIT_DIE)
    hit_modifier = _int_property(weapon_props, "hit")
    armor_class = _armor_class(conn, target)
    hit_total = hit_roll + hit_modifier + skill
    hit = hit_total > armor_class
    rolls = {
        "hit_roll": hit_roll,
        "hit_modifier": hit_modifier,
        "skill_bonus": skill,
        "hit_total": hit_total,
        "target_armor_class": armor_class,
    }
    if not hit:
        return False, 0, rolls
    die, modifier = _parse_damage(weapon_props.get("damage"))
    damage_roll = _roll_die(die)
    rolls.update(damage_die=f"d{die}", damage_roll=damage_roll, damage_modifier=modifier)
    return True, max(MIN_HIT_DAMAGE, damage_roll + modifier), rolls


def attempt_theft(conn, thief: dict, victim: dict, item: str) -> dict:
    """Roll for stealing `item`. Returns {"outcome", "rolls"}, where outcome is
    "stolen", "failed" (nobody noticed) or "discovered". Discovery opens
    combat, and the victim has the first move. Moving the item is left to the
    caller."""
    roll = _roll_die(HIT_DIE)
    skill = int(thief["skills"].get(THEFT_SKILL, 0))
    dexterity_bonus = max(0, thief["dexterity"] - HIGH_DEXTERITY)
    total = roll + skill + dexterity_bonus
    rolls = {"roll": roll, "skill_bonus": skill, "dexterity_bonus": dexterity_bonus,
             "total": total, "must_exceed": THEFT_DIFFICULTY}
    if roll == 1 or total <= THEFT_NOTICED:
        _set_combat_active(conn, thief, victim, "theft")
        for char in (thief, victim):
            _note(conn, char["character_id"],
                  f"{victim['name']} caught {thief['name']} trying to steal {item}. "
                  "Combat began.")
        return {"outcome": "discovered", "rolls": rolls}
    return {"outcome": "stolen" if total > THEFT_DIFFICULTY else "failed", "rolls": rolls}


def use_object_on_target(character_name: str, object_name: str, target_name: str):
    """Apply a mechanical effect of using `object_name` by `character_name`
    on `target_name` ('self' allowed). Runs in one transaction.

    Rejected while a fight is active: moves must then go through combat(),
    which uses up the character's turn.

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
        fight = _active_fight(conn)
        if fight:
            return {
                "success": False,
                "in_combat": True,
                "turn": fight.get("turn"),
                "error": (
                    "use_object is blocked during combat. Use the combat tool "
                    "instead (action='attack' with a weapon, 'defend', 'flee' or "
                    f"'surrender'). It is {fight.get('turn')}'s turn."
                ),
            }
        return _use_object(conn, character_name, object_name, target_name)

    try:
        return entities.database.transaction(_apply)
    except entities.database.DatabaseError as exc:
        return {"success": False, "error": str(exc)}


def _use_object(conn, character_name, object_name, target_name, attacking=False):
    """use_object inside an open transaction. combat() attacks also come
    through here, with attacking=True: any carried object is then swung or
    thrown at the target instead of being used for its normal purpose."""
    resolved_char = entities.resolve_character(character_name, conn=conn)
    if not resolved_char.get("success"):
        return resolved_char
    character = resolved_char["character"]

    resolved_obj = _resolve_usable_object(conn, character, object_name)
    if not resolved_obj.get("success"):
        return resolved_obj
    obj = resolved_obj["object"]

    category = (obj.get("category") or "").lower()
    props = obj.get("properties") or {}

    if category == "weapon" or attacking:
        return _use_attack(conn, character, obj, target_name)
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


def _use_attack(conn, character, weapon, target_name):
    """Any attack on another character, from use_object (the opening blow) or
    combat() (every later one): open
    COMBAT MODE if no fight is active, roll the attack and apply damage.
    Improvised (non-weapon) objects deal half damage, and a defending target
    takes half. Defeating a combatant ends the fight. Advancing the turn is
    left to combat()."""
    self_error = {"success": False, "error": "A character cannot attack themselves."}
    if target_name.strip().lower() == "self":
        return self_error
    resolved = entities.resolve_character(target_name, conn=conn)
    if not resolved.get("success"):
        return resolved
    target = resolved["character"]
    if target["character_id"] == character["character_id"]:
        return self_error
    if target["location_id"] != character["location_id"]:
        return {"success": False, "error": f"{target['name']} is not here."}

    weapon_name = weapon["name"]
    state = _set_combat_active(conn, character, target, weapon_name) or {}
    already_open = state.pop("already_open", False)

    hit, damage, rolls = _roll_attack(
        conn, weapon["properties"], target,
        int(character["skills"].get(weapon_name.lower(), 0)))
    new_hp = target["hp_current"]
    halved = []
    if hit:
        if (weapon["category"] or "").lower() != "weapon":
            damage = max(MIN_HIT_DAMAGE, damage // 2)
            halved.append("improvised weapon halved the damage")
        if (state.get("defending") or "").strip().lower() == target["name"].strip().lower():
            damage = (damage + 1) // 2
            halved.append("defending halved the damage")
            # A landed attack ends the defender's stance.
            del state["defending"]
            _write_combat_marker(conn, state)
        new_hp = _apply_hp_txn(conn, target["character_id"], damage)
        _note(conn, target["character_id"],
              f"Took {damage} damage from {character['name']}'s {weapon_name}. "
              f"HP {target['hp_current']} -> {new_hp}."
              + (f" ({'; '.join(halved)})" if halved else ""))
    if not already_open:
        _note_all_combatants(conn, character["name"], weapon_name, target["name"], damage)
    elif not hit:
        _note(conn, target["character_id"],
              f"{character['name']} attacked with {weapon_name} but missed.")

    defeated = hit and new_hp == 0
    # Defeating a bystander must not end a fight between two other characters.
    ended = defeated and target["character_id"] in (
        state.get("attacker_id"), state.get("defender_id"))
    if ended:
        reason = f"{target['name']} was defeated by {character['name']}"
        _close_state(state, reason, conn)
        _summary(conn, character["character_id"], target["character_id"],
                 reason, actor_won=True)

    # The player earns an NPC's xp value once, by the blow that defeats them.
    xp_gained = 0
    if (defeated and target["hp_current"] > 0
            and character["character_type"] == "player"
            and target["character_type"] != "player"):
        xp_gained = target["xp"]
        _add_xp(conn, character["character_id"], xp_gained)

    message = f"{character['name']} attacks {target['name']} with {weapon_name}"
    message += f" for {damage} damage." if hit else " but misses."
    if defeated:
        message += f" {target['name']} is defeated."
        if xp_gained:
            message += f" {character['name']} gains {xp_gained} XP."
        if ended:
            message += " Combat ends."
    elif not already_open:
        message += f" Combat begins — {target['name']}'s turn."
    return {
        "success": True,
        "effect": "attack",
        "weapon": weapon_name,
        "attacker": character["name"],
        "target": target["name"],
        "hit": hit,
        "damage": damage,
        "rolls": rolls,
        "target_hp_current": new_hp,
        "target_hp_max": target["hp_max"],
        "target_defeated": defeated,
        "xp_gained": xp_gained,
        "combat": _combat_status_dict(
            character["name"], state.get("turn") or target["name"], ended=ended),
        "message": message,
    }


def _add_xp(conn, character_id, change):
    """Add to a character's xp (never below 0). Returns the new total."""
    rows = entities._fetch(
        conn, "SELECT xp FROM characters WHERE character_id = %s FOR UPDATE", (character_id,))
    total = max(0, rows[0][0] + change)
    cursor = conn.cursor()
    try:
        cursor.execute("UPDATE characters SET xp = %s WHERE character_id = %s",
                       (total, character_id))
    finally:
        cursor.close()
    return total


def _status_for(hp_current):
    return "defeated" if hp_current == 0 else "active"


def _note_all_combatants(conn, attacker_name, weapon_name, target_name, damage):
    """Record the opening blow in both combatants' notes."""
    outcome = f"for {damage} damage" if damage else "but missed"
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
                    f"{target_name} with {weapon_name} {outcome}.",
                ),
            )
    finally:
        cursor.close()


def _combat_status_dict(attacker, target, ended):
    return {
        "in_combat": not ended,
        "turn": None if ended else target,
        "ended": ended,
    }


def _use_consumable(conn, user, obj, target_name):
    """`user` uses up a consumable on themselves or, if it has the property
    "use_on_others", on another living character in the same place."""
    character = user  # whoever feels the effect
    if target_name.strip().lower() not in ("self", user["name"].lower()):
        resolved = entities.resolve_character(target_name, conn=conn)
        if not resolved.get("success"):
            return resolved
        character = resolved["character"]
    on_other = character["character_id"] != user["character_id"]
    if on_other:
        if not obj["properties"].get("use_on_others"):
            return {"success": False,
                    "error": f"'{obj['name']}' can only be used on self right now."}
        if character["location_id"] != user["location_id"]:
            return {"success": False, "error": f"{character['name']} is not here."}
        if character["hp_current"] <= 0:
            return {"success": False,
                    "error": f"{character['name']} is defeated and beyond the help of "
                             f"{obj['name']}."}

    # Non-transferable copies (the Barmaid's bar stock) are never used up.
    if _non_transferable(obj):
        return {
            "success": False,
            "error": f"{user['name']}'s {obj['name']} is non-transferable and cannot be consumed.",
        }
    props = obj["properties"]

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
        becomes = str(props.get("becomes") or "").strip()
        if becomes:
            return _transform_consumed(
                conn, cursor, user, obj, becomes, obj["instance_id"])

        # Otherwise its "health" property heals (up to maximum HP) or, when
        # negative, harms. Without that property HP does not change.
        new_hp = max(0, min(character["hp_max"],
                            character["hp_current"] + _int_property(props, "health")))
        change = new_hp - character["hp_current"]

        cursor.execute(
            "UPDATE characters SET hp_current = %s, status = %s WHERE character_id = %s",
            (new_hp, _status_for(new_hp) if change < 0 else character["status"],
             character["character_id"]),
        )
        # Nothing is left behind: one unit simply disappears.
        _consume_quantity(conn, user["inventory_id"], obj["instance_id"])
        cursor.execute(
            "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
            (
                character["character_id"],
                "consumed",
                (f"{user['name']} used {obj['name']} on me." if on_other
                 else f"Consumed {obj['name']}.")
                + f" HP {character['hp_current']} -> {new_hp}.",
            ),
        )
    finally:
        cursor.close()

    return {
        "success": True,
        "effect": "consume",
        "object": obj["name"],
        "target": character["name"],
        "healed": max(0, change),
        "damage": max(0, -change),
        "hp_current": new_hp,
        "hp_max": character["hp_max"],
        "message": ((f"{user['name']} uses {obj['name']} on {character['name']}, who"
                     if on_other else f"{user['name']} consumes {obj['name']} and")
                    + (f" recovers {change} HP." if change > 0
                       else f" loses {-change} HP." if change < 0
                       else " feels no change in HP.")
                    + (f" {character['name']} is defeated." if change < 0 and new_hp == 0
                       else "")),
    }


def _transform_consumed(conn, cursor, character, obj, becomes_name, instance_id):
    """Consume one unit of the held instance and ADD the transformed
    object (by definition name) to the character's inventory."""
    transformed = entities.resolve_object_definition(becomes_name, conn=conn)
    if not transformed.get("success"):
        return transformed  # definition misconfigured: fail cleanly

    # Remove exactly one unit of the consumed instance...
    _consume_quantity(conn, character["inventory_id"], instance_id)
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


def _consume_quantity(conn, inventory_id, instance_id):
    """Decrement an instance's quantity by one in an inventory, deleting the
    row when it reaches zero."""
    cursor = conn.cursor()
    try:
        rows = database.execute_and_fetch_all(
            cursor,
            "SELECT quantity FROM inventory_contents "
            "WHERE inventory_id = %s AND instance_id = %s FOR UPDATE",
            (inventory_id, instance_id),
        )
        if not rows:
            return
        quantity = rows[0][0]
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


def _active_fight(conn):
    """The active fight's state, or None. Unlike _read_combat_state_txn this
    never creates the marker, so it is safe to call outside combat."""
    loc = entities.resolve_location()
    marker = entities.resolve_object_definition(COMBAT_TRACKER_NAME, conn=conn)
    if not loc.get("success") or not marker.get("success"):
        return None
    instance = entities.get_instance(
        loc["location"]["inventory_id"], marker["object"]["object_id"], conn=conn)
    state = instance["properties_override"] if instance else {}
    return state if state.get("fight") == "active" else None


def _read_combat_state_txn(conn):
    """Read the fight state using an existing transaction connection."""
    loc = entities.resolve_location()
    if not loc.get("success"):
        return None
    object_id = _combat_marker_object_id(conn=conn)
    marker = _combat_marker_instance(conn, loc["location"]["inventory_id"], object_id)
    return _combat_marker_state(conn, marker)


def _read_combat_state():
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
                    improvised weapon at half damage. Runs through
                    use_object, so the actor must be carrying it.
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

        actor_id, actor_name = _resolve_actor(conn, character, state)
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
        for name, field in ((weapon, "weapon"), (target or other_name, "target")):
            valid = entities.validate_identifier(name, field)
            if not valid["success"]:
                return valid
        result = _use_object(conn, actor_name, weapon, target or other_name,
                             attacking=True)
        if not result.get("success"):
            return result  # a rejected move does not use up the turn

        payload = {key: result[key] for key in (
            "success", "effect", "weapon", "target", "hit", "damage", "rolls",
            "target_hp_current", "target_defeated", "xp_gained", "message")}
        if result["combat"]["ended"]:
            return {**payload, "in_combat": False, "turn": None}

        previous_turn = (state.get("turn") or "").strip()
        # Re-read: the attack may have ended the target's defensive stance.
        _set_turn_state(_read_combat_state_txn(conn), other_name, conn)
        payload.update(in_combat=True, turn=other_name)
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
    return c["character_id"], c["name"]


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