FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OUTPUT_DIR=/app/output \
    PROFILE_DIR=/app/browser_profile

RUN apt-get update && apt-get install -y --no-install-recommends \
    libatomic1 xauth xvfb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements.txt \
    && playwright install chromium --with-deps

COPY report_builder.py workbook_routes.py ./
COPY address_advice.py rail_catalog.py rail_catalog.json route_service.py station_finder.py app.py portal.py ./
COPY assets/ ./assets/

RUN mkdir -p /app/output /app/browser_profile

EXPOSE 8000

CMD ["xvfb-run", "--auto-servernum", "--server-args=-screen 0 1440x900x24", "uvicorn", "portal:portal_app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "15"]
