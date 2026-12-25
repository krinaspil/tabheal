"""FastAPI upload example for tabheal.

Accepts a CSV/TSV/.xlsx upload, heals it in memory with ``heal_bytes``,
and returns clean rows plus quarantined rows with 1-based source line
numbers and structured cell errors. No file is written to disk.

Run:
    pip install fastapi uvicorn python-multipart tabheal
    uvicorn examples.fastapi_upload:app --reload

Try it:
    curl -F "file=@dirty_orders.csv" http://127.0.0.1:8000/upload

Example ``dirty_orders.csv``::

    Order #,Cust Name,Amount,Order Date,Paid
    1,Asha,"$1,200.50",2026-12-01,yes
    2,Ravi,not-a-number,2026-12-02,no
    3,Meena,450,02/12/2026,true

Row 2 is quarantined (bad amount); rows 1 and 3 come back clean and typed.
The response also includes the deterministic ``.heal.json`` spec
(``result.spec.to_dict()``), which can be saved and replayed against the
next file from the same source with ``tabheal.replay``.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.encoders import jsonable_encoder

from tabheal import heal_bytes

app = FastAPI(title="tabheal FastAPI upload example")

ORDER_SCHEMA: dict[str, dict[str, Any]] = {
    "order_id": {"type": "int", "required": True, "aliases": ["Order #", "ID"]},
    "customer": {"type": "str", "required": True, "aliases": ["Cust Name"]},
    "amount": {"type": "decimal", "required": True, "min_value": 0},
    "order_date": {"type": "date", "required": True},
    "is_paid": {"type": "bool", "required": False, "default": False, "aliases": ["Paid"]},
}

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/upload")
async def upload(file: Annotated[UploadFile, File()]) -> dict[str, Any]:
    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=422, detail="Uploaded file is empty.")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds 10 MiB limit.")
    try:
        result = heal_bytes(payload, ORDER_SCHEMA, filename=file.filename, date_order="dmy")
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Could not heal upload: {exc}") from exc
    return {
        "filename": file.filename,
        "ok": result.ok,
        "clean_rows": jsonable_encoder(result.clean_rows),
        "quarantined_rows": [
            {"source_line": bad.source_line, "raw_row": jsonable_encoder(bad.raw_row), "errors": [error.to_dict() for error in bad.errors]}
            for bad in result.quarantined_rows
        ],
        "report": result.report.to_dict(),
        "heal_spec": result.spec.to_dict(),
    }
