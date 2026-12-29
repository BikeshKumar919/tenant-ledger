# Tenant Ledger · Python 3.11+ and Docker Compose · local demo only
1. In an activated virtual environment run `python -m pip install -r requirements.txt`.
2. Start PostgreSQL with `docker compose up -d --wait` (local port 55439).
3. Run `python -m pytest -q` then `python -m uvicorn main:app`.
4. Open [Swagger](http://127.0.0.1:8000/docs), authorize with `demo-a`, `demo-b` or `demo-support` (A balances only), and try the bulk example.
