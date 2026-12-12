from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


# ---------- Clients ----------
class ClientCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    contacts: str = Field("", max_length=500)
    status: str = Field("active", pattern="^(active|archived)$")


class ClientUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    contacts: Optional[str] = Field(None, max_length=500)
    status: Optional[str] = Field(None, pattern="^(active|archived)$")


class ClientOut(BaseModel):
    id: int
    name: str
    contacts: str
    status: str
    created_at: str
    updated_at: str


# ---------- Deals ----------
class DealCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    status: str = Field("new", min_length=1, max_length=100)
    amount: float = 0.0
    client_id: Optional[int] = None


class DealUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=300)
    status: Optional[str] = Field(None, min_length=1, max_length=100)
    amount: Optional[float] = None
    client_id: Optional[int] = None
    client_id_set: bool = False  # when true, set client_id even if null


class DealOut(BaseModel):
    id: int
    title: str
    status: str
    amount: float
    client_id: Optional[int] = None
    created_at: str
    updated_at: str


# ---------- Tasks ----------
class TaskCreate(BaseModel):
    description: str = Field(..., min_length=1, max_length=1000)
    due_date: Optional[str] = None
    is_done: bool = False
    client_id: Optional[int] = None
    deal_id: Optional[int] = None


class TaskUpdate(BaseModel):
    description: Optional[str] = Field(None, min_length=1, max_length=1000)
    due_date: Optional[str] = None
    due_date_set: bool = False
    is_done: Optional[bool] = None
    client_id: Optional[int] = None
    client_id_set: bool = False
    deal_id: Optional[int] = None
    deal_id_set: bool = False


class TaskOut(BaseModel):
    id: int
    description: str
    due_date: Optional[str] = None
    is_done: int
    client_id: Optional[int] = None
    deal_id: Optional[int] = None
    created_at: str
    updated_at: str
