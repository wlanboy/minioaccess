import logging
import os
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import auth
import mc_commands
from mc_commands import (
    POLICY_TYPES,
    McError,
    bucket_policy_name,
    bucket_usage,
    change_password,
    create_bucket,
    create_user,
    delete_bucket,
    delete_policy,
    delete_user,
    detach_policy,
    disable_user,
    enable_user,
    get_bucket_policies,
    get_policy,
    is_builtin_policy,
    is_valid_access_key,
    is_valid_bucket,
    is_valid_policy_name,
    is_valid_secret,
    list_buckets,
    list_policies,
    list_policy_details,
    list_users,
    policy_users,
    remove_bucket_policies,
    set_bucket_access,
)

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
logger = logging.getLogger(__name__)

# Optionale Basic Auth aus .secenv (generatesec.sh) oder der Umgebung. Beim Import gelesen,
# damit eine halbe oder kaputte Konfiguration den Start abbricht. Werte aus der Umgebung
# haben Vorrang vor .secenv.
load_dotenv(".secenv")
AUTH_CREDENTIALS = auth.credentials_from_env(os.environ)

MIN_SECRET_LENGTH = 12


def static_max_age(env: Mapping[str, str]) -> int:
    """Browser-Cache für statische Dateien in Sekunden, 0 = überall no-cache. Ungültige Werte brechen den Start ab."""
    raw = env.get("STATIC_MAX_AGE", "").strip() or "300"
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        raise SystemExit(f"STATIC_MAX_AGE muss eine Sekundenzahl >= 0 sein, ist {raw!r}")
    return value


STATIC_MAX_AGE = static_max_age(os.environ)


class CachedStaticFiles(StaticFiles):
    """index.html prüft der Browser per ETag, alles andere gilt max_age Sekunden.

    public ist nötig, weil der Browser Antworten auf Anfragen mit Authorization-Header sonst nicht speichert.
    max_age=0 schaltet das Caching ab, dann gilt überall no-cache.
    """

    def __init__(self, *args, max_age: int = 300, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.max_age = max_age

    def file_response(self, full_path, *args, **kwargs) -> Response:
        response = super().file_response(full_path, *args, **kwargs)
        if self.max_age > 0 and Path(str(full_path)).name != "index.html":
            response.headers["Cache-Control"] = f"max-age={self.max_age}, public"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


@asynccontextmanager
async def lifespan(_app: FastAPI):
    mc_commands.configure(mc_commands.load_settings())
    mc_commands.check_connection()
    yield


app = FastAPI(lifespan=lifespan)


@app.exception_handler(McError)
async def mc_error_handler(_request: Request, exc: McError):
    """Fehler aus mc (Exit-Code ≠ 0, Timeout, mc fehlt) als Fehlermeldung an das Frontend."""
    return JSONResponse({"detail": f"Fehler: {exc.message}"}, status_code=exc.status)


# ---------------------------------------------------------------------------
# CSRF-Schutz
# ---------------------------------------------------------------------------
# Schreibende API-Aufrufe brauchen den Header X-Requested-With. Einen eigenen
# Header kann eine fremde Seite nur nach einem CORS-Preflight setzen, und den
# beantwortet die App nicht (keine CORS-Middleware). Formular-POSTs und
# no-cors-fetch() von fremden Seiten scheitern damit. Sec-Fetch-Site und Origin
# werden zusätzlich geprüft, falls der Browser sie mitschickt.
#
# Origin muss zu Host oder X-Forwarded-Host passen. Ein Reverse Proxy, der den
# Host umschreibt, trägt den ursprünglichen Host meist in X-Forwarded-Host ein.
# Den Header kann eine fremde Seite ebenfalls nicht ohne Preflight setzen.

CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "minioaccess"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _allowed_hosts(request: Request) -> set[str]:
    hosts = {request.headers.get("host", "")}
    # Bei mehreren Proxys steht der ursprüngliche Host vorne
    forwarded = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if forwarded:
        hosts.add(forwarded)
    return hosts - {""}


def _csrf_violation(request: Request) -> str | None:
    if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        return "CSRF-Header fehlt."
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return f"Cross-Site-Anfrage abgelehnt ({fetch_site})."
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc not in _allowed_hosts(request):
        return "Origin passt nicht zum Host."
    return None


@app.middleware("http")
async def csrf_protect(request: Request, call_next):
    if request.method not in SAFE_METHODS and request.url.path.startswith("/api/"):
        violation = _csrf_violation(request)
        if violation:
            return JSONResponse({"detail": f"Fehler: {violation}"}, status_code=403)
    return await call_next(request)


# Basic Auth liegt außerhalb des CSRF-Schutzes (ohne Anmeldung gibt es 401 statt 403)
# und innerhalb der Security-Header, damit auch die 401 CSP und nosniff trägt.
# Starlette führt die zuletzt hinzugefügte Middleware zuerst aus.
if AUTH_CREDENTIALS:
    app.add_middleware(auth.BasicAuthMiddleware, credentials=AUTH_CREDENTIALS)
    logger.info("Basic Auth an (Benutzer %s)", AUTH_CREDENTIALS.user.decode())
else:
    logger.info("Basic Auth aus")


# ---------------------------------------------------------------------------
# Security-Header
# ---------------------------------------------------------------------------
# Gilt für alle Antworten (Frontend und API). frame-ancestors 'none' verhindert
# das Einbetten in fremde Frames (Clickjacking auf die Löschen-Buttons).
# img-src erlaubt data: für das Favicon in static/index.html. Inline-Scripts
# und -Styles gibt es nicht. Die Middleware steht nach csrf_protect und liegt
# damit außen, so bekommen auch dessen 403-Antworten die Header.

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    # Frontend-Dateien ohne Cache-Busting: index.html und alles andere bei
    # STATIC_MAX_AGE=0 setzt CachedStaticFiles auf no-cache (ETag, 304 wenn
    # unverändert), die übrigen statischen Dateien auf max-age. setdefault lässt
    # diesen Header stehen und greift nur für Antworten ohne eigenen, etwa 404.
    if not request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


# GZip zuletzt hinzufügen, damit es ganz außen liegt und auch die Antworten der
# Middlewares davor (Header, 401, 403) komprimiert.
app.add_middleware(GZipMiddleware, minimum_size=1000)


# ---------------------------------------------------------------------------
# Request-Modelle
# ---------------------------------------------------------------------------

class UserCreate(BaseModel):
    access_key: str
    secret_key: str


class PasswordChange(BaseModel):
    secret_key: str


class BucketCreate(BaseModel):
    name: str


class PolicyAttach(BaseModel):
    user: str
    policy_type: str


# ---------------------------------------------------------------------------
# Hilfsfunktionen
# ---------------------------------------------------------------------------

def _fail(message: str):
    raise HTTPException(status_code=400, detail=message)


def _ok(message: str) -> dict:
    return {"message": message}


def _require_name(value: str, label: str) -> str:
    value = value.strip()
    if not value:
        _fail(f"Fehler: {label} darf nicht leer sein.")
    return value


def _require_bucket(value: str) -> str:
    value = _require_name(value, "Bucket-Name")
    if not is_valid_bucket(value):
        _fail(f"Fehler: Ungültiger Bucket-Name '{value}'.")
    return value


def _find_bucket(value: str) -> dict:
    """Eintrag aus list_buckets() (name, created), sonst 404."""
    value = _require_bucket(value)
    for bucket in list_buckets():
        if bucket["name"] == value:
            return bucket
    raise HTTPException(status_code=404, detail=f"Fehler: Bucket '{value}' existiert nicht.")


def _require_existing_bucket(value: str) -> str:
    return _find_bucket(value)["name"]


def _require_user(value: str) -> str:
    value = _require_name(value, "Benutzername")
    if not is_valid_access_key(value):
        _fail(
            f"Fehler: Ungültiger Benutzername '{value}' (3–128 Zeichen aus A–Z, a–z, 0–9 und ._@=+,-, "
            "nicht mit '-' beginnend)."
        )
    return value


def _require_policy(value: str) -> str:
    value = _require_name(value, "Policy-Name")
    if not is_valid_policy_name(value):
        _fail(f"Fehler: Ungültiger Policy-Name '{value}'.")
    return value


def _require_secret(secret: str, label: str):
    if len(secret) < MIN_SECRET_LENGTH:
        _fail(f"Fehler: {label} muss mindestens {MIN_SECRET_LENGTH} Zeichen lang sein.")
    if not is_valid_secret(secret):
        _fail(f"Fehler: {label} darf keinen Zeilenumbruch enthalten.")


# Die Endpunkte sind bewusst synchron (def statt async def): mc läuft per
# subprocess und blockiert, FastAPI führt sie deshalb im Threadpool aus.

# ---------------------------------------------------------------------------
# Probes (Kubernetes, Docker HEALTHCHECK)
# ---------------------------------------------------------------------------

@app.get("/healthz")
def healthz():
    """Liveness: Der Prozess antwortet. Ruft mc nicht auf."""
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    """Readiness: MinIO ist mit den Admin-Credentials erreichbar (`mc admin info`)."""
    try:
        mc_commands.ping()
    except McError as e:
        return JSONResponse({"status": "unavailable", "detail": e.message}, status_code=503)
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

@app.get("/api/users")
def users_list():
    return list_users()


@app.post("/api/users")
def users_create(body: UserCreate):
    name = _require_user(body.access_key)
    _require_secret(body.secret_key, "Das Secret")
    create_user(name, body.secret_key)
    return _ok(f"Benutzer '{name}' erstellt.")


@app.delete("/api/users/{name}")
def users_delete(name: str):
    name = _require_user(name)
    delete_user(name)
    return _ok(f"Benutzer '{name}' gelöscht.")


@app.put("/api/users/{name}/password")
def users_password(name: str, body: PasswordChange):
    name = _require_user(name)
    _require_secret(body.secret_key, "Das neue Passwort")
    change_password(name, body.secret_key)
    return _ok(f"Passwort für Benutzer '{name}' geändert.")


@app.post("/api/users/{name}/enable")
def users_enable(name: str):
    name = _require_user(name)
    enable_user(name)
    return _ok(f"Benutzer '{name}' aktiviert.")


@app.post("/api/users/{name}/disable")
def users_disable(name: str):
    name = _require_user(name)
    disable_user(name)
    return _ok(f"Benutzer '{name}' deaktiviert.")


# ---------------------------------------------------------------------------
# Buckets
# ---------------------------------------------------------------------------

@app.get("/api/buckets")
def buckets_list():
    return list_buckets()


@app.get("/api/buckets/{name}")
def buckets_detail(name: str):
    """Ein Bucket mit Größe (Bytes) und Objektanzahl. Teuer (`mc du`), nur für die Detailseite."""
    bucket = _find_bucket(name)
    return {**bucket, **bucket_usage(bucket["name"])}


@app.post("/api/buckets")
def buckets_create(body: BucketCreate):
    name = _require_bucket(body.name)
    create_bucket(name)
    return _ok(f"Bucket '{name}' erstellt.")


@app.delete("/api/buckets/{name}")
def buckets_delete(name: str, force: bool = False):
    """Löscht nur leere Buckets, außer mit ?force=true (dann samt Inhalt)."""
    name = _require_bucket(name)
    suffix = " inklusive aller Objekte" if force else ""
    # Erst den Bucket: Scheitert rb (z. B. nicht leer), bleiben die Berechtigungen unverändert.
    delete_bucket(name, force)
    cleanup = remove_bucket_policies(name)
    message = f"Bucket '{name}'{suffix} gelöscht."
    if cleanup.detached:
        message += f" {cleanup.detached} Berechtigung(en) entfernt."
    if cleanup.errors:
        return {
            "message": f"{message} Nicht alles aufgeräumt: {'; '.join(cleanup.errors)}",
            "warning": True,
        }
    return _ok(message)


@app.get("/api/buckets/{name}/policies")
def bucket_policies(name: str):
    return get_bucket_policies(_require_existing_bucket(name))


@app.post("/api/buckets/{name}/policies")
def bucket_policy_attach(name: str, body: PolicyAttach):
    name = _require_existing_bucket(name)
    user = _require_user(body.user)
    if body.policy_type not in POLICY_TYPES:
        _fail(f"Fehler: Unbekannter Policy-Typ '{body.policy_type}'.")
    change = set_bucket_access(name, user, body.policy_type)
    if change.already_attached and not change.detached and not change.errors:
        return _ok(f"Benutzer '{user}' hat die Policy '{change.policy}' auf Bucket '{name}' bereits.")
    if change.detached:
        message = (f"Zugriff von Benutzer '{user}' auf Bucket '{name}' auf '{change.policy}' geändert, "
                   f"entfernt: {', '.join(change.detached)}.")
    else:
        message = f"Policy '{change.policy}' für Benutzer '{user}' auf Bucket '{name}' gesetzt."
    if change.errors:
        return {
            "message": f"{message} Alte Zuordnungen nicht vollständig entfernt: {'; '.join(change.errors)}",
            "warning": True,
        }
    return _ok(message)


@app.delete("/api/buckets/{name}/policies/{policy}/users/{user}")
def bucket_policy_detach(name: str, policy: str, user: str):
    """Löst nur die eigenen Policies dieses Buckets (<bucket>-<typ>), keine fremden wie consoleAdmin."""
    name = _require_bucket(name)
    policy = _require_policy(policy)
    user = _require_user(user)
    if policy not in {bucket_policy_name(name, t) for t in POLICY_TYPES}:
        _fail(f"Fehler: Policy '{policy}' gehört nicht zu Bucket '{name}'.")
    detach_policy(policy, user)
    return _ok(f"Policy '{policy}' von Benutzer '{user}' entfernt.")


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------

@app.get("/api/policies")
def policies_list():
    return list_policy_details()


@app.get("/api/policies/{name}")
def policies_detail(name: str):
    name = _require_policy(name)
    if name not in list_policies():
        raise HTTPException(status_code=404, detail=f"Fehler: Policy '{name}' existiert nicht.")
    return get_policy(name)


@app.delete("/api/policies/{name}")
def policies_delete(name: str, detach: bool = False):
    """Lehnt zugeordnete Policies mit 409 ab, außer mit ?detach=true (dann erst lösen, dann löschen).

    System-Policies von MinIO (consoleAdmin, readwrite …) lehnt die API immer ab.
    """
    name = _require_policy(name)
    if is_builtin_policy(name):
        _fail(f"Fehler: Policy '{name}' ist eine System-Policy von MinIO und kann nicht gelöscht werden.")
    users = policy_users().get(name, [])
    if users and not detach:
        raise HTTPException(
            status_code=409,
            detail=f"Fehler: Policy '{name}' ist noch zugeordnet: {', '.join(users)}.",
        )
    for user in users:
        detach_policy(name, user)
    delete_policy(name)
    if users:
        return _ok(f"Policy '{name}' von {len(users)} Benutzer(n) gelöst und gelöscht.")
    return _ok(f"Policy '{name}' gelöscht.")


# Statisches Frontend zuletzt einhängen, damit /api/* Vorrang hat.
app.mount(
    "/",
    CachedStaticFiles(directory="static", html=True, max_age=STATIC_MAX_AGE),
    name="static",
)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=9002)
