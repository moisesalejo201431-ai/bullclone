from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from api._cpm_engine import verify_and_analyze_source

ACCESS_PASSWORD = "themoy2014"

app = FastAPI()


class VerifyRequest(BaseModel):
    access_password: str = ""
    email: str = ""
    password: str = ""


@app.post("/api/verify")
@app.post("/")
async def verify_endpoint(body: VerifyRequest):
    if body.access_password.strip() != ACCESS_PASSWORD:
        return JSONResponse(
            status_code=403,
            content={"ok": False, "message": "Contraseña de acceso incorrecta"},
        )

    email = body.email.strip()
    password = body.password
    if not email or not password:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "message": "Ingresa correo y contraseña"},
        )

    res = verify_and_analyze_source(email, password)
    return JSONResponse(
        status_code=200 if res.get("ok") else 400,
        content=res,
    )
