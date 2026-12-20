"""A/B runtime comparison: test-db rebuild WITH vs WITHOUT foreign keys.

The structure file (test_seed_structure.sql) is loaded once per run; the
'no FK' variant strips every CONSTRAINT ... FOREIGN KEY line at load time
(FOREIGN_KEY_CHECKS is irrelevant for CREATE TABLE — the constraints exist
because the DDL declares them).

Measures two things per variant, each on a freshly wiped + rebuilt test db:
  1. rebuild time (structure + seed, several runs)
  2. representative write-transaction time (the gameplay operations:
     purchase-beer generate path, a gift transfer, an interact mood write)

Run:  python fk_bench.py
"""

import re
import time

import database
import rebuild_test_db

_FK_LINE = re.compile(r"^\s*CONSTRAINT\s+\w+\s+FOREIGN KEY", re.IGNORECASE)


def _get_connection_with_retry(attempts: int = 5):
    """The DB server handshake occasionally times out; retry instead of dying."""
    last = None
    for i in range(attempts):
        try:
            return database.get_connection()
        except Exception as exc:
            last = exc
            print(f"  connection attempt {i + 1} failed: {type(exc).__name__}; retrying...")
            time.sleep(2)
    raise last


def load_structure(strip_fk: bool) -> str:
    with open(rebuild_test_db.STRUCTURE_SQL_PATH, encoding="utf-8") as f:
        lines = f.read().splitlines()
    if strip_fk:
        # Drop every CONSTRAINT ... FOREIGN KEY line. If stripping empties a
        # table body or leaves a dangling trailing comma, repair the syntax.
        out = []
        for line in lines:
            if _FK_LINE.match(line):
                continue
            if out and out[-1].rstrip().endswith(",") and line.strip().startswith(")"):
                # previous kept line ended a list whose remaining members were
                # all stripped: remove the dangling comma.
                out[-1] = out[-1].rstrip()[:-1]
            out.append(line)
        lines = out
    return "\n".join(lines)


def rebuild_with(structure_sql: str):
    """Wipe + rebuild the test db using the given structure SQL."""
    if not database.is_test_mode():
        raise RuntimeError("test mode required")
    rebuild_test_db._create_database_if_missing()
    database.close_shared_connection()
    database.close_txn_connection()
    rebuild_test_db._drop_all_tables()
    conn = database.get_connection()
    try:
        cursor = conn.cursor()
        for stmt in _split_sql(structure_sql):
            cursor.execute(stmt)
        cursor.close()
        conn.commit()
    finally:
        conn.close()
    rebuild_test_db._seed()


def _split_sql(sql: str):
    lines = sql.splitlines()
    statements, cur = [], []
    for line in lines:
        if line.strip().startswith("--"):
            continue
        cur.append(line)
        if rebuild_test_db._ends_with_semicolon(line):
            statements.append("\n".join(cur))
            cur = []
    return statements


def bench_transactions(n: int = 20) -> float:
    """Time n representative write transactions on the seeded test db."""
    import entities
    import game_tools

    ops = []

    def _buy(_conn):
        ops.append(game_tools.transfer_item("Glass of Beer", "Barmaid", "Thorin", price=1))

    def _gift(_conn):
        ops.append(game_tools.transfer_item("Dagger", "Thorin", "Knight"))

    def _mood(_conn):
        ops.append(game_tools.interact("Knight", "bench poke", "Grumpy", 5))

    database.close_shared_connection()
    database.close_txn_connection()
    # warm the connection first (handshake excluded from timing)
    database.transaction(lambda c: None)

    t0 = time.perf_counter()
    for fn in (_buy, _gift, _mood) * (n // 3 + 1):
        try:
            fn(None)
        except Exception:
            pass
    elapsed = time.perf_counter() - t0
    database.close_shared_connection()
    database.close_txn_connection()
    return elapsed


def run_variant(label: str, strip_fk: bool, rebuilds: int = 3, txns: int = 30):
    database.set_test_mode(True)
    structure = load_structure(strip_fk)
    times = []
    for _ in range(rebuilds):
        t0 = time.perf_counter()
        rebuild_with(structure)
        times.append(time.perf_counter() - t0)
    txn_time = bench_transactions(txns)
    print(f"[{label}] rebuild: min={min(times):.2f}s avg={sum(times)/len(times):.2f}s "
          f"({', '.join(f'{t:.2f}' for t in times)}) | "
          f"{txns} write txns: {txn_time:.2f}s ({txn_time/txns*1000:.1f} ms/txn)")
    return min(times), txn_time


if __name__ == "__main__":
    with_fk = run_variant("WITH FK   ", strip_fk=False)
    without = run_variant("WITHOUT FK", strip_fk=True)
    print()
    print(f"rebuild speedup : {with_fk[0]/without[0]:.2f}x")
    print(f"txn speedup     : {with_fk[1]/without[1]:.2f}x")