from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
import os
import html

from .routes import search, auth, chat, dashboard, account, pwa, verification, parking, calls
from .database import initialize_database, get_db
from sqlalchemy import text
from sqlalchemy.orm import Session
from .request_security import RequestSecurityMiddleware

app = FastAPI(
    title="Connectra - Vehicle Contact Directory",
    description="Connect with vehicle owners instantly via plate lookup",
    version="1.0.0"
)
app.add_middleware(RequestSecurityMiddleware)

# Create database tables automatically on startup
@app.on_event("startup")
def on_startup():
    try:
        initialize_database()
    except Exception as e:
        print("Startup DB check:", e)

# Health check route for instant diagnostic
@app.get("/health")
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "unavailable", "app": "Connectra"})
    return {"status": "ok", "app": "Connectra", "message": "Service is healthy"}

# Exception handler for login redirects
@app.exception_handler(HTTPException)
async def custom_http_exception_handler(request: Request, exc: HTTPException):
    if exc.status_code == 303 and "Location" in (exc.headers or {}):
        return RedirectResponse(url=exc.headers["Location"], status_code=303)
    if exc.status_code == 401:
        return RedirectResponse(url="/login?error=Please+sign+in+first.", status_code=303)
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers)

# Catch-all exception handler to display actionable tracebacks
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    import traceback
    import sys
    tb = traceback.format_exc()
    print("GLOBAL UNHANDLED EXCEPTION:\n", tb, file=sys.stderr)
    if os.getenv("CONNECTRA_DEBUG") != "1" or os.getenv("VERCEL") == "1":
        return JSONResponse(status_code=500, content={"detail": "Internal server error."})
    from fastapi.responses import HTMLResponse
    return HTMLResponse(
        status_code=500,
        content=f"<html><body style='font-family:monospace;padding:24px;background:#0f172a;color:#f8fafc;'>"
                f"<h2 style='color:#f87171'>🚨 500 Internal Server Error</h2>"
                f"<p style='color:#fbbf24'><b>Error:</b> {html.escape(str(exc))}</p>"
                f"<pre style='background:#1e293b;padding:16px;border-radius:12px;overflow:auto;color:#4ade80'>{html.escape(tb)}</pre>"
                f"</body></html>"
    )

# Include Routers
app.include_router(search.router)
app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(chat.router)
app.include_router(account.router)
app.include_router(pwa.router)
app.include_router(verification.router)
app.include_router(parking.router)
app.include_router(calls.router)
app.mount('/static', StaticFiles(directory=Path(__file__).resolve().parent / 'static'), name='static')

if __name__ == "__main__":
    import uvicorn
    initialize_database()
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
