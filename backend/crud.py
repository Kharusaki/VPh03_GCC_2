from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .models import ALL_TABLES_SQL


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


class CRUD:
    """Single CRUD layer for the mini-CRM SQLite database.

    Notes:
    - WAL mode is enabled for safer concurrent reads/writes.
    - foreign_keys is enabled on every connection (SQLite default is OFF).
    - A lock serializes writes to avoid "database is locked" errors.
    """

    def __init__(self, db_path: str | Path = "db/crm.sqlite3", timeout: float = 10.0) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=self.timeout, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        # SQLite LOWER() only handles ASCII, which breaks Cyrillic search.
        # Register a Unicode-aware function under a neutral name (never LOWER).
        conn.create_function(
            "ci_lower",
            1,
            lambda value: str(value).casefold() if value is not None else "",
            deterministic=True,
        )
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                for sql in ALL_TABLES_SQL:
                    conn.execute(sql)
                conn.commit()
            finally:
                conn.close()

    # -------------------- Clients --------------------
    def create_client(self, name: str, contacts: str = "", status: str = "active") -> dict[str, Any]:
        now = _utc_now()
        status = self._normalize_client_status(status)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO clients (name, contacts, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (name.strip(), contacts.strip(), status, now, now),
                )
                conn.commit()
                client_id = int(cur.lastrowid)
            finally:
                conn.close()
        return self.get_client(client_id)  # type: ignore[return-value]

    def get_client(self, client_id: int) -> Optional[dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
            return _row_to_dict(row) if row else None
        finally:
            conn.close()

    def list_clients(self, include_archived: bool = True) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if include_archived:
                rows = conn.execute("SELECT * FROM clients ORDER BY id DESC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM clients WHERE status = 'active' ORDER BY id DESC"
                ).fetchall()
            return [_row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def update_client(
        self,
        client_id: int,
        *,
        name: Optional[str] = None,
        contacts: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        existing = self.get_client(client_id)
        if not existing:
            return None
        new_name = existing["name"] if name is None else name.strip()
        new_contacts = existing["contacts"] if contacts is None else contacts.strip()
        new_status = (
            existing["status"] if status is None else self._normalize_client_status(status)
        )
        now = _utc_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE clients
                    SET name = ?, contacts = ?, status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_name, new_contacts, new_status, now, client_id),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_client(client_id)

    def archive_client(self, client_id: int) -> Optional[dict[str, Any]]:
        return self.update_client(client_id, status="archived")

    def unarchive_client(self, client_id: int) -> Optional[dict[str, Any]]:
        return self.update_client(client_id, status="active")

    def delete_client(self, client_id: int) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM clients WHERE id = ?", (client_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def search_clients(self, query: str, include_archived: bool = True) -> list[dict[str, Any]]:
        q = f"%{query.strip().casefold()}%"
        conn = self._connect()
        try:
            if include_archived:
                rows = conn.execute(
                    """
                    SELECT * FROM clients
                    WHERE ci_lower(name) LIKE ? OR ci_lower(contacts) LIKE ? OR ci_lower(status) LIKE ?
                    ORDER BY id DESC
                    """,
                    (q, q, q),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM clients
                    WHERE status = 'active' AND (ci_lower(name) LIKE ? OR ci_lower(contacts) LIKE ?)
                    ORDER BY id DESC
                    """,
                    (q, q),
                ).fetchall()
            return [_row_to_dict(r) for r in rows]
        finally:
            conn.close()

    @staticmethod
    def _normalize_client_status(status: str) -> str:
        status = (status or "").strip().lower()
        if status not in {"active", "archived"}:
            raise ValueError("Client status must be 'active' or 'archived'.")
        return status

    # -------------------- Deals --------------------
    def create_deal(
        self,
        title: str,
        status: str = "new",
        amount: float = 0.0,
        client_id: Optional[int] = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        self._ensure_client_exists_if_set(client_id)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO deals (title, status, amount, client_id, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (title.strip(), status.strip(), float(amount), client_id, now, now),
                )
                conn.commit()
                deal_id = int(cur.lastrowid)
            finally:
                conn.close()
        return self.get_deal(deal_id)  # type: ignore[return-value]

    def get_deal(self, deal_id: int) -> Optional[dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()
            return _row_to_dict(row) if row else None
        finally:
            conn.close()

    def list_deals(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM deals ORDER BY id DESC").fetchall()
            return [_row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def update_deal(
        self,
        deal_id: int,
        *,
        title: Optional[str] = None,
        status: Optional[str] = None,
        amount: Optional[float] = None,
        client_id: Optional[int] = ...,  # type: ignore[assignment]
    ) -> Optional[dict[str, Any]]:
        existing = self.get_deal(deal_id)
        if not existing:
            return None
        new_title = existing["title"] if title is None else title.strip()
        new_status = existing["status"] if status is None else status.strip()
        new_amount = existing["amount"] if amount is None else float(amount)
        new_client_id = existing["client_id"] if client_id is ... else client_id
        self._ensure_client_exists_if_set(new_client_id)
        now = _utc_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE deals
                    SET title = ?, status = ?, amount = ?, client_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_title, new_status, new_amount, new_client_id, now, deal_id),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_deal(deal_id)

    def delete_deal(self, deal_id: int) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM deals WHERE id = ?", (deal_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def search_deals(self, query: str) -> list[dict[str, Any]]:
        q = f"%{query.strip().casefold()}%"
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM deals
                WHERE ci_lower(title) LIKE ? OR ci_lower(status) LIKE ?
                ORDER BY id DESC
                """,
                (q, q),
            ).fetchall()
            return [_row_to_dict(r) for r in rows]
        finally:
            conn.close()

    # -------------------- Tasks --------------------
    def create_task(
        self,
        description: str,
        due_date: Optional[str] = None,
        is_done: bool | int = False,
        client_id: Optional[int] = None,
        deal_id: Optional[int] = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        self._ensure_client_exists_if_set(client_id)
        self._ensure_deal_exists_if_set(deal_id)
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    """
                    INSERT INTO tasks (description, due_date, is_done, client_id, deal_id, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        description.strip(),
                        due_date,
                        1 if bool(is_done) else 0,
                        client_id,
                        deal_id,
                        now,
                        now,
                    ),
                )
                conn.commit()
                task_id = int(cur.lastrowid)
            finally:
                conn.close()
        return self.get_task(task_id)  # type: ignore[return-value]

    def get_task(self, task_id: int) -> Optional[dict[str, Any]]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return _row_to_dict(row) if row else None
        finally:
            conn.close()

    def list_tasks(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM tasks ORDER BY id DESC").fetchall()
            return [_row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def update_task(
        self,
        task_id: int,
        *,
        description: Optional[str] = None,
        due_date: Optional[str] = ...,  # type: ignore[assignment]
        is_done: Optional[bool | int] = None,
        client_id: Optional[int] = ...,  # type: ignore[assignment]
        deal_id: Optional[int] = ...,  # type: ignore[assignment]
    ) -> Optional[dict[str, Any]]:
        existing = self.get_task(task_id)
        if not existing:
            return None
        new_description = existing["description"] if description is None else description.strip()
        new_due_date = existing["due_date"] if due_date is ... else due_date
        new_is_done = existing["is_done"] if is_done is None else (1 if bool(is_done) else 0)
        new_client_id = existing["client_id"] if client_id is ... else client_id
        new_deal_id = existing["deal_id"] if deal_id is ... else deal_id
        self._ensure_client_exists_if_set(new_client_id)
        self._ensure_deal_exists_if_set(new_deal_id)
        now = _utc_now()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE tasks
                    SET description = ?, due_date = ?, is_done = ?, client_id = ?, deal_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_description,
                        new_due_date,
                        int(new_is_done),
                        new_client_id,
                        new_deal_id,
                        now,
                        task_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
        return self.get_task(task_id)

    def delete_task(self, task_id: int) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    # -------------------- Helpers --------------------
    def _ensure_client_exists_if_set(self, client_id: Optional[int]) -> None:
        if client_id is None:
            return
        if self.get_client(int(client_id)) is None:
            raise ValueError(f"Client with id={client_id} does not exist.")

    def _ensure_deal_exists_if_set(self, deal_id: Optional[int]) -> None:
        if deal_id is None:
            return
        if self.get_deal(int(deal_id)) is None:
            raise ValueError(f"Deal with id={deal_id} does not exist.")
