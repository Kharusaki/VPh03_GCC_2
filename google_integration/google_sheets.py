"""Google Sheets CRUD-клиент на сервисном аккаунте.

Модуль можно использовать как библиотеку (класс ``GoogleSheetsClient``)
или как CLI из PowerShell (``python google_sheets.py --help``).

Переменные окружения:
    GOOGLE_SERVICE_ACCOUNT_FILE — путь к JSON-ключу сервисного аккаунта;
    GOOGLE_SHEET_ID             — ID Google Таблицы.

Значения по умолчанию берутся из файлов проекта.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from google.auth.exceptions import GoogleAuthError
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .credentials import find_credentials_file, is_service_account

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
DEFAULT_CREDENTIALS_FILE = "service_account.json"
# ID таблицы не хранится в коде: задайте его в spreadsheet_id.txt,
# в переменной окружения GOOGLE_SHEET_ID или аргументом конструктора.
DEFAULT_SPREADSHEET_ID = ""
SPREADSHEET_ID_FILES = ("spreadsheet_id.txt", "Айди таблицы.txt")

_SPREADSHEET_ID_RE = re.compile(r"[A-Za-z0-9_-]{20,}")
_SPREADSHEET_URL_RE = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]+)")

# Локали, в которых десятичный разделитель — запятая, а значит
# аргументы формул в Google Sheets разделяются точкой с запятой.
_SEMICOLON_LOCALES = {
    "ru_RU", "uk_UA", "be_BY", "de_DE", "de_AT", "de_CH", "fr_FR", "fr_CA",
    "es_ES", "es_AR", "es_MX", "it_IT", "pt_BR", "pt_PT", "pl_PL", "tr_TR",
    "nl_NL", "cs_CZ", "sk_SK", "hu_HU", "ro_RO", "bg_BG", "hr_HR", "sr_RS",
    "sl_SI", "lt_LT", "lv_LV", "et_EE", "fi_FI", "sv_SE", "da_DK", "nb_NO",
    "el_GR", "id_ID", "vi_VN",
}

_VALID_RENDER_OPTIONS = {"FORMATTED_VALUE", "UNFORMATTED_VALUE", "FORMULA"}
_VALID_INPUT_OPTIONS = {"RAW", "USER_ENTERED"}
_VALID_MERGE_TYPES = {"MERGE_ALL", "MERGE_COLUMNS", "MERGE_ROWS"}
_VALID_DIMENSIONS = {"ROWS", "COLUMNS"}
_VALID_BORDER_STYLES = {
    "DOTTED", "DASHED", "SOLID", "SOLID_MEDIUM", "SOLID_THICK", "DOUBLE", "NONE",
}


class GoogleSheetsError(RuntimeError):
    """Понятная человеку ошибка работы с Google Sheets API."""


def column_letter(index: int) -> str:
    """Вернуть букву столбца по номеру, начиная с 1 (1 -> A, 27 -> AA)."""
    if index < 1:
        raise ValueError("Номер столбца начинается с 1.")
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def column_index(letters: str) -> int:
    """Вернуть номер столбца по буквам, начиная с 1 (A -> 1, AA -> 27)."""
    letters = letters.strip().upper()
    if not letters or not letters.isalpha():
        raise ValueError(f"Некорректное имя столбца: {letters!r}.")
    result = 0
    for char in letters:
        result = result * 26 + (ord(char) - 64)
    return result


def _extract_spreadsheet_id(raw: str) -> str:
    raw = raw.strip()
    url_match = _SPREADSHEET_URL_RE.search(raw)
    if url_match:
        return url_match.group(1)
    id_match = _SPREADSHEET_ID_RE.search(raw)
    return id_match.group(0) if id_match else raw


def _read_id_from_files() -> str | None:
    bases = (Path.cwd(), Path(__file__).resolve().parent)
    for base in bases:
        for filename in SPREADSHEET_ID_FILES:
            path = base / filename
            if path.is_file():
                value = _extract_spreadsheet_id(
                    path.read_text(encoding="utf-8-sig").strip()
                )
                if value:
                    return value
    return None


def _resolve_spreadsheet_id(spreadsheet_id: str | None) -> str:
    if spreadsheet_id:
        return _extract_spreadsheet_id(spreadsheet_id)
    for env_name in ("GOOGLE_SHEET_ID", "GOOGLE_SPREADSHEET_ID"):
        env_value = os.getenv(env_name)
        if env_value:
            return _extract_spreadsheet_id(env_value)
    resolved = _read_id_from_files() or DEFAULT_SPREADSHEET_ID
    if not resolved:
        raise GoogleSheetsError(
            "Не указан ID таблицы. Создайте файл spreadsheet_id.txt "
            "(пример — spreadsheet_id.example.txt), задайте переменную "
            "окружения GOOGLE_SHEET_ID или передайте spreadsheet_id явно."
        )
    return resolved


def _resolve_credentials_path(credentials_path: str | Path | None) -> Path:
    return find_credentials_file(
        (DEFAULT_CREDENTIALS_FILE, "*service*account*.json", "*credentials*.json"),
        explicit=credentials_path,
        env_names=("GOOGLE_SERVICE_ACCOUNT_FILE", "GOOGLE_APPLICATION_CREDENTIALS"),
        description="JSON-ключ сервисного аккаунта",
        content_check=is_service_account,
    )


def _parse_a1_endpoint(value: str) -> tuple[str, int | None, int | None]:
    value = value.strip()
    cell_match = re.fullmatch(r"([A-Za-z]+)(\d+)", value)
    if cell_match:
        return "cell", column_index(cell_match.group(1)), int(cell_match.group(2))
    col_match = re.fullmatch(r"([A-Za-z]+)", value)
    if col_match:
        return "column", column_index(col_match.group(1)), None
    row_match = re.fullmatch(r"(\d+)", value)
    if row_match:
        return "row", None, int(row_match.group(1))
    raise ValueError(f"Некорректный адрес диапазона: {value!r}.")


def _color(value: str | Sequence[float] | Mapping[str, float]) -> dict[str, float]:
    if isinstance(value, Mapping):
        return {str(key): float(component) for key, component in value.items()}
    if isinstance(value, str):
        hex_value = value.strip().lstrip("#")
        if len(hex_value) == 3:
            hex_value = "".join(char * 2 for char in hex_value)
        if len(hex_value) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", hex_value):
            raise ValueError(f"Цвет должен быть в формате #RRGGBB: {value!r}.")
        return {
            "red": int(hex_value[0:2], 16) / 255,
            "green": int(hex_value[2:4], 16) / 255,
            "blue": int(hex_value[4:6], 16) / 255,
        }
    if len(value) != 3:
        raise ValueError("Цвет должен содержать три компонента RGB.")
    components = [float(component) for component in value]
    if any(component > 1 for component in components):
        components = [component / 255 for component in components]
    return {"red": components[0], "green": components[1], "blue": components[2]}


def _format_cell_for_console(value: Any, max_width: int) -> str:
    if value is None:
        text = ""
    else:
        text = str(value)
    text = text.replace("\r", "").replace("\n", " ⏎ ")
    if len(text) > max_width:
        text = text[: max_width - 1] + "…"
    return text


def print_table(values: Sequence[Sequence[Any]], max_col_width: int = 40) -> None:
    """Напечатать двумерный массив как таблицу с номерами строк и столбцами."""
    if not values:
        print("  (пусто)")
        return

    width = max((len(row) for row in values), default=0)
    if width == 0:
        print("  (пусто)")
        return

    prepared: list[list[str]] = []
    for row in values:
        prepared.append([
            _format_cell_for_console(row[index], max_col_width)
            if index < len(row) else ""
            for index in range(width)
        ])

    widths = [
        max(len(prepared[row][col]) for row in range(len(prepared)))
        for col in range(width)
    ]
    header = "     | " + " | ".join(
        f"{column_letter(col + 1):<{widths[col]}}" for col in range(width)
    )
    separator = "-----+" + "+".join("-" * (size + 2) for size in widths)
    print(header)
    print(separator)
    for row_index, row in enumerate(prepared, start=1):
        cells = " | ".join(
            f"{row[col]:<{widths[col]}}" for col in range(width)
        )
        print(f"{row_index:>4} | {cells}")


class GoogleSheetsClient:
    """CRUD-обёртка над Google Sheets API v4.

    Пример:
        client = GoogleSheetsClient()
        client.append_rows("Лист1", [["2026-12-10", "Заказ", 100]])
        print(client.read_all("Лист1"))
    """

    def __init__(
        self,
        credentials_path: str | Path | None = None,
        spreadsheet_id: str | None = None,
        scopes: str | Sequence[str] = SHEETS_SCOPE,
        service: Any | None = None,
    ) -> None:
        self.spreadsheet_id = _resolve_spreadsheet_id(spreadsheet_id)
        self.scopes = (scopes,) if isinstance(scopes, str) else tuple(scopes)
        self.credentials_path: Path | None = None
        self.service_account_email: str | None = None
        self._sheet_ids: dict[str, int] | None = None
        self._locale: str | None = None

        if service is not None:
            # Удобно для тестов и внедрения готового сервиса.
            self.service = service
            if credentials_path:
                self.credentials_path = Path(credentials_path).resolve()
                self.service_account_email = self._read_client_email(
                    self.credentials_path
                )
            return

        self.credentials_path = _resolve_credentials_path(credentials_path)
        self.service_account_email = self._read_client_email(
            self.credentials_path
        )
        self.service = self._build_service()

    # ------------------------------------------------------------------
    # Инициализация и служебные методы
    # ------------------------------------------------------------------
    @staticmethod
    def _read_client_email(path: Path) -> str | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("type") != "service_account":
                raise GoogleSheetsError(
                    f"{path} не является JSON-ключом сервисного аккаунта "
                    "(поле type должно быть 'service_account')."
                )
            return payload.get("client_email")
        except json.JSONDecodeError as exc:
            raise GoogleSheetsError(
                f"Не удалось прочитать JSON-ключ {path}: {exc}"
            ) from exc

    def _build_service(self) -> Any:
        assert self.credentials_path is not None
        try:
            credentials = Credentials.from_service_account_file(
                str(self.credentials_path), scopes=list(self.scopes)
            )
            return build("sheets", "v4", credentials=credentials,
                         cache_discovery=False)
        except (GoogleAuthError, ValueError) as exc:
            raise GoogleSheetsError(
                f"Не удалось авторизоваться сервисным аккаунтом: {exc}"
            ) from exc

    def _execute(self, request: Any, action: str) -> Any:
        try:
            return request.execute()
        except HttpError as exc:
            raise self._translate_http_error(exc, action) from exc

    def _translate_http_error(self, exc: HttpError, action: str) -> GoogleSheetsError:
        status = getattr(exc.resp, "status", None)
        details = str(exc)
        try:
            payload = json.loads(exc.content.decode("utf-8"))
            details = payload.get("error", {}).get("message", details)
        except Exception:
            pass

        email = self.service_account_email or "сервисного аккаунта"
        if status == 404:
            return GoogleSheetsError(
                f"Не удалось выполнить «{action}»: таблица не найдена или нет "
                f"доступа.\nID таблицы: {self.spreadsheet_id} "
                f"(длина {len(self.spreadsheet_id)}, обычно 44 символа).\n"
                f"Откройте таблицу и предоставьте права редактора аккаунту "
                f"{email}.\nОтвет Google: {details}"
            )
        if status == 403:
            return GoogleSheetsError(
                f"Нет прав на «{action}». Проверьте, что таблица открыта "
                f"аккаунту {email} с правами редактора, а Sheets API включён "
                f"в проекте сервисного аккаунта.\nОтвет Google: {details}"
            )
        if status == 429:
            return GoogleSheetsError(
                f"Превышена квота Google Sheets API при «{action}». "
                "Подождите минуту и повторите попытку.\n"
                f"Ответ Google: {details}"
            )
        return GoogleSheetsError(
            f"Ошибка Google Sheets API при «{action}» (HTTP {status}): {details}"
        )

    def get_spreadsheet_info(self) -> dict[str, Any]:
        """Метаданные таблицы; результат кэширует названия и ID листов."""
        info = self._execute(
            self.service.spreadsheets().get(spreadsheetId=self.spreadsheet_id),
            "получение информации о таблице",
        )
        properties = info.get("properties", {})
        self._locale = properties.get("locale")
        self._sheet_ids = {
            sheet["properties"]["title"]: sheet["properties"]["sheetId"]
            for sheet in info.get("sheets", [])
            if "properties" in sheet
        }
        return info

    def test_connection(self) -> dict[str, Any]:
        """Проверить доступ к таблице и вернуть её свойства."""
        return self.get_spreadsheet_info().get("properties", {})

    @property
    def spreadsheet_title(self) -> str:
        return self.test_connection().get("title", "")

    @property
    def spreadsheet_url(self) -> str:
        return f"https://docs.google.com/spreadsheets/d/{self.spreadsheet_id}/edit"

    def get_sheet_url(self, sheet_name: str | None = None) -> str:
        if not sheet_name:
            return self.spreadsheet_url
        return f"{self.spreadsheet_url}#gid={self.get_sheet_id(sheet_name)}"

    @property
    def spreadsheet_locale(self) -> str:
        if self._locale is None:
            self.get_spreadsheet_info()
        return self._locale or "en_US"

    @property
    def formula_separator(self) -> str:
        """Разделитель аргументов формул с учётом локали таблицы."""
        locale = self.spreadsheet_locale
        return ";" if locale in _SEMICOLON_LOCALES else ","

    def _load_sheet_ids(self, force: bool = False) -> dict[str, int]:
        if self._sheet_ids is None or force:
            self.get_spreadsheet_info()
        return self._sheet_ids or {}

    def get_sheet_names(self) -> list[str]:
        return list(self._load_sheet_ids().keys())

    def get_sheet_id(self, sheet_name: str) -> int:
        sheet_ids = self._load_sheet_ids()
        if sheet_name not in sheet_ids:
            raise ValueError(
                f"Лист {sheet_name!r} не найден. Доступные листы: "
                f"{', '.join(sheet_ids) or '(нет)'}"
            )
        return sheet_ids[sheet_name]

    @staticmethod
    def _quote_sheet_name(sheet_name: str) -> str:
        return "'" + sheet_name.replace("'", "''") + "'"

    def _resolve_range(self, range_a1: str, sheet_name: str | None = None) -> str:
        range_a1 = (range_a1 or "").strip()
        if not range_a1:
            if not sheet_name:
                raise ValueError("Укажите диапазон или имя листа.")
            return self._quote_sheet_name(sheet_name)
        if "!" in range_a1:
            return range_a1
        if not sheet_name:
            raise ValueError(
                "Диапазон без имени листа допустим только вместе с sheet_name."
            )
        return f"{self._quote_sheet_name(sheet_name)}!{range_a1}"

    def _split_sheet_range(
        self, range_a1: str, sheet_name: str | None = None
    ) -> tuple[str, str]:
        range_a1 = (range_a1 or "").strip()
        if "!" in range_a1:
            raw_sheet, cells = range_a1.rsplit("!", 1)
            raw_sheet = raw_sheet.strip()
            if raw_sheet.startswith("'") and raw_sheet.endswith("'"):
                raw_sheet = raw_sheet[1:-1].replace("''", "'")
            return raw_sheet, cells.strip()
        if sheet_name is None:
            raise ValueError(
                "Для оформления укажите полный диапазон вида 'Лист1'!A1:H1."
            )
        return sheet_name, range_a1

    def _grid_range(
        self, range_a1: str, sheet_name: str | None = None
    ) -> dict[str, int]:
        sheet, cells = self._split_sheet_range(range_a1, sheet_name)
        sheet_id = self.get_sheet_id(sheet)
        if not cells:
            return {"sheetId": sheet_id}

        if ":" in cells:
            left, right = cells.split(":", 1)
        else:
            left = right = cells

        left_kind, left_col, left_row = _parse_a1_endpoint(left)
        right_kind, right_col, right_row = _parse_a1_endpoint(right)

        if left_kind != right_kind:
            raise ValueError(f"Несовместимые границы диапазона: {cells!r}.")

        grid: dict[str, int] = {"sheetId": sheet_id}
        if left_kind == "cell" and right_kind == "cell":
            assert left_col and left_row and right_col and right_row
            if left_col > right_col or left_row > right_row:
                raise ValueError(f"Начало диапазона больше конца: {cells!r}.")
            grid.update({
                "startColumnIndex": left_col - 1,
                "endColumnIndex": right_col,
                "startRowIndex": left_row - 1,
                "endRowIndex": right_row,
            })
        elif left_kind == "column" and right_kind == "column":
            assert left_col and right_col
            if left_col > right_col:
                raise ValueError(f"Начало диапазона больше конца: {cells!r}.")
            grid.update({
                "startColumnIndex": left_col - 1,
                "endColumnIndex": right_col,
                "startRowIndex": 0,
            })
        elif left_kind == "row" and right_kind == "row":
            assert left_row and right_row
            if left_row > right_row:
                raise ValueError(f"Начало диапазона больше конца: {cells!r}.")
            grid.update({
                "startRowIndex": left_row - 1,
                "endRowIndex": right_row,
                "startColumnIndex": 0,
            })
        else:
            raise ValueError(f"Некорректный диапазон: {cells!r}.")
        return grid

    # ------------------------------------------------------------------
    # READ
    # ------------------------------------------------------------------
    def read_range(
        self,
        range_a1: str = "",
        sheet_name: str | None = None,
        value_render_option: str = "FORMATTED_VALUE",
        date_time_render_option: str | None = None,
    ) -> list[list[Any]]:
        """Прочитать диапазон.

        ``value_render_option``:
        * ``FORMATTED_VALUE`` — как отображается в таблице (по умолчанию);
        * ``UNFORMATTED_VALUE`` — числа/даты в машинном виде;
        * ``FORMULA`` — вернуть сами формулы (строки, начинающиеся с ``=``).
        """
        if value_render_option not in _VALID_RENDER_OPTIONS:
            raise ValueError(
                f"value_render_option должен быть одним из "
                f"{sorted(_VALID_RENDER_OPTIONS)}"
            )
        full_range = self._resolve_range(range_a1, sheet_name)
        params: dict[str, Any] = {
            "spreadsheetId": self.spreadsheet_id,
            "range": full_range,
            "valueRenderOption": value_render_option,
            "majorDimension": "ROWS",
        }
        if date_time_render_option:
            params["dateTimeRenderOption"] = date_time_render_option
        result = self._execute(
            self.service.spreadsheets().values().get(**params),
            f"чтение диапазона {full_range}",
        )
        return result.get("values", [])

    def read_all(
        self,
        sheet_name: str | None = None,
        value_render_option: str = "FORMATTED_VALUE",
    ) -> list[list[Any]] | dict[str, list[list[Any]]]:
        """Прочитать весь лист или все листы сразу.

        Без ``sheet_name`` возвращает словарь ``{имя_листа: значения}``.
        """
        if sheet_name is not None:
            return self.read_range(
                "", sheet_name=sheet_name,
                value_render_option=value_render_option,
            )

        names = self.get_sheet_names()
        if not names:
            return {}
        result = self._execute(
            self.service.spreadsheets().values().batchGet(
                spreadsheetId=self.spreadsheet_id,
                ranges=[self._quote_sheet_name(name) for name in names],
                valueRenderOption=value_render_option,
                majorDimension="ROWS",
            ),
            "чтение всех листов",
        )
        value_ranges = result.get("valueRanges", [])
        return {
            name: (
                value_ranges[index].get("values", [])
                if index < len(value_ranges) else []
            )
            for index, name in enumerate(names)
        }

    def read_cell(
        self,
        sheet_name: str,
        cell: str,
        value_render_option: str = "FORMATTED_VALUE",
    ) -> Any:
        values = self.read_range(
            cell, sheet_name=sheet_name,
            value_render_option=value_render_option,
        )
        return values[0][0] if values and values[0] else None

    # ------------------------------------------------------------------
    # CREATE / UPDATE
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_cell(value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, Decimal):
            return float(value)
        return value

    def _normalize_values(self, values: Sequence[Any] | Any) -> list[list[Any]]:
        if isinstance(values, (str, bytes)) or not isinstance(
            values, (list, tuple)
        ):
            values = [values]
        if not values:
            return []
        first = values[0]
        if not isinstance(first, (list, tuple)):
            values = [values]
        normalized: list[list[Any]] = []
        for row in values:
            if not isinstance(row, (list, tuple)):
                row = [row]
            normalized.append([self._normalize_cell(cell) for cell in row])
        return normalized

    def write_range(
        self,
        range_a1: str,
        values: Sequence[Any] | Any,
        sheet_name: str | None = None,
        value_input_option: str = "USER_ENTERED",
    ) -> dict[str, Any]:
        """Записать значения (UPDATE).

        ``USER_ENTERED`` (по умолчанию) разбирает строки как введённые
        пользователем: числа, даты и формулы начинаются с ``=``.
        """
        if value_input_option not in _VALID_INPUT_OPTIONS:
            raise ValueError("value_input_option: RAW или USER_ENTERED.")
        full_range = self._resolve_range(range_a1, sheet_name)
        body = {"values": self._normalize_values(values)}
        return self._execute(
            self.service.spreadsheets().values().update(
                spreadsheetId=self.spreadsheet_id,
                range=full_range,
                valueInputOption=value_input_option,
                body=body,
            ),
            f"запись диапазона {full_range}",
        )

    def write_cell(
        self,
        sheet_name: str,
        cell: str,
        value: Any,
        value_input_option: str = "USER_ENTERED",
    ) -> dict[str, Any]:
        return self.write_range(
            cell, [[value]], sheet_name=sheet_name,
            value_input_option=value_input_option,
        )

    def append_rows(
        self,
        sheet_name: str,
        values: Sequence[Any] | Any,
        value_input_option: str = "USER_ENTERED",
        insert_data_option: str = "INSERT_ROWS",
    ) -> dict[str, Any]:
        """Добавить строки в конец данных (CREATE)."""
        if value_input_option not in _VALID_INPUT_OPTIONS:
            raise ValueError("value_input_option: RAW или USER_ENTERED.")
        if insert_data_option not in {"OVERWRITE", "INSERT_ROWS"}:
            raise ValueError("insert_data_option: OVERWRITE или INSERT_ROWS.")
        return self._execute(
            self.service.spreadsheets().values().append(
                spreadsheetId=self.spreadsheet_id,
                range=self._quote_sheet_name(sheet_name),
                valueInputOption=value_input_option,
                insertDataOption=insert_data_option,
                body={"values": self._normalize_values(values)},
            ),
            f"добавление строк в {sheet_name!r}",
        )

    def clear_range(
        self, range_a1: str = "", sheet_name: str | None = None
    ) -> dict[str, Any]:
        """Очистить значения диапазона (DELETE). Форматирование сохраняется."""
        full_range = self._resolve_range(range_a1, sheet_name)
        return self._execute(
            self.service.spreadsheets().values().clear(
                spreadsheetId=self.spreadsheet_id,
                range=full_range,
                body={},
            ),
            f"очистка диапазона {full_range}",
        )

    # ------------------------------------------------------------------
    # Листы и строки
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_sheet_title(title: str) -> None:
        if not title or len(title) > 100:
            raise ValueError("Имя листа должно быть от 1 до 100 символов.")
        if re.search(r"[\[\]:*?/\\]", title):
            raise ValueError("Имя листа не может содержать []:*?/\\")

    def create_sheet(
        self, title: str, rows: int = 1000, columns: int = 26
    ) -> int:
        self._validate_sheet_title(title)
        if title in self._load_sheet_ids():
            raise ValueError(f"Лист {title!r} уже существует.")
        result = self.batch_update([{
            "addSheet": {
                "properties": {
                    "title": title,
                    "gridProperties": {
                        "rowCount": max(rows, 1),
                        "columnCount": max(columns, 1),
                    },
                }
            }
        }])
        sheet_id = (
            result.get("replies", [{}])[0]
            .get("addSheet", {})
            .get("properties", {})
            .get("sheetId")
        )
        if sheet_id is None:
            self._load_sheet_ids(force=True)
        else:
            assert self._sheet_ids is not None
            self._sheet_ids[title] = int(sheet_id)
        return int(sheet_id) if sheet_id is not None else self.get_sheet_id(title)

    def ensure_sheet(
        self, title: str, rows: int = 1000, columns: int = 26
    ) -> int:
        if title in self._load_sheet_ids():
            return self.get_sheet_id(title)
        return self.create_sheet(title, rows=rows, columns=columns)

    def delete_sheet(self, title: str) -> dict[str, Any]:
        sheet_id = self.get_sheet_id(title)
        result = self.batch_update([
            {"deleteSheet": {"sheetId": sheet_id}}
        ])
        if self._sheet_ids is not None:
            self._sheet_ids.pop(title, None)
        return result

    def rename_sheet(self, old_title: str, new_title: str) -> dict[str, Any]:
        self._validate_sheet_title(new_title)
        sheet_id = self.get_sheet_id(old_title)
        result = self.batch_update([{
            "updateSheetProperties": {
                "properties": {"sheetId": sheet_id, "title": new_title},
                "fields": "title",
            }
        }])
        if self._sheet_ids is not None:
            self._sheet_ids.pop(old_title, None)
            self._sheet_ids[new_title] = sheet_id
        return result

    def insert_rows(
        self, sheet_name: str, start_row: int, count: int = 1
    ) -> dict[str, Any]:
        if start_row < 1 or count < 1:
            raise ValueError("start_row и count должны быть >= 1.")
        return self.batch_update([{
            "insertDimension": {
                "range": {
                    "sheetId": self.get_sheet_id(sheet_name),
                    "dimension": "ROWS",
                    "startIndex": start_row - 1,
                    "endIndex": start_row - 1 + count,
                },
                "inheritFromBefore": False,
            }
        }])

    def delete_rows(
        self, sheet_name: str, start_row: int, count: int = 1
    ) -> dict[str, Any]:
        if start_row < 1 or count < 1:
            raise ValueError("start_row и count должны быть >= 1.")
        return self.batch_update([{
            "deleteDimension": {
                "range": {
                    "sheetId": self.get_sheet_id(sheet_name),
                    "dimension": "ROWS",
                    "startIndex": start_row - 1,
                    "endIndex": start_row - 1 + count,
                }
            }
        }])

    def delete_row(self, sheet_name: str, row_number: int) -> dict[str, Any]:
        return self.delete_rows(sheet_name, row_number, count=1)

    def batch_update(self, requests: Sequence[dict[str, Any]]) -> dict[str, Any]:
        """Выполнить batchUpdate; пустой список не отправляется в API."""
        if not requests:
            return {}
        return self._execute(
            self.service.spreadsheets().batchUpdate(
                spreadsheetId=self.spreadsheet_id,
                body={"requests": list(requests)},
            ),
            "пакетное обновление",
        )

    # ------------------------------------------------------------------
    # Форматирование: построение запросов
    # ------------------------------------------------------------------
    def build_format_request(
        self,
        range_a1: str,
        *,
        background_color: str | Sequence[float] | Mapping[str, float] | None = None,
        text_color: str | Sequence[float] | Mapping[str, float] | None = None,
        font_family: str | None = None,
        font_size: int | None = None,
        bold: bool | None = None,
        italic: bool | None = None,
        underline: bool | None = None,
        horizontal_alignment: str | None = None,
        vertical_alignment: str | None = None,
        wrap_strategy: str | None = None,
        number_format: str | Mapping[str, Any] | None = None,
        number_format_type: str = "NUMBER",
        border_style: str | None = None,
        border_color: str = "#B4C6E7",
        sheet_name: str | None = None,
    ) -> dict[str, Any]:
        """Собрать repeatCell-запрос (не отправляет его в API)."""
        cell_format: dict[str, Any] = {}
        fields: list[str] = []

        if background_color is not None:
            cell_format["backgroundColor"] = _color(background_color)
            fields.append("userEnteredFormat.backgroundColor")

        text_format: dict[str, Any] = {}
        if text_color is not None:
            text_format["foregroundColor"] = _color(text_color)
            fields.append("userEnteredFormat.textFormat.foregroundColor")
        if font_family is not None:
            text_format["fontFamily"] = font_family
            fields.append("userEnteredFormat.textFormat.fontFamily")
        if font_size is not None:
            text_format["fontSize"] = int(font_size)
            fields.append("userEnteredFormat.textFormat.fontSize")
        if bold is not None:
            text_format["bold"] = bool(bold)
            fields.append("userEnteredFormat.textFormat.bold")
        if italic is not None:
            text_format["italic"] = bool(italic)
            fields.append("userEnteredFormat.textFormat.italic")
        if underline is not None:
            text_format["underline"] = bool(underline)
            fields.append("userEnteredFormat.textFormat.underline")

        if horizontal_alignment is not None:
            cell_format["horizontalAlignment"] = horizontal_alignment.upper()
            fields.append("userEnteredFormat.horizontalAlignment")
        if vertical_alignment is not None:
            cell_format["verticalAlignment"] = vertical_alignment.upper()
            fields.append("userEnteredFormat.verticalAlignment")
        if wrap_strategy is not None:
            cell_format["wrapStrategy"] = wrap_strategy.upper()
            fields.append("userEnteredFormat.wrapStrategy")

        if number_format is not None:
            if isinstance(number_format, Mapping):
                cell_format["numberFormat"] = dict(number_format)
            else:
                cell_format["numberFormat"] = {
                    "type": number_format_type,
                    "pattern": number_format,
                }
            fields.append("userEnteredFormat.numberFormat")

        if border_style is not None:
            style = border_style.upper()
            if style not in _VALID_BORDER_STYLES:
                raise ValueError(
                    f"border_style должен быть одним из {sorted(_VALID_BORDER_STYLES)}"
                )
            border = {"style": style, "color": _color(border_color)}
            cell_format["borders"] = {
                side: dict(border)
                for side in ("top", "bottom", "left", "right")
            }
            fields.append("userEnteredFormat.borders")

        if not fields:
            raise ValueError("Не задан ни один параметр форматирования.")
        if text_format:
            cell_format["textFormat"] = text_format

        return {
            "repeatCell": {
                "range": self._grid_range(range_a1, sheet_name),
                "cell": {"userEnteredFormat": cell_format},
                "fields": ",".join(fields),
            }
        }

    def build_format_requests(
        self,
        ranges: Iterable[str],
        *,
        sheet_name: str | None = None,
        **format_options: Any,
    ) -> list[dict[str, Any]]:
        return [
            self.build_format_request(
                range_a1, sheet_name=sheet_name, **format_options
            )
            for range_a1 in ranges
        ]

    def build_merge_request(
        self,
        range_a1: str,
        merge_type: str = "MERGE_ALL",
        sheet_name: str | None = None,
    ) -> dict[str, Any]:
        merge_type = merge_type.upper()
        if merge_type not in _VALID_MERGE_TYPES:
            raise ValueError(f"merge_type должен быть одним из {_VALID_MERGE_TYPES}")
        return {
            "mergeCells": {
                "range": self._grid_range(range_a1, sheet_name),
                "mergeType": merge_type,
            }
        }

    def build_unmerge_request(
        self, range_a1: str, sheet_name: str | None = None
    ) -> dict[str, Any]:
        return {
            "unmergeCells": {
                "range": self._grid_range(range_a1, sheet_name)
            }
        }

    def build_dimension_request(
        self,
        range_a1: str,
        dimension: str,
        pixels: int,
        sheet_name: str | None = None,
    ) -> dict[str, Any]:
        dimension = dimension.upper()
        if dimension not in _VALID_DIMENSIONS:
            raise ValueError("dimension: ROWS или COLUMNS.")
        if pixels < 1:
            raise ValueError("pixels должен быть >= 1.")
        grid = self._grid_range(range_a1, sheet_name)
        if dimension == "COLUMNS":
            if "startColumnIndex" not in grid or "endColumnIndex" not in grid:
                raise ValueError("Для COLUMNS нужен диапазон столбцов, например A:H.")
            start_index = grid["startColumnIndex"]
            end_index = grid["endColumnIndex"]
        else:
            if "startRowIndex" not in grid or "endRowIndex" not in grid:
                raise ValueError("Для ROWS нужен диапазон строк, например 1:3.")
            start_index = grid["startRowIndex"]
            end_index = grid["endRowIndex"]
        # updateDimensionProperties принимает DimensionRange, а не GridRange.
        return {
            "updateDimensionProperties": {
                "range": {
                    "sheetId": grid["sheetId"],
                    "dimension": dimension,
                    "startIndex": start_index,
                    "endIndex": end_index,
                },
                "properties": {"pixelSize": int(pixels)},
                "fields": "pixelSize",
            }
        }

    def build_sheet_properties_request(
        self,
        sheet_name: str,
        *,
        frozen_rows: int | None = None,
        frozen_columns: int | None = None,
        hide_gridlines: bool | None = None,
        tab_color: str | Sequence[float] | Mapping[str, float] | None = None,
        index: int | None = None,
    ) -> dict[str, Any]:
        properties: dict[str, Any] = {
            "sheetId": self.get_sheet_id(sheet_name)
        }
        fields: list[str] = []
        grid_properties: dict[str, Any] = {}

        if frozen_rows is not None:
            grid_properties["frozenRowCount"] = max(int(frozen_rows), 0)
            fields.append("gridProperties.frozenRowCount")
        if frozen_columns is not None:
            grid_properties["frozenColumnCount"] = max(int(frozen_columns), 0)
            fields.append("gridProperties.frozenColumnCount")
        if hide_gridlines is not None:
            grid_properties["hideGridlines"] = bool(hide_gridlines)
            fields.append("gridProperties.hideGridlines")
        if tab_color is not None:
            properties["tabColor"] = _color(tab_color)
            fields.append("tabColor")
        if index is not None:
            properties["index"] = int(index)
            fields.append("index")

        if grid_properties:
            properties["gridProperties"] = grid_properties
        if not fields:
            raise ValueError("Не задано ни одно свойство листа.")
        return {
            "updateSheetProperties": {
                "properties": properties,
                "fields": ",".join(fields),
            }
        }

    def build_banding_request(
        self,
        range_a1: str,
        first_color: str = "#FFFFFF",
        second_color: str = "#F3F6FC",
        sheet_name: str | None = None,
    ) -> dict[str, Any]:
        return {
            "addBanding": {
                "bandedRange": {
                    "range": self._grid_range(range_a1, sheet_name),
                    "rowProperties": {
                        "firstBandColor": _color(first_color),
                        "secondBandColor": _color(second_color),
                    },
                }
            }
        }

    def build_conditional_format_request(
        self,
        range_a1: str,
        condition_type: str,
        condition_values: Sequence[Any],
        *,
        background_color: str | None = None,
        text_color: str | None = None,
        bold: bool | None = None,
        index: int = 0,
        sheet_name: str | None = None,
    ) -> dict[str, Any]:
        condition = {
            "type": condition_type.upper(),
            "values": [
                {"userEnteredValue": str(value)}
                for value in condition_values
            ],
        }
        cell_format: dict[str, Any] = {}
        text_format: dict[str, Any] = {}
        if background_color is not None:
            cell_format["backgroundColor"] = _color(background_color)
        if text_color is not None:
            text_format["foregroundColor"] = _color(text_color)
        if bold is not None:
            text_format["bold"] = bool(bold)
        if text_format:
            cell_format["textFormat"] = text_format
        if not cell_format:
            raise ValueError("Для условного формата задайте цвет или шрифт.")
        return {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [self._grid_range(range_a1, sheet_name)],
                    "booleanRule": {
                        "condition": condition,
                        "format": cell_format,
                    },
                },
                "index": int(index),
            }
        }

    # ------------------------------------------------------------------
    # Форматирование: выполнение
    # ------------------------------------------------------------------
    def format_range(
        self, range_a1: str, sheet_name: str | None = None, **format_options: Any
    ) -> dict[str, Any]:
        return self.batch_update([
            self.build_format_request(
                range_a1, sheet_name=sheet_name, **format_options
            )
        ])

    def format_ranges(
        self, ranges: Iterable[str], sheet_name: str | None = None,
        **format_options: Any
    ) -> dict[str, Any]:
        return self.batch_update(
            self.build_format_requests(
                ranges, sheet_name=sheet_name, **format_options
            )
        )

    def merge_cells(
        self, range_a1: str, merge_type: str = "MERGE_ALL",
        sheet_name: str | None = None
    ) -> dict[str, Any]:
        return self.batch_update([
            self.build_merge_request(range_a1, merge_type, sheet_name)
        ])

    def unmerge_cells(
        self, range_a1: str, sheet_name: str | None = None
    ) -> dict[str, Any]:
        return self.batch_update([
            self.build_unmerge_request(range_a1, sheet_name)
        ])

    def set_borders(
        self, range_a1: str, style: str = "SOLID",
        color: str = "#B4C6E7", sheet_name: str | None = None
    ) -> dict[str, Any]:
        return self.format_range(
            range_a1, sheet_name=sheet_name,
            border_style=style, border_color=color,
        )

    def set_column_width(
        self, sheet_name: str, columns: str, pixels: int
    ) -> dict[str, Any]:
        return self.batch_update([
            self.build_dimension_request(
                f"{self._quote_sheet_name(sheet_name)}!{columns}",
                "COLUMNS", pixels,
            )
        ])

    def set_row_height(
        self, sheet_name: str, rows: str, pixels: int
    ) -> dict[str, Any]:
        return self.batch_update([
            self.build_dimension_request(
                f"{self._quote_sheet_name(sheet_name)}!{rows}",
                "ROWS", pixels,
            )
        ])

    def freeze(
        self, sheet_name: str, rows: int = 0, columns: int = 0
    ) -> dict[str, Any]:
        return self.batch_update([
            self.build_sheet_properties_request(
                sheet_name, frozen_rows=rows, frozen_columns=columns
            )
        ])

    def add_conditional_format(
        self,
        range_a1: str,
        condition_type: str,
        condition_values: Sequence[Any],
        **format_options: Any,
    ) -> dict[str, Any]:
        return self.batch_update([
            self.build_conditional_format_request(
                range_a1, condition_type, condition_values, **format_options
            )
        ])

    def set_banding(
        self,
        range_a1: str,
        first_color: str = "#FFFFFF",
        second_color: str = "#F3F6FC",
        sheet_name: str | None = None,
    ) -> dict[str, Any]:
        return self.batch_update([
            self.build_banding_request(
                range_a1, first_color, second_color, sheet_name
            )
        ])


# ----------------------------------------------------------------------
# Точка входа и CLI
# ----------------------------------------------------------------------
def _configure_console() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def run_demo(client: GoogleSheetsClient) -> None:
    """Прочитать и напечатать все ячейки всех листов."""
    print("=" * 78)
    print("GOOGLE SHEETS CRUD — проверка подключения")
    print("=" * 78)
    properties = client.test_connection()
    print(f"Таблица:             {properties.get('title', '(без названия)')}")
    print(f"ID:                  {client.spreadsheet_id}")
    print(f"Ссылка:              {client.spreadsheet_url}")
    print(f"Локаль:              {client.spreadsheet_locale}")
    print(f"Разделитель формул:  {client.formula_separator!r}")
    print(f"Сервисный аккаунт:   {client.service_account_email or '(внедрён)'}")
    sheet_names = client.get_sheet_names()
    print(f"Листы ({len(sheet_names)}):           {', '.join(sheet_names)}")

    for sheet_name in sheet_names:
        print()
        print("-" * 78)
        print(f"ЛИСТ: {sheet_name}")
        print("-" * 78)
        values = client.read_all(sheet_name)
        print_table(values)

        formulas = client.read_range(
            "", sheet_name=sheet_name, value_render_option="FORMULA"
        )
        formula_cells: list[tuple[str, str]] = []
        for row_index, row in enumerate(formulas, start=1):
            for col_index, value in enumerate(row, start=1):
                if isinstance(value, str) and value.startswith("="):
                    formula_cells.append((
                        f"{column_letter(col_index)}{row_index}", value
                    ))
        if formula_cells:
            print()
            print("Формулы в листе (value_render_option=FORMULA):")
            for cell, formula in formula_cells[:30]:
                print(f"  {cell}: {formula}")
            if len(formula_cells) > 30:
                print(f"  ... ещё {len(formula_cells) - 30}")
    print()
    print("Готово: все ячейки прочитаны.")


def _parse_cli_values(args: argparse.Namespace) -> list[list[Any]]:
    if getattr(args, "values", None):
        try:
            data = json.loads(args.values)
        except json.JSONDecodeError as exc:
            raise GoogleSheetsError(f"Некорректный JSON в --values: {exc}") from exc
        if not isinstance(data, list):
            raise GoogleSheetsError(
                "--values должен быть JSON-массивом строк, например "
                "'[[\"a\", \"b\"], [\"c\", \"d\"]]'."
            )
        if data and not isinstance(data[0], list):
            data = [data]
        return data
    if getattr(args, "row", None) is not None:
        return [next(csv.reader([args.row]))]
    raise GoogleSheetsError("Укажите --row 'a,b,c' или --values '[[...]]'.")


def _add_common_arguments(
    parser: argparse.ArgumentParser, suppress_defaults: bool = False
) -> None:
    default = argparse.SUPPRESS if suppress_defaults else None
    parser.add_argument(
        "--credentials", default=default,
        help="Путь к JSON-ключу сервисного аккаунта.",
    )
    parser.add_argument(
        "--spreadsheet-id", default=default,
        help="ID Google Таблицы (или полная ссылка).",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "CRUD для Google Таблиц через сервисный аккаунт. "
            "Без аргументов читает и печатает все ячейки."
        )
    )
    _add_common_arguments(parser)
    subparsers = parser.add_subparsers(dest="command")

    demo = subparsers.add_parser("demo", help="Прочитать и напечатать все ячейки.")
    _add_common_arguments(demo)

    info = subparsers.add_parser("info", help="Показать информацию о таблице.")
    _add_common_arguments(info)

    read = subparsers.add_parser("read", help="Прочитать лист или диапазон.")
    _add_common_arguments(read)
    read.add_argument(
        "--sheet", default=None,
        help="Имя листа (необязательно при --all).",
    )
    read.add_argument("--range", default="", help="Диапазон, например A1:H10.")
    read.add_argument("--all", action="store_true", help="Прочитать все листы.")
    read.add_argument("--formulas", action="store_true", help="Вернуть формулы.")
    read.add_argument("--unformatted", action="store_true",
                      help="Вернуть машинные значения.")

    append = subparsers.add_parser("append", help="Добавить строки в конец.")
    _add_common_arguments(append)
    append.add_argument("--sheet", required=True)
    append.add_argument("--row", default=None, help="CSV-строка значений.")
    append.add_argument("--values", default=None, help="JSON-массив строк.")

    update = subparsers.add_parser("update", help="Записать диапазон.")
    _add_common_arguments(update)
    update.add_argument("--sheet", required=True)
    update.add_argument("--range", required=True)
    update.add_argument("--row", default=None)
    update.add_argument("--values", default=None)

    clear = subparsers.add_parser("clear", help="Очистить значения диапазона.")
    _add_common_arguments(clear)
    clear.add_argument("--sheet", required=True)
    clear.add_argument("--range", default="", help="Пусто — очистить весь лист.")

    delete_row = subparsers.add_parser("delete-row", help="Удалить строку.")
    _add_common_arguments(delete_row)
    delete_row.add_argument("--sheet", required=True)
    delete_row.add_argument("--row-number", type=int, required=True)

    insert_rows = subparsers.add_parser("insert-rows", help="Вставить строки.")
    _add_common_arguments(insert_rows)
    insert_rows.add_argument("--sheet", required=True)
    insert_rows.add_argument("--start-row", type=int, required=True)
    insert_rows.add_argument("--count", type=int, default=1)

    create_sheet = subparsers.add_parser("create-sheet", help="Создать лист.")
    _add_common_arguments(create_sheet)
    create_sheet.add_argument("--sheet", required=True)
    create_sheet.add_argument("--rows", type=int, default=1000)
    create_sheet.add_argument("--columns", type=int, default=26)

    delete_sheet = subparsers.add_parser("delete-sheet", help="Удалить лист.")
    _add_common_arguments(delete_sheet)
    delete_sheet.add_argument("--sheet", required=True)

    rename_sheet = subparsers.add_parser("rename-sheet", help="Переименовать лист.")
    _add_common_arguments(rename_sheet)
    rename_sheet.add_argument("--old", required=True)
    rename_sheet.add_argument("--new", required=True)

    return parser


def _render_option(args: argparse.Namespace) -> str:
    if getattr(args, "formulas", False):
        return "FORMULA"
    if getattr(args, "unformatted", False):
        return "UNFORMATTED_VALUE"
    return "FORMATTED_VALUE"


def main(argv: Sequence[str] | None = None) -> int:
    _configure_console()
    arguments = list(sys.argv[1:] if argv is None else argv)

    if not arguments:
        try:
            run_demo(GoogleSheetsClient())
            return 0
        except (GoogleSheetsError, FileNotFoundError, ValueError) as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 1

    parser = _build_parser()
    args = parser.parse_args(arguments)
    if not args.command:
        parser.print_help()
        return 0

    try:
        client = GoogleSheetsClient(
            credentials_path=args.credentials,
            spreadsheet_id=args.spreadsheet_id,
        )

        if args.command == "demo":
            run_demo(client)
        elif args.command == "info":
            properties = client.test_connection()
            print(f"Название:            {properties.get('title', '')}")
            print(f"ID:                  {client.spreadsheet_id}")
            print(f"Ссылка:              {client.spreadsheet_url}")
            print(f"Локаль:              {client.spreadsheet_locale}")
            print(f"Разделитель формул:  {client.formula_separator!r}")
            print(f"Сервисный аккаунт:   {client.service_account_email}")
            print(f"Листы:               {', '.join(client.get_sheet_names())}")
        elif args.command == "read":
            render = _render_option(args)
            if args.all:
                data = client.read_all(value_render_option=render)
                assert isinstance(data, dict)
                for sheet_name, values in data.items():
                    print()
                    print(f"--- {sheet_name} ---")
                    print_table(values)
            else:
                if not args.sheet:
                    raise GoogleSheetsError(
                        "Для чтения диапазона укажите --sheet, "
                        "либо используйте --all."
                    )
                values = client.read_range(
                    args.range, sheet_name=args.sheet,
                    value_render_option=render,
                )
                print_table(values)
        elif args.command == "append":
            result = client.append_rows(
                args.sheet, _parse_cli_values(args)
            )
            print("Добавлено:", result.get("updates", {}))
        elif args.command == "update":
            result = client.write_range(
                args.range, _parse_cli_values(args), sheet_name=args.sheet
            )
            print("Обновлено:", result.get("updatedRange"),
                  "ячеек:", result.get("updatedCells"))
        elif args.command == "clear":
            result = client.clear_range(args.range, sheet_name=args.sheet)
            print("Очищено:", result.get("clearedRange"))
        elif args.command == "delete-row":
            client.delete_row(args.sheet, args.row_number)
            print(f"Строка {args.row_number} удалена.")
        elif args.command == "insert-rows":
            client.insert_rows(args.sheet, args.start_row, args.count)
            print(f"Вставлено строк: {args.count}.")
        elif args.command == "create-sheet":
            sheet_id = client.create_sheet(
                args.sheet, rows=args.rows, columns=args.columns
            )
            print(f"Лист {args.sheet!r} создан (sheetId={sheet_id}).")
        elif args.command == "delete-sheet":
            client.delete_sheet(args.sheet)
            print(f"Лист {args.sheet!r} удалён.")
        elif args.command == "rename-sheet":
            client.rename_sheet(args.old, args.new)
            print(f"Лист переименован: {args.old!r} -> {args.new!r}.")
        return 0
    except (GoogleSheetsError, FileNotFoundError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
