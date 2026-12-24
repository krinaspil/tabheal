"""Streamlit upload app for cleaning CSV, TSV, and XLSX files with tabheal.

Run from the repository root:
    pip install -e ".[streamlit]"
    streamlit run examples/streamlit_upload.py
"""

from __future__ import annotations

from typing import Any

from tabheal import heal_bytes

ORDER_SCHEMA: dict[str, dict[str, Any]] = {
    "order_id": {"type": "int", "required": True, "aliases": ["Order #", "ID"]},
    "customer": {"type": "str", "required": True, "aliases": ["Cust Name"]},
    "amount": {"type": "decimal", "required": True, "min_value": 0},
    "order_date": {"type": "date", "required": True},
}


def quarantine_records(result: Any) -> list[dict[str, Any]]:
    """Flatten quarantined rows while preserving source lines and diagnostics."""
    records: list[dict[str, Any]] = []
    for row in result.quarantined_rows:
        records.append(
            {
                "source_line": row.source_line,
                "raw_row": row.raw_row,
                "errors": [error.to_dict() for error in row.errors],
            }
        )
    return records


def main() -> None:
    import streamlit as st

    st.set_page_config(page_title="tabheal upload demo", page_icon="🧹", layout="wide")
    st.title("Clean a data export with tabheal")
    st.write(
        "Upload a CSV, TSV, or XLSX export. Valid rows are separated from "
        "quarantined rows, with source-line numbers and validation diagnostics."
    )

    uploaded = st.file_uploader(
        "Choose a data file",
        type=["csv", "tsv", "txt", "xlsx", "xlsm"],
    )
    if uploaded is None:
        st.info("Upload a file to see the cleaned and quarantined rows.")
        return

    try:
        result = heal_bytes(
            uploaded.getvalue(),
            ORDER_SCHEMA,
            filename=uploaded.name,
            date_order="auto",
        )
    except (OSError, TypeError, UnicodeError, ValueError) as exc:
        st.error(f"Could not process {uploaded.name}: {exc}")
        return

    clean_count = len(result.clean_rows)
    quarantine_count = len(result.quarantined_rows)
    first, second = st.columns(2)
    first.metric("Clean rows", clean_count)
    second.metric("Quarantined rows", quarantine_count)

    st.subheader("Clean rows")
    if result.clean_rows:
        st.dataframe(result.clean_rows, use_container_width=True, hide_index=True)
    else:
        st.info("No rows passed validation.")

    st.subheader("Quarantined rows")
    quarantined = quarantine_records(result)
    if quarantined:
        st.dataframe(quarantined, use_container_width=True, hide_index=True)
    else:
        st.success("No rows were quarantined.")


if __name__ == "__main__":
    main()
