# minioaccess

minioaccess is a simple web manager for the MinIO Community Edition. It manages users, buckets, ACLs and policies through the MinIO admin API and uses the `mc` client for this. A FastAPI backend serves a static HTML and JavaScript frontend and a JSON API.

* uses the mc client for access to the admin api, from the maintained fork [pgsty/mc](https://github.com/pgsty/mc)
* provides management of
  * users
  * buckets
  * ACLs
  * policies
* frontend: static HTML + vanilla JS (no framework, no build step), served by FastAPI from `static/`
* JSON API under `/api/*`; write requests require the header `X-Requested-With: minioaccess` (CSRF protection)
* optional login with HTTP Basic Auth, see [Login (optional)](#login-optional)

## Screenshots
![Users](screenshots/users.png)
![Buckets](screenshots/buckets.png)
![ACLs](screenshots/acls.png)
![Policies](screenshots/policies.png)

## get uv - makes python life easier
```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

## run
```
uv sync
uv run uvicorn main:app --host 0.0.0.0 --port 9002
```

### from scratch
- uv lock --upgrade
- uv sync
- uv run ruff check .
- uv run pyright .
- uv run pytest
- uv pip compile pyproject.toml -o requirements.txt
- uv run uvicorn main:app --reload

### get local mc client
```
./getclient.sh
```
Downloads `mc` for the current OS and architecture (linux/darwin, amd64/arm64) to `./mc` and verifies its SHA-256 checksum.
Version and checksums come from `mc-version.env`. To load another version, set both the release tag and the
version in the archive name, e.g. `MC_VERSION=RELEASE.2026-11-09T00-00-00Z MC_ARCHIVE_VERSION=20261109000000.0.0 ./getclient.sh`;
the checksum is then taken from the release's `mcli_<version>_checksums.txt`.

The original MinIO client [minio/mc](https://github.com/minio/mc) is archived and gets no more updates. `mc` therefore
comes from [pgsty/mc](https://github.com/pgsty/mc/releases), a maintained fork by the team that also builds the
`pgsty/minio` server image used in `compose.yaml`. Its releases are `tar.gz` archives with a binary named `mcli`,
which `getclient.sh` and the Dockerfile install as `mc`.

## Docker build
```
docker build --build-arg REVISION=$(git rev-parse HEAD) -t minioweb .
# multi-arch
docker buildx build --platform linux/amd64,linux/arm64 -t minioweb .
```
The `mc` version and the Linux checksums live in `mc-version.env`, which both the Dockerfile and `getclient.sh` read.
To change the version, update all four values there: the release tag, the version in the archive name and the
checksums of the two Linux archives from `mcli_<version>_checksums.txt` of the release.
The file is committed and must only hold versions and checksums. Credentials go in `.env`, which stays out of git
and out of the image.
The image runs as non-root user `appuser` (UID 1000); app files and `mc` stay owned by root. The license and notice
of `mc` (AGPL-3.0) are in `/app/licenses/mc/`. `mc` keeps its config
under `/tmp/.mc`, so the container also runs with a read-only root filesystem (`--read-only --tmpfs /tmp`).

## Login (optional)
Without a login, anyone who reaches port 9002 has full MinIO admin rights. Either enable Basic Auth or run the
service only behind an authenticating proxy (oauth2-proxy, Authelia).

```
./generatesec.sh admin   # asks for the password twice, writes .secenv
docker compose up -d
```

| Variable | Content |
|---|---|
| `MINIOACCESS_AUTH_USER` | user name, no colon |
| `MINIOACCESS_AUTH_HASH` | bcrypt hash of the password (`$2a$`, `$2b$` or `$2y$`) |

If both are empty or `.secenv` is missing, there is no login. If only one is set or the hash is not bcrypt, the app refuses to start.
Compose reads `.secenv` with `format: raw`, so the `$` in the hash stay intact. A local start
(`uv run uvicorn main:app`) also reads `.secenv`; values from the environment take precedence. `/healthz` and
`/readyz` stay open for Docker and Kubernetes probes, everything else asks for the password. To switch the login
off, delete `.secenv` and restart. Basic Auth sends the password only Base64-encoded, so outside localhost put
TLS in front.

## Static files
`index.html` is sent with `no-cache` and an ETag. All other static files get `Cache-Control: max-age=300, public`
(`STATIC_MAX_AGE`, `0` = `no-cache` everywhere), so the browser does not ask for every file again, even with Basic
Auth. API responses carry no such header. Without a hash in the file name, a new version applies only after the
time has passed or with Ctrl+F5.

## Reverse proxy
Write requests check that the `Origin` header of the browser matches the `Host` header or the first value of
`X-Forwarded-Host`. A proxy that rewrites `Host` must either pass the original host on
(nginx: `proxy_set_header Host $host;`) or set `X-Forwarded-Host`. Otherwise every change fails with `403`.

## Health endpoints
| Endpoint | Checks | Use |
|---|---|---|
| `GET /healthz` | process answers, no `mc` call | liveness probe, Docker `HEALTHCHECK` |
| `GET /readyz` | `mc admin info` succeeds (MinIO reachable, admin credentials valid), else `503` | readiness probe |

If MinIO is not reachable at startup, the app logs a warning and starts anyway; `/readyz` returns `503` until
MinIO answers. With `STRICT_STARTUP=true` the app refuses to start instead. A missing `mc` binary or missing
`MINIO_*` variables always stop the start.

```yaml
livenessProbe:
  httpGet: { path: /healthz, port: 9002 }
readinessProbe:
  httpGet: { path: /readyz, port: 9002 }
  periodSeconds: 30
  timeoutSeconds: 20   # > MC_TIMEOUT
```

## set env vars
```
export MINIO_ACCESS_KEY=xxxxxx
export MINIO_SECRET_KEY=xxxxxx
export MINIO_ENDPOINT=https://gmk.lan:9000
export MINIO_ALIAS=gmk
# optional
export MC_BINARY=/usr/local/bin/mc   # default: mc from PATH, else ./mc (Docker image: /app/mc)
export MC_TIMEOUT=15                 # seconds per mc call, default 15
export STRICT_STARTUP=false          # true: exit at startup if MinIO is unreachable, default false
export STATIC_MAX_AGE=300            # browser cache for JS, CSS and favicon in seconds, 0 = no-cache everywhere, default 300
```

## Docker run
```
docker run --rm -p 9002:9002 \
  -e MINIO_ACCESS_KEY=$MINIO_ACCESS_KEY \
  -e MINIO_SECRET_KEY=$MINIO_SECRET_KEY \
  -e MINIO_ENDPOINT=$MINIO_ENDPOINT \
  -e MINIO_ALIAS=$MINIO_ALIAS \
  minioweb
```

## Docker run daemon
```
docker run --name minioweb -d -p 9002:9002 \
  -e MINIO_ACCESS_KEY=$MINIO_ACCESS_KEY \
  -e MINIO_SECRET_KEY=$MINIO_SECRET_KEY \
  -e MINIO_ENDPOINT=$MINIO_ENDPOINT \
  -e MINIO_ALIAS=$MINIO_ALIAS \
  --restart unless-stopped wlanboy/minioweb
```
## Docker Compose
`compose.yaml` builds the image from the Dockerfile and starts it next to a local MinIO. The image is
`pgsty/minio`, a community build of the upstream MinIO server. The official images are no longer freely
available. `MINIO_ACCESS_KEY` and `MINIO_SECRET_KEY` from `.env` become the MinIO root credentials, and
the app always talks to `http://minio:9000`. Exported shell variables take precedence over `.env`.
```
cp .env.example .env   # enter your values
docker compose up -d --build
```
MinIO listens on `127.0.0.1:9000` (`MINIO_PORT`) and keeps its data in the `minio-data` volume.
`MINIO_VERSION` selects the image tag (default `RELEASE.2026-08-04T00-00-00Z`), `MINIOACCESS_PORT`
the app port (default 9002).
