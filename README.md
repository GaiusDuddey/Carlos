# Carlos v2

A desktop AI assistant — free, local, and contained.

See [CARLOS_SPEC.md](CARLOS_SPEC.md) for the full specification.

## Quick start (development)

```powershell
# Create and activate the virtual environment
py -3.13 -m venv .venv
.venv\Scripts\activate

# Install dev dependencies
pip install -e ".[dev,bench]"

# Run linting
ruff check src/ tests/

# Run tests
pytest

# Run the model benchmark (requires Ollama with models pulled)
python scripts/bench.py
```

## Status

Part 0 — Foundations and model selection.
