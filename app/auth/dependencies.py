import secrets

from fastapi import HTTPException, Security
from fastapi.security import APIKeyHeader

from app.core.config import settings

_API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)


async def require_api_key(api_key: str | None = Security(_API_KEY_HEADER)) -> str:
    if not settings.api_key:
        raise HTTPException(status_code=503, detail="API authentication is not configured.")
    if not api_key:
        raise HTTPException(status_code=401, detail="X-API-Key header is required.")
    if not secrets.compare_digest(api_key, settings.api_key):
        raise HTTPException(status_code=403, detail="Invalid API key.")
    return api_key
