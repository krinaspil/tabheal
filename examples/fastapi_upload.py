"""FastAPI upload endpoint that heals a CSV/XLSX file with tabheal.

Run with:
    uv run --with fastapi --with python-multipart --with uvicorn \
        uvicorn examples.fastapi_upload:app --reload
Then:
    curl -F "file=@orders.csv" http://127.0.0.1:8000/upload
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, UploadFile

from tabheal import heal_bytes

app = FastAPI(title="tabheal upload example")

SCHEMA: dict[str, Any] = {
    "order_id": {"type": "int", "aliases": ["Order #"]},
    "customer": {"type": "str", "aliases": ["Cust Name"]},
    "amount": {"type": "decimal", "min_value": 0},
    "order_date": {"type": "date"},
}


@app.post("/upload")
async def upload(file: UploadFile) -> dict[str, Any]:
    """Return clean rows plus quarantined rows with their exact source line numbers."""
    payload = await file.read()
    try:
        result = heal_bytes(payload, SCHEMA, filename=file.filename, date_order="dmy")
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail=f"Cannot read upload: {exc}") from exc

    missing = result.report.missing_required_columns
    if missing:
        detail = f"Missing required column(s): {', '.join(missing)}"
        raise HTTPException(status_code=422, detail=detail)

    return {
        "clean_count": result.report.clean_count,
        "clean_rows": [
            {k: str(v) if v is not None else None for k, v in row.items()}
            for row in result.clean_rows
        ],
        "quarantined": [
            {
                "source_line": row.source_line,
                "errors": [{"column": err.column, "reason": err.reason} for err in row.errors],
            }
            for row in result.quarantined_rows
        ],
    }
