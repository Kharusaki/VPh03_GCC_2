from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .config import get_db_path
from .crud import CRUD
from .schemas import (
    ClientCreate,
    ClientOut,
    ClientUpdate,
    DealCreate,
    DealOut,
    DealUpdate,
    TaskCreate,
    TaskOut,
    TaskUpdate,
)

app = FastAPI(title="Mini CRM API", version="1.0.0")


@app.exception_handler(sqlite3.IntegrityError)
async def sqlite_integrity_handler(_request: Request, exc: sqlite3.IntegrityError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": f"Database integrity error: {exc}"})


@app.exception_handler(sqlite3.OperationalError)
async def sqlite_operational_handler(_request: Request, exc: sqlite3.OperationalError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": f"Database operational error: {exc}"})


def get_crud() -> CRUD:
    # Single place that knows DB path; CRUD itself handles WAL/locks.
    return CRUD(get_db_path())


def _not_found(entity: str, entity_id: int) -> HTTPException:
    return HTTPException(status_code=404, detail=f"{entity} with id={entity_id} not found")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# -------------------- Clients --------------------
@app.get("/clients", response_model=list[ClientOut])
def list_clients(include_archived: bool = True) -> list[dict[str, Any]]:
    return get_crud().list_clients(include_archived=include_archived)


@app.get("/clients/search", response_model=list[ClientOut])
def search_clients(q: str = Query("", min_length=0), include_archived: bool = True) -> list[dict[str, Any]]:
    return get_crud().search_clients(q, include_archived=include_archived)


@app.get("/clients/{client_id}", response_model=ClientOut)
def get_client(client_id: int) -> dict[str, Any]:
    client = get_crud().get_client(client_id)
    if not client:
        raise _not_found("Client", client_id)
    return client


@app.post("/clients", response_model=ClientOut, status_code=201)
def create_client(payload: ClientCreate) -> dict[str, Any]:
    try:
        return get_crud().create_client(
            name=payload.name,
            contacts=payload.contacts,
            status=payload.status,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.put("/clients/{client_id}", response_model=ClientOut)
def update_client(client_id: int, payload: ClientUpdate) -> dict[str, Any]:
    try:
        updated = get_crud().update_client(
            client_id,
            name=payload.name,
            contacts=payload.contacts,
            status=payload.status,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not updated:
        raise _not_found("Client", client_id)
    return updated


@app.post("/clients/{client_id}/archive", response_model=ClientOut)
def archive_client(client_id: int) -> dict[str, Any]:
    updated = get_crud().archive_client(client_id)
    if not updated:
        raise _not_found("Client", client_id)
    return updated


@app.post("/clients/{client_id}/unarchive", response_model=ClientOut)
def unarchive_client(client_id: int) -> dict[str, Any]:
    updated = get_crud().unarchive_client(client_id)
    if not updated:
        raise _not_found("Client", client_id)
    return updated


@app.delete("/clients/{client_id}")
def delete_client(client_id: int) -> dict[str, Any]:
    ok = get_crud().delete_client(client_id)
    if not ok:
        raise _not_found("Client", client_id)
    return {"status": "deleted", "id": client_id}


# -------------------- Deals --------------------
@app.get("/deals", response_model=list[DealOut])
def list_deals() -> list[dict[str, Any]]:
    return get_crud().list_deals()


@app.get("/deals/search", response_model=list[DealOut])
def search_deals(q: str = Query("", min_length=0)) -> list[dict[str, Any]]:
    return get_crud().search_deals(q)


@app.get("/deals/{deal_id}", response_model=DealOut)
def get_deal(deal_id: int) -> dict[str, Any]:
    deal = get_crud().get_deal(deal_id)
    if not deal:
        raise _not_found("Deal", deal_id)
    return deal


@app.post("/deals", response_model=DealOut, status_code=201)
def create_deal(payload: DealCreate) -> dict[str, Any]:
    try:
        return get_crud().create_deal(
            title=payload.title,
            status=payload.status,
            amount=payload.amount,
            client_id=payload.client_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.put("/deals/{deal_id}", response_model=DealOut)
def update_deal(deal_id: int, payload: DealUpdate) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if payload.title is not None:
        kwargs["title"] = payload.title
    if payload.status is not None:
        kwargs["status"] = payload.status
    if payload.amount is not None:
        kwargs["amount"] = payload.amount
    if payload.client_id_set:
        kwargs["client_id"] = payload.client_id
    try:
        updated = get_crud().update_deal(deal_id, **kwargs)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not updated:
        raise _not_found("Deal", deal_id)
    return updated


@app.delete("/deals/{deal_id}")
def delete_deal(deal_id: int) -> dict[str, Any]:
    ok = get_crud().delete_deal(deal_id)
    if not ok:
        raise _not_found("Deal", deal_id)
    return {"status": "deleted", "id": deal_id}


# -------------------- Tasks --------------------
@app.get("/tasks", response_model=list[TaskOut])
def list_tasks() -> list[dict[str, Any]]:
    return get_crud().list_tasks()


@app.get("/tasks/{task_id}", response_model=TaskOut)
def get_task(task_id: int) -> dict[str, Any]:
    task = get_crud().get_task(task_id)
    if not task:
        raise _not_found("Task", task_id)
    return task


@app.post("/tasks", response_model=TaskOut, status_code=201)
def create_task(payload: TaskCreate) -> dict[str, Any]:
    try:
        return get_crud().create_task(
            description=payload.description,
            due_date=payload.due_date,
            is_done=payload.is_done,
            client_id=payload.client_id,
            deal_id=payload.deal_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@app.put("/tasks/{task_id}", response_model=TaskOut)
def update_task(task_id: int, payload: TaskUpdate) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if payload.description is not None:
        kwargs["description"] = payload.description
    if payload.due_date_set:
        kwargs["due_date"] = payload.due_date
    if payload.is_done is not None:
        kwargs["is_done"] = payload.is_done
    if payload.client_id_set:
        kwargs["client_id"] = payload.client_id
    if payload.deal_id_set:
        kwargs["deal_id"] = payload.deal_id
    try:
        updated = get_crud().update_task(task_id, **kwargs)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if not updated:
        raise _not_found("Task", task_id)
    return updated


@app.delete("/tasks/{task_id}")
def delete_task(task_id: int) -> dict[str, Any]:
    ok = get_crud().delete_task(task_id)
    if not ok:
        raise _not_found("Task", task_id)
    return {"status": "deleted", "id": task_id}
