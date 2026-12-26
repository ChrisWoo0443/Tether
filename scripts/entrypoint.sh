#!/bin/sh
set -eu

wait_for_postgres() {
  python - <<'PY'
import asyncio
import os
import sys

import asyncpg

url = os.environ.get("DATABASE_URL", "")
dsn = url.replace("postgresql+asyncpg://", "postgresql://")

async def main() -> None:
    last_error = None
    for _ in range(60):
        try:
            conn = await asyncpg.connect(dsn)
            await conn.close()
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            await asyncio.sleep(1)
    print(f"postgres not ready: {last_error}", file=sys.stderr)
    sys.exit(1)

asyncio.run(main())
PY
}

cmd="${1:-api}"

case "$cmd" in
  api)
    wait_for_postgres
    alembic upgrade head
    exec uvicorn app.main:app --host 0.0.0.0 --port 8000
    ;;
  worker)
    wait_for_postgres
    exec python -m worker.main
    ;;
  receiver)
    exec uvicorn receiver.main:app --host 0.0.0.0 --port 8081
    ;;
  *)
    exec "$@"
    ;;
esac
