# Relative path: backend/omweb/main_components/app_core.py
"""
FastAPI application creation, global exception handlers, and CORS middleware.
"""
import logging
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

logger = logging.getLogger("omweb.main")

# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------
app = FastAPI(
    title="PELDRUN Web & Runtime API",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

# ---------------------------------------------------------------------------
# Application-level exception handler -- memory API envelope
# ---------------------------------------------------------------------------
@app.exception_handler(RequestValidationError)
async def _memory_style_validation_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Normalize FastAPI 422 responses to the memory API's 400 shape."""
    fields = []
    for err in exc.errors():
        if not isinstance(err, dict):
            continue
        fields.append(
            {
                "loc": [str(x) for x in err.get("loc", [])],
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
        )
    return JSONResponse(
        status_code=400,
        content={
            "status": "error",
            "operation": "request_validation",
            "error": "invalid_request",
            "message": "Request validation failed.",
            "fields": fields,
        },
    )

# ---------------------------------------------------------------------------
# CORS Configuration
# ---------------------------------------------------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
