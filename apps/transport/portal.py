from contextlib import asynccontextmanager
import os
import signal

from fastapi import FastAPI, Response

from app import app, lifespan, service


@asynccontextmanager
async def supervise_browser(application):
    async with lifespan(application):
        browser = service._browser
        if browser is None or not browser.is_connected():
            raise RuntimeError("Chromium did not start")

        def restart_worker(*_):
            os.kill(os.getpid(), signal.SIGTERM)

        browser.on("disconnected", restart_worker)
        try:
            yield
        finally:
            browser.remove_listener("disconnected", restart_worker)


portal_app = FastAPI(lifespan=supervise_browser)


@portal_app.get("/transport/health")
async def health():
    browser = service._browser
    if browser is not None and browser.is_connected():
        return {"status": "ok"}
    return Response(status_code=503)


portal_app.mount("/transport", app)
