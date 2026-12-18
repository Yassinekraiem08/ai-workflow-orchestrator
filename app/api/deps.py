"""
FastAPI dependency for authentication.

Accepts either:
  - X-API-Key header (raw API key)
  - Authorization: Bearer <jwt> header (JWT issued by POST /auth/token)

Public routes (health, metrics) skip this dependency entirely.
Protected routers declare it at the router level via dependencies=[Depends(require_auth)].
"""

import jwt
from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.db.models import WorkflowRun
from app.services import auth_service

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
_bearer_scheme = HTTPBearer(auto_error=False)


async def require_auth(
    api_key: str | None = Security(_api_key_header),
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer_scheme),
) -> str:
    """
    Returns the same opaque owner ID for an API key and its JWT.
    Raises HTTP 401 if neither a valid API key nor a valid Bearer token is present.
    """
    if api_key and auth_service.validate_api_key(api_key):
        return auth_service.identity_for_key(api_key)

    if credentials:
        try:
            payload = auth_service.decode_access_token(credentials.credentials)
            return payload["sub"]
        except jwt.exceptions.InvalidTokenError:
            pass

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_owner(run: WorkflowRun, user_id: str) -> None:
    """Do not disclose another owner's run or infer ownership of legacy records."""
    if run.user_id != user_id:
        raise HTTPException(status_code=404, detail=f"Workflow run '{run.id}' not found")
