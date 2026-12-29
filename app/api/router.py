from fastapi import APIRouter

from app.api import connections, domains, health

router = APIRouter()
router.include_router(health.router, tags=['health'])
router.include_router(domains.router, prefix='/domains', tags=['domains'])
router.include_router(connections.router, prefix='/connections', tags=['connections'])
