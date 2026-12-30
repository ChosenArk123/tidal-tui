# tidal-tui Repository Rules

## Git & Local Environment
- After completing and verifying requested changes (with relevant tests passing), commit and push them to `main` by default unless the user explicitly asks not to or something goes wrong (e.g., failing tests, merge conflicts, or push errors).
- Whenever you push to `main`, rebuild the local environment so the installed CLI/TUI matches the pushed code:
  - Reinstall the global `uv` tool with Python 3.14 from this repo (e.g., `uv tool install --force --reinstall --python 3.14 .`).
  - If dependencies changed, also sync the project virtualenv (`uv sync`).
