FROM node:22-slim AS frontend-build

WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
# node:22-slim's bundled npm is older than the one the lockfile was generated with; a version
# mismatch here makes `npm ci` reject an otherwise-valid lockfile as "out of sync".
RUN npm install -g npm@11 && npm ci
COPY frontend/ ./
RUN npm run build -- --configuration production


FROM python:3.12-slim

WORKDIR /srv

# Baked in at build time (see .github/workflows/ci.yml, which passes the git tag/branch via
# docker/metadata-action's `version` output) - "dev" for a plain local `docker build .` with no
# build-arg given. Read by app/config.py, surfaced via GET /api/version for the frontend's
# version display + update-check (see app/version_check.py).
ARG HIVEDASH_VERSION=dev
ENV HIVEDASH_VERSION=${HIVEDASH_VERSION}

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY alembic.ini ./
COPY migrations ./migrations
COPY CHANGELOG.md ./
COPY --from=frontend-build /src/dist/frontend/browser ./app/static

EXPOSE 8000

# The DB lives on a mounted volume (see docker-compose.yml) - migrations run on every start so a
# schema change never needs a manual step, and are a no-op when already up to date.
#
# --proxy-headers + FORWARDED_ALLOW_IPS: the container is normally reached through a reverse proxy
# (e.g. Nginx Proxy Manager itself). Trusting its X-Forwarded-Proto is how the app learns the
# visitor actually came in over HTTPS - which decides whether login cookies get the Secure flag
# (COOKIE_SECURE=auto, see app/config.py). uvicorn reads FORWARDED_ALLOW_IPS from the environment
# itself; "*" is the default here because the proxy's address inside a Docker network is not
# known in advance - narrow it down in .env (see .env.example).
ENV FORWARDED_ALLOW_IPS="*"
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)" || exit 1

CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers"]
