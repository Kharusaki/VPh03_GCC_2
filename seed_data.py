from __future__ import annotations

import asyncio
import random
from datetime import date, timedelta
from typing import Any

import httpx

from backend.config import get_api_base_url

TOTAL_CLIENTS = 100
TOTAL_DEALS = 100
TOTAL_TASKS = 100
CONCURRENCY = 25

FIRST_NAMES = [
    "Алексей", "Мария", "Иван", "Екатерина", "Дмитрий", "Ольга", "Сергей", "Анна",
    "Никита", "Татьяна", "Павел", "Елена", "Андрей", "Наталья", "Михаил", "Ирина",
    "Владимир", "Юлия", "Кирилл", "Светлана",
]
LAST_NAMES = [
    "Иванов", "Петров", "Сидоров", "Кузнецов", "Смирнов", "Попов", "Васильев",
    "Новиков", "Фёдоров", "Морозов", "Волков", "Соколов", "Лебедев", "Козлов",
    "Егоров", "Павлов", "Семёнов", "Голубев", "Виноградов", "Богданов",
]
COMPANIES = [
    "ООО Ромашка", "АО Вектор", "ИП Сокол", "ООО ТехноПлюс", "ЗАО Альфа",
    "ООО Север", "АО Орбита", "ООО Городские Решения", "ИП Логика", "ООО МедиаДом",
]
CITIES = ["Москва", "Санкт-Петербург", "Казань", "Новосибирск", "Екатеринбург", "Самара", "Нижний Новгород"]
DEAL_TITLES = [
    "Поставка оборудования", "Разработка сайта", "Внедрение CRM", "Аудит процессов",
    "Подписка на сервис", "Обучение сотрудников", "Маркетинговая кампания",
    "Техническая поддержка", "Интеграция API", "Поставка лицензий",
]
DEAL_STATUSES = ["new", "in_progress", "won", "lost", "on_hold"]
TASK_DESCRIPTIONS = [
    "Позвонить клиенту", "Подготовить коммерческое предложение", "Согласовать договор",
    "Отправить счёт", "Провести демонстрацию", "Уточнить требования",
    "Запланировать встречу", "Проверить оплату", "Собрать обратную связь", "Обновить документы",
]


def random_phone(rng: random.Random) -> str:
    return f"+7-{rng.randint(900, 999)}-{rng.randint(100,999)}-{rng.randint(10,99)}-{rng.randint(10,99)}"


def random_email(rng: random.Random, name: str, idx: int) -> str:
    translit = name.lower().replace(" ", ".")
    domains = ["example.com", "mail.ru", "company.ru", "inbox.ru"]
    return f"{translit}.{idx}@{rng.choice(domains)}"


def make_client(rng: random.Random, idx: int) -> dict[str, Any]:
    first = rng.choice(FIRST_NAMES)
    last = rng.choice(LAST_NAMES)
    name = f"{last} {first}"
    company = rng.choice(COMPANIES)
    city = rng.choice(CITIES)
    contacts = f"{random_email(rng, f'{last}.{first}', idx)}; {random_phone(rng)}; {company}; {city}"
    status = "archived" if rng.random() < 0.1 else "active"
    return {"name": name, "contacts": contacts, "status": status}


def make_deal(rng: random.Random, idx: int, client_ids: list[int]) -> dict[str, Any]:
    title = f"{rng.choice(DEAL_TITLES)} #{idx}"
    status = rng.choice(DEAL_STATUSES)
    amount = round(rng.uniform(5_000, 500_000), 2)
    # Most deals linked to real clients; some without client
    client_id = rng.choice(client_ids) if client_ids and rng.random() < 0.9 else None
    return {"title": title, "status": status, "amount": amount, "client_id": client_id}


def make_task(rng: random.Random, idx: int, client_ids: list[int], deal_ids: list[int]) -> dict[str, Any]:
    desc = f"{rng.choice(TASK_DESCRIPTIONS)} #{idx}"
    due = date.today() + timedelta(days=rng.randint(-30, 90))
    is_done = rng.random() < 0.35
    # Link to real existing records; some may be NULL
    client_id = rng.choice(client_ids) if client_ids and rng.random() < 0.8 else None
    deal_id = rng.choice(deal_ids) if deal_ids and rng.random() < 0.7 else None
    # ensure at least sometimes unlinked? fine either way
    return {
        "description": desc,
        "due_date": due.isoformat(),
        "is_done": is_done,
        "client_id": client_id,
        "deal_id": deal_id,
    }


async def post_one(client: httpx.AsyncClient, sem: asyncio.Semaphore, url: str, payload: dict[str, Any]) -> dict[str, Any]:
    async with sem:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        return resp.json()


async def seed() -> None:
    base = get_api_base_url()
    rng = random.Random(42)  # deterministic-ish but realistic variety
    limits = httpx.Limits(max_connections=CONCURRENCY, max_keepalive_connections=CONCURRENCY)
    timeout = httpx.Timeout(30.0)

    async with httpx.AsyncClient(base_url=base, timeout=timeout, limits=limits) as client:
        # health check
        r = await client.get("/health")
        r.raise_for_status()
        print(f"API OK: {base}")

        sem = asyncio.Semaphore(CONCURRENCY)

        # 1) Clients
        print(f"Creating {TOTAL_CLIENTS} clients...")
        client_payloads = [make_client(rng, i + 1) for i in range(TOTAL_CLIENTS)]
        client_results = await asyncio.gather(
            *(post_one(client, sem, "/clients", p) for p in client_payloads)
        )
        client_ids = [int(c["id"]) for c in client_results]
        print(f"Created clients: {len(client_ids)}")

        # 2) Deals (reference real clients)
        print(f"Creating {TOTAL_DEALS} deals...")
        deal_payloads = [make_deal(rng, i + 1, client_ids) for i in range(TOTAL_DEALS)]
        deal_results = await asyncio.gather(
            *(post_one(client, sem, "/deals", p) for p in deal_payloads)
        )
        deal_ids = [int(d["id"]) for d in deal_results]
        print(f"Created deals: {len(deal_ids)}")

        # 3) Tasks (reference real clients and deals)
        print(f"Creating {TOTAL_TASKS} tasks...")
        task_payloads = [make_task(rng, i + 1, client_ids, deal_ids) for i in range(TOTAL_TASKS)]
        task_results = await asyncio.gather(
            *(post_one(client, sem, "/tasks", p) for p in task_payloads)
        )
        task_ids = [int(t["id"]) for t in task_results]
        print(f"Created tasks: {len(task_ids)}")

    print("Seed complete.")
    print(f"Totals: clients={len(client_ids)}, deals={len(deal_ids)}, tasks={len(task_ids)}")


if __name__ == "__main__":
    asyncio.run(seed())
