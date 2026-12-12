from __future__ import annotations

import csv
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import httpx
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from backend.config import PROJECT_ROOT, load_config, resolve_path, save_config


def _api_base() -> str:
    # Docker/compose can point the GUI at another API host; local runs keep using settings.json.
    env_value = os.environ.get("CRM_API_BASE_URL", "").strip()
    if env_value:
        return env_value.rstrip("/")
    return load_config().get("api_base_url", "http://127.0.0.1:8000").rstrip("/")


def _in_docker() -> bool:
    """True when the GUI runs inside the all-in-one container."""
    value = os.environ.get("CRM_IN_DOCKER", "").strip().lower()
    return value in {"1", "true", "yes", "on"} or Path("/.dockerenv").exists()


def _host_visible_path(path: Path) -> str:
    """Translate a container path to the path the user sees on the host."""
    if not _in_docker():
        return str(path)
    try:
        rel = path.resolve().relative_to((PROJECT_ROOT / "exports").resolve())
    except ValueError:
        return str(path)

    # The path is passed from compose as a host path, so keep its separator
    # style instead of letting pathlib turn it into a Linux path.
    raw = os.environ.get("CRM_HOST_EXPORTS_DIR", "").strip()
    if str(rel) == ".":
        return raw.rstrip("\\/") if raw else "exports"
    if raw:
        sep = "\\" if "\\" in raw else "/"
        return raw.rstrip("\\/") + sep + str(rel).replace("/", sep)
    return str(Path("exports") / rel)


BRIDGE_DIRNAME = ".crm_bridge"
BRIDGE_FILENAME = "last_clipboard.json"


def _publish_to_browser(text: str, title: str = "") -> None:
    """Hand a value over to the noVNC page in the host browser.

    The container cannot write to the host clipboard, and the VNC clipboard is
    not a reliable transport, so the value is written into a hidden folder in
    exports/, which websockify serves as /crm_bridge. The page polls it and
    shows explicit "Открыть ссылку" / "Копировать" buttons.
    """
    bridge_dir = PROJECT_ROOT / "exports" / BRIDGE_DIRNAME
    bridge_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "text": text,
        "title": title,
        # Offset-aware so the browser can parse it against its own clock
        # (the container may run in UTC while the user is not).
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    tmp_path = bridge_dir / (BRIDGE_FILENAME + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(bridge_dir / BRIDGE_FILENAME)


API_START_HINT = (
    "Запустите сервер API вручную:\n"
    "  .\\.venv\\Scripts\\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000\n"
    "или нажмите «Переподключиться» в строке состояния."
)


class ApiClient:
    """HTTP client with readable offline errors."""

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _offline_error(self, reason: str) -> RuntimeError:
        return RuntimeError(
            f"API недоступен ({self.base_url}): {reason}.\n\n"
            "Данные CRM хранятся локально (SQLite), но интерфейсу нужен локальный сервер API.\n"
            + API_START_HINT
        )

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        url = self.base_url + path
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.request(method, url, **kwargs)
        except httpx.ConnectError as exc:
            raise self._offline_error("не удалось установить соединение") from exc
        except httpx.TimeoutException as exc:
            raise self._offline_error(f"сервер не ответил за {self.timeout:g} с") from exc
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except Exception:
                detail = resp.text
            raise RuntimeError(f"HTTP {resp.status_code}: {detail}")
        if resp.content:
            return resp.json()
        return None

    def health(self, timeout: float = 2.0) -> bool:
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.get(self.base_url + "/health")
            return resp.status_code == 200
        except Exception:
            return False

    @property
    def is_local(self) -> bool:
        try:
            return (httpx.URL(self.base_url).host or "") in {"127.0.0.1", "localhost", "::1"}
        except Exception:
            return False

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> Any:
        return self.request("PUT", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Any:
        return self.request("DELETE", path, **kwargs)


def ensure_backend(api: ApiClient, wait_seconds: float = 20.0) -> tuple[bool, str, Optional[subprocess.Popen[Any]]]:
    """Check the API and, for a local address, start uvicorn automatically.

    Returns (ok, human readable status, spawned process or None).
    """
    if api.health():
        return True, "подключено", None
    if os.environ.get("CRM_DISABLE_API_AUTOSTART", "").strip().lower() in {"1", "true", "yes", "on"}:
        return False, "API недоступен (автозапуск отключён)", None
    if not api.is_local:
        return False, "удалённый API недоступен", None

    url = httpx.URL(api.base_url)
    host = url.host or "127.0.0.1"
    port = url.port or 8000
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", host, "--port", str(port)],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:  # pragma: no cover - environment specific
        return False, f"не удалось запустить сервер: {exc}", None

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False, "сервер API завершился при запуске", None
        if api.health(timeout=1.0):
            return True, "подключено (сервер запущен автоматически)", proc
        time.sleep(0.3)
    return False, f"сервер не ответил за {wait_seconds:g} с", proc


class GoogleManager:
    """Holds Google-related runtime state. Reset after settings change."""

    def __init__(self) -> None:
        self._oauth_creds = None

    def reset(self) -> None:
        self._oauth_creds = None

    def google_reachable(self, timeout: float = 4.0) -> bool:
        """Quick TCP check so an offline machine fails fast instead of hanging."""
        try:
            with socket.create_connection(("oauth2.googleapis.com", 443), timeout=timeout):
                return True
        except OSError:
            return False

    def get_oauth_creds(self):
        try:
            from google_integration.google_drive import get_oauth_credentials
        except Exception as e:
            raise RuntimeError(
                "Не установлены Google-зависимости или модуль интеграции недоступен. "
                "Установите requirements.txt (pip install -r requirements.txt). "
                f"Исходная ошибка: {e}"
            ) from e
        cfg = load_config()
        secret_value = str(cfg.get("google_oauth_client_secret_file") or "").strip()
        token_value = str(cfg.get("google_oauth_token_file") or "config/google_oauth_token.json").strip()
        if not secret_value and not token_value:
            raise RuntimeError(
                "Не выбран OAuth client secret JSON.\n"
                "Откройте вкладку «Настройки Google» и укажите файл client_secret*.json.\n"
                "Google-интеграция необязательна: CRM работает локально без неё, "
                "отчёты можно сохранять в CSV."
            )
        # A saved OAuth token is enough for export; the client secret is only
        # required when the token has to be refreshed/renewed. This also lets
        # the Docker image use a mounted token without mounting the secret.
        secret = resolve_path(secret_value) if secret_value else None
        token = resolve_path(token_value) if token_value else None
        # Do not cache broken state; only cache after success.
        try:
            creds = get_oauth_credentials(client_secret_path=secret, token_path=token)
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"Файл Google-настроек не найден: {exc}\n"
                "Проверьте путь на вкладке «Настройки Google»."
            ) from exc
        self._oauth_creds = creds
        return creds

    def build_sheets_client(self, spreadsheet_id: str):
        try:
            from google_integration.google_sheets import GoogleSheetsClient
        except Exception as e:
            raise RuntimeError(
                "Не найден модуль google_integration.google_sheets или зависимости Google API. "
                "Установите requirements.txt."
            ) from e
        creds = self.get_oauth_creds()
        # Build service using OAuth2 user credentials (personal account).
        from googleapiclient.discovery import build

        service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        return GoogleSheetsClient(spreadsheet_id=spreadsheet_id, service=service)

    def create_spreadsheet_via_drive(self, title: str) -> dict[str, Any]:
        """Create a Google Spreadsheet as the authorized user (OAuth2) using Drive API."""
        try:
            from google_integration.google_drive import GoogleOAuthDriveClient
        except Exception as e:
            raise RuntimeError(
                "Не найден модуль google_integration.google_drive или зависимости Google API. "
                "Установите requirements.txt."
            ) from e
        creds = self.get_oauth_creds()
        cfg = load_config()
        folder_id = (cfg.get("google_drive_folder_id") or "").strip() or None
        drive = GoogleOAuthDriveClient(creds)
        # Drive create gives us the file id; this is the spreadsheet id.
        return drive.create_file(
            name=title,
            mime_type="application/vnd.google-apps.spreadsheet",
            folder_id=folder_id,
        )


def _as_number(value: Any) -> Optional[float]:
    """Best-effort conversion: Treeview stores everything as text."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        raw = value.strip().replace(" ", "").replace("\u00a0", "")
        if not raw:
            return None
        if "," in raw and "." not in raw:
            raw = raw.replace(",", ".")
        try:
            return float(raw)
        except ValueError:
            return None
    return None


def analyze_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    numeric_sums: dict[str, float] = {}
    for row in rows:
        for k, v in row.items():
            if k == "id":
                continue
            number = _as_number(v)
            if number is not None:
                numeric_sums[k] = numeric_sums.get(k, 0.0) + number
    summary = {"total_rows": total}
    for k, v in numeric_sums.items():
        summary[f"sum_{k}"] = round(v, 2)
    return summary


def format_sheet(client: GoogleSheetsClient, sheet_name: str, headers: list[str], row_count: int, col_count: int) -> None:
    last_col = _col_letter(col_count)
    header_range = f"'{sheet_name}'!A1:{last_col}1"
    data_range = f"'{sheet_name}'!A1:{last_col}{max(1, row_count + 1)}"
    client.format_range(
        header_range,
        background_color="#1F3864",
        text_color="#FFFFFF",
        bold=True,
        horizontal_alignment="CENTER",
        vertical_alignment="MIDDLE",
    )
    client.set_borders(data_range)
    client.freeze(sheet_name, rows=1)
    # Auto-ish widths
    for i, h in enumerate(headers, start=1):
        width = max(100, min(260, len(str(h)) * 12 + 40))
        client.set_column_width(sheet_name, f"{_col_letter(i)}:{_col_letter(i)}", width)


def _col_letter(index: int) -> str:
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


class TableTab(ttk.Frame):
    def __init__(self, master: tk.Misc, app: "CRMApp", entity: str, columns: list[tuple[str, str, int]]):
        super().__init__(master)
        self.app = app
        self.entity = entity  # clients | deals | tasks
        self.columns = columns
        self._build_ui()

    def _build_ui(self) -> None:
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", padx=8, pady=6)

        ttk.Button(toolbar, text="Обновить", command=self.refresh).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Добавить", command=self.on_add).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Редактировать", command=self.on_edit).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Удалить", command=self.on_delete).pack(side="left", padx=2)

        if self.entity == "clients":
            ttk.Button(toolbar, text="Архивировать", command=self.on_archive).pack(side="left", padx=2)
            ttk.Button(toolbar, text="Разархивировать", command=self.on_unarchive).pack(side="left", padx=2)

        ttk.Button(toolbar, text="Выгрузить в Google", command=self.on_export).pack(side="right", padx=2)
        ttk.Button(toolbar, text="Экспорт в CSV (офлайн)", command=self.on_export_local).pack(side="right", padx=2)

        # Search
        search_frame = ttk.Frame(self)
        search_frame.pack(fill="x", padx=8, pady=(0, 6))
        ttk.Label(search_frame, text="Поиск:").pack(side="left")
        self.search_var = tk.StringVar()
        entry = ttk.Entry(search_frame, textvariable=self.search_var, width=40)
        entry.pack(side="left", padx=6)
        entry.bind("<Return>", lambda _e: self.on_search())
        ttk.Button(search_frame, text="Найти", command=self.on_search).pack(side="left", padx=2)
        ttk.Button(search_frame, text="Сброс", command=self.refresh).pack(side="left", padx=2)

        # Table
        table_frame = ttk.Frame(self)
        table_frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        cols = [c[0] for c in self.columns]
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=20)
        for key, title, width in self.columns:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w")

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.tree.bind("<Double-1>", lambda _e: self.on_edit())

    def api(self) -> ApiClient:
        return self.app.api

    def refresh(self, quiet: bool = False) -> None:
        """Refresh is always asynchronous so the interface never freezes."""
        self.refresh_async(quiet=quiet)

    def refresh_async(self, quiet: bool = False) -> None:
        """Refresh without freezing the Tk main loop (used on startup)."""
        client = self.app.api

        def worker() -> None:
            try:
                rows = client.get(f"/{self.entity}")
            except Exception as e:
                if not quiet:
                    msg = str(e)
                    self.app.post(lambda: messagebox.showerror("Ошибка", f"Не удалось загрузить данные:\n{msg}"))
                return
            self.app.post(lambda: self._fill(rows))

        threading.Thread(target=worker, daemon=True).start()

    def on_search(self) -> None:
        q = self.search_var.get().strip()
        if not q:
            self.refresh()
            return
        if self.entity not in ("clients", "deals"):
            # tasks: no search endpoint in spec, filter locally
            try:
                rows = self.api().get(f"/{self.entity}")
                ql = q.lower()
                rows = [r for r in rows if any(ql in str(v).lower() for v in r.values())]
                self._fill(rows)
            except Exception as e:
                messagebox.showerror("Ошибка", str(e))
            return
        try:
            rows = self.api().get(f"/{self.entity}/search", params={"q": q})
            self._fill(rows)
        except Exception as e:
            messagebox.showerror("Ошибка", f"Ошибка поиска:\n{e}")

    def _fill(self, rows: list[dict[str, Any]]) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for row in rows:
            values = [row.get(c[0], "") for c in self.columns]
            self.tree.insert("", "end", iid=str(row.get("id")), values=values)

    def selected_id(self) -> Optional[int]:
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            return int(sel[0])
        except Exception:
            return None

    def selected_row(self) -> Optional[dict[str, Any]]:
        sel = self.tree.selection()
        if not sel:
            return None
        item = self.tree.item(sel[0])
        vals = item.get("values", [])
        return {self.columns[i][0]: vals[i] for i in range(min(len(vals), len(self.columns)))}

    # ---- actions ----
    def on_add(self) -> None:
        data = self._open_form("Добавить")
        if not data:
            return
        try:
            self.api().post(f"/{self.entity}", json=data)
            self.refresh()
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def on_edit(self) -> None:
        row_id = self.selected_id()
        if not row_id:
            messagebox.showinfo("Выбор", "Выберите запись в таблице.")
            return
        current = self.selected_row() or {}
        data = self._open_form("Редактировать", current)
        if not data:
            return
        try:
            # For nullable fields in deals/tasks, mark *_set flags
            if self.entity == "deals":
                data["client_id_set"] = True
            if self.entity == "tasks":
                data["due_date_set"] = True
                data["client_id_set"] = True
                data["deal_id_set"] = True
            self.api().put(f"/{self.entity}/{row_id}", json=data)
            self.refresh()
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def on_delete(self) -> None:
        row_id = self.selected_id()
        if not row_id:
            messagebox.showinfo("Выбор", "Выберите запись.")
            return
        if not messagebox.askyesno("Подтверждение", f"Удалить запись #{row_id}?"):
            return
        try:
            self.api().delete(f"/{self.entity}/{row_id}")
            self.refresh()
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def on_archive(self) -> None:
        row_id = self.selected_id()
        if not row_id:
            return
        try:
            self.api().post(f"/clients/{row_id}/archive")
            self.refresh()
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def on_unarchive(self) -> None:
        row_id = self.selected_id()
        if not row_id:
            return
        try:
            self.api().post(f"/clients/{row_id}/unarchive")
            self.refresh()
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def _open_form(self, title: str, current: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
        current = current or {}
        dlg = tk.Toplevel(self)
        dlg.title(f"{title}: {self.entity}")
        dlg.transient(self.winfo_toplevel())
        dlg.grab_set()
        dlg.resizable(False, False)

        vars_map: dict[str, tk.Variable] = {}
        fields = self._form_fields()
        for i, (key, label, kind) in enumerate(fields):
            ttk.Label(dlg, text=label).grid(row=i, column=0, sticky="w", padx=8, pady=4)
            val = current.get(key, "")
            if kind == "bool":
                var = tk.BooleanVar(value=bool(val) and str(val) not in ("0", "False", "false", ""))
                cb = ttk.Checkbutton(dlg, variable=var)
                cb.grid(row=i, column=1, sticky="w", padx=8, pady=4)
                vars_map[key] = var
            else:
                var = tk.StringVar(value="" if val is None else str(val))
                ent = ttk.Entry(dlg, textvariable=var, width=45)
                ent.grid(row=i, column=1, sticky="w", padx=8, pady=4)
                vars_map[key] = var

        result: dict[str, Any] = {}

        def on_ok() -> None:
            try:
                result.update(self._collect_form(vars_map))
            except ValueError as e:
                messagebox.showerror("Валидация", str(e), parent=dlg)
                return
            dlg.destroy()

        def on_cancel() -> None:
            dlg.destroy()

        btns = ttk.Frame(dlg)
        btns.grid(row=len(fields), column=0, columnspan=2, pady=10)
        ttk.Button(btns, text="OK", command=on_ok).pack(side="left", padx=6)
        ttk.Button(btns, text="Отмена", command=on_cancel).pack(side="left", padx=6)
        dlg.wait_window()
        return result or None

    def _form_fields(self) -> list[tuple[str, str, str]]:
        if self.entity == "clients":
            return [
                ("name", "Имя *", "str"),
                ("contacts", "Контакты", "str"),
                ("status", "Статус (active/archived)", "str"),
            ]
        if self.entity == "deals":
            return [
                ("title", "Название *", "str"),
                ("status", "Статус", "str"),
                ("amount", "Сумма", "float"),
                ("client_id", "ID клиента (пусто = NULL)", "int_or_null"),
            ]
        if self.entity == "tasks":
            return [
                ("description", "Описание *", "str"),
                ("due_date", "Срок (YYYY-MM-DD, пусто = NULL)", "str_or_null"),
                ("is_done", "Выполнена", "bool"),
                ("client_id", "ID клиента (пусто = NULL)", "int_or_null"),
                ("deal_id", "ID сделки (пусто = NULL)", "int_or_null"),
            ]
        return []

    def _collect_form(self, vars_map: dict[str, tk.Variable]) -> dict[str, Any]:
        data: dict[str, Any] = {}
        for key, _label, kind in self._form_fields():
            var = vars_map[key]
            if kind == "bool":
                data[key] = bool(var.get())
            elif kind == "int_or_null":
                raw = str(var.get()).strip()
                data[key] = int(raw) if raw else None
            elif kind == "float":
                raw = str(var.get()).strip()
                data[key] = float(raw) if raw else 0.0
            elif kind == "str_or_null":
                raw = str(var.get()).strip()
                data[key] = raw if raw else None
            else:
                data[key] = str(var.get()).strip()
        # basic required validation
        if self.entity == "clients" and not data.get("name"):
            raise ValueError("Имя клиента обязательно.")
        if self.entity == "deals" and not data.get("title"):
            raise ValueError("Название сделки обязательно.")
        if self.entity == "tasks" and not data.get("description"):
            raise ValueError("Описание задачи обязательно.")
        if self.entity == "clients":
            data.setdefault("status", "active")
        return data

    # ---- export ----
    def _collect_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item_id in self.tree.get_children():
            vals = self.tree.item(item_id).get("values", [])
            rows.append({self.columns[i][0]: vals[i] for i in range(min(len(vals), len(self.columns)))})
        return rows

    def on_export(self) -> None:
        """Export to Google Sheets (requires internet + Google account)."""
        rows = self._collect_rows()
        if not rows:
            messagebox.showinfo("Экспорт", "Нет данных для выгрузки.")
            return
        self.app.set_status("Выгрузка в Google...")

        def worker() -> None:
            try:
                result = self._export_rows(rows)
            except Exception as e:
                msg = str(e)
                self.app.post(lambda: self._export_failed(rows, msg))
                return
            self.app.post(lambda: self._show_export_success(result))

        threading.Thread(target=worker, daemon=True).start()

    def _export_failed(self, rows: list[dict[str, Any]], msg: str) -> None:
        self.app.set_status("Google недоступен — доступен локальный экспорт в CSV")
        if messagebox.askyesno(
            "Google недоступен",
            "Не удалось выгрузить отчёт в Google:\n\n"
            f"{msg}\n\n"
            "CRM полностью работает и без Google — данные хранятся локально.\n"
            "Сохранить этот отчёт в CSV-файл на компьютере?",
        ):
            self._save_csv(rows)

    def on_export_local(self) -> None:
        """Offline export: always works, no Google required."""
        rows = self._collect_rows()
        if not rows:
            messagebox.showinfo("Экспорт", "Нет данных для выгрузки.")
            return
        self._save_csv(rows)

    def _save_csv(self, rows: list[dict[str, Any]]) -> None:
        try:
            path = self._export_rows_local(rows)
        except Exception as e:
            messagebox.showerror("Ошибка экспорта", f"Не удалось сохранить CSV:\n{e}")
            return
        self.app.set_status(f"Отчёт сохранён: {path.name}")
        self._show_local_export_success(path)

    def _export_rows_local(self, rows: list[dict[str, Any]]) -> Path:
        summary = analyze_rows(rows)
        headers = [c[0] for c in self.columns]
        timestamp = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
        exports_dir = PROJECT_ROOT / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        path = exports_dir / f"CRM Report - {self.entity} - {timestamp}.csv"
        # utf-8-sig + ';' opens correctly in Russian Excel.
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow(headers)
            for row in rows:
                writer.writerow([row.get(h, "") for h in headers])
            writer.writerow([])
            writer.writerow(["Summary", "Value"])
            for key, value in summary.items():
                writer.writerow([key, value])
        return path

    def _export_rows(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        # 1) collect + analyze (already collected)
        summary = analyze_rows(rows)
        headers = [c[0] for c in self.columns]
        timestamp = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
        title = f"CRM Report - {self.entity} - {timestamp}"

        # 2) create spreadsheet on behalf of personal account (OAuth2) via google_drive module
        gm: GoogleManager = self.app.google_manager
        created = gm.create_spreadsheet_via_drive(title)
        spreadsheet_id = created.get("id") or created.get("spreadsheetId")
        if not spreadsheet_id:
            raise RuntimeError("Не удалось получить ID созданной таблицы.")
        # log ID
        print(f"[export] created spreadsheet_id={spreadsheet_id} title={title}")

        # 3) write data via google_sheets.py (using OAuth service, no rewrite of module)
        sheets_client = gm.build_sheets_client(spreadsheet_id)
        sheet_name = "Отчёт"
        # Ensure sheet exists with expected name
        try:
            existing = sheets_client.get_sheet_names()
            if sheet_name not in existing and existing:
                sheets_client.rename_sheet(existing[0], sheet_name)
        except Exception:
            pass

        values = [headers]
        for r in rows:
            values.append([r.get(h, "") for h in headers])

        # Append summary as extra rows
        values.append([])
        values.append(["Summary", "Value"])
        for k, v in summary.items():
            values.append([k, v])

        sheets_client.write_range(f"'{sheet_name}'!A1", values)
        format_sheet(sheets_client, sheet_name, headers, len(rows), len(headers))

        # 4) build link
        url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}"
        print(f"[export] spreadsheet_url={url}")
        return {"spreadsheet_id": spreadsheet_id, "url": url, "title": title}

    def _show_export_success(self, result: dict[str, Any]) -> None:
        dlg = tk.Toplevel(self)
        dlg.title("Отчёт создан")
        dlg.transient(self.winfo_toplevel())
        dlg.grab_set()

        ttk.Label(dlg, text="Отчёт успешно создан.", font=("Segoe UI", 10, "bold")).pack(padx=12, pady=(12, 6))
        ttk.Label(dlg, text=result.get("title", "")).pack(padx=12, pady=2)

        url = result.get("url", "")
        link_var = tk.StringVar(value=url)
        entry = ttk.Entry(dlg, textvariable=link_var, width=80)
        entry.pack(padx=12, pady=6)
        entry.configure(state="readonly")
        entry.focus_set()
        entry.selection_range(0, tk.END)

        if _in_docker() and url:
            # Publish immediately: the panel in the browser shows up on its own,
            # so the link is one click away even if the user closes this dialog.
            try:
                _publish_to_browser(url, title="Ссылка на отчёт")
            except Exception:
                pass

        if _in_docker():
            ttk.Label(
                dlg,
                text=(
                    "GUI работает в контейнере, поэтому браузер на компьютере открывает не оно.\n"
                    "Ссылка уже отправлена в окно noVNC: справа внизу появилась зелёная кнопка "
                    "«CRM: ссылка на отчёт» — нажмите её, затем «Открыть ссылку» или «Копировать»."
                ),
                wraplength=620,
                justify="left",
                foreground="#555555",
            ).pack(fill="x", padx=12, pady=(0, 4))

        btns = ttk.Frame(dlg)
        btns.pack(pady=10)
        if _in_docker():
            ttk.Button(btns, text="Открыть в браузере", command=lambda: self._open_url(url)).pack(side="left", padx=6)
        else:
            ttk.Button(btns, text="Открыть", command=lambda: self._open_url(url)).pack(side="left", padx=6)
        ttk.Button(
            btns,
            text="Скопировать ссылку" if _in_docker() else "Копировать ссылку",
            command=lambda: self._copy_to_clipboard(url),
        ).pack(side="left", padx=6)
        ttk.Button(btns, text="Закрыть", command=dlg.destroy).pack(side="left", padx=6)

    def _show_local_export_success(self, path: Path) -> None:
        dlg = tk.Toplevel(self)
        dlg.title("Отчёт сохранён")
        dlg.transient(self.winfo_toplevel())
        dlg.grab_set()

        ttk.Label(dlg, text="Отчёт сохранён локально (Google не требуется).", font=("Segoe UI", 10, "bold")).pack(
            padx=12, pady=(12, 6)
        )
        ttk.Label(dlg, text="Файл открывается в Excel; кодировка и разделитель подобраны для русского Excel.").pack(
            padx=12, pady=(0, 6)
        )

        display_path = _host_visible_path(path)
        path_var = tk.StringVar(value=display_path)
        entry = ttk.Entry(dlg, textvariable=path_var, width=90)
        entry.pack(padx=12, pady=6)
        entry.configure(state="readonly")
        entry.focus_set()
        entry.selection_range(0, tk.END)

        if _in_docker():
            ttk.Label(
                dlg,
                text=(
                    "Файл уже лежит в папке exports на компьютере (она подключена к контейнеру). "
                    "Откройте её в проводнике. Путь можно скопировать кнопкой ниже; "
                    "если вставка не сработала, используйте панель «Clipboard» в noVNC."
                ),
                wraplength=620,
                justify="left",
                foreground="#555555",
            ).pack(fill="x", padx=12, pady=(0, 4))

        btns = ttk.Frame(dlg)
        btns.pack(pady=10)
        if _in_docker():
            ttk.Button(
                btns,
                text="Скопировать путь к файлу",
                command=lambda: self._copy_to_clipboard(display_path),
            ).pack(side="left", padx=6)
            ttk.Button(
                btns,
                text="Скопировать путь к папке",
                command=lambda: self._copy_to_clipboard(_host_visible_path(path.parent)),
            ).pack(side="left", padx=6)
        else:
            ttk.Button(btns, text="Открыть файл", command=lambda: self._open_path(path)).pack(side="left", padx=6)
            ttk.Button(btns, text="Открыть папку", command=lambda: self._open_path(path.parent)).pack(side="left", padx=6)
            ttk.Button(btns, text="Копировать путь", command=lambda: self._copy_to_clipboard(str(path))).pack(
                side="left", padx=6
            )
        ttk.Button(btns, text="Закрыть", command=dlg.destroy).pack(side="left", padx=6)

    def _open_url(self, url: str) -> None:
        if _in_docker():
            # A container cannot launch the host's default browser. The link is
            # published to the noVNC page, which shows an "Открыть ссылку"
            # button that opens it in a real tab.
            _publish_to_browser(url, title="Ссылка на отчёт")
            self.app.set_status("Ссылка отправлена в панель «Буфер обмена CRM» в окне браузера")
            return
        try:
            opened = webbrowser.open(url)
        except Exception:
            opened = False
        if not opened:
            self._copy_to_clipboard(url)

    def _open_path(self, path: Path) -> None:
        if _in_docker():
            # Files are on the host via the exports bind mount; opening them
            # from inside the container would only affect the container.
            self._copy_to_clipboard(_host_visible_path(path))
            return
        try:
            if os.name == "nt":
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось открыть:\n{e}")

    def _copy_to_clipboard(self, text: str, notify: bool = True) -> None:
        try:
            if _in_docker():
                # The X clipboard is not a reliable transport to the host, so
                # the value is published to the noVNC page instead.
                _publish_to_browser(text, title="Скопировано в CRM")
                if notify:
                    messagebox.showinfo(
                        "Буфер обмена",
                        "Значение отправлено в окно браузера.\n\n"
                        "Справа внизу в noVNC есть кнопка «CRM: ссылка на отчёт» — "
                        "нажмите её, затем «Копировать» или «Открыть ссылку».",
                    )
                return
            # Keep the widget that owns the X selection alive for as long as the
            # value is needed: clipboard data is served on demand, not copied.
            root = self.winfo_toplevel()
            root.clipboard_clear()
            root.clipboard_append(text)
            root.update()
            if notify:
                messagebox.showinfo("Буфер обмена", "Скопировано.")
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось скопировать:\n{e}\n\n{text}")


class SettingsTab(ttk.Frame):
    def __init__(self, master: tk.Misc, app: "CRMApp") -> None:
        super().__init__(master)
        self.app = app
        self._build_ui()
        self.load_from_config()

    def _build_ui(self) -> None:
        frm = ttk.Frame(self)
        frm.pack(fill="x", padx=12, pady=12)

        self.sa_var = tk.StringVar()
        self.oauth_var = tk.StringVar()
        self.folder_var = tk.StringVar()
        self.api_var = tk.StringVar()
        self.show_secrets = tk.BooleanVar(value=False)

        row = 0
        ttk.Label(frm, text="JSON сервисного аккаунта (Drive, от сервисного аккаунта):").grid(row=row, column=0, sticky="w", pady=4)
        row += 1
        self.sa_entry = ttk.Entry(frm, textvariable=self.sa_var, width=80, show="*")
        self.sa_entry.grid(row=row, column=0, sticky="we", padx=(0, 6))
        ttk.Button(frm, text="Выбрать...", command=self.pick_sa).grid(row=row, column=1, sticky="w")
        row += 1

        ttk.Label(frm, text="OAuth2 client secret JSON (Google Docs/Sheets от личного аккаунта):").grid(row=row, column=0, sticky="w", pady=4)
        row += 1
        self.oauth_entry = ttk.Entry(frm, textvariable=self.oauth_var, width=80, show="*")
        self.oauth_entry.grid(row=row, column=0, sticky="we", padx=(0, 6))
        ttk.Button(frm, text="Выбрать...", command=self.pick_oauth).grid(row=row, column=1, sticky="w")
        row += 1

        ttk.Label(frm, text="ID папки Google Drive:").grid(row=row, column=0, sticky="w", pady=4)
        row += 1
        self.folder_entry = ttk.Entry(frm, textvariable=self.folder_var, width=80, show="*")
        self.folder_entry.grid(row=row, column=0, sticky="we", padx=(0, 6))
        ttk.Button(frm, text="Вставить", command=self.paste_folder_id).grid(row=row, column=1, sticky="w")
        row += 1

        ttk.Label(frm, text="Базовый URL API (FastAPI):").grid(row=row, column=0, sticky="w", pady=4)
        row += 1
        ttk.Entry(frm, textvariable=self.api_var, width=80).grid(row=row, column=0, sticky="we", padx=(0, 6))
        row += 1

        actions = ttk.Frame(frm)
        actions.grid(row=row, column=0, sticky="w", pady=12)
        ttk.Button(actions, text="Сохранить настройки", command=self.save).pack(side="left", padx=4)
        ttk.Button(actions, text="Перечитать", command=self.load_from_config).pack(side="left", padx=4)
        ttk.Button(actions, text="Проверить OAuth (необязательно)", command=self.test_oauth).pack(side="left", padx=4)
        ttk.Button(actions, text="Очистить Google-поля", command=self.clear_google_fields).pack(side="left", padx=4)
        ttk.Checkbutton(
            actions,
            text="Показать значения",
            variable=self.show_secrets,
            command=self._apply_visibility,
        ).pack(side="left", padx=(12, 4))

        frm.columnconfigure(0, weight=1)

        hint = (
            "Google-интеграция необязательна: клиенты, сделки и задачи хранятся локально в SQLite "
            "и работают без интернета. Без Google доступен экспорт отчётов в CSV.\n"
            "Пути к JSON-файлам и ID папки скрыты звёздочками. Включите «Показать значения», чтобы проверить их. "
            "Сами JSON-ключи и OAuth-токен в settings.json не записываются — только пути к файлам.\n"
            "В Docker выбирайте файлы из папки config/: она подключена к контейнеру. "
            "Файлы ключей и токен исключены из Git и Docker-образа.\n"
            "После сохранения настроек кэш Google-клиентов сбрасывается."
        )
        ttk.Label(self, text=hint, foreground="#555555", wraplength=900, justify="left").pack(fill="x", padx=12, pady=(0, 12))

    def pick_sa(self) -> None:
        path = filedialog.askopenfilename(title="Выберите JSON сервисного аккаунта", filetypes=[("JSON", "*.json"), ("All", "*.*")])
        if path:
            self.sa_var.set(path)

    def pick_oauth(self) -> None:
        path = filedialog.askopenfilename(title="Выберите OAuth2 client secret JSON", filetypes=[("JSON", "*.json"), ("All", "*.*")])
        if path:
            self.oauth_var.set(path)

    def paste_folder_id(self) -> None:
        # Ctrl+V may not work in ttk.Entry in this environment; explicit clipboard_get.
        try:
            text = self.clipboard_get()
        except Exception as e:
            messagebox.showerror("Буфер обмена", f"Не удалось прочитать буфер обмена:\n{e}")
            return
        text = str(text).strip().split()[0] if str(text).strip() else ""
        self.folder_var.set(text)

    def _apply_visibility(self) -> None:
        show = "" if self.show_secrets.get() else "*"
        for entry in (self.sa_entry, self.oauth_entry, self.folder_entry):
            entry.configure(show=show)

    def load_from_config(self) -> None:
        cfg = load_config()
        self.sa_var.set(cfg.get("google_service_account_file", ""))
        self.oauth_var.set(cfg.get("google_oauth_client_secret_file", ""))
        self.folder_var.set(cfg.get("google_drive_folder_id", ""))
        self.api_var.set(cfg.get("api_base_url", "http://127.0.0.1:8000"))
        self._apply_visibility()

    def clear_google_fields(self) -> None:
        self.sa_var.set("")
        self.oauth_var.set("")
        self.folder_var.set("")
        messagebox.showinfo(
            "Настройки",
            "Поля Google очищены. Нажмите «Сохранить настройки», чтобы записать изменения.",
        )

    def save(self) -> None:
        sa_value = self.sa_var.get().strip()
        oauth_value = self.oauth_var.get().strip()
        # Protect against pasting the JSON body instead of a path: settings.json
        # must never contain a private key or client secret.
        for label, value in (
            ("JSON сервисного аккаунта", sa_value),
            ("OAuth2 client secret", oauth_value),
        ):
            if value.startswith("{") or '"private_key"' in value or '"client_secret"' in value:
                messagebox.showerror(
                    "Настройки",
                    f"В поле «{label}» указан путь к файлу, а не его содержимое. "
                    "Вставьте только путь к JSON-файлу.",
                )
                return

        updates = {
            "google_service_account_file": sa_value,
            "google_oauth_client_secret_file": oauth_value,
            "google_drive_folder_id": self.folder_var.get().strip(),
            "api_base_url": self.api_var.get().strip().rstrip("/") or "http://127.0.0.1:8000",
        }
        save_config(updates)
        # Critical: reset cached google clients so next export uses fresh settings.
        self.app.google_manager.reset()
        self.app.refresh_api_base()
        self._apply_visibility()
        messagebox.showinfo("Настройки", "Настройки сохранены. Кэш Google-клиентов сброшен.")

    def test_oauth(self) -> None:
        # Save first to ensure we test current values.
        self.save()
        self.app.set_status("Проверка доступа к Google...")

        def worker() -> None:
            try:
                if not self.app.google_manager.google_reachable():
                    raise RuntimeError(
                        "Google недоступен: нет соединения с oauth2.googleapis.com "
                        "(нет интернета, включён VPN/блокировка или прокси).\n\n"
                        "Это не мешает работе CRM: данные хранятся локально, "
                        "а отчёты можно сохранять в CSV кнопкой «Экспорт в CSV (офлайн)»."
                    )
                creds = self.app.google_manager.get_oauth_creds()
                ok = bool(creds and creds.valid)
                self.app.post(lambda: self.app.set_status("Google: авторизация успешна" if ok else "Google: авторизация не выполнена"))
                self.app.post(lambda: messagebox.showinfo("OAuth", "Авторизация успешна." if ok else "Авторизация не выполнена."))
            except Exception as e:
                msg = str(e)
                self.app.post(lambda: self.app.set_status("Google недоступен — работаем локально"))
                self.app.post(lambda: messagebox.showerror("OAuth ошибка", msg))

        threading.Thread(target=worker, daemon=True).start()


class CRMApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Mini CRM")
        self.geometry("1250x720")
        self.google_manager = GoogleManager()
        self.api = ApiClient(_api_base())

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True)

        self.clients_tab = TableTab(nb, self, "clients", [
            ("id", "ID", 60),
            ("name", "Имя", 220),
            ("contacts", "Контакты", 260),
            ("status", "Статус", 100),
            ("created_at", "Создан", 180),
            ("updated_at", "Обновлён", 180),
        ])
        self.deals_tab = TableTab(nb, self, "deals", [
            ("id", "ID", 60),
            ("title", "Название", 260),
            ("status", "Статус", 120),
            ("amount", "Сумма", 120),
            ("client_id", "ID клиента", 100),
            ("created_at", "Создан", 180),
            ("updated_at", "Обновлён", 180),
        ])
        self.tasks_tab = TableTab(nb, self, "tasks", [
            ("id", "ID", 60),
            ("description", "Описание", 300),
            ("due_date", "Срок", 120),
            ("is_done", "Выполнена", 90),
            ("client_id", "ID клиента", 90),
            ("deal_id", "ID сделки", 90),
            ("created_at", "Создан", 170),
            ("updated_at", "Обновлён", 170),
        ])
        self.settings_tab = SettingsTab(nb, self)

        nb.add(self.clients_tab, text="Клиенты")
        nb.add(self.deals_tab, text="Сделки")
        nb.add(self.tasks_tab, text="Задачи")
        nb.add(self.settings_tab, text="Настройки Google")

        self._build_statusbar()
        self._api_proc: Optional[subprocess.Popen[Any]] = None
        self._bootstrap_running = False
        self._ui_queue: queue.Queue[Any] = queue.Queue()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_ui()
        self.after(200, self._bootstrap)

    # ---- thread -> UI bridge (Tk must only be touched from the main thread) ----
    def post(self, callback: Any) -> None:
        self._ui_queue.put(callback)

    def _poll_ui(self) -> None:
        while True:
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:  # pragma: no cover - keep the UI alive
                traceback.print_exc()
        self.after(60, self._poll_ui)

    def _build_statusbar(self) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill="x", side="bottom")
        self.status_var = tk.StringVar(value=f"API: {_api_base()} · проверка...")
        self.status_label = ttk.Label(bar, textvariable=self.status_var, anchor="w", relief="sunken")
        self.status_label.pack(side="left", fill="x", expand=True)
        ttk.Button(bar, text="Переподключиться", command=self._bootstrap).pack(side="right", padx=2, pady=1)

    def set_status(self, text: str, ok: Optional[bool] = None) -> None:
        prefix = ""
        if ok is True:
            prefix = "API: подключено · "
        elif ok is False:
            prefix = "API: НЕТ СВЯЗИ · "
        self.status_var.set(f"{prefix}{text}")

    def set_api_status(self, ok: bool, detail: str = "") -> None:
        base = _api_base()
        if ok:
            self.set_status(f"{base} · {detail or 'подключено'}", ok=True)
        else:
            self.set_status(f"{base} · {detail or 'нет связи'}", ok=False)

    def refresh_api_base(self) -> None:
        self.api = ApiClient(_api_base())
        self._bootstrap()

    def _bootstrap(self) -> None:
        """Check/start the local API in a background thread; never block the UI."""
        if self._bootstrap_running:
            return
        self._bootstrap_running = True
        self.set_status(f"{_api_base()} · подключение...")
        api = self.api

        def worker() -> None:
            try:
                ok, detail, proc = ensure_backend(api)
            except Exception as exc:  # pragma: no cover - defensive
                ok, detail, proc = False, str(exc), None

            def apply() -> None:
                self._bootstrap_running = False
                if proc is not None and self._api_proc is None:
                    self._api_proc = proc
                self.set_api_status(ok, detail)
                if ok:
                    self.initial_load()

            self.post(apply)

        threading.Thread(target=worker, daemon=True).start()

    def initial_load(self) -> None:
        """Load tables asynchronously; a dead API never blocks the interface."""
        for tab in (self.clients_tab, self.deals_tab, self.tasks_tab):
            tab.refresh_async(quiet=True)

    def _on_close(self) -> None:
        proc = self._api_proc
        self._api_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        self.destroy()


def main() -> None:
    app = CRMApp()
    app.mainloop()


if __name__ == "__main__":
    main()
