"""SQLite-backed replay store: a paid tx hash can be redeemed once.

Replaces the original JSON file so concurrent server threads (and
restarts) cannot double-redeem the same payment. Stdlib only.
"""

from __future__ import annotations

import sqlite3
import threading
import time


class ReplayStore:
    """Thread-safe set of redeemed transaction hashes, persisted in SQLite.

    ``path=":memory:"`` gives an ephemeral store (demo/tests); a file
    path survives restarts, which is what ``serve`` mode uses.
    """

    def __init__(self, path: str = ":memory:"):
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        with self._lock, self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS redeemed_tx ("
                " tx_hash TEXT PRIMARY KEY,"
                " invoice_id TEXT NOT NULL,"
                " redeemed_at INTEGER NOT NULL)"
            )

    def contains(self, tx_hash: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM redeemed_tx WHERE tx_hash = ?", (tx_hash,)
            ).fetchone()
        return row is not None

    def claim(self, tx_hash: str, invoice_id: str) -> bool:
        """Atomically record redemption. False if already redeemed."""
        with self._lock:
            try:
                with self._conn:
                    self._conn.execute(
                        "INSERT INTO redeemed_tx VALUES (?, ?, ?)",
                        (tx_hash, invoice_id, int(time.time())),
                    )
            except sqlite3.IntegrityError:
                return False
        return True

    def count(self) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM redeemed_tx"
            ).fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
