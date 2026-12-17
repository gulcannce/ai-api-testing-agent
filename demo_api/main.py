"""Bookstore demo API with three deliberate bugs.

The contract is `openapi.yaml` next to this file. The implementation breaks it in three
realistic ways (search the code for "BUG"):

1. Missing input validation: POST /orders accepts any integer quantity (0, -5, 999),
   while the contract requires 1 <= quantity <= 10.
2. Wrong status code: GET /books/{book_id} for an unknown id raises an unhandled
   KeyError, so the client gets 500 instead of the documented 404.
3. Slow response: GET /books/search takes about 1.2 s, while the contract declares a
   500 ms SLA (`x-sla-ms`).

Run it with:  uvicorn demo_api.main:app --port 8000
"""

from __future__ import annotations

import asyncio
import os
from itertools import count

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

ADMIN_TOKEN = os.getenv("DEMO_ADMIN_TOKEN", "demo-admin-token")
USER_TOKEN = os.getenv("DEMO_USER_TOKEN", "demo-user-token")
SEARCH_DELAY_S = float(os.getenv("DEMO_SEARCH_DELAY_S", "1.2"))

SEED_BOOKS = [
    {"id": 1, "title": "Clean Code", "author": "Robert C. Martin", "price": 32.5, "stock": 12},
    {
        "id": 2,
        "title": "The Pragmatic Programmer",
        "author": "Hunt & Thomas",
        "price": 41.0,
        "stock": 7,
    },
    {
        "id": 3,
        "title": "Lessons Learned in Software Testing",
        "author": "Kaner et al.",
        "price": 38.9,
        "stock": 4,
    },
    {"id": 4, "title": "Explore It!", "author": "Elisabeth Hendrickson", "price": 29.0, "stock": 9},
]


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    book_id: int = Field(ge=1)
    quantity: int  # BUG 1: the contract says ge=1, le=10; the bounds were never added
    coupon: str | None = Field(default=None, min_length=3, max_length=20)


def create_app(search_delay_s: float | None = None) -> FastAPI:
    """Build a fresh app with its own in-memory data (tests get isolated state)."""
    delay = SEARCH_DELAY_S if search_delay_s is None else search_delay_s
    app = FastAPI(title="Bookstore Demo API", version="1.0.0", docs_url="/docs")
    books = {b["id"]: dict(b) for b in SEED_BOOKS}
    order_ids = count(1)

    def role(authorization: str | None = Header(default=None)) -> str:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="missing bearer token")
        token = authorization.removeprefix("Bearer ").strip()
        if token == ADMIN_TOKEN:
            return "admin"
        if token == USER_TOKEN:
            return "user"
        raise HTTPException(status_code=401, detail="invalid token")

    @app.exception_handler(KeyError)
    async def _key_error(_request, _exc):  # how an unhandled lookup surfaces in production
        return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/books")
    def list_books(limit: int = Query(default=10, ge=1, le=50), _: str = Depends(role)) -> list:
        return list(books.values())[:limit]

    @app.get("/books/search")
    async def search_books(
        q: str = Query(min_length=2, max_length=50), _: str = Depends(role)
    ) -> list:
        await asyncio.sleep(delay)  # BUG 3: unindexed scan, well over the 500 ms SLA
        needle = q.lower()
        return [
            b
            for b in books.values()
            if needle in b["title"].lower() or needle in b["author"].lower()
        ]

    @app.get("/books/{book_id}")
    def get_book(book_id: int, _: str = Depends(role)) -> dict:
        return books[book_id]  # BUG 2: KeyError -> 500 instead of the documented 404

    @app.delete("/books/{book_id}", status_code=204)
    def delete_book(book_id: int, who: str = Depends(role)) -> Response:
        if who != "admin":
            raise HTTPException(status_code=403, detail="admin role required")
        if book_id not in books:
            raise HTTPException(status_code=404, detail="book not found")
        del books[book_id]
        return Response(status_code=204)

    @app.post("/orders", status_code=201)
    def create_order(order: OrderRequest, _: str = Depends(role)) -> dict:
        book = books.get(order.book_id)
        if book is None:
            raise HTTPException(status_code=404, detail="book not found")
        return {
            "id": next(order_ids),
            "book_id": order.book_id,
            "quantity": order.quantity,
            "total": round(book["price"] * order.quantity, 2),
            "status": "created",
        }

    return app


app = create_app()
