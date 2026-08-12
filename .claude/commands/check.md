---
description: Run the full local gate (lint, types, tests, fixture pipeline)
---

Run, and fix what fails:

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest -q
uv run dvi ingest --factor ai_screen_work --source fixture
uv run dvi score --factor ai_screen_work
uv run dvi publish --factor ai_screen_work
```

Report failures with the actual output. Do not declare green without running it.
