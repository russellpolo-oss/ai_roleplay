"""Database access layer for the local AI Dungeon Master POC.

Loads connection settings from the existing project .env file and provides
parameterized, transaction-aware helpers for the remote MariaDB server.

Secrets are never printed or logged. No tables are ever created or modified
from this module.
"""

import os

import mysql.connector
from dotenv import load_dotenv
from mysql.connector import Error as MySQLError

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))

# Load the existing .env without overwriting it.
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))

_REQUIRED_VARS = ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD")


class DatabaseError(Exception):
    """Safe, LLM-friendly database error that never leaks credentials."""

    def __init__(self, message: str, cause: Exception | None = None):
        super().__init__(message)
        self.cause = cause


# When set (via set_test_mode, i.e. the --test-db CLI flag), all connection
# settings come from the DB_*_TEST variables instead of the live ones. The live
# database is only ever read/written when test mode is off.
_test_mode = False


def set_test_mode(enabled: bool):
    """Switch all connection helpers to the DB_*_TEST credentials."""
    global _test_mode, _txn_conn
    close_shared_connection()
    if _txn_conn is not None:
        try:
            _txn_conn.close()
        except MySQLError:
            pass
        _txn_conn = None
    _test_mode = bool(enabled)


def is_test_mode() -> bool:
    return _test_mode


def _active_settings() -> dict:
    """Return the active connection settings for the current mode."""
    if _test_mode:
        missing = [name for name in
                   ("DB_HOST_TEST", "DB_NAME_TEST", "DB_USER_TEST", "DB_PASSWORD_TEST")
                   if not os.environ.get(name)]
        if missing:
            raise DatabaseError(
                "Missing required .env variables for test mode: " + ", ".join(missing)
            )
        return {
            "host": os.environ["DB_HOST_TEST"],
            "port": int(os.environ.get("DB_PORT_TEST") or 3306),
            "database": os.environ["DB_NAME_TEST"],
            "user": os.environ["DB_USER_TEST"],
            "password": os.environ["DB_PASSWORD_TEST"],
        }
    missing = [name for name in _REQUIRED_VARS if not os.environ.get(name)]
    if missing:
        raise DatabaseError(
            "Missing required .env variables: " + ", ".join(missing)
        )
    return {
        "host": os.environ["DB_HOST"],
        "port": int(os.environ.get("DB_PORT") or 3306),
        "database": os.environ["DB_NAME"],
        "user": os.environ["DB_USER"],
        "password": os.environ["DB_PASSWORD"],
    }


def get_connection_settings() -> dict:
    """Return connection settings from the environment (already loaded).

    Raises DatabaseError listing only missing variable *names*, never values.
    """
    return _active_settings()


def get_connection():
    """Open a new connection to the configured MariaDB database."""
    try:
        conn = mysql.connector.connect(
            **get_connection_settings(),
            autocommit=False,
            use_pure=True,
            connection_timeout=10,
        )
        return conn
    except MySQLError as exc:
        # Deliberately generic: never echo connection details or credentials.
        raise DatabaseError(
            f"Failed to connect to database '{os.environ.get('DB_NAME', '?')}' "
            f"on host '{os.environ.get('DB_HOST', '?')}' (error code {exc.errno}).",
            cause=exc,
        ) from exc


# A single shared connection for read-only helpers. Reads are short and the
# connector pings/reconnects on drop, so this avoids a TCP+auth handshake per
# query against the remote server. Writes always use explicit transactions.
_shared_conn = None


def _get_shared_connection():
    global _shared_conn
    if _shared_conn is None or not _shared_conn.is_connected():
        try:
            if _shared_conn is not None:
                _shared_conn.close()
        except MySQLError:
            pass
        _shared_conn = get_connection()
        # Each read must see the latest committed state. Without autocommit
        # the first SELECT would pin a REPEATABLE READ snapshot for good.
        _shared_conn.autocommit = True
    return _shared_conn


def close_shared_connection():
    """Close the shared read connection (used on shutdown / mode switch)."""
    global _shared_conn
    if _shared_conn is not None:
        try:
            _shared_conn.close()
        except MySQLError:
            pass
        _shared_conn = None


def close_txn_connection():
    """Close the cached write-transaction connection.

    Must be called before DDL (DROP/ALTER TABLE) on a database that still has
    an open transaction: an idle connection holding a snapshot blocks DDL with
    'Waiting for table metadata lock'.
    """
    global _txn_conn
    if _txn_conn is not None:
        try:
            _txn_conn.close()
        except MySQLError:
            pass
        _txn_conn = None


# A cached connection for write transactions. Opening a fresh connection per
# transaction() call means a full TCP + auth handshake against the remote
# server every time — with dozens of tool calls that dominates runtime. This
# cache keeps one warm connection; a reentrancy guard makes nested
# transaction() calls join the outer transaction instead of opening a second
# connection (which would let an inner commit escape the outer rollback).
_txn_conn = None
_txn_depth = 0


def _get_txn_connection():
    global _txn_conn
    if _txn_conn is None or not _txn_conn.is_connected():
        if _txn_conn is not None:
            try:
                _txn_conn.close()
            except MySQLError:
                pass
        _txn_conn = get_connection()
    return _txn_conn


def _invalidate_txn_connection():
    global _txn_conn
    if _txn_conn is not None:
        try:
            _txn_conn.close()
        except MySQLError:
            pass
        _txn_conn = None


def fetch_all(query: str, params: tuple | list = ()) -> list:
    """Run a read-only query. Inside transaction() it uses the transaction's
    connection, so it sees that transaction's own writes; otherwise it uses
    the shared read connection."""
    if _txn_depth > 0:
        # Errors propagate as is: transaction() rolls back and wraps them.
        cursor = _get_txn_connection().cursor()
        try:
            return execute_and_fetch_all(cursor, query, params)
        finally:
            cursor.close()
    conn = _get_shared_connection()
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(query, params)
            return cursor.fetchall()
        finally:
            cursor.close()
    except MySQLError as exc:
        # One retry in case the shared connection was dropped server-side.
        close_shared_connection()
        conn = _get_shared_connection()
        try:
            cursor = conn.cursor()
            try:
                cursor.execute(query, params)
                return cursor.fetchall()
            finally:
                cursor.close()
        except MySQLError:
            raise DatabaseError(
                "Query failed. See server logs for details.", cause=exc) from exc


def fetch_one(query: str, params: tuple | list = ()):
    """Run a read-only query and return the first row or None."""
    rows = fetch_all(query, params)
    return rows[0] if rows else None


def execute_and_fetch_all(cursor, query: str, params: tuple | list = ()) -> list:
    """Execute a query on `cursor`, fully consuming the result set.

    mysql-connector-python (recent versions) tracks a pending result and raises
    InternalError("Unread result found") when a new statement is executed while
    a SELECT result is still buffered. Locking reads (FOR UPDATE) followed by
    further statements on the same cursor must therefore consume the rows
    immediately. Returns the fetched rows and leaves the connection ready for
    the next execute.
    """
    cursor.execute(query, params)
    return cursor.fetchall()


def transaction(operations):
    """Run `operations(conn)` inside one transaction.

    Commits on success; rolls back everything on any exception.
    `operations` receives an open connection and may call helper functions
    with that connection. Returns whatever `operations` returns.

    A warm connection is reused across calls to avoid a TCP+auth handshake per
    transaction. Nested transaction() calls join the outer transaction (a
    single connection, one commit/rollback at the outermost level), so an
    inner failure can no longer commit behind the outer transaction's back.
    """
    global _txn_depth
    _txn_depth += 1
    try:
        conn = _get_txn_connection()
        result = operations(conn)
        if _txn_depth == 1:
            conn.commit()
        return result
    except BaseException as exc:
        if _txn_depth <= 1:
            conn = _get_txn_connection()
            if conn.is_connected():
                try:
                    conn.rollback()
                except MySQLError:
                    pass
                _invalidate_txn_connection()
        if not isinstance(exc, MySQLError):
            raise
        # Log the real underlying error (sanitized: no credentials). The
        # LLM-facing message stays generic; the detail goes here.
        try:
            from main import log_activity
            import traceback as _tb
            log_activity("db_transaction_error", {
                "errno": getattr(exc, "errno", None),
                "msg": str(exc),
                "traceback": _tb.format_exc(),
            })
        except Exception:
            pass
        raise DatabaseError(
            "Database transaction failed and was rolled back.", cause=exc
        ) from exc
    finally:
        _txn_depth -= 1


def test_connection() -> tuple[bool, str]:
    """Return (ok, message) describing whether the DB is reachable."""
    try:
        conn = _get_shared_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT VERSION()")
        version = cursor.fetchone()[0]
        cursor.close()
        return True, f"Connected. MariaDB version: {version}"
    except DatabaseError as exc:
        close_shared_connection()
        return False, str(exc)
    except MySQLError as exc:
        close_shared_connection()
        return False, f"Connection error (code {exc.errno})."