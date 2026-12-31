"""promote_test_data.py

Runs test_seed_data.sql against the LIVE database (rpg_game) so the live
dataset is replaced with the known test dataset. test_seed_data.sql is
idempotent: it deletes every id it owns before re-inserting, so this is a
clean replace and safe to re-run.

live_migrations.sql runs first, adding any columns the live database lacks.

Usage:  python promote_test_data.py
        python promote_test_data.py --migrate-only   # keep the current game: only
                                                     # update the structure
"""

import os
import sys

import database
import rebuild_test_db

MIGRATIONS_SQL_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "live_migrations.sql")


def promote(migrate_only=False):
    if database.is_test_mode():
        raise RuntimeError(
            "promote_test_data.py writes to the LIVE database; test mode is ON"
        )
    rebuild_test_db._execute_sql_file(MIGRATIONS_SQL_PATH)
    if migrate_only:
        print("Live database structure updated; the current game was kept.")
        return
    rebuild_test_db._execute_sql_file(rebuild_test_db.SEED_SQL_PATH)
    print("Live database replaced with test seed data.")


if __name__ == "__main__":
    if set(sys.argv[1:]) - {"--migrate-only"}:
        sys.exit(__doc__)
    promote(migrate_only="--migrate-only" in sys.argv)