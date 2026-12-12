from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# SQLite type notes:
# - INTEGER PRIMARY KEY is the rowid alias.
# - TEXT is used for strings and ISO-8601 dates/timestamps.
# - REAL is used for money/amounts.
# - INTEGER is used for booleans (0/1) and foreign keys.
# - Foreign keys are enforced only when PRAGMA foreign_keys=ON is set per connection.

CLIENTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    contacts TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

DEALS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    amount REAL NOT NULL DEFAULT 0,
    client_id INTEGER NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (client_id) REFERENCES clients(id) ON DELETE SET NULL
);
"""

TASKS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    description TEXT NOT NULL,
    due_date TEXT NULL,
    is_done INTEGER NOT NULL DEFAULT 0 CHECK (is_done IN (0, 1)),
    client_id INTEGER NULL,
    deal_id INTEGER NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (client_id) REFERENCES clients(id) ON DELETE SET NULL,
    FOREIGN KEY (deal_id) REFERENCES deals(id) ON DELETE SET NULL
);
"""

INDEXES_SQL = [
    "CREATE INDEX IF NOT EXISTS idx_clients_name ON clients(name);",
    "CREATE INDEX IF NOT EXISTS idx_clients_status ON clients(status);",
    "CREATE INDEX IF NOT EXISTS idx_deals_title ON deals(title);",
    "CREATE INDEX IF NOT EXISTS idx_deals_client_id ON deals(client_id);",
    "CREATE INDEX IF NOT EXISTS idx_tasks_client_id ON tasks(client_id);",
    "CREATE INDEX IF NOT EXISTS idx_tasks_deal_id ON tasks(deal_id);",
]

ALL_TABLES_SQL = [CLIENTS_TABLE_SQL, DEALS_TABLE_SQL, TASKS_TABLE_SQL] + INDEXES_SQL


@dataclass
class Client:
    id: Optional[int]
    name: str
    contacts: str = ""
    status: str = "active"  # active | archived
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Deal:
    id: Optional[int]
    title: str
    status: str = "new"
    amount: float = 0.0
    client_id: Optional[int] = None
    created_at: str = ""
    updated_at: str = ""


@dataclass
class Task:
    id: Optional[int]
    description: str
    due_date: Optional[str] = None
    is_done: int = 0  # 0/1
    client_id: Optional[int] = None
    deal_id: Optional[int] = None
    created_at: str = ""
    updated_at: str = ""
