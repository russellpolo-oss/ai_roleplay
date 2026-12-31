"""Entity resolution and validation utilities.

All name matching is case-insensitive and tolerates minor naming variations.
Every public function returns a structured result dict with `success`, `error`,
and data fields — raw SQL errors are never propagated to the LLM layer.

All lookups resolve names dynamically from the database; no IDs are hardcoded.
"""

import difflib
import json
import re

import database

# Name of the active player for Phase 1.
ACTIVE_PLAYER = "Thorin"

CURRENCY_NAME = "Gold Pieces"
CURRENCY_CATEGORY = "currency"

# Visibility levels that are revealed automatically (per location view).
AUTO_VISIBLE = ("obvious",)

FUZZY_CUTOFF = 0.6

# Source of the note recording how a townsperson got their job (succession.py).
LINEAGE_SOURCE = "lineage"


def _normalize(name: str) -> str:
    """Lowercase, strip punctuation/extra whitespace for tolerant matching."""
    return re.sub(r"[^a-z0-9 ]+", "", (name or "").strip().lower())


def _tokens(name: str) -> list:
    return _normalize(name).split()


def _score(query_norm: str, candidate: str) -> float:
    """Similarity score in [0, 1] between a query and a candidate name."""
    q, c = _normalize(query_norm), _normalize(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    # Fuzzy fallback for minor spelling/naming variations.
    return difflib.SequenceMatcher(None, q, c).ratio()


def _materially_different(a: dict, b: dict) -> bool:
    """True if two candidates represent materially different entities."""
    if a["kind"] != b["kind"]:
        return True
    if a["kind"] == "character":
        # Same character name but different type/location counts as different.
        return a.get("character_type") != b.get("character_type")
    return a.get("object_id") != b.get("object_id")


# ---------------------------------------------------------------------------
# Argument validation
# ---------------------------------------------------------------------------

def validate_identifier(name, field="name"):
    """Validate a required natural-language identifier string."""
    if not isinstance(name, str) or not name.strip():
        return {"success": False, "error": f"{field} must be a non-empty string."}
    if len(name.strip()) > 150:
        return {"success": False, "error": f"{field} is too long (max 150 chars)."}
    return {"success": True}


def validate_mood_intensity(value):
    if not isinstance(value, int) or isinstance(value, bool):
        return {"success": False, "error": "new_mood_intensity must be an integer."}
    if not 1 <= value <= 10:
        return {"success": False, "error": "new_mood_intensity must be between 1 and 10."}
    return {"success": True}


# ---------------------------------------------------------------------------
# Database-backed lookups (module-level helpers use their own connections;
# transaction-aware variants accept an open connection)
# ---------------------------------------------------------------------------

def resolve_character(name, conn=None):
    """Resolve a character by name. Returns {'success', 'character'|...}."""
    check = validate_identifier(name, "character name")
    if not check["success"]:
        return check
    query = (
        "SELECT character_id, name, character_type, description, personality, "
        "location_id, inventory_id, hp_current, hp_max, status, mood, mood_intensity, "
        "level, xp, skills, personal_name, generation, dexterity "
        "FROM characters WHERE name = %s"
    )
    rows = database.fetch_all(query, (name.strip(),)) if conn is None else _fetch(conn, query, (name.strip(),))
    if len(rows) == 1:
        return {"success": True, "character": _char_row(rows[0])}
    if len(rows) > 1:
        return {"success": False, "error": f"Multiple characters named '{name}' found."}
    # Tolerant fallback: fuzzy match against all names.
    return _fuzzy_resolve_character(name, conn=conn)


def _fetch(conn, query, params):
    cursor = conn.cursor()
    try:
        cursor.execute(query, params)
        return cursor.fetchall()
    finally:
        cursor.close()


def _char_row(row):
    return {
        "character_id": row[0],
        "name": row[1],
        "character_type": row[2],
        "description": row[3],
        "personality": row[4],
        "location_id": row[5],
        "inventory_id": row[6],
        "hp_current": row[7],
        "hp_max": row[8],
        "status": row[9],
        "mood": row[10],
        "mood_intensity": row[11],
        "level": row[12],
        "xp": row[13],
        "skills": _parse_json(row[14]),
        # "Shelia" is the base name, "Shelia the 2nd" the full personal name.
        "base_name": row[15],
        "generation": row[16],
        "personal_name": personal_name(row[15], row[16]),
        "dexterity": row[17],
    }


def personal_name(base_name, generation):
    """A townsperson's name: "Shelia", then "Shelia the 2nd" and so on. None
    for characters known only by their role."""
    if not base_name or generation < 2:
        return base_name
    suffix = "th" if generation % 100 in (11, 12, 13) else {
        1: "st", 2: "nd", 3: "rd"}.get(generation % 10, "th")
    return f"{base_name} the {generation}{suffix}"


def _names_of(char):
    """Everything a character answers to: role, full and plain personal name."""
    return [n for n in (char["name"], char["personal_name"], char["base_name"]) if n]


def _name_score(name, char):
    return max(_score(name, n) for n in _names_of(char))


def _fuzzy_resolve_character(name, conn=None):
    query = (
        "SELECT character_id, name, character_type, description, personality, "
        "location_id, inventory_id, hp_current, hp_max, status, mood, mood_intensity, "
        "level, xp, skills, personal_name, generation, dexterity "
        "FROM characters"
    )
    rows = database.fetch_all(query) if conn is None else _fetch(conn, query, ())
    scored = [(_name_score(name, char), char) for char in map(_char_row, rows)]
    # An exact (personal) name beats merely similar ones.
    matches = ([char for score, char in scored if score == 1.0]
               or [char for score, char in scored if score >= FUZZY_CUTOFF])
    if not matches:
        return {"success": False, "error": f"No character matching '{name}' was found."}
    if len(matches) == 1:
        return {"success": True, "character": matches[0]}
    # Multiple materially different matches: report ambiguity.
    names = sorted({char["name"] for char in matches})
    return {
        "success": False,
        "ambiguous": True,
        "error": f"Multiple characters match '{name}': {', '.join(names)}. Be more specific.",
        "candidates": names,
    }


def resolve_location(name=None, conn=None):
    """Resolve a location by name; if name is None, resolve the active player's
    current location."""
    if name is None:
        row = database.fetch_one(
            "SELECT l.location_id, l.name, l.description, l.terrain, l.inventory_id "
            "FROM characters c JOIN locations l ON c.location_id = l.location_id "
            "WHERE c.name = %s AND c.character_type = 'player'",
            (ACTIVE_PLAYER,),
        )
        if row is None:
            return {"success": False, "error": f"Active player '{ACTIVE_PLAYER}' not found."}
        return {"success": True, "location": _loc_row(row)}
    check = validate_identifier(name, "location name")
    if not check["success"]:
        return check
    query = (
        "SELECT location_id, name, description, terrain, inventory_id "
        "FROM locations WHERE name = %s"
    )
    if conn is not None:
        rows = _fetch(conn, query, (name.strip(),))
    else:
        rows = database.fetch_all(query, (name.strip(),))
    if len(rows) == 1:
        return {"success": True, "location": _loc_row(rows[0])}
    if len(rows) > 1:
        return {"success": False, "error": f"Multiple locations named '{name}'."}
    return {"success": False, "error": f"No location matching '{name}' was found."}


def same_place(a, b):
    """Compare location names, ignoring case, punctuation and a leading "the"."""
    def key(name):
        return re.sub(r"^the ", "", _normalize(name))
    return key(a) == key(b)


def find_location(name, conn=None):
    """The location called `name` (see same_place), or None."""
    query = "SELECT location_id, name, description, terrain, inventory_id FROM locations"
    rows = database.fetch_all(query) if conn is None else _fetch(conn, query, ())
    return next((_loc_row(r) for r in rows if same_place(r[1], name)), None)


def location_by_id(location_id, conn=None):
    query = ("SELECT location_id, name, description, terrain, inventory_id "
             "FROM locations WHERE location_id = %s")
    params = (location_id,)
    rows = database.fetch_all(query, params) if conn is None else _fetch(conn, query, params)
    return _loc_row(rows[0]) if rows else None


def exits_from(location_id, conn=None):
    """The exits of a location. "key" names the object needed to enter the
    destination, or is None."""
    query = (
        "SELECT le.direction, l.name, le.description, l.location_id "
        "FROM location_exits le "
        "JOIN locations l ON le.destination_location_id = l.location_id "
        "WHERE le.source_location_id = %s ORDER BY le.exit_id"
    )
    params = (location_id,)
    rows = database.fetch_all(query, params) if conn is None else _fetch(conn, query, params)
    # A location is locked if some key's "unlocks" property names it.
    key_query = "SELECT name, properties FROM objects WHERE category = 'key'"
    keys = database.fetch_all(key_query) if conn is None else _fetch(conn, key_query, ())
    return [
        {
            "direction": r[0], "destination": r[1], "description": r[2], "location_id": r[3],
            "key": next((name for name, props in keys
                         if same_place(_parse_json(props).get("unlocks") or "", r[1])), None),
        }
        for r in rows
    ]


def holds_key(inventory_id, location_name, conn=None):
    """True if the inventory contains a key that unlocks the location."""
    return any(
        (o["category"] or "").lower() == "key"
        and same_place(o["properties"].get("unlocks") or "", location_name)
        for o in objects_in_inventory(inventory_id, conn=conn)
    )


def _loc_row(row):
    return {
        "location_id": row[0],
        "name": row[1],
        "description": row[2],
        "terrain": row[3],
        "inventory_id": row[4],
    }


def resolve_object_definition(name, conn=None):
    """Resolve an object *definition* (the objects table) by name."""
    check = validate_identifier(name, "object name")
    if not check["success"]:
        return check
    query = (
        "SELECT object_id, name, category, description, weight, value, properties "
        "FROM objects WHERE name = %s"
    )
    rows = database.fetch_all(query, (name.strip(),)) if conn is None else _fetch(conn, query, (name.strip(),))
    if len(rows) == 1:
        return {"success": True, "object": _obj_row(rows[0])}
    if len(rows) > 1:
        return {"success": False, "error": f"Multiple object definitions named '{name}'."}
    return {"success": False, "error": f"No object matching '{name}' was found."}


def _obj_row(row):
    return {
        "object_id": row[0],
        "name": row[1],
        "category": row[2],
        "description": row[3],
        "weight": row[4],
        "value": row[5],
        "properties": _parse_json(row[6]),
    }


# Comma-separated object-property flags understood by the game logic.
PROPERTY_FLAGS = ("generate_on_sale", "non-transferable")


def parse_property_flags(properties):
    """Parse an object's properties blob into a set of property flags.

    The properties column holds either a JSON object, a comma-separated string
    like "generate_on_sale,non-transferable", or a JSON array string. Returns a
    lowercase set of the tokens found.
    """
    if properties is None:
        return set()
    if isinstance(properties, dict):
        raw = properties.get("flags", "")
        if isinstance(raw, (list, tuple)):
            return {str(tok).strip().lower() for tok in raw if str(tok).strip()}
        if not isinstance(raw, str):
            return set()
        properties = raw
    if not isinstance(properties, str):
        return set()
    text = properties.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return {str(tok).strip().lower() for tok in parsed if str(tok).strip()}
        except ValueError:
            pass
    return {tok.strip().lower() for tok in text.strip("[]").split(",") if tok.strip()}


def _parse_json(raw):
    if raw is None:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def resolve_inventory(name, conn=None):
    """Resolve an inventory by its character owner name or inventory name."""
    check = validate_identifier(name, "inventory name")
    if not check["success"]:
        return check
    query = "SELECT inventory_id, name FROM inventories WHERE name = %s"
    rows = database.fetch_all(query, (name.strip(),)) if conn is None else _fetch(conn, query, (name.strip(),))
    if not rows:
        # Maybe it's a character name — use that character's inventory.
        resolved = resolve_character(name)
        if resolved.get("success"):
            inv = resolved["character"]["inventory_id"]
            row = database.fetch_one(
                "SELECT inventory_id, name FROM inventories WHERE inventory_id = %s",
                (inv,),
            )
            if row:
                return {"success": True, "inventory_id": row[0], "inventory_name": row[1]}
        return {"success": False, "error": f"No inventory matching '{name}' was found."}
    if len(rows) == 1:
        return {"success": True, "inventory_id": rows[0][0], "inventory_name": rows[0][1]}
    return {"success": False, "error": f"Multiple inventories named '{name}'."}


def resolve_currency_instance_id(character_id, conn=None):
    """Resolve the Gold Pieces object definition id (for currency handling)."""
    query = "SELECT object_id FROM objects WHERE LOWER(category) = LOWER(%s) AND name = %s"
    params = (CURRENCY_CATEGORY, CURRENCY_NAME)
    if conn is None:
        row = database.fetch_one(query, params)
    else:
        rows = _fetch(conn, query, params)
        row = rows[0] if rows else None
    return row[0] if row else None


def count_category(conn, inventory_id, category):
    """Number of distinct object definitions with the given category held in
    an inventory (quantity summed). Used for the one-armor-at-a-time rule."""
    query = (
        "SELECT COUNT(*) FROM inventory_contents ic "
        "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
        "JOIN objects o ON oi.object_id = o.object_id "
        "WHERE ic.inventory_id = %s AND ic.quantity > 0 AND LOWER(o.category) = LOWER(%s)"
    )
    rows = _fetch(conn, query, (inventory_id, category.lower()))
    return rows[0][0] if rows else 0


def get_quantity(inventory_id, object_id, conn=None):
    """Return the quantity of an object in an inventory, summed over all of
    its instances (0 if absent)."""
    query = (
        "SELECT COALESCE(SUM(ic.quantity), 0) FROM inventory_contents ic "
        "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
        "WHERE ic.inventory_id = %s AND oi.object_id = %s"
    )
    rows = _fetch(conn, query, (inventory_id, object_id)) if conn is not None \
        else database.fetch_all(query, (inventory_id, object_id))
    return int(rows[0][0])


def get_instance(inventory_id, object_id, conn=None):
    """Resolve the object instance of a given definition in an inventory."""
    query = (
        "SELECT oi.instance_id, oi.custom_name, oi.condition_value, oi.visibility, "
        "oi.properties_override, oi.notes, oi.contents_inventory_id "
        "FROM object_instances oi "
        "JOIN inventory_contents ic ON ic.instance_id = oi.instance_id "
        "WHERE ic.inventory_id = %s AND oi.object_id = %s"
    )
    rows = database.fetch_all(query, (inventory_id, object_id)) if conn is None else _fetch(
        conn, query, (inventory_id, object_id))
    if rows:
        return {
            "instance_id": rows[0][0],
            "custom_name": rows[0][1],
            "condition_value": rows[0][2],
            "visibility": rows[0][3],
            "properties_override": _parse_json(rows[0][4]),
            "notes": rows[0][5],
            "contents_inventory_id": rows[0][6],
        }
    return None


def objects_in_inventory(inventory_id, conn=None, visibility=None):
    """List objects in an inventory with visibility. `visibility` filters.

    Each has a "label", the name shown to the LLM: normally the display name,
    but "Potion #8" (the instance id) when the inventory also holds a
    DIFFERENT object of that name, so that every item can be named."""
    query = (
        "SELECT oi.object_id, o.name, o.category, o.description, o.value, o.properties, "
        "oi.instance_id, oi.custom_name, oi.condition_value, oi.visibility, oi.notes, ic.quantity, "
        "oi.properties_override "
        "FROM inventory_contents ic "
        "JOIN object_instances oi ON ic.instance_id = oi.instance_id "
        "JOIN objects o ON oi.object_id = o.object_id "
        "WHERE ic.inventory_id = %s"
    )
    params = [inventory_id]
    if visibility is not None:
        query += " AND oi.visibility = %s"
        params.append(visibility)
    query += " ORDER BY oi.instance_id"
    if conn is not None:
        rows = _fetch(conn, query, tuple(params))
    else:
        rows = database.fetch_all(query, tuple(params))
    objects = [
        {
            "object_id": r[0], "name": r[1], "category": r[2],
            "description": r[3], "value": r[4], "properties": _parse_json(r[5]),
            "instance_id": r[6], "custom_name": r[7],
            "condition_value": r[8], "visibility": r[9], "notes": r[10],
            "quantity": r[11], "properties_override": _parse_json(r[12]),
        }
        for r in rows
    ]
    for obj in objects:
        display = obj["custom_name"] or obj["name"]
        same_name = [o for o in objects if (o["custom_name"] or o["name"]) == display]
        obj["label"] = (f"{display} #{obj['instance_id']}"
                        if count_variants(same_name) > 1 else display)
    return objects


def count_variants(objects):
    """How many materially different objects are in the list. Copies with the
    same definition, custom name, notes and properties are interchangeable."""
    return len({
        (o["object_id"], o["custom_name"], o["notes"],
         json.dumps(o["properties_override"], sort_keys=True))
        for o in objects
    })


def match_objects(objects, name):
    """The objects from an objects_in_inventory() list that `name` refers to:
    a label with an instance id ("Potion #8"), or an exact object name, custom
    name or note ("Healing potion")."""
    numbered = re.fullmatch(r"(.*?)\s*#\s*(\d+)", name.strip())
    if numbered:
        wanted, instance_id = _normalize(numbered[1]), int(numbered[2])
        return [o for o in objects if o["instance_id"] == instance_id
                and wanted in (_normalize(o["name"]), _normalize(o["custom_name"] or ""))]
    wanted = _normalize(name)
    return [o for o in objects if wanted and wanted in (
        _normalize(o["name"]), _normalize(o["custom_name"] or ""),
        _normalize(o["notes"] or ""))]


def ambiguous_object_error(holder_name, object_name, objects):
    """Tool error for a name that fits several different held objects."""
    labels = [o["label"] for o in objects]
    return {
        "success": False,
        "ambiguous": True,
        "error": (f"{holder_name} has different items matching '{object_name}': "
                  f"{', '.join(labels)}. Call again with one of these exact names "
                  "(inspect_entity shows how they differ)."),
        "candidates": labels,
    }


def characters_in_location(location_id, conn=None):
    query = (
        "SELECT character_id, name, character_type, description, personality, "
        "location_id, inventory_id, hp_current, hp_max, status, mood, mood_intensity, "
        "level, xp, skills, personal_name, generation, dexterity "
        "FROM characters WHERE location_id = %s ORDER BY character_type, name"
    )
    rows = database.fetch_all(query, (location_id,)) if conn is None else _fetch(conn, query, (location_id,))
    return [_char_row(r) for r in rows]


def character_notes(character_id, limit=10, conn=None):
    """Latest notes first, after the lineage note, which is never forgotten."""
    query = (
        "SELECT note_id, created_at, source, note FROM character_notes "
        "WHERE character_id = %s "
        "ORDER BY COALESCE(source = %s, 0) DESC, created_at DESC, note_id DESC LIMIT %s"
    )
    params = (character_id, LINEAGE_SOURCE, limit)
    rows = database.fetch_all(query, params) if conn is None else _fetch(conn, query, params)
    return [
        {"note_id": r[0], "created_at": str(r[1]), "source": r[2], "note": r[3]}
        for r in rows
    ]


def merchant_price(character_id, object_id, conn=None):
    query = "SELECT price FROM merchant_prices WHERE character_id = %s AND object_id = %s"
    params = (character_id, object_id)
    if conn is None:
        row = database.fetch_one(query, params)
    else:
        rows = _fetch(conn, query, params)
        row = rows[0] if rows else None
    return row[0] if row else None


def merchant_prices(character_id, conn=None):
    """Everything a character sells, as {object_id: price}. Empty if the
    character is not a merchant."""
    query = "SELECT object_id, price FROM merchant_prices WHERE character_id = %s"
    params = (character_id,)
    rows = database.fetch_all(query, params) if conn is None else _fetch(conn, query, params)
    return dict(rows)


def buying_percent(inventory_id, conn=None):
    """What share of an object's value its holder pays for surplus goods, set
    by "buys_at_percent" on an item they hold (the Shop Ledger). None if they
    do not buy."""
    return next(
        (o["properties"]["buys_at_percent"]
         for o in objects_in_inventory(inventory_id, conn=conn)
         if o["properties"].get("buys_at_percent")), None)


def buying_offer(obj, percent):
    """Gold a buyer pays per unit, rounded down; 0 means they do not want it."""
    if (obj["category"] or "").lower() == CURRENCY_CATEGORY:
        return 0
    return int(obj["value"] or 0) * int(percent) // 100


def is_visible(instance_visibility, include_inspect=False):
    """Visibility rules: 'obvious' always; 'inspect' only on inspection;
    'hidden' never automatically."""
    if instance_visibility == "obvious":
        return True
    if include_inspect and instance_visibility == "inspect":
        return True
    return False


# ---------------------------------------------------------------------------
# Entity resolution for the inspect tool (objects + characters at a location)
# ---------------------------------------------------------------------------

def resolve_entity_at_location(name, location_id):
    """Resolve an entity name against characters in the location, obvious room
    inventory, and inventories of characters present. Returns ambiguity results
    when multiple materially different entities match."""
    check = validate_identifier(name, "entity name")
    if not check["success"]:
        return check

    candidates = []

    # Characters present in the location.
    for char in characters_in_location(location_id):
        if _name_score(name, char) >= FUZZY_CUTOFF:
            candidates.append({"kind": "character", "entity": char})

    # Room-level inventory at the location.
    loc = database.fetch_one(
        "SELECT inventory_id FROM locations WHERE location_id = %s", (location_id,))
    if loc:
        for obj in objects_in_inventory(loc[0]):
            if _object_matches(name, obj) and obj["visibility"] in ("obvious", "inspect"):
                candidates.append({"kind": "object", "entity": obj, "room_inventory": True})

    # Objects carried by characters present in the location.
    for char in characters_in_location(location_id):
        for obj in objects_in_inventory(char["inventory_id"]):
            if _object_matches(name, obj) and obj["visibility"] in ("obvious", "inspect"):
                candidates.append({"kind": "object", "entity": obj, "carrier": char["name"],
                                   "carrier_id": char["character_id"]})

    if not candidates:
        return {"success": False, "error": f"No entity matching '{name}' was found here."}

    # An exact match beats a merely similar name.
    exact = [
        c for c in candidates
        if (match_objects([c["entity"]], name) if c["kind"] == "object"
            else _name_score(name, c["entity"]) == 1.0)
    ]
    candidates = exact or candidates

    kinds = {c["kind"] for c in candidates}
    if len(kinds) > 1:
        return {
            "success": False,
            "ambiguous": True,
            "error": f"'{name}' matches multiple kinds of entity here ({', '.join(sorted(kinds))}). Be more specific.",
            "candidates": sorted({c["entity"].get("label") or c["entity"]["name"] for c in candidates}),
        }

    # Several objects of one name are all returned, so they can be compared.
    # Different names (or characters) are ambiguous.
    names = {c["entity"].get("custom_name") or c["entity"]["name"] for c in candidates}
    char_ids = {c["entity"]["character_id"] for c in candidates if c["kind"] == "character"}
    if not (exact and kinds == {"object"}) and (len(names) > 1 or len(char_ids) > 1):
        return {
            "success": False,
            "ambiguous": True,
            "error": f"Multiple different entities match '{name}': {', '.join(sorted(names))}.",
            "candidates": sorted(names),
        }

    return {"success": True, "matches": candidates}


def _object_matches(name, obj):
    display = obj.get("custom_name") or obj["name"]
    return _score(name, display) >= FUZZY_CUTOFF or bool(match_objects([obj], name))
