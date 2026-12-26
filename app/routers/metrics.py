from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.deps import get_current_tenant, get_session
from app.metrics import collect_metrics, render_prometheus
from app.models import Tenant
from app.schemas import MetricsSummary

router = APIRouter(tags=["metrics"])


@router.get("/v1/metrics", response_model=MetricsSummary)
async def tenant_metrics(
    session: AsyncSession = Depends(get_session),
    tenant: Tenant = Depends(get_current_tenant),
) -> MetricsSummary:
    return await collect_metrics(session, tenant_id=str(tenant.id))


@router.get("/metrics")
async def prometheus_metrics(request: Request) -> Response:
    factory = request.app.state.sessionmaker
    async with factory() as session:
        summary = await collect_metrics(session, tenant_id=None)
    payload, content_type = render_prometheus(summary)
    return Response(content=payload, media_type=content_type)
