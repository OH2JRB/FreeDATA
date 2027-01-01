from fastapi import HTTPException
from fastapi.responses import JSONResponse
import structlog

log = structlog.get_logger("API")


# Returns a standard API response
def api_response(data, status=200):
    return JSONResponse(content=data, status_code=status)


def api_abort(message, code):
    log.warning("[API] Request refused", status=code, error=message)
    raise HTTPException(status_code=code, detail={"error": message})


def api_ok(message="ok"):
    return api_response({"message": message})
