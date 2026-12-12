# Модуль Google Sheets (`google_integration/google_sheets.py`)

OOP-клиент для CRUD-операций с Google Таблицей через сервисный аккаунт.
Используется как библиотека или как CLI. Может применяться отдельно от CRM.

## Настройка

1. Создайте сервисный аккаунт в Google Cloud Console и включите Google Sheets API.
2. Скачайте JSON-ключ и положите его в папку проекта, например `service_account.json`
   (файл в Git не попадает).
3. Выдайте доступ к нужной таблице адресу сервисного аккаунта из JSON-ключа
   (поле `client_email`, вид `<имя>@<проект>.iam.gserviceaccount.com`) с правами **Редактор**.
   Без этого API вернёт `403` или `404`.
4. Укажите ID таблицы одним из способов:
   - файл `spreadsheet_id.txt` с ID или ссылкой на таблицу;
   - переменная окружения `GOOGLE_SHEET_ID`;
   - аргумент `spreadsheet_id` при создании клиента.

Путь к ключу можно задать переменной окружения `GOOGLE_SERVICE_ACCOUNT_FILE`.
ID таблицы — строка примерно из 44 символов; при потере символа API сообщит,
что таблица не найдена.

## CLI

```powershell
# Прочитать весь лист
python -m google_integration.google_sheets read --sheet "Лист1"

# Прочитать диапазон с формулами
python -m google_integration.google_sheets read --sheet "Лист1" --range "A1:H10" --formulas

# Добавить строку (CSV)
python -m google_integration.google_sheets append --sheet "Лист1" --row "10.12.2026,ORD-0001,ООО Ромашка,Ноутбук,2,75000"

# Записать диапазон JSON-массивом (формула начинается с =)
python -m google_integration.google_sheets update --sheet "Лист1" --range "A2:H2" --values '[["10.12.2026","ORD-0001","ООО Ромашка","Ноутбук",2,75000,"=E2*F2","Выполнен"]]'

# Очистить диапазон
python -m google_integration.google_sheets clear --sheet "Лист1" --range "A2:H2"

# Удалить строку
python -m google_integration.google_sheets delete-row --sheet "Лист1" --row-number 2

# Листы
python -m google_integration.google_sheets create-sheet --sheet "Тестовый лист"
python -m google_integration.google_sheets rename-sheet --old "Тестовый лист" --new "Архив"
python -m google_integration.google_sheets delete-sheet --sheet "Архив"
```

В PowerShell JSON удобно оборачивать в одинарные кавычки, внутри используя двойные.
Значения с запятыми внутри ячейки оформляются по правилам CSV.

## Библиотека

```python
from google_integration.google_sheets import GoogleSheetsClient

sheets = GoogleSheetsClient()  # ключ и ID ищутся автоматически

sheets.append_rows("Лист1", [
    ["10.12.2026", "ORD-0001", "ООО Ромашка", "Ноутбук", 2, 75000, "=E2*F2", "Выполнен"],
])

rows = sheets.read_all("Лист1")
formulas = sheets.read_range("A1:H10", sheet_name="Лист1", value_render_option="FORMULA")
sheets.write_range("A2:H2", [["11.12.2026", "ORD-0002", "АО Вектор", "Монитор", 1, 30000]], sheet_name="Лист1")
sheets.clear_range("A2:H2", sheet_name="Лист1")
sheets.delete_row("Лист1", 2)
```

Форматирование:

```python
sheets.merge_cells("'Лист1'!A1:H1")
sheets.format_range(
    "'Лист1'!A1:H1",
    background_color="#1F3864",
    text_color="#FFFFFF",
    font_family="Calibri",
    font_size=16,
    bold=True,
    horizontal_alignment="CENTER",
    vertical_alignment="MIDDLE",
)
sheets.set_column_width("Лист1", "A:H", 120)
sheets.set_row_height("Лист1", "1:1", 48)
sheets.freeze("Лист1", rows=1)
```

## Частые ошибки

| Симптом | Что проверить |
|---|---|
| `404 Requested entity was not found` | ID таблицы и доступ для `client_email` сервисного аккаунта |
| `403 The caller does not have permission` | права **Редактор** на таблицу; включён ли Google Sheets API |
| `403 Google Drive API has not been used` | сообщение относится к Drive API, модуль использует Sheets API |
| `Не найден JSON-ключ` | положите ключ рядом с модулем или задайте `GOOGLE_SERVICE_ACCOUNT_FILE` |
| `Activate.ps1 cannot be loaded` | `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` |
| Кириллица в консоли некорректна | используйте Windows Terminal / PowerShell 7 |

## Безопасность

- Не публикуйте JSON-ключ и OAuth-токены: в ключе приватный ключ сервисного аккаунта.
- Если ключ попал в публичный репозиторий — удалите его в Google Cloud Console и создайте новый.
- Для production храните ключи в секретном хранилище, а не в папке проекта.
