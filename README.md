# MaintPro

Field-service and invoicing platform for maintenance companies (Arabic-first).
Flask + SQLite, single-file deploy, PWA-ready.

## Current version

**2026-12-13.131** — source lives at the repository root.

- `MaintPro_Arabic.py` — core application (data model, auth, invoicing, visits, inventory)
- `api_server.py` — HTTP API and web server
- `pro*.py` — feature modules
- `test_all.py` — full regression suite (613 checks)
- `restore-backup.py` — restore a backup onto a clean install
- `run-maintpro.sh` / `.bat` — launchers
- `docs/` — deployment, privacy policy, terms of use
- `assets/`, `index.html`, `sw.js`, `manifest.json` — PWA front end

## Run it

```bash
pip install -r requirements.txt
python3 MaintPro_Arabic.py
```

Requires Python 3.10+.

## Test it

```bash
python3 test_all.py
```

## Older releases

Build artifacts and audit reports are kept under `releases/`, one folder per version.
They are frozen snapshots; the working source is always at the repository root.
