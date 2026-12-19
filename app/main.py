import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.routers import admin, transfers, users, wallets

app = FastAPI(title="Digital Wallet API")


# ---------------------------------------------------------------------------
# X-Request-ID middleware
# ---------------------------------------------------------------------------

@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


# ---------------------------------------------------------------------------
# Global exception handlers — all return {code, message, request_id}
# ---------------------------------------------------------------------------

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    # A missing required Header (e.g. Idempotency-Key) arrives here with a
    # validation error; we surface it as HTTP 400 per the API contract.
    errors = exc.errors()
    missing_headers = [
        e for e in errors if e.get("loc", ("",))[0] == "header"
    ]
    status_code = 400 if missing_headers else 422
    return JSONResponse(
        status_code=status_code,
        content={
            "code": str(status_code),
            "message": str(exc),
            "request_id": getattr(request.state, "request_id", None),
        },
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": str(exc.status_code),
            "message": exc.detail,
            "request_id": getattr(request.state, "request_id", None),
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={
            "code": "500",
            "message": "Internal server error",
            "request_id": getattr(request.state, "request_id", None),
        },
    )


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(users.router, prefix="/users", tags=["users"])
app.include_router(wallets.router, prefix="/wallets", tags=["wallets"])
app.include_router(transfers.router, prefix="/transfers", tags=["transfers"])
app.include_router(admin.router, prefix="/admin", tags=["admin"])
