"""Wipe and rebuild the TEST database (DB_NAME_TEST, never the live one).

The dataset itself lives in a plain-text SQL file so it can be read and
edited directly:

  test_seed_data.sql  -- the known starting dataset (the file to edit when
                         you want to change starting conditions, or to use
                         as a restore-from point for a corrupted live db).

Steps performed by rebuild():
  1. CREATE DATABASE IF NOT EXISTS rpg_game_test (test-mode connection).
  2. Execute test_seed_structure.sql — explicit DROP TABLE IF EXISTS + CREATE
     TABLE for all 9 tables, so the tested structure is plain, reviewable SQL.
  3. Execute test_seed_data.sql — the known starting dataset.

Run directly:  python rebuild_test_db.py
Also imported by validate_tools.py (first thing it does).
"""

import os
import sys

import database

_HERE = os.path.dirname(os.path.abspath(__file__))
SEED_SQL_PATH = os.path.join(_HERE, "test_seed_data.sql")
STRUCTURE_SQL_PATH = os.path.join(_HERE, "test_seed_structure.sql")


def _create_database_if_missing():
    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS `{database._active_settings()['database']}`")
        cursor.close()
        conn.commit()
    finally:
        conn.close()


def _drop_all_tables():
    """Drop every table in the CURRENT database (test mode only).

    The explicit structure lives in test_seed_structure.sql, which rebuild()
    executes immediately after this.
    """
    if not database.is_test_mode():
        raise RuntimeError("refusing to drop tables outside test mode")
    tables = [r[0] for r in database.fetch_all("SHOW TABLES")]
    if not tables:
        return
    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        for t in tables:
            cursor.execute(f"DROP TABLE `{t}`")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
        cursor.close()
        conn.commit()
    finally:
        conn.close()


def _execute_sql_file(path):
    """Execute a .sql file of semicolon-separated statements.

    Statement boundaries are `;` at the end of a line (all statements in these
    files are written that way); `--` comment lines are skipped, string-aware
    so a `--` inside a quoted literal is preserved.
    """
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()

    statements = []
    cur = []
    for line in lines:
        if line.strip().startswith("--"):
            continue
        cur.append(line)
        if _ends_with_semicolon(line):
            statements.append("\n".join(cur))
            cur = []
    if "".join(cur).strip():
        raise ValueError(f"{path}: unterminated statement at end of file")

    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        for stmt in statements:
            cursor.execute(stmt)
        cursor.close()
        conn.commit()
    finally:
        conn.close()


def _ends_with_semicolon(line):
    """True if the line's code ends with a `;` not inside a string literal."""
    in_str = None
    i = 0
    last_code_char = ""
    while i < len(line):
        ch = line[i]
        if in_str:
            if ch == in_str:
                in_str = None
            i += 1
        elif ch in ("'", '"'):
            in_str = ch
            i += 1
        elif ch == "-" and i + 1 < len(line) and line[i + 1] == "-":
            if i == 0 or line[i - 1].isspace():
                break  # comment runs to end of line
            i += 1
        else:
            last_code_char = ch
            i += 1
    return last_code_char == ";"


def _recreate_from_live_schema():
    """Rebuild the test schema by executing test_seed_structure.sql."""
    _execute_sql_file(STRUCTURE_SQL_PATH)


def _seed():
    """Execute test_seed_data.sql against the (empty) test database."""
    _execute_sql_file(SEED_SQL_PATH)


def rebuild():
    """Wipe the test DB, recreate structure from live schema, seed data."""
    if not database.is_test_mode():
        raise RuntimeError("rebuild() requires test mode (set_test_mode(True))")
    _create_database_if_missing()
    # Cached connections hold open transactions; an idle snapshot blocks
    # DROP TABLE with 'Waiting for table metadata lock'. Close both first.
    database.close_shared_connection()
    database.close_txn_connection()
    _drop_all_tables()
    _recreate_from_live_schema()
    _seed()
    tables = sorted(r[0] for r in database.fetch_all("SHOW TABLES"))
    return f"test db '{database._active_settings()['database']}' rebuilt with tables: {tables}"


if __name__ == "__main__":
    database.set_test_mode(True)
    try:
        print(rebuild())
    except database.DatabaseError as exc:
        print(f"REBUILD FAILED: {exc}")
        sys.exit(1)