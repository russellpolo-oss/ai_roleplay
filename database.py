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


def get_connection_settings() -> dict:
    """Return connection settings from the environment (already loaded).

    Raises DatabaseError listing only missing variable *names*, never values.
    """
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
    return _shared_conn


def close_shared_connection():
    """Close the shared read connection (used on shutdown)."""
    global _shared_conn
    if _shared_conn is not None:
        try:
            _shared_conn.close()
        except MySQLError:
            pass
        _shared_conn = None


def fetch_all(query: str, params: tuple | list = ()) -> list:
    """Run a read-only query using the shared connection."""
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


def transaction(operations):
    """Run `operations(conn)` inside one transaction.

    Commits on success; rolls back everything on any exception.
    `operations` receives an open connection and may call helper functions
    with that connection. Returns whatever `operations` returns.
    """
    conn = None
    try:
        conn = get_connection()
        result = operations(conn)
        conn.commit()
        return result
    except MySQLError as exc:
        if conn is not None and conn.is_connected():
            try:
                conn.rollback()
            except MySQLError:
                pass
        if isinstance(exc, DatabaseError):
            raise
        raise DatabaseError(
            "Database transaction failed and was rolled back.", cause=exc
        ) from exc
    finally:
        if conn is not None and conn.is_connected():
            conn.close()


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