"""Keep validation inputs and upstream SDK errors out of API responses."""

from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.services.secrets import CookieEncryptionError


class SafeRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                return await original(request)
            except RequestValidationError as exc:
                return JSONResponse(
                    status_code=422,
                    content={
                        "detail": [
                            {
                                "loc": error["loc"],
                                "type": error["type"],
                                "msg": "Invalid request field.",
                            }
                            for error in exc.errors()
                        ]
                    },
                )
            except CookieEncryptionError as exc:
                return JSONResponse(status_code=503, content={"detail": str(exc)})
            except HTTPException:
                raise
            except Exception:
                return JSONResponse(
                    status_code=503,
                    content={
                        "detail": "Persistence unavailable. Check database migration and service-role configuration."
                    },
                )

        return handler
