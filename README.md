# Mini CRM (FastAPI + Tkinter + SQLite + Google)

Небольшая CRM: локальное API на FastAPI, десктопный интерфейс на Tkinter, база SQLite.
Google-интеграция (Sheets/Drive) необязательна — приложение полностью работает офлайн,
а отчёты можно сохранять в CSV.

## Возможности

- Клиенты, сделки и задачи: CRUD, поиск, архивирование клиентов.
- Локальная база SQLite (WAL, внешние ключи, таймаут подключения).
- GUI автоматически проверяет API и при необходимости запускает локальный сервер.
- В Docker запускается весь проект: API и GUI (GUI доступен в браузере через noVNC).
- Экспорт отчётов:
  - в Google Sheets (OAuth2, при наличии интернета и настроек);
  - в CSV-файл (`exports/`) — работает всегда, без Google и сети.
- Устойчивость к недоступности сети: ошибки показываются в строке состояния,
  интерфейс не блокируется.

## Структура

```text
backend/               FastAPI, модели, CRUD, конфиг
gui/                   Tkinter-приложение
google_integration/    Google Sheets/Drive модули (опционально)
config/                settings.json (локальный) и settings.example.json (шаблон)
db/                    SQLite-база (создаётся автоматически)
exports/               локальные CSV-отчёты (не коммитятся)
seed_data.py           тестовое заполнение БД через API
Dockerfile             образ всего приложения (API + GUI + noVNC)
docker-compose.yml     запуск API и GUI одной командой
docker/                entrypoint для Xvfb, noVNC и запуска сервисов
docs/                  дополнительная документация
```

## Быстрый старт без Docker (Windows, PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Скопируйте шаблон конфига:

```powershell
Copy-Item config\settings.example.json config\settings.json
```

Запуск GUI (сервер API поднимется автоматически, если он ещё не запущен):

```powershell
python -m gui.app
```

Либо запустите API и GUI отдельно:

```powershell
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
python -m gui.app
```

Проверка API: <http://127.0.0.1:8000/health>

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config/settings.example.json config/settings.json
python -m gui.app
```

Для Tkinter в Linux может понадобиться системный пакет: `sudo apt install python3-tk`.

### Тестовые данные

При запущенном API:

```powershell
python seed_data.py
```

Скрипт создаёт 100 клиентов, 100 сделок и 100 задач через HTTP API.
Количество задаётся константами в начале `seed_data.py`.

## Настройки

`config/settings.json` (локальный файл, в Git не попадает):

| Параметр | Назначение |
|---|---|
| `db_path` | путь к SQLite-базе |
| `api_base_url`, `api_host`, `api_port` | адрес API |
| `google_service_account_file` | JSON сервисного аккаунта (необязательно) |
| `google_oauth_client_secret_file` | OAuth2 client secret JSON (необязательно) |
| `google_drive_folder_id` | ID папки Google Drive (необязательно) |
| `google_oauth_token_file` | путь к OAuth-токену |

Google-параметры можно оставить пустыми: CRM и CSV-экспорт работают без них.

Во вкладке «Настройки Google» пути к JSON-файлам и ID папки по умолчанию скрыты
звёздочками. Кнопка «Показать значения» временно раскрывает их, «Очистить Google-поля»
убирает сохранённые значения. В `settings.json` записываются только пути к файлам,
а не содержимое ключей или токена.

## Google-интеграция (опционально)

Каждый пользователь создаёт **свои** ключи в Google Cloud Console — в репозитории
их нет и быть не должно.

1. В [Google Cloud Console](https://console.cloud.google.com/) создайте проект
   и включите API: **Google Sheets API**, **Google Drive API** (и **Google Docs API**,
   если нужны документы).
2. **OAuth client** (для создания таблиц от своего имени):
   *Credentials → Create credentials → OAuth client ID → Desktop app*;
   скачайте JSON — имя файла будет вида `client_secret_<цифры>-<буквы>.apps.googleusercontent.com.json`.
3. **Сервисный аккаунт** (для доступа к уже существующей таблице):
   *Create credentials → Service account → Keys → Add key → JSON*;
   скачайте файл — имя будет вида `<проект>-<хеш>.json`.
   Адрес сервисного аккаунта (`client_email` внутри JSON) добавьте в нужную
   таблицу с правами **Редактор**.
4. Положите оба JSON в папку проекта (или в любую её подпапку, например
   `notforgit/`) и укажите пути в `config/settings.json` либо во вкладке
   «Настройки Google» в GUI.

Имена файлов ключей произвольны: если путь в настройках не указан или устарел,
приложение ищет ключи по содержимому (`type: service_account` для сервисного
аккаунта, блок `installed`/`web` для OAuth client) в корне проекта и его
подпапках. Переменные окружения `GOOGLE_SERVICE_ACCOUNT_FILE`,
`GOOGLE_OAUTH_CLIENT_SECRET_FILE`, `GOOGLE_APPLICATION_CREDENTIALS` тоже
поддерживаются.

- OAuth-вход выполняется через браузер; токен сохраняется в `config/google_oauth_token.json`.
- Кнопка «Проверить OAuth» сначала проверяет доступность Google и не подвешивает интерфейс.
- ID таблицы для модуля `google_integration.google_sheets` задаётся файлом
  `spreadsheet_id.txt` (пример — `spreadsheet_id.example.txt`), переменной
  `GOOGLE_SHEET_ID` или аргументом конструктора.
- Подробнее о модуле работы с таблицами: [docs/google_sheets.md](docs/google_sheets.md).

## Docker

В контейнере запускается весь проект: FastAPI, Tkinter GUI в виртуальном X-дисплее
(Xvfb) и веб-клиент noVNC, через который GUI открывается в обычном браузере.

### Вариант 1. Docker Compose (рекомендуется)

```powershell
docker compose up -d --build
```

После запуска:

- GUI: <http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale>
- API: <http://127.0.0.1:8000/health>
- Логи: `docker compose logs -f`
- Остановка: `docker compose down` (с удалением базы — `docker compose down -v`)

Если порт `8000` уже занят локальным API, переназначьте порты:

```powershell
$env:API_PORT = "8123"
$env:NOVNC_PORT = "6081"
docker compose up -d --build
```

Особенности:

- GUI подключён к API внутри контейнера (`http://127.0.0.1:8000`).
- База хранится в named volume `crm_db`.
- `config/` монтируется в контейнер read-write: GUI может сохранять настройки
  и обновлять OAuth-токен. Пути к Google-ключам в интерфейсе скрыты звёздочками.
- `exports/` монтируется в контейнер, поэтому CSV-отчёты сразу видны на хосте.
- Порты опубликованы только на `127.0.0.1`, наружу noVNC не открывается.
- В образ не попадают JSON-ключи, OAuth-токены, база и отчёты — это исключено
  через `.dockerignore`.

`exports/` — это обычная папка проекта на компьютере. Чтобы в диалогах GUI
показывался полный путь к ней, задайте его перед запуском:

```powershell
$env:CRM_HOST_EXPORTS_DIR = (Resolve-Path .\exports).Path
docker compose up -d --build
```

### Вариант 2. Без монтирования папок (чистый образ)

Если не нужны файлы на хосте и достаточно того, что лежит внутри контейнера:

```powershell
docker build -t mini-crm .
docker run -d --name mini-crm `
  -p 127.0.0.1:8000:8000 -p 127.0.0.1:6080:6080 `
  mini-crm
```

Всё состояние (SQLite-база, настройки, CSV-отчёты) останется внутри контейнера.
Чтобы данные не терялись при пересоздании контейнера, подключите named volume
вместо папок хоста:

```powershell
docker run -d --name mini-crm `
  -p 127.0.0.1:8000:8000 -p 127.0.0.1:6080:6080 `
  -v mini_crm_db:/app/db `
  -v mini_crm_config:/app/config `
  -v mini_crm_exports:/app/exports `
  mini-crm
```

Забрать отчёты из такого контейнера на компьютер:

```powershell
docker cp mini-crm:/app/exports/. .\exports
```

Остановить и удалить:

```powershell
docker rm -f mini-crm
docker volume rm mini_crm_db mini_crm_config mini_crm_exports
```

Тестовые данные внутри контейнера:

```powershell
docker exec mini-crm python seed_data.py
```

### Кнопки «Открыть» и «Копировать» в Docker

GUI работает внутри контейнера и не может запускать браузер или Excel на
компьютере. Поэтому в Docker:

- у ссылки на Google-таблицу есть кнопки **«Открыть в браузере»** и
  **«Скопировать ссылку»**;
- у CSV-отчёта показывается путь на компьютере и кнопки копирования пути;
- ссылка передаётся в окно noVNC через файл `exports/.crm_bridge/last_clipboard.json`
  (его отдаёт websockify по адресу `/crm_bridge/`). В правом нижнем углу
  страницы noVNC появляется зелёная кнопка **«CRM: ссылка на отчёт»**: по клику
  открывается панель с кнопками **«Открыть ссылку»** (новая вкладка) и
  **«Копировать»**. Копирование требует явного клика — браузеры не позволяют
  странице писать в системный буфер обмена без действия пользователя.

Для CSV дополнительно ничего открывать не нужно: файл уже лежит в `exports/`
на компьютере, его можно открыть в Excel или проводнике.

### Google внутри Docker

OAuth-вход через браузер внутри контейнера не выполняется (браузера нет).
Варианты:

- выполнить OAuth-вход один раз без Docker (или на машине с браузером) и
  положить готовый `config/google_oauth_token.json` — при compose-запуске он
  смонтирован в контейнер;
- либо пользоваться CSV-экспортом, который работает всегда.

## Подготовка к публикации на GitHub

В репозиторий не должны попадать:

- JSON-ключи Google (`*.json`, кроме `config/settings.example.json`);
- OAuth-токен `config/google_oauth_token.json`;
- локальная база `db/*.sqlite3*`;
- отчёты и учебные файлы (`exports/`, `*.csv`, `*.xlsx`, `*.docx`);
- личная папка `notforgit/` (ключи, токены, документы);
- `.venv`, кеши и логи.

Правила уже прописаны в `.gitignore` и `.dockerignore`. Перед публикацией проверьте:

```powershell
git add -n .
git status
```

В списке не должно быть ключей, токенов, базы и файлов отчётов.
Если ключ уже попал в публичный репозиторий — отзовите его в Google Cloud Console
и выпустите новый.

## Проверка работоспособности

```powershell
# API запущено, ответ должен быть {"status":"ok"}
Invoke-RestMethod http://127.0.0.1:8000/health

# синтаксис и импорты
python -m compileall backend gui google_integration

# весь проект в Docker: контейнер должен стать healthy
docker compose up -d --build
docker compose ps
# GUI: http://127.0.0.1:6080/vnc.html?autoconnect=1&resize=scale
```