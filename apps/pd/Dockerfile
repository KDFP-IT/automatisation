FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TMPDIR=/pd-work/tmp HOME=/tmp
WORKDIR /pd

RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 portal \
    && useradd --uid 10001 --gid portal --no-create-home portal \
    && install -d -m 0700 -o 10001 -g 10001 /pd-work/tmp
COPY apps/pd/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY apps/pd/scripts/ ./scripts/
COPY apps/pd/assets/ ./assets/

WORKDIR /pd/scripts
USER 10001:10001
EXPOSE 8080
CMD ["waitress-serve", "--listen=0.0.0.0:8080", "--max-request-body-size=1074790400", "--channel-timeout=1230", "pd_server:app"]
