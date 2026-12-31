"""Missions: learning about them, accepting them, and judging their outcome.

The LLM narrates; this module decides. After every successful tool call that
changes the world, track() checks the active missions inside the same
transaction, marks them completed or failed, and pays the rewards.

A mission (table `missions`) holds three JSON columns:
  success_criteria  list; ALL must be met to complete the mission
  failure_criteria  list; ANY one fails it, and failure beats success
  rewards           {"xp": 25, "gold": 5, "objects": ["Rope", ...]}, all optional

Criteria judged from the current state of the world:
  {"type": "defeated", "character": "Knight"}
  {"type": "has_item", "object": "Rope", "quantity": 2}
  {"type": "leave_item", "object": "Dagger", "location": "Rented Room"}
  {"type": "reach_location", "location": "The Inn"}
  {"type": "skill", "weapon": "Dagger", "level": 1}
Criteria counted from actions taken while the mission is active:
  {"type": "give_item", "object": "Silver Crown", "to": "Nobleman"}
  {"type": "take_item", "object": "Gold Pieces", "from": "Shopkeeper", "quantity": 20}
"quantity" defaults to 1. A purchase or a gift does not count as take_item.

A mission is offered by its giver (giver_character_id) and by any object, such
as a flyer, whose properties list it: {"missions": ["<title>"]}.
"""

import json

import database
import entities
import mechanics

KNOWN, ACTIVE, COMPLETED, FAILED = "known", "active", "completed", "failed"

# Fields required by each criterion type, and what they refer to.
CRITERIA = {
    "defeated": {"character": "character"},
    "has_item": {"object": "object"},
    "leave_item": {"object": "object", "location": "location"},
    "reach_location": {"location": "location"},
    "skill": {"weapon": "object", "level": "number"},
    "give_item": {"object": "object", "to": "character"},
    "take_item": {"object": "object", "from": "character"},
}


# ---------------------------------------------------------------------------
# Reading missions
# ---------------------------------------------------------------------------

def _load(conn, character_id):
    """Every mission, with its status and progress for one character. The
    status is None if the character has not heard of it."""
    rows = entities._fetch(
        conn,
        "SELECT m.mission_id, m.title, m.description, m.giver_character_id, "
        "m.success_criteria, m.failure_criteria, m.rewards, cm.status, cm.progress "
        "FROM missions m LEFT JOIN character_missions cm "
        "ON cm.mission_id = m.mission_id AND cm.character_id = %s "
        "ORDER BY m.mission_id", (character_id,))
    return [
        {
            "mission_id": r[0], "title": r[1], "description": r[2],
            "giver_id": r[3], "success": json.loads(r[4]),
            "failure": json.loads(r[5] or "[]"), "rewards": json.loads(r[6] or "{}"),
            "status": r[7], "progress": json.loads(r[8] or "{}"),
        }
        for r in rows
    ]


def _same(a, b):
    return entities._normalize(str(a)) == entities._normalize(str(b))


def _describe(criterion, progress=None):
    """One criterion in plain words, with progress where it is counted."""
    c, wanted = criterion, criterion.get("quantity", 1)
    item = f"{wanted} x {c.get('object')}" if wanted > 1 else c.get("object")
    text = {
        "defeated": f"{c.get('character')} is defeated",
        "has_item": f"have {item}",
        "leave_item": f"leave {item} in {c.get('location')}",
        "reach_location": f"go to {c.get('location')}",
        "skill": f"reach skill {c.get('level')} with {c.get('weapon')}",
        "give_item": f"give {item} to {c.get('to')}",
        "take_item": f"take {item} from {c.get('from')} without paying",
    }[c["type"]]
    return f"{text} ({progress} of {wanted} so far)" if progress and wanted > 1 else text


def _describe_rewards(rewards):
    parts = []
    if rewards.get("xp"):
        parts.append(f"{rewards['xp']} XP")
    if rewards.get("gold"):
        parts.append(f"{rewards['gold']} GP")
    return parts + list(rewards.get("objects", []))


def _view(mission):
    return {
        "title": mission["title"],
        "status": mission["status"],
        "description": mission["description"],
        "to_succeed": [_describe(c, mission["progress"].get(f"success:{i}"))
                       for i, c in enumerate(mission["success"])],
        "fails_if": [_describe(c) for c in mission["failure"]],
        "reward": _describe_rewards(mission["rewards"]),
    }


def offered_by_character(character_id, player_id):
    """Titles of the missions an NPC could tell the player about."""
    return [r[0] for r in database.fetch_all(
        "SELECT m.title FROM missions m LEFT JOIN character_missions cm "
        "ON cm.mission_id = m.mission_id AND cm.character_id = %s "
        "WHERE m.giver_character_id = %s AND cm.mission_id IS NULL ORDER BY m.mission_id",
        (player_id, character_id))]


def titles_on_object(obj):
    """Titles of the missions written on an object, such as a flyer."""
    return {**obj["properties"], **obj["properties_override"]}.get("missions", [])


def problems_with(conn, mission):
    """Why a mission can never work (unknown names, bad values); [] if fine."""
    lookups = {
        "character": lambda n: any(_same(n, r[0]) for r in entities._fetch(
            conn, "SELECT name FROM characters", ())),
        "object": lambda n: entities.resolve_object_definition(n, conn=conn)["success"],
        "location": lambda n: entities.find_location(n, conn=conn) is not None,
        "number": lambda n: isinstance(n, int) and n > 0,
    }
    problems = [] if mission["success"] else ["it has no success criteria"]
    for c in mission["success"] + mission["failure"]:
        fields = CRITERIA.get(c.get("type"))
        if fields is None:
            problems.append(f"unknown criterion {c}")
            continue
        for field, kind in {**fields, "quantity": "number"}.items():
            value = c.get(field, 1 if field == "quantity" else "")
            if not lookups[kind](value):
                problems.append(f"{c['type']}: bad {field} {value!r}")
    for key, value in mission["rewards"].items():
        if key == "objects":
            problems += [f"unknown reward {n!r}" for n in value if not lookups["object"](n)]
        elif key not in ("xp", "gold") or not lookups["number"](value):
            problems.append(f"bad reward {key}: {value!r}")
    return problems


# ---------------------------------------------------------------------------
# The mission tool
# ---------------------------------------------------------------------------

def act(conn, action, name, character_name):
    """Carry out the mission tool: learn, accept, review or abandon."""
    resolved = entities.resolve_character(character_name, conn=conn)
    if not resolved["success"]:
        return resolved
    char = resolved["character"]
    missions = _load(conn, char["character_id"])

    if action == "review" and not name:
        return {"success": True, "missions": [_view(m) for m in missions if m["status"]]}

    mission = next((m for m in missions if _same(m["title"], name or "")), None)
    source = _source_here(conn, char, mission) if mission else None
    if mission is None or not (mission["status"] or source):
        known = [m["title"] for m in missions if m["status"]]
        return {
            "success": False,
            "error": (f"{char['name']} knows of no mission called '{name}' and nobody here "
                      f"offers it. Known missions: {', '.join(known) or 'none'}."),
        }
    title, status = mission["title"], mission["status"]

    if action == "review":
        if not status:
            return {"success": False,
                    "error": f"{char['name']} has not learned of '{title}' yet: use action='learn'."}
        return {"success": True, "mission": _view(mission)}

    if action == "learn":
        if not status:
            mission["status"] = KNOWN
            _save(conn, char["character_id"], mission)
        return {"success": True, "mission": _view(mission),
                "message": f"{char['name']} knows about '{title}' (from {source or 'before'})."}

    if action == "accept":
        if status in (ACTIVE, COMPLETED, FAILED):
            return {"success": False, "error": f"'{title}' is already {status}."}
        problems = problems_with(conn, mission)
        if problems:
            return {"success": False,
                    "error": f"'{title}' cannot be played: {'; '.join(problems)}."}
        if any(_met(conn, char, c, 0) for c in mission["failure"]):
            return {"success": False, "error": f"It is too late for '{title}'."}
        mission.update(status=ACTIVE, progress={})
        _save(conn, char["character_id"], mission)
        return {"success": True, "mission": _view(mission),
                "message": f"{char['name']} accepts the mission '{title}'."}

    # abandon
    if status != ACTIVE:
        return {"success": False, "error": f"'{title}' is not active."}
    mission.update(status=KNOWN, progress={})
    _save(conn, char["character_id"], mission)
    return {"success": True, "message": f"{char['name']} abandons the mission '{title}'."}


def _source_here(conn, char, mission):
    """Who or what within reach offers the mission (its name), or None."""
    present = entities.characters_in_location(char["location_id"], conn=conn)
    for other in present:
        if other["character_id"] == mission["giver_id"] and other["hp_current"] > 0:
            return other["name"]
    location = entities.location_by_id(char["location_id"], conn=conn)
    for inventory_id in (location["inventory_id"], char["inventory_id"]):
        for obj in entities.objects_in_inventory(inventory_id, conn=conn):
            if obj["visibility"] != "hidden" and any(
                    _same(t, mission["title"]) for t in titles_on_object(obj)):
                return obj["name"]
    return None


def _save(conn, character_id, mission):
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO character_missions (character_id, mission_id, status, progress) "
            "VALUES (%s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE status = VALUES(status), progress = VALUES(progress)",
            (character_id, mission["mission_id"], mission["status"],
             json.dumps(mission["progress"])))
    finally:
        cursor.close()


# ---------------------------------------------------------------------------
# Judging missions
# ---------------------------------------------------------------------------

def track(conn, result, transfer=False):
    """Judge all active missions after a successful tool call. `result` is
    the tool's result; with transfer=True it describes a moved item. Outcomes
    are added to it as "mission_updates"."""
    updates = []
    event = result if transfer else None
    changed = True
    while changed:  # a reward may complete another mission
        changed = False
        for (character_id, name) in entities._fetch(
                conn,
                "SELECT DISTINCT c.character_id, c.name FROM character_missions cm "
                "JOIN characters c ON c.character_id = cm.character_id "
                "WHERE cm.status = %s", (ACTIVE,)):
            for mission in _load(conn, character_id):
                if mission["status"] != ACTIVE:
                    continue
                char = entities.resolve_character(name, conn=conn)["character"]
                if event and _count(mission, char, event):
                    _save(conn, character_id, mission)
                update = _judge(conn, char, mission)
                if update:
                    updates.append(update)
                    changed = True
        event = None  # count the action only once
    if updates:
        result["mission_updates"] = updates
    return result


def _count(mission, char, event):
    """Add a transfer to the counted criteria it matches. True if any did."""
    counted = False
    for kind in ("success", "failure"):
        for i, c in enumerate(mission[kind]):
            if c["type"] == "give_item":
                matches = _same(event["from"], char["name"]) and _same(event["to"], c["to"])
            elif c["type"] == "take_item":
                matches = (_same(event["to"], char["name"]) and _same(event["from"], c["from"])
                           and not event["payment_gp"] and not event.get("gift"))
            else:
                continue
            if matches and _same(event["object"], c["object"]):
                key = f"{kind}:{i}"
                mission["progress"][key] = (
                    mission["progress"].get(key, 0) + event["quantity_moved"])
                counted = True
    return counted


def _met(conn, char, c, count):
    """Whether a criterion holds now; `count` is its progress, if counted."""
    kind, wanted = c["type"], c.get("quantity", 1)
    if kind in ("give_item", "take_item"):
        return count >= wanted
    if kind == "defeated":
        return entities.resolve_character(c["character"], conn=conn)["character"]["hp_current"] <= 0
    if kind == "reach_location":
        here = entities.location_by_id(char["location_id"], conn=conn)
        return entities.same_place(here["name"], c["location"])
    if kind == "skill":
        return int(char["skills"].get(c["weapon"].lower(), 0)) >= c["level"]
    inventory_id = (char["inventory_id"] if kind == "has_item"
                    else entities.find_location(c["location"], conn=conn)["inventory_id"])
    object_id = entities.resolve_object_definition(
        c["object"], conn=conn)["object"]["object_id"]
    return entities.get_quantity(inventory_id, object_id, conn=conn) >= wanted


def _judge(conn, char, mission):
    """Fail or complete a mission if its criteria say so. Returns the update
    to report, or None."""
    def met(kind):
        return [_met(conn, char, c, mission["progress"].get(f"{kind}:{i}", 0))
                for i, c in enumerate(mission[kind])]

    failures = met("failure")
    if any(failures):
        mission["status"] = FAILED
        _save(conn, char["character_id"], mission)
        reason = _describe(mission["failure"][failures.index(True)])
        return {"mission": mission["title"], "status": FAILED,
                "message": f"{char['name']} failed '{mission['title']}': {reason}. No reward."}
    if all(met("success")):
        mission["status"] = COMPLETED
        _save(conn, char["character_id"], mission)
        reward = _pay(conn, char, mission["rewards"])
        return {"mission": mission["title"], "status": COMPLETED, "reward": reward,
                "message": (f"{char['name']} completed '{mission['title']}' and receives "
                            f"{', '.join(reward) or 'no reward'}.")}
    return None


def _pay(conn, char, rewards):
    """Create the rewards for a character; returns them in plain words."""
    import game_tools  # game_tools imports this module

    if rewards.get("xp"):
        mechanics._add_xp(conn, char["character_id"], rewards["xp"])
    paid = _describe_rewards({**rewards, "objects": []})
    cursor = conn.cursor()
    try:
        if rewards.get("gold"):
            gold_id = entities.resolve_currency_instance_id(None, conn=conn)
            gold = entities.get_quantity(char["inventory_id"], gold_id, conn=conn)
            game_tools._set_object_quantity(
                cursor, char["inventory_id"], gold_id, gold + rewards["gold"])
        for name in rewards.get("objects", []):
            obj = entities.resolve_object_definition(name, conn=conn)["object"]
            inventory_id = char["inventory_id"]
            # Only one piece of armor can be carried: leave a second one here.
            if (obj["category"] or "").lower() == "armor" and entities.count_category(
                    conn, inventory_id, "armor"):
                inventory_id = entities.location_by_id(
                    char["location_id"], conn=conn)["inventory_id"]
                name += " (left on the floor: already wearing armor)"
            game_tools._generate_item(cursor, inventory_id, obj["object_id"], 1)
            paid.append(name)
    finally:
        cursor.close()
    return paid
