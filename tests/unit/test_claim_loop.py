import asyncio
from types import SimpleNamespace

from app.config import Settings
from worker import main as worker_main


async def test_claim_loop_never_exceeds_concurrency(monkeypatch) -> None:
    backlog = [SimpleNamespace(id=number) for number in range(20)]
    running = 0
    peak = 0
    finished = 0
    stop = asyncio.Event()

    async def fake_claim(sessionmaker, worker_id, batch_size):
        claimed = backlog[:batch_size]
        del backlog[:batch_size]
        return claimed

    async def fake_process(sessionmaker, client, claim, settings):
        nonlocal running, peak, finished
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        finished += 1
        if finished == 20:
            stop.set()

    monkeypatch.setattr(worker_main, "claim_batch", fake_claim)
    monkeypatch.setattr(worker_main, "process_delivery", fake_process)
    settings = Settings(worker_concurrency=4, worker_batch_size=25)

    await asyncio.wait_for(
        worker_main.claim_loop(None, None, stop, settings, "worker-test"), timeout=5
    )

    assert finished == 20
    assert peak == 4
