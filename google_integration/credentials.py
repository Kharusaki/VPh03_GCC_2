"""Поиск JSON-ключей Google без жёстко заданных имён файлов.

Ни в коде, ни в конфиге по умолчанию нет ссылок на конкретные файлы ключей:
путь берётся из `config/settings.json`, переменной окружения или находится
автоматически. Автопоиск смотрит в корень проекта и в его подпапки, поэтому
ключи можно держать в локальном каталоге, который не попадает в Git.

Имена файлов ключей произвольны (Google называет их по проекту), поэтому кроме
glob-шаблонов используется проверка содержимого: сервисный аккаунт узнаётся по
полю `type: service_account`, OAuth client secret — по блоку `installed`/`web`.

Если путь из настроек устарел (файл перенесли), поиск не падает сразу, а
пробует найти ключ по содержимому — приложение продолжает работать.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Каталоги, в которых заведомо нет пользовательских ключей.
_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "exports",
    "db",
    "docs",
}

# Ключи Google небольшие; всё, что больше, точно не ключ.
_MAX_KEY_SIZE = 256 * 1024


def _search_roots() -> list[Path]:
    """Корень проекта, текущий каталог и их непосредственные подпапки."""
    roots: list[Path] = []
    for base in (Path.cwd(), PROJECT_ROOT):
        if base not in roots:
            roots.append(base)
    for base in list(roots):
        try:
            children = sorted(child for child in base.iterdir() if child.is_dir())
        except OSError:
            continue
        for child in children:
            if child.name in _SKIP_DIRS or child.name.startswith("."):
                continue
            if child not in roots:
                roots.append(child)
    return roots


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > _MAX_KEY_SIZE:
            return None
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _find_by_content(
    roots: Sequence[Path], check: Callable[[dict[str, Any]], bool]
) -> Path | None:
    for root in roots:
        try:
            candidates = sorted(root.glob("*.json"))
        except OSError:
            continue
        for candidate in candidates:
            data = _load_json(candidate)
            if data is not None and check(data):
                return candidate.resolve()
    return None


def find_credentials_file(
    patterns: Sequence[str],
    *,
    explicit: str | Path | None = None,
    env_names: Sequence[str] = (),
    description: str = "JSON-ключ Google",
    content_check: Callable[[dict[str, Any]], bool] | None = None,
) -> Path:
    """Найти файл ключа по явному пути, переменной окружения, имени или содержимому.

    `patterns` — glob-шаблоны стандартных имён (`client_secret*.json` и т.п.),
    `content_check` — предикат по разобранному JSON для файлов с произвольным именем.
    """
    missing: Path | None = None

    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return candidate.resolve()
        # Путь из настроек мог устареть после переноса файла: не сдаёмся сразу.
        missing = candidate

    for name in env_names:
        value = os.getenv(name)
        if not value:
            continue
        candidate = Path(value)
        if candidate.is_file():
            return candidate.resolve()

    roots = _search_roots()
    for root in roots:
        for pattern in patterns:
            matches = sorted(root.glob(pattern))
            if matches:
                return matches[0].resolve()

    if content_check is not None:
        found = _find_by_content(roots, content_check)
        if found is not None:
            return found

    if missing is not None:
        raise FileNotFoundError(
            f"{description} не найден по пути из настроек: {missing}. "
            "Укажите актуальный путь или положите файл в папку проекта."
        )
    env_hint = f" или задайте {' / '.join(env_names)}" if env_names else ""
    raise FileNotFoundError(
        f"{description} не найден. Положите файл в папку проекта "
        f"(подходят имена: {', '.join(patterns)}){env_hint}."
    )


def is_service_account(data: dict[str, Any]) -> bool:
    return data.get("type") == "service_account" or (
        "private_key" in data and "client_email" in data
    )


def is_oauth_client_secret(data: dict[str, Any]) -> bool:
    return "installed" in data or "web" in data