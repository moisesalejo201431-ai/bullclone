from typing import Any, Dict, List
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from api._cpm_engine import create_and_verify_single_clone

ACCESS_PASSWORD = "themoy2014"

app = FastAPI()


class CloneStepRequest(BaseModel):
    access_password: str = ""
    source_uid: str = ""
    record: Dict[str, Any] = {}
    cars: List[Dict[str, Any]] = []
    fixed_password: str = ""


@app.post("/api/clone_step")
@app.post("/")
async def clone_step_endpoint(body: CloneStepRequest):
    if body.access_password.strip() != ACCESS_PASSWORD:
        return JSONResponse(status_code=403, content={"ok": False})

    fixed_password = body.fixed_password.strip()
    if not isinstance(body.record, dict) or len(fixed_password) < 6:
        return JSONResponse(status_code=400, content={"ok": False})

    res = create_and_verify_single_clone(
        body.record,
        body.cars or [],
        body.source_uid,
        fixed_password,
    )
    return JSONResponse(status_code=200, content=res)
