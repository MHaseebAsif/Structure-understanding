"""Block until DATABASE_URL accepts connections (no fixed sleep)."""

from __future__ import annotations

import asyncio
import os
import sys
import time


def _normalize(url: str) -> str:
    url = url.strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


async def _wait(timeout_seconds: int = 60) -> None:
    import asyncpg

    dsn = _normalize(os.environ["DATABASE_URL"])
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        try:
            conn = await asyncpg.connect(dsn=dsn, timeout=3)
            await conn.execute("SELECT 1")
            await conn.close()
            print(f"[wait_for_db] Postgres ready after {attempt} attempt(s)")
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            print(f"[wait_for_db] attempt {attempt}: {exc}")
            await asyncio.sleep(1)
    print(f"[wait_for_db] giving up after {timeout_seconds}s: {last_error}", file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    asyncio.run(_wait())
