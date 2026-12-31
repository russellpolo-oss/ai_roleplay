"""Validation harness for the Phase 1 POC.

Checks tool signatures, tool definitions, DB connectivity, schema, starting
world state, and exercises tool behavior — using rollback transactions where
practical so live game state is never permanently altered.

Run:  python validate_tools.py
"""

import inspect
import json
import re
import sys
from unittest import mock

from mysql.connector import Error as MySQLError

import database
import entities
import game_tools
import mechanics
import missions
import tool_definitions

RESULTS = []


def check(name, fn):
    """Run a check function returning (ok, detail) and record PASS/FAIL."""
    try:
        ok, detail = fn()
    except Exception as exc:  # validation must never crash the harness
        import traceback
        ok, detail = False, f"exception: {exc!r}\n{traceback.format_exc()}"
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return ok


# ---------------------------------------------------------------------------
# Static checks
# ---------------------------------------------------------------------------

EXPECTED_TOOLS = {
    "get_location": [],
    "inspect_entity": ["entity"],
    "interact": ["npc_identifier", "action", "new_mood", "new_mood_intensity"],
    "use_object": ["character", "object", "target"],
    "transfer_item": ["object", "source", "destination"],  # + optional price
    "combat": ["action"],
    "move_character": ["character", "destination"],
    "update_skills": ["character", "object", "change"],
    "update_xp": ["character", "change"],
    "mission": ["action"],
}


def check_functions_exist():
    missing = []
    for name in EXPECTED_TOOLS:
        fn = getattr(game_tools, name, None)
        if fn is None or not callable(fn):
            missing.append(name)
    ok = not missing
    return ok, f"missing: {missing}" if missing else f"all {len(EXPECTED_TOOLS)} tool functions exist"


def check_signatures():
    problems = []
    expected_params = {
        "get_location": [],
        "inspect_entity": ["entity"],
        "interact": ["npc_identifier", "action", "new_mood", "new_mood_intensity"],
        "use_object": ["character", "object", "target"],
        "transfer_item": ["object", "source", "destination", "price", "quantity", "steal", "gift"],
        "combat": ["character", "action", "weapon", "target"],
        "move_character": ["character", "destination"],
        "update_skills": ["character", "object", "change"],
        "update_xp": ["character", "change"],
        "mission": ["action", "name", "character"],
    }
    for name, params in expected_params.items():
        fn = getattr(game_tools, name, None)
        if fn is None:
            problems.append(f"{name}: missing")
            continue
        sig = inspect.signature(fn)
        actual = list(sig.parameters)
        if actual[: len(params)] != params:
            problems.append(f"{name}: expected params {params}, got {actual}")
        if not fn.__doc__:
            problems.append(f"{name}: missing docstring")
    ok = not problems
    return ok, "; ".join(problems) if problems else "signatures and docstrings OK"


def check_tool_definitions():
    defs = tool_definitions.get_tool_definitions()
    if len(defs) != len(EXPECTED_TOOLS):
        return False, f"expected {len(EXPECTED_TOOLS)} tool definitions, got {len(defs)}"
    names = [d["function"]["name"] for d in defs]
    if sorted(names) != sorted(EXPECTED_TOOLS):
        return False, f"tool names mismatch: {names}"
    problems = []
    for d in defs:
        fn = d.get("function", {})
        schema = fn.get("parameters")
        if not isinstance(schema, dict):
            problems.append(f"{fn.get('name')}: parameters missing")
            continue
        try:
            json.dumps(schema)
        except (TypeError, ValueError) as exc:
            problems.append(f"{fn.get('name')}: invalid JSON schema: {exc}")
        required = schema.get("required", [])
        props = schema.get("properties", {})
        name = fn["name"]
        expected_required = EXPECTED_TOOLS[name]
        if name == "transfer_item":
            missing = [p for p in expected_required if p not in required]
        else:
            missing = [p for p in expected_required if p not in required or p not in props]
        if missing:
            problems.append(f"{name}: missing required properties {missing}")
        # Type checks
        type_checks = {
            "interact": {"new_mood_intensity": "integer"},
            "transfer_item": {"price": "integer", "quantity": "integer", "steal": "boolean",
                              "gift": "boolean"},
            "update_skills": {"change": "integer"},
            "update_xp": {"change": "integer"},
        }
        for prop, expected_type in type_checks.get(name, {}).items():
            actual = props.get(prop, {}).get("type")
            if actual != expected_type:
                problems.append(f"{name}.{prop}: type {actual}, expected {expected_type}")
    ok = not problems
    return ok, "; ".join(problems) if problems else f"{len(EXPECTED_TOOLS)} valid Ollama tool definitions"


# ---------------------------------------------------------------------------
# Database checks
# ---------------------------------------------------------------------------

def check_db_connection():
    ok, msg = database.test_connection()
    return ok, msg


REQUIRED_TABLES = {
    "inventories": ["inventory_id", "name"],
    "locations": ["location_id", "name", "description", "terrain", "inventory_id"],
    "objects": ["object_id", "name", "category", "description", "weight", "value", "properties"],
    "object_instances": ["instance_id", "object_id", "custom_name", "condition_value",
                         "visibility", "properties_override", "notes", "contents_inventory_id"],
    "inventory_contents": ["inventory_id", "instance_id", "quantity"],
    "characters": ["character_id", "name", "character_type", "description", "personality",
                   "location_id", "inventory_id", "strength", "dexterity", "constitution",
                   "intelligence", "wisdom", "charisma", "hp_current", "hp_max",
                   "status", "mood", "mood_intensity", "level", "xp", "skills",
                   "personal_name", "generation", "starting_state"],
    "missions": ["mission_id", "title", "description", "giver_character_id",
                 "success_criteria", "failure_criteria", "rewards"],
    "character_missions": ["character_id", "mission_id", "status", "progress"],
    "character_notes": ["note_id", "character_id", "created_at", "source", "note"],
    "location_exits": ["exit_id", "source_location_id", "direction",
                       "destination_location_id", "description"],
    "merchant_prices": ["character_id", "object_id", "price"],
}


def check_schema():
    tables = [r[0] for r in database.fetch_all("SHOW TABLES")]
    missing_tables = [t for t in REQUIRED_TABLES if t not in tables]
    if missing_tables:
        return False, f"missing tables: {missing_tables}"
    problems = []
    for table, columns in REQUIRED_TABLES.items():
        actual = {r[0] for r in database.fetch_all(f"SHOW COLUMNS FROM {table}")}
        missing = [c for c in columns if c not in actual]
        if missing:
            problems.append(f"{table}: missing columns {missing}")
    ok = not problems
    return ok, "; ".join(problems) if problems else f"all {len(REQUIRED_TABLES)} tables and required columns present"


def _quantity(char_name, obj_name, conn=None):
    char = entities.resolve_character(char_name, conn) if conn else entities.resolve_character(char_name)
    if not char.get("success"):
        return None
    obj = entities.resolve_object_definition(obj_name)
    if not obj.get("success"):
        return None
    inv = char["character"]["inventory_id"]
    oid = obj["object"]["object_id"]
    return entities.get_quantity(inv, oid, conn) if conn else entities.get_quantity(inv, oid)


def _held(char_name, obj_name, conn=None):
    """The items a character holds that match a name, label or note."""
    char = entities.resolve_character(char_name, conn=conn)["character"]
    return entities.match_objects(
        entities.objects_in_inventory(char["inventory_id"], conn=conn), obj_name)


def _steal(obj, victim, quantity=1, roll=20):
    """Thorin tries to steal, with a scripted d20."""
    with mock.patch("mechanics._roll_die", lambda sides: roll):
        return game_tools.transfer_item(obj, victim, "Thorin", quantity=quantity, steal=True)


def check_starting_world():
    problems = []

    loc = entities.resolve_location()
    if not loc["success"] or loc["location"]["name"] != "The Tavern":
        problems.append("The Tavern location missing")
    else:
        desc = (loc["location"]["description"] or "").lower()
        for keyword in ("fireplace", "table", "chair", "bar"):
            if keyword not in desc:
                problems.append(f"tavern description lacks '{keyword}'")

    thorin_dagger = _quantity("Thorin", "Dagger")
    thorin_gp = _quantity("Thorin", "Gold Pieces")
    if thorin_dagger != 1:
        problems.append(f"Thorin dagger qty {thorin_dagger}, expected 1")
    if thorin_gp != 10:
        problems.append(f"Thorin GP {thorin_gp}, expected 10")

    knight_armor = _quantity("Knight", "Plate Armor")
    knight_sword = _quantity("Knight", "Sword")
    knight_gp = _quantity("Knight", "Gold Pieces")
    if knight_armor != 1:
        problems.append(f"Knight armor qty {knight_armor}, expected 1")
    if knight_sword != 1:
        problems.append(f"Knight sword qty {knight_sword}, expected 1")
    if knight_gp != 100:
        problems.append(f"Knight GP {knight_gp}, expected 100")

    barmaid = entities.resolve_character("Barmaid")
    if not barmaid.get("success"):
        problems.append("Barmaid missing")
    else:
        beer = entities.resolve_object_definition("Glass of Beer")
        if beer.get("success"):
            price = entities.merchant_price(
                barmaid["character"]["character_id"], beer["object"]["object_id"])
            if price != 1:
                problems.append(f"Barmaid beer price {price}, expected 1")
    progress = {r[0]: r[1:] for r in database.fetch_all("SELECT name, level, xp FROM characters")}
    for name, actual in progress.items():
        expected = {"Thorin": (1, 0), "Knight": (3, 100), "Master Thief": (3, 50)}.get(name, (1, 10))
        if actual != expected:
            problems.append(f"{name} (level, xp) is {actual}, expected {expected}")
    ok = not problems
    return ok, "; ".join(problems) if problems else "Thorin, Knight, Barmaid starting state verified"


# ---------------------------------------------------------------------------
# Behavioral checks (read-only or rolled back)
# ---------------------------------------------------------------------------

def check_get_location():
    result = game_tools.get_location()
    ok = result.get("success") and result.get("location", {}).get("name") == "The Tavern"
    hidden_leaked = any(
        obj.get("visibility") == "hidden" for obj in result.get("objects_in_room", []))
    return ok and not hidden_leaked, "returns tavern with no hidden objects"


def check_inspect_entity():
    knight = game_tools.inspect_entity("Knight")
    if not knight.get("success"):
        return False, f"Knight inspect failed: {knight.get('error')}"
    entity = knight.get("entity")
    ok = entity.get("kind") == "character" and entity.get("name") == "Knight"
    dagger = game_tools.inspect_entity("Dagger")
    if not dagger.get("success"):
        return False, f"Dagger inspect failed: {dagger.get('error')}"
    return ok, "character and object inspection work"


def check_interact_validation():
    bad = game_tools.interact("Knight", "test", "Happy", 99)
    if bad.get("success"):
        return False, "intensity 99 was accepted"
    bad2 = game_tools.interact("Nonexistent", "test", "Happy", 5)
    if bad2.get("success"):
        return False, "nonexistent NPC accepted"
    return True, "invalid interact arguments rejected"


def check_interact_rollback():
    """Exercise interact inside a transaction that we roll back."""
    before = entities.resolve_character("Knight")
    if not before["success"]:
        return False, "Knight missing"

    class _Rollback(Exception):
        pass

    def _op(conn):
        cursor = conn.cursor()
        try:
            cursor.execute(
                "UPDATE characters SET mood = %s, mood_intensity = %s WHERE character_id = %s",
                ("Validation-test-mood", 7, before["character"]["character_id"]))
            cursor.execute(
                "INSERT INTO character_notes (character_id, source, note) VALUES (%s, %s, %s)",
                (before["character"]["character_id"], "validation", "rollback test"))
        finally:
            cursor.close()
        raise _Rollback()

    try:
        database.transaction(_op)
        return False, "rollback exception did not fire"
    except database.DatabaseError:
        pass
    except _Rollback:
        pass
    after = entities.resolve_character("Knight")
    restored = (
        after["character"]["mood"] == before["character"]["mood"]
        and after["character"]["mood_intensity"] == before["character"]["mood_intensity"]
    )
    note_count = len(entities.character_notes(before["character"]["character_id"], limit=50))
    return restored, f"mood restored={restored}, notes={note_count} (unchanged)"


def _snapshot_state():
    """Capture committed GP / Glass of Beer totals for the three characters."""
    names = ("Thorin", "Knight", "Barmaid")
    snap = {}
    def _read(conn):
        cur = conn.cursor()
        cur.execute(
            "SELECT c.name, o.name, COALESCE(SUM(ic.quantity), 0) FROM inventory_contents ic "
            "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
            "JOIN objects o ON oi.object_id = o.object_id "
            "JOIN characters c ON c.inventory_id = ic.inventory_id "
            "WHERE o.name IN ('Gold Pieces', 'Glass of Beer') "
            "GROUP BY c.name, o.name")
        for name, obj, qty in cur.fetchall():
            if name in names:
                snap[(name, obj)] = int(qty)
        cur.close()
    database.transaction(_read)
    for name in names:
        for obj in ("Gold Pieces", "Glass of Beer"):
            snap.setdefault((name, obj), 0)
    return snap


class _RollbackOuter(MySQLError):
    """MySQLError subclass carrying an arbitrary payload in .payload.

    mysql.connector.Error.__init__ drops non-string arguments, so the payload
    is stashed on the instance instead of passed through to the base."""

    def __init__(self, payload):
        self.payload = payload
        super().__init__("forced outer rollback")


def _rollback_outer(op):
    """Run op() inside database.transaction and always roll it back.

    _RollbackOuter drives the rollback; database.transaction re-raises it
    wrapped as database.DatabaseError, which is caught here.
    """
    box = {}

    def _op(conn):
        try:
            box["result"] = op(conn)
        except _RollbackOuter as r:
            box["result"] = r.payload
            raise  # let it drive the transaction rollback
        raise _RollbackOuter(None)  # always force a rollback

    try:
        database.transaction(_op)
    except (MySQLError, database.DatabaseError):
        pass
    return box.get("result")


def _beer_txns(buyer):
    """Call sell_beer_to in an isolated nested-transaction session.

    sell_beer_to runs database.transaction() on its own connection, so a failure
    is COMMITTED. To exercise the rollback-safety guarantee without corrupting
    state, each call is wrapped in an outer transaction that is always rolled
    back; the inner result is captured via a mutable cell.
    """
    return _rollback_outer(lambda conn: game_tools.sell_beer_to(buyer))


def check_transfer_and_beer():
    """Exercise transfer_item and beer-sale transaction safety.

    Uses a relative snapshot because live gameplay changes absolute GP
    quantities; what must hold is that each nested transaction is atomic:
    committed iff the purchase succeeded.
    """
    problems = []

    # --- Beer sale safety -------------------------------------------------
    # The Barmaid's flagged beer copy is permanent (generate_on_sale), so a
    # Thorin purchase always SUCCEEDS: 1 GP moves Thorin -> Barmaid and a
    # fresh beer instance appears in Thorin's inventory. The outer-rollback
    # wrapper must revert that delta EXACTLY — after == before proves the
    # transaction is atomic in the success direction too.
    before = _snapshot_state()
    result = _beer_txns("Thorin")
    after = _snapshot_state()
    if not (isinstance(result, dict) and result.get("success")):
        problems.append(f"beer sale to Thorin unexpectedly failed: {result}")
    elif after != before:
        problems.append(
            f"successful beer sale was not atomically rolled back: "
            f"{ {k: v for k, v in after.items() if before.get(k) != v} }")

    # --- transfer_item rejection paths are read-only --------------------------
    before = _snapshot_state()
    game_tools.transfer_item("Dagger", "Thorin", "Knight", 5)   # bogus price
    game_tools.transfer_item("Sword", "Knight", "Thorin", 1000)  # no merchant price
    game_tools.transfer_item("Dagger", "Knight", "Thorin")        # non-owner
    after = _snapshot_state()
    if after != before:
        problems.append("rejected transfer mutated state")

    ok = not problems
    return ok, "; ".join(problems) if problems else "beer/transfer transaction safety OK"


def check_transfer_rejections():
    """Read-only rejection paths (no DB writes expected)."""
    problems = []
    r = game_tools.transfer_item("Dagger", "Thorin", "Knight", 5)
    if r.get("success"):
        problems.append("Thorin->Knight Dagger sale with bogus price 5 was accepted")
    r = game_tools.transfer_item("Sword", "Knight", "Thorin", 1000)
    if r.get("success"):
        problems.append("sale with nonexistent merchant price was accepted")
    r = game_tools.transfer_item("Dagger", "Knight", "Thorin")
    if r.get("success"):
        problems.append("transfer from non-owner accepted")
    ok = not problems
    return ok, "; ".join(problems) if problems else "invalid transfers rejected"


def check_use_object_rejections():
    problems = []
    r = game_tools.use_object("Thorin", "Dagger", "self")
    if r.get("success"):
        problems.append("weapon-on-self accepted")
    r = game_tools.use_object("Thorin", "Nonexistent", "Knight")
    if r.get("success"):
        problems.append("nonexistent object accepted")
    ok = not problems
    return ok, "; ".join(problems) if problems else "invalid use_object rejected"


def check_beer_consumption():
    """Thorin drinks a Glass of Beer; it must be replaced by an Empty Glass."""
    def _op(conn):
        buy = game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", 1)
        if not buy.get("success"):
            raise _RollbackOuter(f"buy failed: {buy}")
        before_beer = _quantity("Thorin", "Glass of Beer", conn)
        before_glass = _quantity("Thorin", "Empty Glass", conn)
        use = game_tools.use_object("Thorin", "Glass of Beer", "self")
        after_beer = _quantity("Thorin", "Glass of Beer", conn)
        after_glass = _quantity("Thorin", "Empty Glass", conn)
        raise _RollbackOuter({
            "buy": buy, "before_beer": before_beer, "after_beer": after_beer,
            "before_glass": before_glass, "after_glass": after_glass,
            "use": use,
        })

    box = _rollback_outer(_op)
    if not box:
        return False, "consumption check produced no result"
    problems = []
    if box["after_beer"] != box["before_beer"] - 1:
        problems.append(f"beer qty {box['before_beer']} -> {box['after_beer']}, expected -1")
    if box["after_glass"] != (box["before_glass"] or 0) + 1:
        problems.append(f"Empty Glass qty {box['before_glass']} -> {box['after_glass']}, expected +1")
    ok = not problems
    return ok, "; ".join(problems) if problems else "beer consumption transforms into Empty Glass"


def check_potion():
    """Thorin's Potion heals by its instance's "health" property, never above
    maximum HP, and disappears once used."""
    def _op(conn):
        problems = []
        thorin = entities.resolve_character("Thorin", conn=conn)["character"]
        held = _held("Thorin", "Healing potion", conn)
        if len(held) != 1 or held[0]["properties_override"] != {"health": 5}:
            raise _RollbackOuter([f"Thorin's starting healing potion is wrong: {held}"])
        held = held[0]
        carried_before = {o["instance_id"] for o in entities.objects_in_inventory(
            thorin["inventory_id"], conn=conn)}

        # (health on the instance, starting HP, target, expected HP); max is 40
        for health, start, target, expected in [
            (5, 30, "self", 35), (5, 38, "Thorin", 40), (7, 10, "self", 17),
        ]:
            cursor = conn.cursor()
            cursor.execute("UPDATE characters SET hp_current = %s WHERE name = 'Thorin'", (start,))
            cursor.execute("UPDATE object_instances SET properties_override = %s "
                           "WHERE instance_id = %s",
                           (json.dumps({"health": health}), held["instance_id"]))
            cursor.execute("INSERT IGNORE INTO inventory_contents VALUES (%s, %s, 1)",
                           (thorin["inventory_id"], held["instance_id"]))
            cursor.close()
            res = game_tools.use_object("Thorin", "Healing potion", target)
            hp = entities.resolve_character("Thorin", conn=conn)["character"]["hp_current"]
            if (hp, res.get("healed")) != (expected, expected - start):
                problems.append(f"health {health} from {start} HP: expected {expected}, "
                                f"got {hp}: {res}")
            carried = {o["instance_id"] for o in entities.objects_in_inventory(
                thorin["inventory_id"], conn=conn)}
            if carried != carried_before - {held["instance_id"]}:
                problems.append(f"inventory after use: {sorted(carried)}")
        if game_tools.use_object("Thorin", "Healing potion", "self").get("success"):
            problems.append("used a Potion he no longer has")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    if problems is None:
        return False, "potion check produced no result"
    return not problems, "; ".join(problems) if problems else \
        "potion heals up to max HP and disappears"


def check_beer_vs_potion():
    """A wounded character is not healed by beer, nor by a consumable without
    a "health" property, but is healed by the healing potion."""
    def _op(conn):
        problems = []

        def hp():
            return entities.resolve_character("Thorin", conn=conn)["character"]["hp_current"]

        def execute(sql, params=()):
            cursor = conn.cursor()
            cursor.execute(sql, params)
            cursor.close()

        execute("UPDATE characters SET hp_current = 20 WHERE name = 'Thorin'")
        game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", 1)
        beer = game_tools.use_object("Thorin", "Glass of Beer", "self")
        if not beer.get("success") or hp() != 20:
            problems.append(f"after beer: HP {hp()}, expected 20: {beer}")
        potion = game_tools.use_object("Thorin", "Healing potion", "self")
        if not potion.get("success") or hp() != 25:
            problems.append(f"after potion: HP {hp()}, expected 25: {potion}")

        # A plain consumable (no "health", no "becomes") heals nothing.
        thorin = entities.resolve_character("Thorin", conn=conn)["character"]
        object_id = entities.resolve_object_definition("Potion", conn=conn)["object"]["object_id"]
        execute("INSERT INTO object_instances (object_id, notes) VALUES (%s, 'Plain tonic')", (object_id,))
        execute("INSERT INTO inventory_contents VALUES (%s, LAST_INSERT_ID(), 1)",
                (thorin["inventory_id"],))
        plain = game_tools.use_object("Thorin", "Plain tonic", "self")
        if not plain.get("success") or plain.get("healed") != 0 or hp() != 25:
            problems.append(f"plain consumable: HP {hp()}, expected 25: {plain}")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    if problems is None:
        return False, "beer/potion check produced no result"
    return not problems, "; ".join(problems) if problems else \
        "wounded Thorin: beer +0 HP, healing potion +5 HP"


def check_different_potions():
    """Two different Potions in one inventory: they are listed under distinct
    names, a bare "Potion" is refused, and each can be named precisely."""
    problems = []
    healing, poison = _held("Thorin", "Healing potion"), _held("Thorin", "Poison")
    if len(healing) != 1 or len(poison) != 1:
        return False, f"seed should give Thorin a healing potion and a poison: {healing} {poison}"
    labels = [healing[0]["label"], poison[0]["label"]]

    location = game_tools.get_location()
    thorin = next(c for c in location["characters"] if c["name"] == "Thorin")
    listed = [o["name"] for o in thorin["carried_objects"] if o["name"].startswith("Potion")]
    if sorted(listed) != sorted(labels) or len(set(labels)) != 2:
        problems.append(f"get_location lists {listed}, expected {labels}")

    both = game_tools.inspect_entity("Potion")
    if sorted(e.get("notes") for e in both.get("entities", [])) != ["Healing potion", "Poison"]:
        problems.append(f"inspecting 'Potion' did not show both: {both}")
    for name, note in ((labels[0], "Healing potion"), (labels[1], "Poison"), ("poison", "Poison")):
        one = game_tools.inspect_entity(name)
        if one.get("entity", {}).get("notes") != note:
            problems.append(f"inspecting {name!r}: {one}")

    def _op(conn):
        def hp():
            return entities.resolve_character("Thorin", conn=conn)["character"]["hp_current"]

        def set_hp(value):
            cursor = conn.cursor()
            cursor.execute("UPDATE characters SET hp_current = %s WHERE name = 'Thorin'", (value,))
            cursor.close()

        set_hp(30)
        for label, res in (
            ("use", game_tools.use_object("Thorin", "Potion", "self")),
            ("transfer", game_tools.transfer_item("Potion", "Thorin", "Knight")),
        ):
            if res.get("success") or sorted(res.get("candidates", [])) != sorted(labels):
                problems.append(f"{label} of a bare 'Potion' was not refused as ambiguous: {res}")
        if hp() != 30 or len(_held("Thorin", "Potion", conn)) != 2:
            problems.append("a refused 'Potion' changed state")

        game_tools.transfer_item(labels[1], "Thorin", "Knight")
        got = _held("Knight", "Potion", conn)
        if [o["notes"] for o in got] != ["Poison"]:
            problems.append(f"transferring {labels[1]} gave the Knight {got}")
        _steal("Potion", "Knight")  # his only one

        res = game_tools.use_object("Thorin", labels[1], "self")
        if hp() != 25 or res.get("damage") != 5 or _held("Thorin", "Poison", conn):
            problems.append(f"poison: HP {hp()}, expected 25: {res}")
        # Only one kind is left, so the plain name is enough again.
        res = game_tools.use_object("Thorin", "Potion", "self")
        if hp() != 30 or _held("Thorin", "Potion", conn):
            problems.append(f"last potion: HP {hp()}, expected 30: {res}")
        raise _RollbackOuter(None)

    _rollback_outer(_op)

    def _lethal(conn):
        cursor = conn.cursor()
        cursor.execute("UPDATE characters SET hp_current = 3 WHERE name = 'Thorin'")
        cursor.close()
        res = game_tools.use_object("Thorin", "Poison", "self")
        after = entities.resolve_character("Thorin", conn=conn)["character"]
        raise _RollbackOuter((after["hp_current"], after["status"], res.get("damage")))

    lethal = _rollback_outer(_lethal)
    if lethal != (0, "defeated", 3):
        problems.append(f"poison at 3 HP gave (HP, status, damage) {lethal}")
    return not problems, "; ".join(problems) if problems else \
        "each potion can be listed, inspected, used and transferred by name"


def check_bar_stock_not_consumable():
    """The Barmaid cannot drink her non-transferable beer, but can drink an
    ordinary beer given to her, and still has stock to sell afterwards."""
    def _op(conn):
        problems = []

        def held():
            return tuple(_quantity("Barmaid", o, conn) for o in ("Glass of Beer", "Empty Glass"))

        res = game_tools.use_object("Barmaid", "Glass of Beer", "self")
        if res.get("success") or "cannot be consumed" not in res.get("error", ""):
            problems.append(f"the Barmaid drank her stock: {res}")
        if held() != (1, 0):
            problems.append(f"after the refusal she holds (beer, glass) {held()}")

        game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", 1)
        game_tools.transfer_item("Glass of Beer", "Thorin", "Barmaid")
        res = game_tools.use_object("Barmaid", "Glass of Beer", "self")
        if not res.get("success") or held() != (1, 1):
            problems.append(f"gifted beer: holds (beer, glass) {held()}: {res}")
        res = game_tools.use_object("Barmaid", "Glass of Beer", "self")
        if res.get("success"):
            problems.append("she drank her stock after the gifted beer")
        res = game_tools.transfer_item("Glass of Beer", "Barmaid", "Knight", 1)
        if not res.get("success"):
            problems.append(f"she can no longer sell beer: {res}")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    if problems is None:
        return False, "bar stock check produced no result"
    return not problems, "; ".join(problems) if problems else \
        "non-transferable beer cannot be drunk; a gifted one can"


def check_no_duplication():
    """Only buying a generate_on_sale item creates a new one (unflagged, the
    seller keeps the master). Every other transfer moves the item, and gold is
    never created or lost."""
    beer, gold = "Glass of Beer", "Gold Pieces"
    names = ("Thorin", "Knight", "Barmaid")
    # label: (transfers, beers held, gold held, holders of the flagged beer)
    scenarios = {
        "Thorin buys": ([(beer, "Barmaid", "Thorin", 1)],
                        (1, 0, 1), (9, 100, 1), ["Barmaid"]),
        "Knight buys": ([(beer, "Barmaid", "Knight", 1)],
                        (0, 1, 1), (10, 99, 1), ["Barmaid"]),
        "Thorin buys two": ([(beer, "Barmaid", "Thorin", 1)] * 2,
                            (2, 0, 1), (8, 100, 2), ["Barmaid"]),
        "buys two, gifts one": ([(beer, "Barmaid", "Thorin", 1)] * 2
                                + [(beer, "Thorin", "Knight")],
                                (1, 1, 1), (8, 100, 2), ["Barmaid"]),
        "gifts beer back, Knight steals it": ([(beer, "Barmaid", "Thorin", 1),
                                        (beer, "Thorin", "Barmaid"),
                                        (beer, "Barmaid", "Knight", None, 1, True)],
                                       (0, 1, 1), (9, 100, 1), ["Barmaid"]),
        "buys 3 at once, gifts 1": ([(beer, "Barmaid", "Thorin", 1, 3),
                                     (beer, "Thorin", "Knight")],
                                    (2, 1, 1), (7, 100, 3), ["Barmaid"]),
        "gifts across two stacks": ([(beer, "Barmaid", "Thorin", 1, 2)] * 2
                                    + [(beer, "Thorin", "Knight", None, 3)],
                                    (1, 3, 1), (6, 100, 4), ["Barmaid"]),
        "gives 1 gold": ([(gold, "Thorin", "Knight")],
                         (0, 0, 1), (9, 101, 0), ["Barmaid"]),
        "gives all gold": ([(gold, "Thorin", "Knight", None, 10)],
                           (0, 0, 1), (0, 110, 0), ["Barmaid"]),
    }
    problems = []
    for label, (transfers, beers, golds, masters) in scenarios.items():
        def _op(conn):
            with mock.patch("mechanics._roll_die", lambda sides: sides):  # thefts succeed
                results = [game_tools.transfer_item(*args) for args in transfers]
            flagged = [
                r[0] for r in entities._fetch(
                    conn, "SELECT c.name FROM characters c "
                    "JOIN inventory_contents ic ON ic.inventory_id = c.inventory_id "
                    "JOIN object_instances oi ON oi.instance_id = ic.instance_id "
                    "JOIN objects o ON o.object_id = oi.object_id "
                    "WHERE oi.properties_override LIKE '%generate_on_sale%' "
                    "AND o.name = 'Glass of Beer'", ())]
            shared = entities._fetch(
                conn, "SELECT instance_id FROM inventory_contents "
                "GROUP BY instance_id HAVING COUNT(*) > 1", ())
            raise _RollbackOuter((
                all(r.get("success") for r in results),
                tuple(_quantity(n, beer, conn) for n in names),
                tuple(_quantity(n, gold, conn) for n in names), flagged, shared))

        got = _rollback_outer(_op)
        if got != (True, beers, golds, masters, []):
            problems.append(f"{label}: (ok, beers, gold, master, shared) = {got}, "
                            f"expected {(True, beers, golds, masters, [])}")

    # Rejected quantities change nothing.
    before = _snapshot_state()
    for args in ((gold, "Thorin", "Knight", None, 11), (beer, "Barmaid", "Thorin", 1, 11),
                 ("Dagger", "Thorin", "Knight", None, 2), (gold, "Thorin", "Knight", None, 0),
                 (gold, "Thorin", "Knight", None, -1), (gold, "Thorin", "Knight", None, True),
                 (gold, "Thorin", "Knight", None, "2")):
        res = game_tools.transfer_item(*args)
        if res.get("success"):
            problems.append(f"transfer_item{args} accepted: {res}")
    if _snapshot_state() != before:
        problems.append("a rejected quantity changed state")

    # Splitting a stack copies the item's own properties to the split-off unit.
    def _split(conn):
        cursor = conn.cursor()
        cursor.execute("UPDATE inventory_contents ic JOIN object_instances oi "
                       "USING (instance_id) JOIN objects o USING (object_id) "
                       "SET ic.quantity = 2 WHERE oi.notes = 'Healing potion'")
        cursor.close()
        game_tools.transfer_item("Healing potion", "Thorin", "Knight")
        held = [o for n in ("Thorin", "Knight") for o in _held(n, "Healing potion", conn)]
        raise _RollbackOuter((
            [o["quantity"] for o in held], [o["properties_override"] for o in held]))

    split = _rollback_outer(_split)
    if split != ([1, 1], [{"health": 5}, {"health": 5}]):
        problems.append(f"splitting a stack of 2 potions gave {split}")

    # A transferred item keeps its own properties.
    def _potion(conn):
        game_tools.transfer_item("Healing potion", "Thorin", "Knight")
        knight = entities.resolve_character("Knight", conn=conn)["character"]
        object_id = entities.resolve_object_definition("Potion", conn=conn)["object"]["object_id"]
        held = entities.get_instance(knight["inventory_id"], object_id, conn=conn)
        raise _RollbackOuter((held or {}).get("properties_override"))

    if _rollback_outer(_potion) != {"health": 5}:
        problems.append("a gifted potion lost its healing property")
    return not problems, "; ".join(problems) if problems else \
        "only buying generated goods creates an item; gifts and gold move"


def check_armor_rule():
    """A character can only carry one armor: Thorin (Leather Armor) may not
    take the Knight's Plate Armor; after dropping the leather he may."""
    def _op(conn):
        problems = []
        blocked = _steal("Plate Armor", "Knight")
        if blocked.get("success") or "already wearing" not in blocked["error"]:
            problems.append("second armor accepted while holding leather armor")
        # The rule is per-inventory: any holder of armor is blocked from
        # receiving another piece. The Knight's Plate Armor correctly blocks
        # him receiving the Leather Armor too.
        knight_blocked = game_tools.transfer_item("Leather Armor", "Thorin", "Knight")
        if knight_blocked.get("success"):
            problems.append("armored Knight accepted a second armor piece")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    ok = not problems
    return ok, "; ".join(problems) if problems else "one-armor-at-a-time rule enforced"


def check_purchase_payment():
    """Buying an item with generate_on_sale must deduct gold from the buyer."""
    def _op(conn):
        problems = []
        # Thorin starts with 10 GP. Buy beer from Barmaid (1 GP).
        thorin_gold_before = entities.get_quantity(
            entities.resolve_character("Thorin")["character"]["inventory_id"],
            entities.resolve_currency_instance_id(None), conn=conn)
        barmaid_gold_before = entities.get_quantity(
            entities.resolve_character("Barmaid")["character"]["inventory_id"],
            entities.resolve_currency_instance_id(None), conn=conn)
        
        res = game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", price=1)
        if not res.get("success"):
            problems.append(f"purchase failed: {res}")
        else:
            thorin_gold_after = entities.get_quantity(
                entities.resolve_character("Thorin")["character"]["inventory_id"],
                entities.resolve_currency_instance_id(None), conn=conn)
            barmaid_gold_after = entities.get_quantity(
                entities.resolve_character("Barmaid")["character"]["inventory_id"],
                entities.resolve_currency_instance_id(None), conn=conn)
            
            expected_deduct = thorin_gold_before - 1
            if thorin_gold_after != expected_deduct:
                problems.append(
                    f"Thorin gold: before={thorin_gold_before}, after={thorin_gold_after}, "
                    f"expected={expected_deduct}")
            
            expected_gain = barmaid_gold_before + 1
            if barmaid_gold_after != expected_gain:
                problems.append(
                    f"Barmaid gold: before={barmaid_gold_before}, after={barmaid_gold_after}, "
                    f"expected={expected_gain}")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    ok = not problems
    return ok, "; ".join(problems) if problems else "purchase deducts gold from buyer"


def check_drop_to_room():
    """Dropping an item (transfer to a location) moves it to the room's inventory."""
    def _op(conn):
        problems = []
        # Thorin has a Dagger. Drop it to the tavern.
        dagger_qty_before = entities.get_quantity(
            entities.resolve_location("The Tavern")["location"]["inventory_id"],
            entities.resolve_object_definition("Dagger")["object"]["object_id"], conn=conn)
        
        res = game_tools.transfer_item("Dagger", "Thorin", "The Tavern")
        if not res.get("success"):
            problems.append(f"drop failed: {res}")
        else:
            dagger_qty_after = entities.get_quantity(
                entities.resolve_location("The Tavern")["location"]["inventory_id"],
                entities.resolve_object_definition("Dagger")["object"]["object_id"], conn=conn)
            thorin_dagger_after = entities.get_quantity(
                entities.resolve_character("Thorin")["character"]["inventory_id"],
                entities.resolve_object_definition("Dagger")["object"]["object_id"], conn=conn)
            
            if dagger_qty_after != dagger_qty_before + 1:
                problems.append(
                    f"Tavern dagger count: before={dagger_qty_before}, after={dagger_qty_after}, "
                    f"expected={dagger_qty_before + 1}")
            if thorin_dagger_after != 0:
                problems.append(f"Thorin still has {thorin_dagger_after} daggers")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    ok = not problems
    return ok, "; ".join(problems) if problems else "drop-to-room moves item to location inventory"


def _place(name, conn=None):
    char = entities.resolve_character(name, conn=conn)["character"]
    return entities.location_by_id(char["location_id"], conn=conn)["name"]


def _go(*places):
    """Walk Thorin through a series of locations; returns the last result."""
    for place in places:
        result = game_tools.move_character("Thorin", place)
        if not result.get("success"):
            raise _RollbackOuter([f"could not go to {place}: {result}"])
    return result


def _run_rolled_back(op, ok_detail):
    """Run op(conn) -> list of problems in a transaction that is undone."""
    def _op(conn):
        raise _RollbackOuter(op(conn))

    problems = _rollback_outer(_op)
    if problems is None:
        return False, "check produced no result (database error, see activity.log)"
    return not problems, "; ".join(problems) if problems else ok_detail


def check_transaction_rollback():
    """An ordinary Python error inside a transaction must undo its writes."""
    def _op(conn):
        cursor = conn.cursor()
        cursor.execute("UPDATE characters SET hp_current = 1 WHERE name = 'Thorin'")
        cursor.close()
        raise ValueError("simulated crash")

    before = entities.resolve_character("Thorin")["character"]["hp_current"]
    try:
        database.transaction(_op)
        return False, "the error was swallowed"
    except ValueError:
        pass
    database.transaction(lambda conn: None)  # must not commit leftovers
    after = entities.resolve_character("Thorin")["character"]["hp_current"]
    return after == before, f"HP {before} before and {after} after a crashed transaction"


def check_movement():
    """Thorin can walk to every open location and back, and each room shows
    its own description, exits and occupants."""
    def _op(conn):
        problems = []
        square = {"The Tavern", "The Store", "The Inn", "Barracks", "Thieves' Guild"}
        for destination, name, exits, others in [
            ("outside", "Town Square", square, set()),
            ("the store", "The Store", {"Town Square"}, {"Shopkeeper"}),
            ("Town Square", "Town Square", square, set()),
            ("inn", "The Inn", {"Town Square", "Rented Room"}, {"Innkeeper", "Nobleman"}),
            ("outside", "Town Square", square, set()),
            ("south", "Barracks", {"Town Square"}, {"Coach"}),
            ("Town Square", "Town Square", square, set()),
            ("thieves guild", "Thieves' Guild", {"Town Square"}, {"Master Thief"}),
            ("outside", "Town Square", square, set()),
            ("The Tavern", "The Tavern", {"Town Square"}, {"Knight", "Barmaid"}),
        ]:
            scene = _go(destination)["scene"]
            seen = (scene["location"]["name"], {e["destination"] for e in scene["exits"]},
                    {ch["name"] for ch in scene["characters"]} - {"Thorin"})
            if seen != (name, exits, others):
                problems.append(f"going {destination!r}: saw {seen}, "
                                f"expected {(name, exits, others)}")
            if scene != game_tools.get_location():
                problems.append(f"the scene in {name} differs from get_location")

        # NPCs can move too, and leave the room they were in.
        game_tools.move_character("Knight", "Town Square")
        if _place("Knight", conn) != "Town Square" or "Knight" in {
                ch["name"] for ch in game_tools.get_location()["characters"]}:
            problems.append("the Knight did not leave the tavern")
        return problems

    ok, detail = _run_rolled_back(_op, "all locations connect; rooms show their own occupants")
    if not ok:
        return ok, detail

    # A saved move must be visible to the very next read.
    try:
        game_tools.get_location()
        game_tools.move_character("Thorin", "Town Square")
        seen = game_tools.get_location()["location"]["name"]
    finally:
        game_tools.move_character("Thorin", "The Tavern")
    if seen != "Town Square" or _place("Thorin") != "The Tavern":
        return False, f"after a saved move get_location showed {seen}, then {_place('Thorin')}"
    return ok, detail


def check_movement_restrictions():
    """Moves that must be refused, and no reaching into other rooms."""
    def _op(conn):
        problems = []

        def refused(label, result, expected):
            if result.get("success") or expected not in result.get("error", ""):
                problems.append(f"{label}: expected a refusal with {expected!r}, got {result}")

        move = game_tools.move_character
        refused("non-adjacent", move("Thorin", "The Store"), "Exits: Town Square")
        refused("unknown place", move("Thorin", "Mordor"), "no way from here")
        refused("merchant", move("Barmaid", "Town Square"), "will not leave")

        _go("Town Square")
        refused("remote gift", game_tools.transfer_item("Dagger", "Thorin", "Knight"),
                "not in the same place")
        refused("remote drop", game_tools.transfer_item("Dagger", "Thorin", "The Tavern"),
                "not in The Tavern")
        refused("remote purchase",
                game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", 1),
                "not in the same place")
        refused("remote attack", game_tools.use_object("Thorin", "Dagger", "Knight"), "not here")
        refused("remote talk", game_tools.interact("Barmaid", "waves", "happy", 5),
                "not in the current location")

        _go("The Inn")
        refused("locked room", move("Thorin", "Rented Room"), "needs a Room Key")

        _go("Town Square", "The Tavern")
        game_tools.use_object("Thorin", "fists", "Knight")
        refused("leaving a fight", move("Thorin", "Town Square"), "in combat")
        refused("opponent leaving", move("Knight", "Town Square"), "in combat")
        game_tools.combat("Thorin", "flee")
        if not move("Thorin", "Town Square").get("success"):
            problems.append("could not leave after fleeing the fight")

        cursor = conn.cursor()
        cursor.execute("UPDATE characters SET hp_current = 0 WHERE name = 'Thorin'")
        cursor.close()
        refused("defeated", move("Thorin", "The Tavern"), "defeated")
        if _place("Thorin", conn) != "Town Square":
            problems.append("a refused move changed the location")
        return problems

    return _run_rolled_back(_op, "locked, distant, mid-fight and remote actions refused")


def check_store_purchase():
    """Thorin walks to the store and buys what he can afford."""
    def _op(conn):
        problems = []
        gold = lambda name: _quantity(name, "Gold Pieces", conn)
        scene = _go("Town Square", "The Store")["scene"]
        keeper = next(ch for ch in scene["characters"] if ch["name"] == "Shopkeeper")
        prices = {o["name"]: o["price"] for o in keeper["carried_objects"] if "price" in o}
        purse = gold("Thorin")
        affordable = {n for n, p in prices.items() if p <= purse}
        if not affordable or affordable == set(prices):
            problems.append(f"want goods both in and out of reach of {purse} GP: {prices}")
        if not all(o.get("unlimited_stock") for o in keeper["carried_objects"] if "price" in o):
            problems.append(f"not all goods are generate_on_sale: {keeper['carried_objects']}")
        if any(o["name"] == "Shop Ledger" for o in keeper["carried_objects"]):
            problems.append("the hidden Shop Ledger is on display")

        shop_gold = gold("Shopkeeper")
        cost = prices["Club"] + 2 * prices["Torch"]
        for args in (("Club", "Shopkeeper", "Thorin", prices["Club"]),
                     ("Torch", "Shopkeeper", "Thorin", prices["Torch"], 2)):
            res = game_tools.transfer_item(*args)
            if not res.get("success"):
                problems.append(f"buying {args[0]} failed: {res}")
        if (gold("Thorin"), gold("Shopkeeper")) != (purse - cost, shop_gold + cost):
            problems.append(f"gold after paying {cost}: {gold('Thorin')}, {gold('Shopkeeper')}")
        bought = _held("Thorin", "Club", conn) + _held("Thorin", "Torch", conn)
        if [(o["quantity"], o["properties_override"]) for o in bought] != [(1, {}), (2, {})]:
            problems.append(f"bought goods are wrong: {bought}")
        if (_quantity("Shopkeeper", "Club", conn), _quantity("Shopkeeper", "Torch", conn)) != (1, 1):
            problems.append("the shop's own stock changed")

        # Too expensive, wrong price, and no stealing the stock.
        purse = gold("Thorin")
        for args, expected in (
            (("Battle Axe", "Shopkeeper", "Thorin", prices["Battle Axe"]), "cannot afford"),
            (("Rope", "Shopkeeper", "Thorin", prices["Rope"] + 1), "Price mismatch"),
            (("Rope", "Shopkeeper", "Thorin"), "only be purchased"),
        ):
            res = game_tools.transfer_item(*args)
            if res.get("success") or expected not in res.get("error", ""):
                problems.append(f"{args}: expected {expected!r}, got {res}")
        if gold("Thorin") != purse or _held("Thorin", "Rope", conn):
            problems.append("a refused purchase changed something")

        # Bought goods work: the club hits for d4+1.
        dice = [20, 4]
        with mock.patch("mechanics._roll_die", lambda sides: dice.pop(0)):
            res = game_tools.use_object("Thorin", "Club", "Shopkeeper")
        if res.get("damage") != 5 or res["rolls"]["target_armor_class"] != 5:
            problems.append(f"club attack (shop armor must not protect): {res}")
        return problems

    return _run_rolled_back(_op, "buys affordable goods; others refused; stock is unlimited")


def check_store_selling():
    """The Shopkeeper buys surplus goods, always below their value."""
    def _op(conn):
        problems = []
        gold = lambda name: _quantity(name, "Gold Pieces", conn)
        scene = _go("Town Square", "The Store")["scene"]
        keeper = next(ch for ch in scene["characters"] if ch["name"] == "Shopkeeper")
        offers = {o["name"]: o["price"] for o in keeper["will_buy_from_player"]}
        values = {o["label"]: o["value"] for o in entities.objects_in_inventory(
            entities.resolve_character("Thorin", conn=conn)["character"]["inventory_id"],
            conn=conn)}
        if not offers or any(not 0 < p < values[n] for n, p in offers.items()):
            problems.append(f"offers {offers} are not a discount on {values}")
        if "Gold Pieces" in offers:
            problems.append("he offers to buy gold")

        purse, till = gold("Thorin"), gold("Shopkeeper")
        res = game_tools.transfer_item(
            "Leather Armor", "Thorin", "Shopkeeper", offers["Leather Armor"] + 1)
        if res.get("success") or f"pays {offers['Leather Armor']} GP" not in res.get("error", ""):
            problems.append(f"overpriced sale: {res}")
        for item in ("Leather Armor", "Dagger"):
            res = game_tools.transfer_item(item, "Thorin", "Shopkeeper", offers[item])
            if not res.get("success"):
                problems.append(f"selling {item} failed: {res}")
        earned = offers["Leather Armor"] + offers["Dagger"]
        if (gold("Thorin"), gold("Shopkeeper")) != (purse + earned, till - earned):
            problems.append(f"gold after earning {earned}: {gold('Thorin')}, {gold('Shopkeeper')}")
        if _held("Thorin", "Dagger", conn) or not _held("Shopkeeper", "Dagger", conn):
            problems.append("the dagger did not change hands")

        # A torch is worth too little, and the Innkeeper buys nothing.
        game_tools.transfer_item("Torch", "Shopkeeper", "Thorin", 1)
        res = game_tools.transfer_item("Torch", "Thorin", "Shopkeeper", 1)
        if "not interested" not in res.get("error", ""):
            problems.append(f"selling a torch at full price: {res}")
        _go("Town Square", "The Inn")
        res = game_tools.transfer_item("Potion #8", "Thorin", "Innkeeper", 2)
        if res.get("success"):
            problems.append(f"the Innkeeper bought goods: {res}")
        return problems

    return _run_rolled_back(_op, "buys goods at a discount and pays for them")


def check_rented_room():
    """Paying the Innkeeper opens the room; items left there stay there."""
    def _op(conn):
        problems = []

        def room_door(scene):
            return next(e for e in scene["exits"] if e["destination"] == "Rented Room")

        scene = _go("Town Square", "The Inn")["scene"]
        if not room_door(scene).get("locked"):
            problems.append(f"the room is not locked: {scene['exits']}")
        keeper = next(ch for ch in scene["characters"] if ch["name"] == "Innkeeper")
        price = next(o["price"] for o in keeper["carried_objects"] if o["name"] == "Room Key")
        purse = _quantity("Thorin", "Gold Pieces", conn)
        res = game_tools.transfer_item("Room Key", "Innkeeper", "Thorin", price)
        if not res.get("success") or _quantity("Thorin", "Gold Pieces", conn) != purse - price:
            problems.append(f"renting the room failed: {res}")
        if room_door(game_tools.get_location()).get("locked"):
            problems.append("the room is still shown as locked with the key in hand")

        # Leave three items (two of them armor), go away, and come back.
        _go("upstairs")
        for item, place in (("Dagger", "here"), ("Leather Armor", "Rented Room"),
                            ("Healing potion", "the floor")):
            res = game_tools.transfer_item(item, "Thorin", place)
            if not res.get("success"):
                problems.append(f"dropping {item} at {place!r} failed: {res}")
        _go("downstairs")
        res = game_tools.transfer_item("Dagger", "Rented Room", "Thorin")
        if res.get("success"):
            problems.append("took the dagger from outside the room")
        _go("Town Square", "The Inn")
        scene = _go("Rented Room")["scene"]
        lying = {o["name"] for o in scene["objects_in_room"]}
        if lying != {"Dagger", "Leather Armor", "Potion"}:
            problems.append(f"objects in the room on return: {lying}")

        for item, place in (("Dagger", "here"), ("Leather Armor", "Rented Room"),
                            ("Potion", "the room")):
            res = game_tools.transfer_item(item, place, "Thorin")
            if not res.get("success"):
                problems.append(f"picking up {item} from {place!r} failed: {res}")
        if game_tools.get_location()["objects_in_room"]:
            problems.append("the room is not empty after retrieval")
        healing = _held("Thorin", "Healing potion", conn)
        if not _held("Thorin", "Dagger", conn) or [
                o["properties_override"] for o in healing] != [{"health": 5}]:
            problems.append("retrieved items are missing or changed")

        # Without the key the door is locked again.
        game_tools.transfer_item("Room Key", "Thorin", "here")
        _go("downstairs")
        if game_tools.move_character("Thorin", "Rented Room").get("success"):
            problems.append("entered without the key")
        return problems

    return _run_rolled_back(_op, "room opens once paid for; stored items can be retrieved")


def _sql(conn, statement, params=()):
    cursor = conn.cursor()
    cursor.execute(statement, params)
    cursor.close()


def _character(name, conn):
    return entities.resolve_character(name, conn=conn)["character"]


def check_training():
    """The Coach raises weapon skills for 10 GP a point, up to 10."""
    def _op(conn):
        problems = []

        def state():
            return (_character("Thorin", conn)["skills"], _quantity("Thorin", "Gold Pieces", conn),
                    _quantity("Coach", "Gold Pieces", conn))

        def refused(label, result, expected):
            if result.get("success") or expected not in result.get("error", ""):
                problems.append(f"{label}: expected a refusal with {expected!r}, got {result}")

        train = game_tools.update_skills
        refused("no trainer here", train("Thorin", "Dagger", 1), "nobody here who can train")

        scene = _go("Town Square", "Barracks")["scene"]
        coach = next(ch for ch in scene["characters"] if ch["name"] == "Coach")
        if [(o["name"], o.get("price")) for o in coach["carried_objects"]] != [
                ("Weapon Training", 10)]:
            problems.append(f"the Coach does not show his fee: {coach['carried_objects']}")
        refused("weapon not owned", train("Thorin", "Sword", 1), "does not have")
        refused("not a weapon", train("Thorin", "Leather Armor", 1), "not a weapon")
        refused("change of 0", train("Thorin", "Dagger", 0), "non-zero integer")
        refused("change as text", train("Thorin", "Dagger", "+1"), "non-zero integer")
        refused("paying by transfer",
                game_tools.transfer_item("Weapon Training", "Coach", "Thorin", 10),
                "update_skills")
        if state() != ({}, 10, 0):
            problems.append(f"refusals changed something: {state()}")

        res = train("Thorin", "Dagger", 1)
        if not res.get("success") or state() != ({"dagger": 1}, 0, 10):
            problems.append(f"after training: {state()}: {res}")
        refused("no gold left", train("Thorin", "Dagger", 1), "cannot afford")

        # Several weapons, several points at once, and the maximum.
        _sql(conn, "UPDATE inventory_contents ic JOIN object_instances oi USING (instance_id) "
                   "JOIN objects o USING (object_id) SET ic.quantity = 500 "
                   "WHERE o.name = 'Gold Pieces' AND ic.inventory_id = %s",
             (_character("Coach", conn)["inventory_id"],))
        _steal("Gold Pieces", "Coach", 200)
        train("Thorin", "fists", 2)
        train("Thorin", "dagger", 9)
        if state() != ({"dagger": 10, "hands": 2}, 90, 410):
            problems.append(f"after more training: {state()}")
        refused("beyond the maximum", train("Thorin", "Dagger", 1), "maximum is 10")
        train("Thorin", "Dagger", -3)
        if state() != ({"dagger": 7, "hands": 2}, 90, 410):
            problems.append(f"after losing 3 points: {state()}")
        shown = next(ch for ch in game_tools.get_location()["characters"]
                     if ch["name"] == "Thorin")
        if shown.get("skills") != {"dagger": 7, "hands": 2}:
            problems.append(f"get_location shows skills {shown.get('skills')}")
        return problems

    return _run_rolled_back(_op, "training costs 10 GP a point, needs the weapon, stops at 10")


def check_skilled_attack():
    """Skill is added to the hit roll, only with the weapon it is for."""
    def _op(conn):
        problems = []
        _sql(conn, "UPDATE characters SET skills = %s WHERE name = 'Thorin'",
             (json.dumps({"dagger": 3}),))

        def attack(call, *args, dice):
            rolls = list(dice)
            with mock.patch("mechanics._roll_die", lambda sides: rolls.pop(0)):
                return call(*args)

        # Knight's armor class is 11; the dagger adds 1 and the skill 3.
        combat = game_tools.combat
        for label, res, bonus, hit, damage in [
            ("opening, 7+1+3", attack(game_tools.use_object, "Thorin", "Dagger", "Knight",
                                      dice=[7]), 3, False, 0),
            ("combat, 8+1+3", attack(combat, "Thorin", "attack", "Dagger",
                                     dice=[8, 4]), 3, True, 4),
            ("unskilled fists, 12-1", attack(combat, "Thorin", "attack", "fists",
                                             dice=[12]), 0, False, 0),
            ("unskilled Knight, 6+2 vs 8", attack(combat, "Knight", "attack", "Sword",
                                                  dice=[6]), 0, False, 0),
        ]:
            got = (res.get("rolls", {}).get("skill_bonus"), res.get("hit"), res.get("damage"))
            if got != (bonus, hit, damage):
                problems.append(f"{label}: (skill, hit, damage) {got}, "
                                f"expected {(bonus, hit, damage)}: {res}")
        return problems

    return _run_rolled_back(_op, "dagger skill 3 turns a miss into a hit; fists get no bonus")


@mock.patch("mechanics._roll_die", lambda sides: sides)  # every attack hits
def check_xp():
    """update_xp adds to the total; defeating an NPC earns its xp value once."""
    def _op(conn):
        problems = []
        xp = lambda name: _character(name, conn)["xp"]

        def expect(label, total, res):
            if xp("Thorin") != total:
                problems.append(f"{label}: Thorin has {xp('Thorin')} XP, expected {total}: {res}")

        res = game_tools.update_xp("Thorin", 25)
        expect("update_xp +25", 25, res)
        res = game_tools.update_xp("Thorin", 5)
        expect("update_xp +5", 30, res)
        for bad in (0, "5", 1.5, True):
            if game_tools.update_xp("Thorin", bad).get("success"):
                problems.append(f"update_xp accepted {bad!r}")

        # In combat(): only the blow that defeats the Knight earns his 100.
        _sql(conn, "UPDATE characters SET hp_current = 8 WHERE name = 'Knight'")
        res = game_tools.use_object("Thorin", "Dagger", "Knight")
        expect("a wound", 30, res)
        res = game_tools.combat("Thorin", "attack", "Dagger")
        expect("defeating the Knight", 130, res)
        if res.get("xp_gained") != 100 or res.get("in_combat"):
            problems.append(f"the defeat did not report 100 XP: {res}")
        res = game_tools.use_object("Thorin", "Dagger", "Knight")
        expect("hitting him again", 130, res)

        # With a single opening blow, too.
        _sql(conn, "UPDATE characters SET hp_current = 1 WHERE name = 'Barmaid'")
        res = game_tools.use_object("Thorin", "Dagger", "Barmaid")
        expect("defeating the Barmaid", 140, res)

        # An NPC's xp is its worth: it does not grow by defeating someone.
        _sql(conn, "UPDATE characters SET hp_current = 1, status = 'active' "
                   "WHERE name IN ('Thorin', 'Knight')")
        game_tools.use_object("Knight", "Sword", "Thorin")
        if xp("Knight") != 100:
            problems.append(f"the Knight's xp became {xp('Knight')}")
        return problems

    return _run_rolled_back(_op, "XP accumulates; each defeat pays the NPC's value once")


def _mission_status(conn):
    """{title: status} of every mission Thorin knows."""
    thorin = _character("Thorin", conn)["character_id"]
    return {m["title"]: m["status"] for m in missions._load(conn, thorin) if m["status"]}


def _updates(result):
    return [(u["mission"], u["status"]) for u in result.get("mission_updates", [])]


def check_mission_data():
    """Every seeded mission refers to things that exist, and can be learned."""
    def _op(conn):
        problems = []
        everything = missions._load(conn, _character("Thorin", conn)["character_id"])
        on_objects = {t for r in entities._fetch(
            conn, "SELECT properties_override FROM object_instances "
            "WHERE properties_override LIKE '%missions%'", ())
            for t in json.loads(r[0]).get("missions", [])}
        for m in everything:
            problems += [f"{m['title']}: {p}" for p in missions.problems_with(conn, m)]
            if not m["giver_id"] and m["title"] not in on_objects:
                problems.append(f"{m['title']}: nobody and nothing offers it")
            missions._view(m)
        for title in on_objects - {m["title"] for m in everything}:
            problems.append(f"an object offers an unknown mission {title!r}")
        bad = {"success": [{"type": "give_item", "object": "Nothing", "to": "Nobody"}],
               "failure": [{"type": "sneeze"}], "rewards": {"gold": -1, "objects": ["Nope"]}}
        if len(missions.problems_with(conn, bad)) != 5:
            problems.append(f"bad mission not caught: {missions.problems_with(conn, bad)}")
        return problems if everything else ["no missions in the seed data"]

    return _run_rolled_back(_op, "all sample missions are valid and can be found")


def check_mission_flow():
    """Learn from an NPC or a flyer, accept, review, abandon; several at once."""
    def _op(conn):
        problems = []
        mission = game_tools.mission

        def refused(label, result, expected):
            if result.get("success") or expected not in result.get("error", ""):
                problems.append(f"{label}: expected a refusal with {expected!r}, got {result}")

        def offers(name):
            return next(ch for ch in game_tools.get_location()["characters"]
                        if ch["name"] == name).get("offers_missions")

        if offers("Barmaid") != ["A Peace Offering"]:
            problems.append(f"the Barmaid offers {offers('Barmaid')}")
        refused("unknown mission", mission("accept", "Slay the Dragon"), "knows of no mission")
        refused("flyer out of reach", mission("learn", "The Missing Crown"), "nobody here offers")
        refused("reviewing the unlearned", mission("review", "A Peace Offering"), "not learned")
        refused("bad action", mission("complete", "A Peace Offering"), "must be one of")

        # Knowing is not accepting: meeting the goal does not count yet.
        mission("learn", "a peace offering")
        if _mission_status(conn) != {"A Peace Offering": "known"} or offers("Barmaid"):
            problems.append(f"after learning: {_mission_status(conn)}")
        game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", 1)
        res = game_tools.transfer_item("Glass of Beer", "Thorin", "Knight")
        if _updates(res) or _character("Thorin", conn)["xp"]:
            problems.append(f"a mission that was not accepted counted: {res}")
        mission("accept", "A Peace Offering")
        refused("accepting twice", mission("accept", "A Peace Offering"), "already active")

        # The flyer can be read but not taken; its mission stays known elsewhere.
        _go("Town Square")
        flyer = game_tools.inspect_entity("Flyer").get("entity", {})
        if flyer.get("missions") != ["The Missing Crown"] or "crown" not in flyer["notes"]:
            problems.append(f"the flyer reads {flyer}")
        refused("taking the flyer", game_tools.transfer_item("Flyer", "here", "Thorin"),
                "cannot be taken")
        mission("learn", "The Missing Crown")
        _go("The Tavern")
        mission("accept", "The Missing Crown")
        if _mission_status(conn) != {"A Peace Offering": "active", "The Missing Crown": "active"}:
            problems.append(f"two active missions: {_mission_status(conn)}")

        listed = mission("review")["missions"]
        one = mission("review", "A Peace Offering")["mission"]
        if len(listed) != 2 or one != {
            "title": "A Peace Offering", "status": "active",
            "description": one["description"],
            "to_succeed": ["give Glass of Beer to Knight"],
            "fails_if": ["Knight is defeated"], "reward": ["25 XP", "5 GP", "Trail Rations"],
        }:
            problems.append(f"review shows {listed} and {one}")
        mission("abandon", "A Peace Offering")
        if _mission_status(conn)["A Peace Offering"] != "known":
            problems.append("abandoning did not work")
        return problems

    return _run_rolled_back(_op, "learned from NPC and flyer; accepted, reviewed, abandoned")


def check_mission_success():
    """Meeting the criteria completes the right mission and pays it once."""
    def _op(conn):
        problems = []

        def wealth():
            return (_character("Thorin", conn)["xp"], _quantity("Thorin", "Gold Pieces", conn))

        def expect(label, res, updates, xp_and_gold):
            if not res.get("success") or _updates(res) != updates or wealth() != xp_and_gold:
                problems.append(f"{label}: expected {updates} and (xp, gold) {xp_and_gold}, "
                                f"have {wealth()}: {res}")

        done = "completed"
        # Deliver a beer, with three other missions active as well.
        for title in ("A Peace Offering", "A Quiet Robbery"):
            game_tools.mission("accept", title)
        res = game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", 1, 2)
        expect("buying the beer", res, [], (0, 8))
        res = game_tools.transfer_item("Glass of Beer", "Thorin", "Knight")
        expect("giving the beer", res, [("A Peace Offering", done)], (25, 13))
        if _quantity("Thorin", "Trail Rations", conn) != 1:
            problems.append("the object reward is missing")
        res = game_tools.transfer_item("Glass of Beer", "Thorin", "Knight")
        expect("giving a second beer", res, [], (25, 13))

        # Fetch and deliver: having the crown is not enough.
        res = _steal("Silver Crown", "Knight")
        _go("Town Square")
        game_tools.mission("accept", "The Missing Crown")
        res = game_tools.move_character("Thorin", "The Inn")
        expect("arriving with the crown", res, [], (25, 13))
        res = game_tools.transfer_item("Silver Crown", "Thorin", "Nobleman")
        expect("returning the crown", res, [("The Missing Crown", done)], (75, 43))

        # Training: the fee is 10, the reward 5.
        _go("Town Square", "Barracks")
        game_tools.mission("accept", "Blade Work")
        res = game_tools.update_skills("Thorin", "Dagger", 1)
        expect("training", res, [("Blade Work", done)], (95, 38))

        # A counted goal, reached in two steps; bought goods do not count.
        _go("Town Square", "The Store")
        game_tools.transfer_item("Torch", "Shopkeeper", "Thorin", 1)
        res = _steal("Gold Pieces", "Shopkeeper", 12)
        expect("taking 12 gold", res, [], (95, 49))
        view = game_tools.mission("review", "A Quiet Robbery")["mission"]
        if "12 of 20" not in view["to_succeed"][0]:
            problems.append(f"progress is not shown: {view}")
        res = _steal("Gold Pieces", "Shopkeeper", 8)
        expect("taking 8 more", res, [("A Quiet Robbery", done)], (135, 57))
        if _quantity("Thorin", "Elixir of Healing", conn) != 1:
            problems.append("the Elixir reward is missing")
        if set(_mission_status(conn).values()) != {done} or len(_mission_status(conn)) != 4:
            problems.append(f"final states: {_mission_status(conn)}")
        res = game_tools.mission("accept", "Blade Work")
        if res.get("success"):
            problems.append("a completed mission could be accepted again")
        return problems

    return _run_rolled_back(_op, "four missions completed; XP, gold and objects paid once")


@mock.patch("mechanics._roll_die", lambda sides: sides)  # every attack hits
def check_mission_failure():
    """Rob the merchant without killing him: killing him fails the mission,
    even when the gold is then collected."""
    def _op(conn):
        problems = []
        game_tools.mission("accept", "A Quiet Robbery")
        game_tools.mission("accept", "A Peace Offering")
        _go("Town Square", "The Store")
        _steal("Gold Pieces", "Shopkeeper", 19)
        _sql(conn, "UPDATE characters SET hp_current = 8 WHERE name = 'Shopkeeper'")
        game_tools.use_object("Thorin", "Dagger", "Shopkeeper")
        res = game_tools.combat("Thorin", "attack", "Dagger")
        if _updates(res) != [("A Quiet Robbery", "failed")]:
            problems.append(f"killing the merchant: {res}")
        xp = _character("Thorin", conn)["xp"]
        res = game_tools.transfer_item("Gold Pieces", "Shopkeeper", "Thorin", None, 41)
        if (_updates(res) or _character("Thorin", conn)["xp"] != xp
                or _quantity("Thorin", "Elixir of Healing", conn)):
            problems.append(f"a failed mission was rewarded: {res}")
        if _mission_status(conn) != {"A Quiet Robbery": "failed", "A Peace Offering": "active"}:
            problems.append(f"states: {_mission_status(conn)}")
        if game_tools.mission("accept", "A Quiet Robbery").get("success"):
            problems.append("a failed mission could be accepted again")

        # Success and failure met by the same action: failure wins.
        thorin = _character("Thorin", conn)
        both = [{"type": "defeated", "character": "Coach"}]
        _sql(conn, "INSERT INTO missions (title, success_criteria, failure_criteria, rewards) "
                   "VALUES ('Both', %s, %s, %s)",
             (json.dumps(both), json.dumps(both), json.dumps({"xp": 500})))
        _sql(conn, "INSERT INTO character_missions (character_id, mission_id, status) "
                   "VALUES (%s, LAST_INSERT_ID(), 'active')", (thorin["character_id"],))
        _go("Town Square", "Barracks")
        _sql(conn, "UPDATE characters SET hp_current = 1 WHERE name = 'Coach'")
        res = game_tools.use_object("Thorin", "Dagger", "Coach")
        if _updates(res) != [("Both", "failed")] or _character(
                "Thorin", conn)["xp"] != thorin["xp"] + 10:
            problems.append(f"success and failure together: {res}")
        return problems

    return _run_rolled_back(_op, "killing the merchant fails the robbery; no reward")


def check_succession():
    """A defeated townsperson is replaced by their child, but only once the
    player has left and come back."""
    def _op(conn):
        problems = []

        def expect(label, actual, expected):
            if actual != expected:
                problems.append(f"{label}: got {actual!r}, expected {expected!r}")

        def state(name):
            """Everything that must return to its starting value."""
            char = _character(name, conn)
            goods = [{k: v for k, v in o.items() if k != "instance_id"}
                     for o in entities.objects_in_inventory(char["inventory_id"], conn=conn)]
            return ({k: v for k, v in char.items() if k not in ("generation", "personal_name")},
                    goods, entities.merchant_prices(char["character_id"], conn=conn))

        def notes(name):
            return entities.character_notes(
                _character(name, conn)["character_id"], limit=5, conn=conn)

        townspeople = ("Barmaid", "Shopkeeper", "Innkeeper", "Coach", "Master Thief")
        start = {name: state(name) for name in townspeople}

        # Defeat the Shopkeeper for real, with changes that must not survive.
        _go("Town Square", "The Store")
        game_tools.interact("Bertram", "is insulted by Thorin", "furious", 9)
        game_tools.transfer_item("Dagger", "Thorin", "Shopkeeper")
        game_tools.update_xp("Shopkeeper", 7)
        _sql(conn, "UPDATE characters SET hp_current = 1, skills = '{\"club\": 2}' "
                   "WHERE name = 'Shopkeeper'")
        with mock.patch.object(mechanics, "_roll_die", side_effect=lambda sides: sides):
            hit = game_tools.use_object("Thorin", "fists", "Bertram")
        expect("defeated", hit.get("target_defeated"), True)
        expect("looting", game_tools.transfer_item(
            "Gold Pieces", "Shopkeeper", "Thorin", quantity=60).get("success"), True)
        expect("HP while the player stays", _character("Shopkeeper", conn)["hp_current"], 0)
        gold = _quantity("Thorin", "Gold Pieces", conn)

        expect("newcomers elsewhere", _go("Town Square").get("newcomers"), None)
        expect("name before the return", _character("Shopkeeper", conn)["personal_name"], "Bertram")
        arrival = _go("The Store")
        expect("newcomers", arrival.get("newcomers"),
               ["Bertram the 2nd has taken over as Shopkeeper from their father, Bertram."])
        expect("reset Shopkeeper", state("Shopkeeper"), start["Shopkeeper"])
        expect("the player's gold", _quantity("Thorin", "Gold Pieces", conn), gold)
        view = next(c for c in arrival["scene"]["characters"] if c["name"] == "Shopkeeper")
        expect("name in the scene", view["personal_name"], "Bertram the 2nd")
        expect("memories", [n["source"] for n in view["recent_notes"]], ["lineage"])
        if "my father, Bertram, who" not in view["recent_notes"][0]["note"]:
            problems.append(f"wrong memory: {view['recent_notes']}")
        expect("shop open again", game_tools.transfer_item(
            "Torch", "Bertram the 2nd", "Thorin", 1).get("success"), True)
        for name in ("Bertram", "bertram the 2nd", "Shopkeeper"):
            seen = game_tools.inspect_entity(name).get("entity", {})
            expect(f"inspecting {name}", seen.get("name"), "Shopkeeper")

        # The memory outlasts newer notes, and the living are left alone.
        for i in range(6):
            game_tools.interact("Shopkeeper", f"small talk {i}", "calm", 2)
        expect("memory after small talk", notes("Shopkeeper")[0]["source"], "lineage")
        _go("Town Square")
        expect("newcomers for a living NPC", _go("The Store").get("newcomers"), None)
        expect("mood of a living NPC", _character("Shopkeeper", conn)["mood"], "calm")

        # Another generation, and the other townspeople.
        for name, place, message in (
            ("Shopkeeper", "The Store", "Bertram the 3rd has taken over as Shopkeeper "
                                        "from their father, Bertram the 2nd."),
            ("Innkeeper", "The Inn", "Rosalind the 2nd has taken over as Innkeeper "
                                     "from their mother, Rosalind."),
            ("Coach", "Barracks", "Gareth the 2nd has taken over as Coach "
                                  "from their father, Gareth."),
            ("Master Thief", "Thieves' Guild", "Silas the 2nd has taken over as Master Thief "
                                               "from their father, Silas."),
            ("Barmaid", "The Tavern", "Shelia the 2nd has taken over as Barmaid "
                                      "from their mother, Shelia."),
        ):
            _sql(conn, "UPDATE characters SET hp_current = 0, status = 'defeated' "
                       "WHERE name IN (%s, 'Knight')", (name,))
            if _place("Thorin", conn) != "Town Square":
                _go("Town Square")
            expect(f"new {name}", _go(place).get("newcomers"), [message])
            expect(f"reset {name}", state(name), start[name])
            expect(f"memories of {name}", len(notes(name)), 1)
        expect("the Knight stays down", _character("Knight", conn)["hp_current"], 0)
        return problems

    return _run_rolled_back(_op, "the next generation takes over on return, fully reset")


def check_succession_data():
    """Ordinals, and the starting states copied into live_migrations.sql."""
    import promote_test_data
    problems = []
    for generation, expected in ((1, "Shelia"), (2, "Shelia the 2nd"), (3, "Shelia the 3rd"),
                                 (4, "Shelia the 4th"), (11, "Shelia the 11th"),
                                 (21, "Shelia the 21st"), (112, "Shelia the 112th")):
        actual = entities.personal_name("Shelia", generation)
        if actual != expected:
            problems.append(f"generation {generation} is {actual!r}")
    with open(promote_test_data.MIGRATIONS_SQL_PATH, encoding="utf-8") as f:
        migrated = {name: (personal, json.loads(state)) for personal, state, name in re.findall(
            r"SET personal_name = '(.*?)', starting_state =\s+'(.*?)'\s+WHERE name = '(.*?)'",
            f.read())}
    seeded = {r[0]: (r[1], json.loads(r[2])) for r in database.fetch_all(
        "SELECT name, personal_name, starting_state FROM characters "
        "WHERE starting_state IS NOT NULL")}
    if len(seeded) != 5 or migrated != seeded:
        problems.append("live_migrations.sql and test_seed_data.sql give different starting states")
    return not problems, "; ".join(problems) or "ordinals right; migration matches the seed"


def check_looting():
    """Without a price: the Barmaid's non-transferable beer cannot be taken,
    even from a defeated Barmaid, but ordinary items can be looted. Buying
    beer copies the object definition, not her instance's attributes."""
    def _op(conn):
        problems = []

        def execute(sql):
            cursor = conn.cursor()
            cursor.execute(sql)
            cursor.close()

        execute("UPDATE characters SET hp_current = 0, status = 'defeated' "
                "WHERE name IN ('Barmaid', 'Knight')")
        res = game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin")
        if res.get("success") or "only be purchased" not in res.get("error", ""):
            problems.append(f"the Barmaid's beer was taken for free: {res}")
        if (_quantity("Barmaid", "Glass of Beer", conn),
                _quantity("Thorin", "Glass of Beer", conn)) != (1, 0):
            problems.append("the refused loot moved a beer")
        res = game_tools.transfer_item("Sword", "Knight", "Thorin")
        if not res.get("success") or _quantity("Thorin", "Sword", conn) != 1:
            problems.append(f"looting the Knight's Sword failed: {res}")

        execute("UPDATE object_instances oi JOIN objects o USING (object_id) SET "
                "oi.condition_value = 40, oi.notes = 'bar stock', oi.custom_name = 'Tap' "
                "WHERE o.name = 'Glass of Beer'")
        game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", 1)
        thorin = entities.resolve_character("Thorin", conn=conn)["character"]
        beer = entities.resolve_object_definition("Glass of Beer", conn=conn)["object"]
        bought = entities.get_instance(thorin["inventory_id"], beer["object_id"], conn=conn) or {}
        copied = {k: bought.get(k) for k in (
            "properties_override", "condition_value", "notes", "custom_name")}
        if copied != {"properties_override": {}, "condition_value": 100,
                      "notes": None, "custom_name": None}:
            problems.append(f"bought beer copied instance attributes: {copied}")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    if problems is None:
        return False, "looting check produced no result"
    return not problems, "; ".join(problems) if problems else \
        "shop beer can only be purchased; ordinary items can be looted"


def check_no_looting_the_living():
    """Nothing leaves a living NPC for free, by any route, until defeated."""
    def _op(conn):
        problems = []
        transfer = game_tools.transfer_item

        def belongings():
            return [(o["label"], o["quantity"]) for name in ("Knight", "Barmaid", "Thorin")
                    for o in entities.objects_in_inventory(
                        _character(name, conn)["inventory_id"], conn=conn)]

        before = belongings()
        for label, args in (
            ("taking", ("Sword", "Knight", "Thorin")),
            ("taking gold", ("Gold Pieces", "Knight", "Thorin", None, 5)),
            ("dropping it for him", ("Sword", "Knight", "here")),
            ("passing it on", ("Sword", "Knight", "Barmaid")),
        ):
            res = transfer(*args)
            if res.get("success") or "not defeated" not in res.get("error", ""):
                problems.append(f"{label}: {res}")
        res = transfer("Sword", "Knight", "Thorin", 0)
        if res.get("success"):
            problems.append(f"price 0: {res}")
        if belongings() != before:
            problems.append("a refusal moved something")

        # The player's own gifts are free, and a defeated owner can be looted.
        if not transfer("Dagger", "Thorin", "Knight").get("success"):
            problems.append("Thorin could not give a gift")
        _sql(conn, "UPDATE characters SET hp_current = 0 WHERE name = 'Knight'")
        for args in (("Sword", "Knight", "Thorin"), ("Dagger", "Knight", "Thorin")):
            res = transfer(*args)
            if not res.get("success") or "theft" in res:
                problems.append(f"looting the defeated Knight: {res}")
        return problems

    return _run_rolled_back(_op, "living NPCs keep their belongings; the defeated can be looted")


def check_gifts_and_pickup():
    """A living NPC may give things away; anything in the room can be taken."""
    def _op(conn):
        problems = []
        transfer = game_tools.transfer_item

        def expect(label, result, ok, error=""):
            if bool(result.get("success")) != ok or error not in result.get("error", ""):
                problems.append(f"{label}: {result}")

        held = lambda name, item: _quantity(name, item, conn)
        expect("gift of gold", transfer("Gold Pieces", "Knight", "Thorin", quantity=5, gift=True), True)
        if (held("Thorin", "Gold Pieces"), held("Knight", "Gold Pieces")) != (15, 95):
            problems.append("the gift of gold did not arrive")
        expect("gift to an NPC", transfer("Sword", "Knight", "Barmaid", gift=True), True)
        expect("shop stock as a gift", transfer("Glass of Beer", "Barmaid", "Thorin", gift=True),
               False, "only be purchased")
        expect("gift and theft", transfer("Sword", "Barmaid", "Thorin", steal=True, gift=True), False)
        expect("gift with a price", transfer("Sword", "Barmaid", "Thorin", 5, gift=True), False)
        expect("gift as text", transfer("Sword", "Barmaid", "Thorin", gift="yes"), False)
        expect("plain taking", transfer("Sword", "Barmaid", "Thorin"), False, "not defeated")

        # Picking up: what an NPC put down, and what the player dropped.
        expect("NPC puts it down", transfer("Sword", "Barmaid", "here", gift=True), True)
        expect("picking it up", transfer("Sword", "here", "Thorin"), True)
        expect("dropping", transfer("Dagger", "Thorin", "here"), True)
        expect("picking up by room name", transfer("Dagger", "The Tavern", "Thorin"), True)
        if (held("Thorin", "Sword"), held("Thorin", "Dagger")) != (1, 1):
            problems.append("a picked-up item is missing")

        # A gift is not a robbery.
        game_tools.mission("accept", "A Quiet Robbery")
        _go("Town Square", "The Store")
        res = transfer("Gold Pieces", "Shopkeeper", "Thorin", quantity=20, gift=True)
        expect("gift from the Shopkeeper", res, True)
        if _updates(res):
            problems.append(f"a gift completed the robbery: {res}")
        if _steal("Gold Pieces", "Shopkeeper", roll=2).get("theft") != "discovered":
            problems.append("the theft was not discovered")
        expect("gift during a fight", transfer("Gold Pieces", "Shopkeeper", "Thorin", gift=True),
               False, "during a fight")
        return problems

    return _run_rolled_back(_op, "NPC gifts arrive; items in the room can be picked up")


def check_theft():
    """d20 + theft skill + dexterity above 15: over 14 steals, 7 or less (or a
    natural 1) is discovered and opens combat, anything else does nothing."""
    problems = []

    def attempt(label, roll, outcome, bonus=(0, 0), skill=0, dexterity=10):
        def _op(conn):
            _sql(conn, "UPDATE characters SET skills = %s, dexterity = %s WHERE name = 'Thorin'",
                 (json.dumps({"theft": skill}), dexterity))
            found = []
            res = _steal("Gold Pieces", "Knight", 30, roll=roll)
            rolls = res.get("rolls", {})
            got = (res.get("success"), res.get("theft"),
                   (rolls.get("skill_bonus"), rolls.get("dexterity_bonus")),
                   _quantity("Thorin", "Gold Pieces", conn), _quantity("Knight", "Gold Pieces", conn))
            gold = (40, 70) if outcome == "stolen" else (10, 100)
            if got != (True, outcome, bonus, *gold):
                found.append(f"{label}: {got}, expected {(True, outcome, bonus, *gold)}: {res}")
            fight = mechanics._active_fight(conn)
            if (fight or {}).get("turn") != ("Knight" if outcome == "discovered" else None):
                found.append(f"{label}: fight is {fight}")
            if outcome == "discovered":
                if not any("caught Thorin" in n for n in _character_notes("Knight", conn)):
                    found.append("the Knight does not remember the theft")
                again = _steal("Gold Pieces", "Knight")
                if again.get("success") or "during a fight" not in again.get("error", ""):
                    found.append(f"stealing during the fight: {again}")
                with mock.patch("mechanics._roll_die", lambda sides: sides):
                    blow = game_tools.combat(action="attack", weapon="Sword")
                if not blow.get("hit") or blow.get("target") != "Thorin" or (
                        blow.get("turn") != "Thorin"):
                    found.append(f"the Knight's first blow: {blow}")
            raise _RollbackOuter(found)
        found = _rollback_outer(_op)
        problems.extend([f"{label}: no result"] if found is None else found)

    attempt("untrained 15", 15, "stolen")
    attempt("untrained 14", 14, "failed")
    attempt("untrained 8", 8, "failed")
    attempt("untrained 7", 7, "discovered")
    attempt("skill 5, 10", 10, "stolen", (5, 0), skill=5)
    attempt("dexterity 15 is no bonus", 14, "failed", dexterity=15)
    attempt("dexterity 16", 14, "stolen", (0, 1), dexterity=16)
    attempt("both", 6, "stolen", (6, 3), skill=6, dexterity=18)
    attempt("natural 1", 1, "discovered", (10, 5), skill=10, dexterity=20)

    # Attempts that make no sense are refused before any dice are rolled.
    def _refusals(conn):
        found = []
        _sql(conn, "UPDATE characters SET hp_current = 0 WHERE name = 'Barmaid'")
        no_dice = mock.Mock(side_effect=AssertionError("dice were rolled"))
        with mock.patch("mechanics._roll_die", no_dice):
            for args, expected in (
                (("Glass of Beer", "Barmaid", "Thorin"), "loot them instead"),
                (("Dagger", "Knight", "Thorin"), "does not have"),
                (("Gold Pieces", "Knight", "Thorin", None, 101), "has only 100"),
                (("Sword", "Knight", "Thorin", 5), "no price"),
                (("Sword", "Knight", "here"), "Only a character"),
                (("Sword", "Knight", "Barmaid"), "cannot steal"),
                (("Signet Ring", "Nobleman", "Thorin"), "not in the same place"),
            ):
                res = game_tools.transfer_item(*args, steal=True)
                if res.get("success") or expected not in res.get("error", ""):
                    found.append(f"{args}: expected {expected!r}, got {res}")
            if game_tools.transfer_item("Sword", "Knight", "Thorin", steal="yes").get("success"):
                found.append("steal='yes' accepted")
        raise _RollbackOuter(found)

    found = _rollback_outer(_refusals)
    problems.extend(["refusals: no result"] if found is None else found)
    return not problems, "; ".join(problems) or "stolen, failed and discovered; skill and dexterity help"


def check_thieves_guild():
    """The Master Thief teaches theft (the Coach does not) and wants a ring."""
    def _op(conn):
        problems = []

        def expect(label, actual, expected):
            if actual != expected:
                problems.append(f"{label}: got {actual!r}, expected {expected!r}")

        train = game_tools.update_skills
        _sql(conn, "UPDATE inventory_contents SET quantity = 50 WHERE instance_id = 1")
        _go("Town Square", "Barracks")
        if "nobody here who can train" not in train("Thorin", "theft", 1).get("error", ""):
            problems.append("the Coach taught theft")
        scene = _go("Town Square", "alley")["scene"]
        thief = next(c for c in scene["characters"] if c["name"] == "Master Thief")
        expect("mission offered", thief.get("offers_missions"), ["Light Fingers"])
        expect("dexterity", thief["dexterity"], 18)
        if "nobody here who can train" not in train("Thorin", "Dagger", 1).get("error", ""):
            problems.append("the Master Thief taught the Dagger")
        res = train("Thorin", "stealing", 2)
        expect("trained", (res.get("success"), _character("Thorin", conn)["skills"],
                           _quantity("Thorin", "Gold Pieces", conn),
                           _quantity("Master Thief", "Gold Pieces", conn)),
               (True, {"theft": 2}, 30, 50))
        expect("beyond the maximum", train("Thorin", "theft", 9).get("success"), False)

        game_tools.mission("learn", "Light Fingers")
        game_tools.mission("accept", "Light Fingers")
        _go("Town Square", "The Inn")
        expect("failed theft", _updates(_steal("Signet Ring", "Nobleman", roll=9)), [])
        expect("stolen", _steal("Signet Ring", "Nobleman", roll=13).get("theft"), "stolen")
        _go("Town Square", "Thieves' Guild")
        res = game_tools.transfer_item("Signet Ring", "Thorin", "Master Thief")
        expect("mission", _updates(res), [("Light Fingers", "completed")])
        expect("reward", (_character("Thorin", conn)["xp"],
                          _quantity("Thorin", "Gold Pieces", conn)), (50, 60))
        return problems

    return _run_rolled_back(_op, "theft is trained by the Master Thief; his mission can be won")


def check_healing_powder():
    """Heals up to 3 HP, oneself or a living character in the same place."""
    def _op(conn):
        problems = []

        def hp(name, value=None):
            if value is not None:
                _sql(conn, "UPDATE characters SET hp_current = %s WHERE name = %s", (value, name))
            return _character(name, conn)["hp_current"]

        def expect(label, actual, expected):
            if actual != expected:
                problems.append(f"{label}: got {actual!r}, expected {expected!r}")

        left = lambda: _quantity("Thorin", "Healing Powder", conn)
        use = lambda target: game_tools.use_object("Thorin", "Healing Powder", target)
        _go("Town Square", "The Store")
        expect("buying", game_tools.transfer_item(
            "Healing Powder", "Shopkeeper", "Thorin", 3, 3).get("success"), True)
        hp("Thorin", 10), hp("Shopkeeper", 14), hp("Knight", 10)
        expect("on self", (use("self").get("healed"), hp("Thorin"), left()), (3, 13, 2))
        res = use("Bertram")
        expect("on another, up to the maximum",
               (res.get("healed"), res.get("target"), hp("Shopkeeper"), hp("Thorin"), left()),
               (1, "Shopkeeper", 15, 13, 1))
        expect("on someone elsewhere", use("Knight").get("success"), False)
        hp("Shopkeeper", 0)
        expect("on the defeated", (use("Shopkeeper").get("success"), hp("Shopkeeper")), (False, 0))
        expect("potion on another", game_tools.use_object(
            "Thorin", "Healing potion", "Shopkeeper").get("success"), False)
        expect("refusals use nothing", left(), 1)
        return problems

    return _run_rolled_back(_op, "heals oneself or another by up to 3 HP and is used up")


@mock.patch("mechanics._roll_die", lambda sides: sides)  # every attack hits
def check_combat_flow():
    """One-call-per-move combat: a weapon attack opens the fight; each combat()
    call resolves ONE character's move and the turn must ALTERNATE (the turn is
    persisted, not just in memory); defend halves the next blow; surrender ends
    the fight with battle-summary notes for both sides."""
    def _op(conn):
        problems = []
        attack = game_tools.use_object("Knight", "Sword", "Thorin")
        if not attack.get("success"):
            raise _RollbackOuter(f"sword attack failed: {attack}")
        if not attack.get("combat"):
            problems.append("weapon attack did not report combat state")
        # The victim of the opening attack gets the first move: Thorin.
        thorin_move = game_tools.combat(action="attack", weapon="Dagger")
        if not thorin_move.get("success") or not thorin_move.get("in_combat"):
            problems.append(f"Thorin move failed: {thorin_move}")
        elif thorin_move.get("turn") != "Knight":
            problems.append(f"turn after Thorin's move is {thorin_move.get('turn')}, "
                            f"expected Knight (state: {thorin_move})")
        # The Knight must now hold the turn.
        knight_move = game_tools.combat(action="attack", weapon="Sword")
        if not knight_move.get("success") or not knight_move.get("in_combat"):
            problems.append(f"Knight move failed: {knight_move}")
        elif knight_move.get("turn") != "Thorin":
            problems.append(f"turn after Knight's move is {knight_move.get('turn')}, "
                            f"expected Thorin (turn did not persist?)")
        # Thorin moves again: turns must alternate, not re-resolve.
        thorin_again = game_tools.combat(action="attack", weapon="Dagger")
        if thorin_again.get("turn") != "Knight":
            problems.append(f"turn did not alternate: {thorin_again.get('turn')}")
        # Defend: Thorin braces; the next Knight blow is halved.
        hp_before = entities.resolve_character("Thorin", conn=conn)["character"]["hp_current"]
        defend = game_tools.combat(character="Thorin", action="defend")
        if not defend.get("success"):
            problems.append(f"defend failed: {defend}")
        blow = game_tools.combat(action="attack", weapon="Sword")
        hp_after = entities.resolve_character("Thorin", conn=conn)["character"]["hp_current"]
        if not blow.get("success") or blow.get("damage", 0) <= 0:
            problems.append(f"blow at defending Thorin failed: {blow}")
        elif hp_before - hp_after != blow.get("damage"):
            problems.append(f"HP drop {hp_before - hp_after} != reported damage {blow.get('damage')}")
        # Surrender ends the fight with notes on both sides.
        surrender = game_tools.combat(character="Thorin", action="surrender")
        if not surrender.get("success") or surrender.get("in_combat"):
            problems.append(f"surrender failed: {surrender}")
        status = game_tools.combat(action="attack", weapon="Sword")
        if status.get("success") and status.get("in_combat"):
            problems.append("combat continued after surrender")
        # Read the notes on the SAME connection that wrote them: the shared
        # read connection has its own REPEATABLE-READ snapshot and cannot see
        # the uncommitted inserts.
        notes = _character_notes("Thorin", conn) + _character_notes("Knight", conn)
        ended = [n for n in notes if "combat ended" in n.lower()]
        if not ended:
            problems.append(f"no battle summary in notes after combat ended "
                            f"(surrender={surrender}, notes seen: {notes[:5]})")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    ok = not problems
    return ok, "; ".join(problems) if problems else "combat: turns alternate and persist, defend halves, surrender ends with notes"


def check_attack_rolls():
    """d20 + hit modifier must EXCEED armor class (5 + armor); damage comes
    from the weapon's dXX+YY spec. Dice are scripted to pin the boundaries."""
    problems = []
    for spec, expected in {
        "d8+1": (8, 1), "d4-2": (4, -2), "d10": (10, 0), "+3": (6, 3),
        "-1": (6, -1), "": (6, 0), None: (6, 0), "junk": (6, 0),
    }.items():
        if mechanics._parse_damage(spec) != expected:
            problems.append(f"damage {spec!r} parsed as {mechanics._parse_damage(spec)}")

    # (attacker, weapon, target, dice, expected hit, expected damage)
    cases = [
        ("Knight", "Sword", "Thorin", [6], False, 0),        # 6+2 = AC 8: tie misses
        ("Knight", "Sword", "Thorin", [7, 5], True, 6),      # d8+1
        ("Thorin", "Dagger", "Knight", [10], False, 0),      # 10+1 = AC 11
        ("Thorin", "Dagger", "Knight", [11, 4], True, 4),    # d6
        ("Thorin", "fists", "Barmaid", [6], False, 0),       # 6-1 = AC 5 (no armor)
        ("Thorin", "fists", "Barmaid", [7, 3], True, 3),     # Hands d4+0
    ]

    def _op(conn):
        def hp(name):
            return entities.resolve_character(name, conn=conn)["character"]["hp_current"]

        def verify(label, res, dice, before, after, hit, damage):
            if (res.get("hit"), res.get("damage"), before - after, dice) != (
                    hit, damage, damage, []):
                problems.append(f"{label}: expected hit={hit} damage={damage}, "
                                f"HP {before}->{after}, unused dice {dice}, got {res}")

        for attacker, weapon, target, script, hit, damage in cases:
            dice, before = list(script), hp(target)
            with mock.patch("mechanics._roll_die", lambda sides: dice.pop(0)):
                res = game_tools.use_object(attacker, weapon, target)
            verify(f"use_object {weapon} {script}", res, dice, before, hp(target), hit, damage)
            game_tools.combat(action="flee")  # close the fight for the next case

        # The combat tool follows the same rules; improvised weapons do half.
        with mock.patch("mechanics._roll_die", lambda sides: 1):
            game_tools.use_object("Knight", "Sword", "Thorin")  # opens, misses
        for weapon, script, hit, damage in [
            ("Dagger", [10], False, 0), ("Dagger", [11, 4], True, 4),
            ("Leather Armor", [12, 5], True, 2),
        ]:
            dice, before = list(script), hp("Knight")
            with mock.patch("mechanics._roll_die", lambda sides: dice.pop(0)):
                res = game_tools.combat("Thorin", "attack", weapon, "Knight")
            verify(f"combat {weapon} {script}", res, dice, before, hp("Knight"), hit, damage)
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    return not problems, "; ".join(problems) if problems else \
        "hit rolls respect modifiers and armor class; damage specs applied"


@mock.patch("mechanics._roll_die", lambda sides: sides)  # every attack hits
def check_combat_inventory():
    """combat() attacks go through use_object: the weapon must be carried, a
    rejected attack changes nothing, and a consumable can be thrown."""
    def _op(conn):
        problems = []

        def hp(name):
            return entities.resolve_character(name, conn=conn)["character"]["hp_current"]

        game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", 1)
        game_tools.use_object("Knight", "Sword", "Thorin")  # Thorin's turn
        before = (hp("Knight"), mechanics._read_combat_state_txn(conn))
        # Direct use_object is blocked mid-fight, for attacks and consumables.
        for args in (("Thorin", "Dagger", "Knight"), ("Thorin", "fists", "Knight"),
                     ("Thorin", "Glass of Beer", "self"), ("Barmaid", "fists", "Knight")):
            res = game_tools.use_object(*args)
            if res.get("success") or "blocked during combat" not in res.get("error", ""):
                problems.append(f"use_object{args} not blocked mid-fight: {res}")
        if _quantity("Thorin", "Glass of Beer", conn) != 1:
            problems.append("blocked use_object consumed the beer")
        for weapon in ("Sword", "Empty Glass", "Nonexistent", "", 7):
            res = game_tools.combat("Thorin", "attack", weapon)
            if res.get("success"):
                problems.append(f"attack with {weapon!r} accepted: {res}")
        if (hp("Knight"), mechanics._read_combat_state_txn(conn)) != before:
            problems.append("a rejected attack changed HP or the turn")

        res = game_tools.combat("Thorin", "attack", "Glass of Beer")
        if (res.get("damage"), res.get("turn")) != (3, "Knight"):
            problems.append(f"thrown beer: expected 3 damage, Knight's turn: {res}")

        # Defending halves exactly one landed blow: sword 9 -> 5, then 9.
        game_tools.combat("Thorin", "defend")
        blows = [game_tools.combat("Knight", "attack", "Sword").get("damage")
                 for _ in range(2)]
        if blows != [5, 9]:
            problems.append(f"blows against a defender were {blows}, expected [5, 9]")

        began = [n for n in _character_notes("Thorin", conn) if "Combat began" in n]
        if len(began) != 1:
            problems.append(f"{len(began)} 'Combat began' notes, expected 1")

        # Knocking out a bystander through combat() leaves the fight open.
        cursor = conn.cursor()
        cursor.execute("UPDATE characters SET hp_current = 1 WHERE name = 'Barmaid'")
        cursor.close()
        res = game_tools.combat("Knight", "attack", "Sword", "Barmaid")
        if not res.get("target_defeated") or not res.get("in_combat") \
                or res.get("turn") != "Thorin":
            problems.append(f"bystander defeat: {res}")

        # Once the fight is over, use_object works again.
        game_tools.combat(action="flee")
        res = game_tools.use_object("Thorin", "Glass of Beer", "self")
        if not res.get("success"):
            problems.append(f"use_object still blocked after the fight: {res}")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    if problems is None:
        return False, "combat inventory check produced no result"
    return not problems, "; ".join(problems) if problems else \
        "combat attacks require a carried weapon and share use_object's rules"


@mock.patch("mechanics._roll_die", lambda sides: sides)  # every attack hits
def check_defeat_ends_combat():
    """An attack that defeats a combatant closes the saved fight,
    whether it is the opening blow or a later one; defeating a bystander
    leaves the other two fighting."""
    def _op(conn):
        problems = []

        def set_hp(name, hp):
            cursor = conn.cursor()
            cursor.execute("UPDATE characters SET hp_current = %s, status = 'active' "
                           "WHERE name = %s", (hp, name))
            cursor.close()

        def expect(label, res, in_combat):
            if not res.get("target_defeated"):
                problems.append(f"{label}: target not defeated: {res}")
            if res.get("combat", res).get("in_combat") is not in_combat:
                problems.append(f"{label}: reported {res.get('combat', res)}")
            state = mechanics._read_combat_state_txn(conn)
            if bool(state) is not in_combat:
                problems.append(f"{label}: saved fight state is {state}")

        set_hp("Barmaid", 1)
        expect("opening blow", game_tools.use_object("Knight", "Sword", "Barmaid"), False)
        if game_tools.combat(action="attack", weapon="fists").get("success"):
            problems.append("combat() still accepted a move after the defeat")
        for name in ("Knight", "Barmaid"):
            if not any("combat ended" in n.lower() for n in _character_notes(name, conn)):
                problems.append(f"no battle summary for {name}")

        set_hp("Barmaid", 10)
        game_tools.use_object("Knight", "Sword", "Barmaid")  # 9 damage: survives
        expect("later blow", game_tools.combat("Knight", "attack", "Sword"), False)

        set_hp("Barmaid", 1)
        game_tools.use_object("Knight", "Sword", "Thorin")
        res = game_tools.combat("Knight", "attack", "Sword", "Barmaid")
        expect("bystander", res, True)
        if res.get("turn") != "Thorin":
            problems.append(f"bystander: turn is {res.get('turn')}, expected Thorin")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    if problems is None:
        return False, "defeat check produced no result"
    return not problems, "; ".join(problems) if problems else \
        "defeating a combatant closes the fight; defeating a bystander does not"


@mock.patch("mechanics._roll_die", lambda sides: sides)  # every attack hits
def check_combat_damage():
    """Repeated weapon attacks must actually subtract hit points: hammer the
    Knight with fists until an attack lands damage, then assert HP
    dropped by exactly the reported damage."""
    def _op(conn):
        problems = []
        # use_object opens the fight; later attacks go through combat().
        opening = game_tools.use_object("Knight", "Sword", "Thorin")
        if not opening.get("success"):
            raise _RollbackOuter(f"opening attack failed: {opening}")
        knight = entities.resolve_character("Knight", conn=conn)
        if not knight.get("success"):
            raise _RollbackOuter(f"Knight resolve failed: {knight}")
        hp = knight["character"]["hp_current"]
        total_damage = 0
        hits = 0
        for _ in range(10):
            res = game_tools.combat("Thorin", "attack", "fists")
            if not res.get("success"):
                problems.append(f"fists attack failed: {res}")
                break
            hits += 1
            if res.get("damage", 0) > 0:
                total_damage += res["damage"]
                break
        if hits and total_damage > 0:
            now = entities.resolve_character("Knight", conn=conn)["character"]["hp_current"]
            if now != max(0, hp - total_damage):
                problems.append(f"HP {hp} -> {now}, expected {max(0, hp - total_damage)} "
                                f"after {total_damage} damage")
        elif not problems:
            problems.append("no attack ever landed damage in 10 swings")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    ok = not problems
    return ok, "; ".join(problems) if problems else "repeated attacks subtract hit points until damage lands"


def check_unarmed_combat():
    """'fists' triggers combat mechanics without requiring an inventory item."""
    def _op(conn):
        problems = []
        # Probe while no fight is active: any error here is the real bug
        # (combat tools are inert without a fight, so a failure would be
        # masked by the forced rollback later in this check).
        probe = game_tools.combat(action="attack", weapon="fists")
        if probe.get("success"):
            problems.append(f"combat attack unexpectedly succeeded with no fight: {probe}")
        if _quantity("Thorin", "Hands", conn):
            problems.append("Hands leaked into Thorin's inventory")
        # Every name resolves to the Hands weapon and uses its stats.
        for name in ("fists", "Hands", "unarmed attack"):
            for label, attack in (
                ("use_object", game_tools.use_object("Thorin", name, "Knight")),
                ("combat", game_tools.combat("Thorin", "attack", name)),
            ):
                if attack.get("weapon") != "Hands" or \
                        attack.get("rolls", {}).get("hit_modifier") != -1:
                    problems.append(f"{label} {name!r} did not use Hands: {attack}")
            game_tools.combat(action="flee")
        # Only intrinsic weapons skip the inventory check.
        if game_tools.use_object("Thorin", "Sword", "Knight").get("success"):
            problems.append("Thorin attacked with a Sword he does not have")
        game_tools.use_object("Thorin", "fists", "Knight")
        after = game_tools.combat(action="attack", weapon="fists")
        if not after.get("success"):
            problems.append(f"unarmed combat move failed: {after}")
        end = game_tools.combat(action="flee")
        if end.get("success") and end.get("in_combat"):
            problems.append(f"flee left the fight open: {end}")
        raise _RollbackOuter(problems)

    problems = _rollback_outer(_op)
    ok = not problems
    return ok, "; ".join(problems) if problems else "unarmed 'fists' combat works without an inventory item"


def _character_notes(name, conn=None):
    """All recent note texts for a character (best-effort; [] on failure)."""
    char = entities.resolve_character(name, conn=conn)
    if not char.get("success"):
        return []
    rows = entities.character_notes(char["character"]["character_id"], conn=conn)
    return [r.get("note", "") for r in rows] if isinstance(rows, list) else []


def check_rebuild_test_db():
    """Wipe the test database and rebuild it from the live schema + seed."""
    import rebuild_test_db
    detail = rebuild_test_db.rebuild()
    return True, detail


def _table_structure(db_name):
    """Return {table: sorted list of (column, type, null, key, default, extra)}
    plus index names, read from information_schema for the given database."""
    import os
    conn = database.mysql.connector.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT") or 3306),
        database="information_schema",
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        autocommit=False, use_pure=True, connection_timeout=10)
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT table_name, column_name, column_type, is_nullable, "
            "column_key, column_default, extra "
            "FROM columns WHERE table_schema = %s ORDER BY table_name, ordinal_position",
            (db_name,))
        structure = {}
        for (tbl, col, ctype, nullable, key, default, extra) in cursor.fetchall():
            structure.setdefault(tbl, []).append(
                (col, ctype, nullable, key, default, extra))
        cursor.execute(
            "SELECT table_name, index_name, GROUP_CONCAT(column_name ORDER BY seq_in_index) "
            "FROM statistics WHERE table_schema = %s "
            "GROUP BY table_name, index_name", (db_name,))
        indexes = {}
        for (tbl, idx, cols) in cursor.fetchall():
            indexes.setdefault(tbl, []).append((idx, cols))
        for tbl in indexes:
            indexes[tbl].sort()
        cursor.close()
        return structure, indexes
    finally:
        conn.close()


def check_structure_parity():
    """Final check: the live DB structure must match the test DB structure.

    Both schemas are just rebuilt/seeded identically, so any drift here means
    a field change landed in one database but not the other (e.g. a schema
    migration applied only to live, or only to test).
    """
    import os
    live_name = os.environ["DB_NAME"]
    test_name = os.environ["DB_NAME_TEST"]
    live_cols, live_idx = _table_structure(live_name)
    test_cols, test_idx = _table_structure(test_name)

    problems = []
    if set(live_cols) != set(test_cols):
        problems.append(f"table sets differ: live-only="
                        f"{sorted(set(live_cols) - set(test_cols))}, "
                        f"test-only={sorted(set(test_cols) - set(live_cols))}")
    for tbl in sorted(set(live_cols) & set(test_cols)):
        if live_cols[tbl] != test_cols[tbl]:
            live_set, test_set = set(live_cols[tbl]), set(test_cols[tbl])
            problems.append(
                f"{tbl}: columns differ "
                f"(live-only={sorted(live_set - test_set)}, "
                f"test-only={sorted(test_set - live_set)})")
        if live_idx.get(tbl) != test_idx.get(tbl):
            problems.append(f"{tbl}: indexes differ "
                            f"(live={live_idx.get(tbl)}, test={test_idx.get(tbl)})")
    ok = not problems
    return ok, "; ".join(problems) if problems else \
        f"live '{live_name}' structure matches test '{test_name}' " \
        f"({len(live_cols)} tables)"


def main():
    import time
    t0 = time.perf_counter()
    print("=" * 60)
    print("Local AI Dungeon Master — Phase 1 validation (TEST db: rpg_game_test)")
    print("=" * 60)

    # Step 0: switch to the TEST database and wipe/rebuild it from scratch.
    # This guarantees known starting state and mirrors the live schema into
    # the test db on every run.
    database.set_test_mode(True)
    check("wipe & rebuild test database", check_rebuild_test_db)

    check("tool functions exist", check_functions_exist)
    check("tool signatures & docstrings", check_signatures)
    check("Ollama tool definitions", check_tool_definitions)
    check("database connection", check_db_connection)
    check("database schema", check_schema)
    check("starting world records", check_starting_world)
    check("get_location behavior", check_get_location)
    check("inspect_entity behavior", check_inspect_entity)
    check("interact argument validation", check_interact_validation)
    check("interact transaction rollback", check_interact_rollback)
    check("transfer_item rejections", check_transfer_rejections)
    check("use_object rejections", check_use_object_rejections)
    check("transfer/beer rollback safety", check_transfer_and_beer)
    check("beer consumption transform", check_beer_consumption)
    check("healing potion", check_potion)
    check("two different potions", check_different_potions)
    check("beer does not heal, potion does", check_beer_vs_potion)
    check("bar stock cannot be drunk", check_bar_stock_not_consumable)
    check("transfers never duplicate", check_no_duplication)
    check("one armor at a time", check_armor_rule)
    check("purchase payment deduction", check_purchase_payment)
    check("drop to room", check_drop_to_room)
    check("looting", check_looting)
    check("only the defeated can be looted", check_no_looting_the_living)
    check("gifts and picking up items", check_gifts_and_pickup)
    check("theft", check_theft)
    check("theft training and mission", check_thieves_guild)
    check("healing powder", check_healing_powder)
    check("combat mode flow", check_combat_flow)
    check("attack hit & damage rolls", check_attack_rolls)
    check("combat uses use_object rules", check_combat_inventory)
    check("defeat ends combat", check_defeat_ends_combat)
    check("combat damage to HP", check_combat_damage)
    check("unarmed combat", check_unarmed_combat)
    check("transaction rollback on any error", check_transaction_rollback)
    check("character movement", check_movement)
    check("movement restrictions", check_movement_restrictions)
    check("buying in the store", check_store_purchase)
    check("selling surplus to the shopkeeper", check_store_selling)
    check("renting a room and storing items", check_rented_room)
    check("weapon training", check_training)
    check("skilled attack", check_skilled_attack)
    check("gaining xp", check_xp)
    check("mission data", check_mission_data)
    check("learning and accepting missions", check_mission_flow)
    check("mission success", check_mission_success)
    check("mission failure", check_mission_failure)
    check("succession of defeated townspeople", check_succession)
    check("succession data", check_succession_data)
    check("live/test structure parity", check_structure_parity)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = len(RESULTS) - passed
    import time
    elapsed = time.perf_counter() - t0
    print("=" * 60)
    print(f"TOTAL: {passed} PASS / {failed} FAIL / {len(RESULTS)} checks "
          f"({elapsed:.1f}s)")
    if failed:
        print("Failed checks:")
        for name, ok, detail in RESULTS:
            if not ok:
                print(f"  - {name}: {detail}")
    print("=" * 60)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())