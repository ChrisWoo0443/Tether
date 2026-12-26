from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

from app.schemas import HealthOut

router = APIRouter(tags=["health"])


@router.get("/healthz", response_model=HealthOut)
async def healthz(request: Request, response: Response) -> HealthOut:
    postgres_ok = False
    redis_ok = False

    try:
        factory = request.app.state.sessionmaker
        async with factory() as session:
            await session.execute(text("SELECT 1"))
        postgres_ok = True
    except Exception:
        postgres_ok = False

    try:
        redis_ok = bool(await request.app.state.redis.ping())
    except Exception:
        redis_ok = False

    healthy = postgres_ok and redis_ok
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthOut(
        status="ok" if healthy else "degraded",
        postgres=postgres_ok,
        redis=redis_ok,
    )
