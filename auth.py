"""Optionale HTTP-Basic-Auth mit bcrypt-Hash. Ohne Zugangsdaten lässt die Middleware alles durch."""

import base64
import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass

import bcrypt
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

PREFIX = "MINIOACCESS"
REALM = "minioaccess"
# Ohne Anmeldung erreichbar: nur was Docker-Healthcheck und Kubernetes-Probes aufrufen
OPEN_PATHS = frozenset({"/healthz", "/readyz"})
# Erfolgreiche Header als SHA-256 merken, sonst kostet jede Datei der Seite eine bcrypt-Prüfung
MAX_CACHED = 256


@dataclass(frozen=True)
class Credentials:
    user: bytes
    password_hash: bytes


def credentials_from_env(environ: Mapping[str, str]) -> Credentials | None:
    """None schaltet die Anmeldung ab. Eine halbe oder kaputte Konfiguration bricht den Start ab."""
    user = environ.get(f"{PREFIX}_AUTH_USER", "").strip()
    password_hash = environ.get(f"{PREFIX}_AUTH_HASH", "").strip()
    if not user and not password_hash:
        return None
    if not user or not password_hash:
        raise SystemExit(f"{PREFIX}_AUTH_USER und {PREFIX}_AUTH_HASH müssen beide gesetzt oder beide leer sein")
    if ":" in user:
        raise SystemExit(f"{PREFIX}_AUTH_USER darf keinen Doppelpunkt enthalten")
    if not password_hash.startswith(("$2a$", "$2b$", "$2y$")) or len(password_hash) != 60:
        # Häufigste Ursache: Compose hat die $ ersetzt, weil format: raw fehlt
        raise SystemExit(
            f"{PREFIX}_AUTH_HASH ist kein bcrypt-Hash ($2a$, $2b$ oder $2y$, 60 Zeichen), siehe generatesec.sh"
        )
    return Credentials(user.encode(), password_hash.encode())


def check_header(header: str, creds: Credentials) -> bool:
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        user, sep, password = base64.b64decode(encoded.strip(), validate=True).partition(b":")
    except ValueError:  # binascii.Error oder Zeichen außerhalb von ASCII
        return False
    if not sep:
        return False
    user_ok = hmac.compare_digest(user, creds.user)
    # bcrypt auch bei falschem Benutzer, damit die Antwortzeit den Namen nicht verrät
    try:
        password_ok = bcrypt.checkpw(password, creds.password_hash)
    except ValueError:  # bcrypt 5: Passwort über 72 Bytes
        return False
    return user_ok and password_ok


class BasicAuthMiddleware:
    """Reine ASGI-Middleware für HTTP und WebSocket, puffert keine Streams (SSE, Downloads)."""

    def __init__(self, app: ASGIApp, credentials: Credentials) -> None:
        self.app = app
        self.credentials = credentials
        self.accepted: set[bytes] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or scope["path"] in OPEN_PATHS:
            await self.app(scope, receive, send)
            return
        if await self.authorized(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b"Anmeldung erforderlich"
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"www-authenticate", f'Basic realm="{REALM}", charset="UTF-8"'.encode()),
                    (b"content-type", b"text/plain; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def authorized(self, scope: Scope) -> bool:
        header = Headers(scope=scope).get("authorization", "")
        if not header:
            return False
        digest = hashlib.sha256(header.encode()).digest()
        if digest in self.accepted:
            return True
        # bcrypt blockiert rund 250 ms, im Event-Loop hielte das alle anderen Requests auf
        if not await run_in_threadpool(check_header, header, self.credentials):
            return False
        if len(self.accepted) >= MAX_CACHED:
            self.accepted.clear()
        self.accepted.add(digest)
        return True
