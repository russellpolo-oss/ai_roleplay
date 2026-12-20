"""Measure the cost model: per-round-trip network latency vs FK overhead.

1. Handshake cost: connect+auth+close, N times.
2. Round-trip cost: trivial SELECT 1 on an open connection, N times.
3. DDL round-trip cost: a tiny CREATE/DROP TABLE, N times.
"""

import os
import time

import database
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def timed(fn, n, label):
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    dt = time.perf_counter() - t0
    print(f"{label}: {dt:.2f}s total, {dt / n * 1000:.1f} ms per op")


def main():
    database.set_test_mode(True)

    import mysql.connector

    def handshake():
        c = database.get_connection()
        c.close()

    timed(handshake, 10, "connect+auth+close ")

    conn = database.get_connection()
    cur = conn.cursor()

    def roundtrip():
        cur.execute("SELECT 1")
        cur.fetchall()

    timed(roundtrip, 100, "SELECT 1 round-trip ")

    def ddl():
        cur.execute("CREATE TABLE IF NOT EXISTS _bench_tmp (id INT PRIMARY KEY)")
        cur.execute("DROP TABLE _bench_tmp")
        conn.commit()

    timed(ddl, 10, "CREATE+DROP TABLE    ")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()