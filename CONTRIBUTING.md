# Contributing to `tabheal`

Thanks for your interest in contributing to `tabheal`! Please review the guidelines below to keep the codebase lean, deterministic, and well-tested.

## Development Philosophy

- **Minimal dependencies:** Core runtime depends only on `openpyxl` for `.xlsx` files. CSV/TSV parsing, encoding detection, header/footer detection, fuzzy matching, number/date coercion, and CLI parsing use the Python standard library only.
- **Optional Pydantic:** Pydantic v2 support must remain an optional extra (`tabheal[pydantic]`) imported lazily at runtime.
- **Determinism & traceability:** Healing runs must be deterministic, replayable via `.heal.json`, and preserve exact 1-based source line/row numbers on quarantined rows.
- **Python 3.10+:** Maintain full compatibility with Python 3.10 through 3.14, with complete type hints and docstrings on public classes and functions.

## Local Setup with `uv`

1. Clone the repository and enter it:

   ```bash
   git clone https://github.com/krinaspil/tabheal.git
   cd tabheal
   ```

2. Create a virtual environment and install editable package + optional/dev dependencies:

   ```bash
   uv venv
   uv pip install -e ".[pydantic]" pytest ruff build
   ```

   Alternatively, sync directly from `pyproject.toml` / `uv.lock`:

   ```bash
   uv sync --all-extras
   ```

## Running Checks

Run `ruff` and `pytest` before committing:

```bash
uv run ruff check .
uv run pytest -v
```

Verify package build:

```bash
uv run python -m build
```

Formatting & lint configuration lives in [`pyproject.toml`](pyproject.toml) (`line-length = 100`, `target-version = "py310"`, lint rules `E`, `F`, `I`, `UP`, `B`, `SIM`).

## Submitting a Pull Request

1. Create a focused branch from `main` (e.g., `fix/european-decimal-parsing` or `feat/cli-json-out`).
2. Add or update unit tests in `tests/` covering edge cases and error diagnostics.
3. Ensure `uv run ruff check .` and `uv run pytest -v` pass with zero failures or warnings.
4. Keep PR descriptions concise: explain the problem, the approach, and any `.heal.json` spec compatibility impact.
