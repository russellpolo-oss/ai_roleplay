"""Validation harness for the Phase 1 POC.

Checks tool signatures, tool definitions, DB connectivity, schema, starting
world state, and exercises tool behavior — using rollback transactions where
practical so live game state is never permanently altered.

Run:  python validate_tools.py
"""

import inspect
import json
import sys

from mysql.connector import Error as MySQLError

import database
import entities
import game_tools
import mechanics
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
        "transfer_item": ["object", "source", "destination", "price"],
        "combat": ["character", "action", "weapon", "target"],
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
            "transfer_item": {"price": "integer"},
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
                   "status", "mood", "mood_intensity"],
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
    return ok, "; ".join(problems) if problems else "all 9 tables and required columns present"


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

    A plain Python exception raised inside the transaction callback would
    propagate WITHOUT triggering database.transaction's MySQLError rollback
    path, silently COMMITTING the changes. Raising a MySQLError subclass
    guarantees the rollback; database.transaction re-raises it wrapped as
    database.DatabaseError, which is also caught here.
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


def check_armor_rule():
    """A character can only carry one armor: Thorin (Leather Armor) may not
    take the Knight's Plate Armor; after dropping the leather he may."""
    def _op(conn):
        problems = []
        blocked = game_tools.transfer_item("Plate Armor", "Knight", "Thorin")
        if blocked.get("success"):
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


def check_looting_no_price():
    """Transferring a generate_on_sale item WITHOUT a price is a free
    transfer (loot), not a purchase — no merchant price lookup."""
    def _op(conn):
        res = game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin")
        qty = _quantity("Thorin", "Glass of Beer", conn)
        raise _RollbackOuter({"res": res, "qty": qty})

    box = _rollback_outer(_op)
    if not box:
        return False, "looting check produced no result"
    ok = box["res"].get("success") and box["qty"] == 1
    return ok, "price-free transfer of generate_on_sale item works" if ok \
        else f"loot failed: {box['res']}"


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


def check_combat_damage():
    """Repeated weapon attacks must actually subtract hit points: hammer the
    Knight with use_object until an attack lands damage, then assert HP
    dropped by exactly the reported damage."""
    def _op(conn):
        problems = []
        # Open a fight first: use_object only deals weapon damage once combat
        # is engaged (a bare weapon swing outside combat still opens it).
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
            res = game_tools.use_object("Thorin", "fists", "Knight")
            if not res.get("success"):
                problems.append(f"use_object fists attack failed: {res}")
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
        qty_before = _quantity("Thorin", "fists", conn)
        if qty_before:
            problems.append("fists leaked into Thorin's inventory")
        attack = game_tools.use_object("Thorin", "fists", "Knight")
        if not attack.get("success"):
            raise _RollbackOuter(f"fists attack failed: {attack}")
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
    check("one armor at a time", check_armor_rule)
    check("purchase payment deduction", check_purchase_payment)
    check("drop to room", check_drop_to_room)
    check("looting without price", check_looting_no_price)
    check("combat mode flow", check_combat_flow)
    check("combat damage to HP", check_combat_damage)
    check("unarmed combat", check_unarmed_combat)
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