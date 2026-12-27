import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

from dotenv import load_dotenv

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    """Konfiguration aus der Umgebung. Wird im lifespan geladen, nicht beim Import."""

    alias: str
    endpoint: str
    access_key: str
    secret_key: str
    mc_binary: str = "./mc"
    mc_timeout: float = 15.0
    strict_startup: bool = False

    def __post_init__(self):
        parts = urlsplit(self.endpoint)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise RuntimeError(f"MINIO_ENDPOINT muss mit http:// oder https:// beginnen: {self.endpoint!r}")


def _require_env(name: str) -> str:
    value = os.getenv(name)
    if value is None:
        raise RuntimeError(f"Required environment variable '{name}' is not set")
    return value


def load_settings() -> Settings:
    """Liest .env und Umgebung. MC_BINARY fehlt → mc aus dem PATH, sonst ./mc (lokale Entwicklung)."""
    load_dotenv()
    return Settings(
        alias=_require_env("MINIO_ALIAS"),
        endpoint=_require_env("MINIO_ENDPOINT"),
        access_key=_require_env("MINIO_ACCESS_KEY"),
        secret_key=_require_env("MINIO_SECRET_KEY"),
        mc_binary=os.getenv("MC_BINARY") or shutil.which("mc") or "./mc",
        mc_timeout=float(os.getenv("MC_TIMEOUT", "15")),
        strict_startup=os.getenv("STRICT_STARTUP", "").strip().lower() in ("1", "true", "yes", "on"),
    )


_settings: Settings | None = None


def configure(settings: Settings | None) -> None:
    global _settings
    _settings = settings


def settings() -> Settings:
    if _settings is None:
        raise RuntimeError("mc_commands ist nicht konfiguriert (configure(load_settings()) fehlt)")
    return _settings


# ---------------------------------------------------------------------------
# Eingabeprüfung
# ---------------------------------------------------------------------------
# Alle Werte außer Secrets landen als Argumente im mc-Aufruf. Was mit "-" beginnt,
# liest mc als Flag (z. B. "--insecure"), deshalb ist "-" am Anfang dort nicht
# erlaubt. Secrets gehen per stdin an mc und dürfen keinen Zeilenumbruch enthalten.

POLICY_TYPES = ("readonly", "readwrite", "writeonly")
# S3-Regeln: 3–63 Zeichen, Kleinbuchstaben/Ziffern/Punkt/Bindestrich.
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_ACCESS_KEY_RE = re.compile(r"^(?!-)[A-Za-z0-9._@=+,-]{3,128}$")
_POLICY_NAME_RE = re.compile(r"^(?!-)[A-Za-z0-9._@=+,-]{1,128}$")


def is_valid_bucket(name: str) -> bool:
    if not _BUCKET_RE.fullmatch(name) or ".." in name:
        return False
    try:
        ipaddress.IPv4Address(name)
        return False
    except ValueError:
        return True


def is_valid_access_key(name: str) -> bool:
    return bool(_ACCESS_KEY_RE.fullmatch(name))


def is_valid_policy_name(name: str) -> bool:
    return bool(_POLICY_NAME_RE.fullmatch(name))


def is_valid_secret(secret: str) -> bool:
    """Das Secret geht per stdin an mc, das nur bis zum ersten Zeilenende liest."""
    return "\n" not in secret and "\r" not in secret


def _check(valid: bool, label: str, value: str):
    """Letzte Sicherung vor dem mc-Aufruf; die API prüft vorher selbst und meldet 400."""
    if not valid:
        raise ValueError(f"Ungültiger Wert für {label}: {value!r}")


# ---------------------------------------------------------------------------
# mc-Aufruf
# ---------------------------------------------------------------------------
# Kein "mc alias set": Das Secret stünde sonst in /proc/<pid>/cmdline und in
# ~/.mc/config.json. mc liest den Alias stattdessen aus MC_HOST_<alias>, das
# nur in der Umgebung des Subprozesses steht.

def _mc_host_url(cfg: Settings) -> str:
    parts = urlsplit(cfg.endpoint)
    user = quote(cfg.access_key, safe="")
    password = quote(cfg.secret_key, safe="")
    return f"{parts.scheme}://{user}:{password}@{parts.netloc}"


def _mc_env(cfg: Settings) -> dict[str, str]:
    return {**os.environ, f"MC_HOST_{cfg.alias}": _mc_host_url(cfg)}


def _alias() -> str:
    return settings().alias


def _target(name: str) -> str:
    return f"{_alias()}/{name}"


def _describe(args: list[str], alias: str) -> str:
    """Name der mc-Aktion ohne Argumente (z. B. "admin user add") fürs Log."""
    words = []
    for word in args:
        if word.startswith("-"):
            continue
        if word == alias or word.startswith(f"{alias}/"):
            break
        words.append(word)
    return " ".join(words)


class McError(Exception):
    """mc ist fehlgeschlagen. `status` ist der HTTP-Status, den die API daraus macht."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _error_message(result: subprocess.CompletedProcess) -> str:
    output = result.stdout.strip() or result.stderr.strip()
    try:
        data = json.loads(output.split("\n")[0])
        return (data.get("error") or {}).get("message") or output
    except (json.JSONDecodeError, AttributeError):
        return output or f"exit {result.returncode}"


def run_mc_command(args: list[str], stdin: str | None = None) -> str:
    """Führt `mc --json <args>` aus und gibt stdout zurück.

    Secrets gehören nicht in args (sichtbar in /proc/<pid>/cmdline), sondern in stdin.

    Wirft McError bei Exit-Code ≠ 0, Timeout oder OSError. Geloggt werden nur
    Aktion, Exit-Code und Dauer, nie Argumente oder Ausgabe (Secrets).
    """
    cfg = settings()
    action = _describe(args, cfg.alias)
    start = time.monotonic()
    try:
        result = subprocess.run(
            [cfg.mc_binary, "--json", *args],
            input=stdin, capture_output=True, text=True, check=False, env=_mc_env(cfg),
            timeout=cfg.mc_timeout,
        )
    except subprocess.TimeoutExpired:
        logger.warning("mc %s: Timeout nach %.0f s", action, cfg.mc_timeout)
        raise McError(f"MinIO antwortet nicht (Timeout nach {cfg.mc_timeout:.0f} s).", 504) from None
    except OSError as e:
        logger.warning("mc %s fehlgeschlagen: %s", action, e)
        raise McError(f"mc konnte nicht gestartet werden: {e}", 500) from e

    elapsed_ms = (time.monotonic() - start) * 1000
    if result.returncode != 0:
        logger.warning("mc %s fehlgeschlagen (exit %d, %.0f ms)", action, result.returncode, elapsed_ms)
        raise McError(_error_message(result))
    logger.debug("mc %s: exit 0, %.0f ms", action, elapsed_ms)
    return result.stdout.strip()


def _parse_ndjson(output: str) -> list[dict]:
    """Parst NDJSON (ein JSON-Objekt pro Zeile) und gibt erfolgreiche Einträge zurück."""
    results = []
    for line in output.split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("status") == "success":
            results.append(data)
    return results


def _split_policies(policy_name: str | None) -> list[str]:
    """mc liefert mehrere Policies eines Users kommasepariert in `policyName`."""
    return [p.strip() for p in (policy_name or "").split(",") if p.strip()]


def ping() -> None:
    """`mc admin info`: wirft McError, wenn MinIO nicht erreichbar ist oder die Credentials nicht passen.

    mc endet hier auch bei „connection refused“ mit Exit 0 und meldet den Fehler nur
    im JSON (`"status": "error"`, `"error"` als String). Deshalb den Status prüfen.
    """
    output = run_mc_command(["admin", "info", _alias()])
    try:
        data = json.loads(output.split("\n")[0])
    except json.JSONDecodeError:
        raise McError(f"Unerwartete Antwort von mc admin info: {output[:200]!r}", 502) from None
    if not isinstance(data, dict) or data.get("status") != "success":
        error = data.get("error") if isinstance(data, dict) else None
        if isinstance(error, dict):
            error = error.get("message")
        raise McError(str(error or "mc admin info meldet einen Fehler."), 502)


def check_connection():
    """Prüft beim Start, ob mc ausführbar und MinIO mit den Admin-Credentials erreichbar ist.

    Ein fehlendes mc-Binary ist immer fatal. Ist MinIO nicht erreichbar, gibt es nur eine
    Warnung, damit die App nicht in einen Crash-Loop läuft; /readyz meldet bis dahin 503.
    Mit STRICT_STARTUP=true bricht der Start auch in diesem Fall ab.
    """
    cfg = settings()
    if not (os.path.isfile(cfg.mc_binary) and os.access(cfg.mc_binary, os.X_OK)):
        raise RuntimeError(f"mc nicht gefunden oder nicht ausführbar: {cfg.mc_binary!r} (MC_BINARY setzen)")
    try:
        ping()
    except McError as e:
        if cfg.strict_startup:
            raise RuntimeError(f"MinIO nicht erreichbar: {e}") from e
        logger.warning("MinIO beim Start nicht erreichbar (%s → %s): %s", cfg.alias, cfg.endpoint, e)
        return
    logger.info("MinIO-Verbindung OK (%s → %s)", cfg.alias, cfg.endpoint)


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

def _user_entries() -> list[dict]:
    """`admin user list` liefert pro User accessKey, userStatus und policyName."""
    output = run_mc_command(["admin", "user", "list", _alias()])
    return [entry for entry in _parse_ndjson(output) if "accessKey" in entry]


def list_users():
    return [
        {
            "name": entry["accessKey"],
            "enabled": entry.get("userStatus") == "enabled",
            "policies": _split_policies(entry.get("policyName")),
        }
        for entry in _user_entries()
    ]


def policy_users() -> dict[str, list[str]]:
    """Welche User welche Policy haben, aus einem einzigen `admin user list`."""
    result: dict[str, list[str]] = {}
    for entry in _user_entries():
        for policy in _split_policies(entry.get("policyName")):
            result.setdefault(policy, []).append(entry["accessKey"])
    return result


def enable_user(access_key: str) -> str:
    _check(is_valid_access_key(access_key), "Benutzer", access_key)
    return run_mc_command(["admin", "user", "enable", _alias(), access_key])


def disable_user(access_key: str) -> str:
    _check(is_valid_access_key(access_key), "Benutzer", access_key)
    return run_mc_command(["admin", "user", "disable", _alias(), access_key])


def create_user(access_key: str, secret_key: str) -> str:
    """Erstellt einen Benutzer oder setzt das Secret eines vorhandenen neu.

    `mc admin user add ALIAS KEY` liest das Secret von stdin, wenn es kein Terminal ist.
    """
    _check(is_valid_access_key(access_key), "Benutzer", access_key)
    _check(is_valid_secret(secret_key), "Secret", secret_key)
    return run_mc_command(["admin", "user", "add", _alias(), access_key], stdin=secret_key + "\n")


def delete_user(access_key: str) -> str:
    """Löscht einen Benutzer."""
    _check(is_valid_access_key(access_key), "Benutzer", access_key)
    return run_mc_command(["admin", "user", "remove", _alias(), access_key])


def change_password(access_key: str, secret_key: str) -> str:
    """Ändert das Passwort eines Benutzers (`admin user add` überschreibt das Secret)."""
    return create_user(access_key, secret_key)


# ---------------------------------------------------------------------------
# Buckets
# ---------------------------------------------------------------------------

def list_buckets() -> list[dict]:
    """Buckets mit Name und Erstellungszeit (`lastModified` aus `mc ls`, ISO 8601 mit Offset)."""
    output = run_mc_command(["ls", _alias()])
    return [
        {"name": entry["key"].rstrip("/"), "created": entry.get("lastModified")}
        for entry in _parse_ndjson(output)
        if entry.get("type") == "folder" and "key" in entry
    ]


def bucket_usage(bucket_name: str) -> dict:
    """Größe in Bytes und Objektanzahl per `mc du`. Teuer, weil mc den Bucket komplett auflistet."""
    _check(is_valid_bucket(bucket_name), "Bucket", bucket_name)
    output = run_mc_command(["du", _target(bucket_name)])
    entries = _parse_ndjson(output)
    if not entries:
        raise McError(f"Unerwartete Antwort von mc du: {output[:200]!r}", 502)
    return {"size": entries[-1].get("size", 0), "objects": entries[-1].get("objects", 0)}


def create_bucket(bucket_name: str) -> str:
    """Erstellt einen neuen Bucket."""
    _check(is_valid_bucket(bucket_name), "Bucket", bucket_name)
    return run_mc_command(["mb", _target(bucket_name)])


def delete_bucket(bucket_name: str, force: bool = False) -> str:
    """Löscht einen Bucket. Ohne force schlägt das bei einem nicht leeren Bucket fehl."""
    _check(is_valid_bucket(bucket_name), "Bucket", bucket_name)
    flags = ["--force"] if force else []
    return run_mc_command(["rb", *flags, _target(bucket_name)])


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------

def bucket_policy_name(bucket: str, policy_type: str) -> str:
    return f"{bucket}-{policy_type}"


def policy_statements(bucket: str, policy_type: str) -> list[dict]:
    """Statements einer bucket-spezifischen Policy.

    Bucket-Actions gelten für arn:aws:s3:::bucket, Objekt-Actions für arn:aws:s3:::bucket/*.
    """
    bucket_arn = f"arn:aws:s3:::{bucket}"
    objects_arn = f"arn:aws:s3:::{bucket}/*"
    if policy_type == "readonly":
        bucket_actions = ["s3:GetBucketLocation", "s3:ListBucket"]
        object_actions = ["s3:GetObject"]
    elif policy_type == "writeonly":
        # Multipart-Uploads (große Dateien) brauchen mehr als PutObject.
        bucket_actions = ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"]
        object_actions = ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
    elif policy_type == "readwrite":
        return [{"Effect": "Allow", "Action": ["s3:*"], "Resource": [bucket_arn, objects_arn]}]
    else:
        raise ValueError(f"Unbekannter Policy-Typ: {policy_type!r}")
    return [
        {"Effect": "Allow", "Action": bucket_actions, "Resource": [bucket_arn]},
        {"Effect": "Allow", "Action": object_actions, "Resource": [objects_arn]},
    ]


def create_bucket_policy(bucket: str, policy_type: str) -> str:
    """Erstellt eine bucket-spezifische Policy und gibt den Policy-Namen zurück."""
    _check(is_valid_bucket(bucket), "Bucket", bucket)
    _check(policy_type in POLICY_TYPES, "Policy-Typ", policy_type)
    policy_name = bucket_policy_name(bucket, policy_type)
    policy = {"Version": "2012-10-17", "Statement": policy_statements(bucket, policy_type)}

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(policy, f)
        temp_path = f.name

    try:
        run_mc_command(["admin", "policy", "create", _alias(), policy_name, temp_path])
    except McError as e:
        if "already exists" not in e.message:
            raise
    finally:
        os.unlink(temp_path)
    return policy_name


def _normalize_statements(statements) -> list:
    """Vergleichbare Form von Statements: MinIO sortiert Actions beim Speichern um,
    und Action/Resource dürfen String oder Liste sein."""
    if not isinstance(statements, list):
        return []
    normalized = []
    for stmt in statements:
        if not isinstance(stmt, dict):
            return []
        rest = {k: v for k, v in stmt.items() if k not in ("Action", "Resource")}
        normalized.append((
            json.dumps(rest, sort_keys=True),
            sorted(_as_list(stmt.get("Action"))),
            sorted(_as_list(stmt.get("Resource"))),
        ))
    return sorted(normalized)


def ensure_bucket_policy(bucket: str, policy_type: str) -> str:
    """Stellt sicher, dass die bucket-spezifische Policy existiert und aktuell ist.

    Weicht eine vorhandene Policy von policy_statements() ab (z. B. writeonly aus der
    Zeit vor der Multipart-Erweiterung), wird sie neu geschrieben. `mc admin policy
    create` überschreibt eine vorhandene Policy, auch wenn sie Usern zugeordnet ist.
    """
    _check(is_valid_bucket(bucket), "Bucket", bucket)
    _check(policy_type in POLICY_TYPES, "Policy-Typ", policy_type)
    policy_name = bucket_policy_name(bucket, policy_type)
    if policy_name in list_policies():
        current = _policy_document(policy_name).get("Statement")
        if _normalize_statements(current) == _normalize_statements(policy_statements(bucket, policy_type)):
            return policy_name
        logger.info("Policy %s weicht vom Sollstand ab und wird neu geschrieben", policy_name)
    return create_bucket_policy(bucket, policy_type)


def get_bucket_policies(bucket: str) -> list[dict]:
    """User-Policy-Zuordnungen eines Buckets aus einem einzigen `admin user list`.

    Berücksichtigt nur die von dieser App angelegten Policies <bucket>-<typ>.
    Ein Präfixvergleich auf "<bucket>-" würde bei Bucket "data" auch die
    Policies von "data-backup" zeigen.
    """
    _check(is_valid_bucket(bucket), "Bucket", bucket)
    own = {bucket_policy_name(bucket, t) for t in POLICY_TYPES}
    return [
        {"user": entry["accessKey"], "policy": policy}
        for entry in _user_entries()
        for policy in _split_policies(entry.get("policyName"))
        if policy in own
    ]


def list_policies() -> list[str]:
    """Listet alle vorhandenen Policies auf."""
    output = run_mc_command(["admin", "policy", "list", _alias()])
    return [entry["policy"] for entry in _parse_ndjson(output) if "policy" in entry]


def _as_list(value) -> list:
    """Action/Resource dürfen in Policies ein String oder eine Liste sein."""
    if isinstance(value, str):
        return [value]
    return list(value or [])


# Rückfall, wenn mc kein policyInfo liefert (ältere Versionen). Neuere MinIO-Versionen
# bringen weitere mit (iamAdmin, tablesAdmin …), die erkennt _read_policy am fehlenden CreateDate.
KNOWN_BUILTIN_POLICIES = frozenset({"consoleAdmin", "diagnostics", "readonly", "readwrite", "writeonly"})


@dataclass(frozen=True)
class PolicyInfo:
    document: dict
    builtin: bool


def _read_policy(policy_name: str) -> PolicyInfo:
    """Policy-Dokument aus `mc admin policy info`, bei unlesbarer Ausgabe ein leeres Dict.

    Aktuelle mc-Versionen liefern {"policy": "<name>", "policyInfo": {"Policy": {...}}},
    ältere {"policy": {...}}. In policyInfo stehen CreateDate und UpdateDate nur bei
    selbst angelegten Policies, bei den eingebauten von MinIO fehlen sie.
    """
    known = policy_name in KNOWN_BUILTIN_POLICIES
    output = run_mc_command(["admin", "policy", "info", _alias(), policy_name])
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return PolicyInfo({}, known)
    if not isinstance(data, dict):
        return PolicyInfo({}, known)
    info = data.get("policyInfo")
    if isinstance(info, dict) and isinstance(info.get("Policy"), dict):
        return PolicyInfo(info["Policy"], known or "CreateDate" not in info)
    if isinstance(data.get("policy"), dict):
        return PolicyInfo(data["policy"], known)
    return PolicyInfo(data if "Statement" in data else {}, known)


def _policy_document(policy_name: str) -> dict:
    return _read_policy(policy_name).document


def is_builtin_policy(policy_name: str) -> bool:
    """True für die eingebauten Policies von MinIO (consoleAdmin, readwrite, iamAdmin …)."""
    _check(is_valid_policy_name(policy_name), "Policy", policy_name)
    return _read_policy(policy_name).builtin


def _policy_summary(policy_name: str, info: PolicyInfo, users: dict[str, list[str]] | None) -> dict:
    """Gemeinsamer Teil von get_policy_details und get_policy. users=None fragt policy_users() ab."""
    if users is None:
        users = policy_users()
    return {"name": policy_name, "builtin": info.builtin, "users": users.get(policy_name, [])}


def get_policy_details(policy_name: str, users: dict[str, list[str]] | None = None) -> dict:
    """Actions und Resources einer Policy, dazu `builtin` und die zugeordneten User.

    `users` ist das Ergebnis von policy_users(); fehlt es, wird es abgefragt.
    """
    info = _read_policy(policy_name)
    actions: list[str] = []
    resources: list[str] = []
    statements = info.document.get("Statement", [])
    for stmt in statements if isinstance(statements, list) else []:
        if not isinstance(stmt, dict):
            continue
        actions.extend(a for a in _as_list(stmt.get("Action")) if a not in actions)
        resources.extend(r for r in _as_list(stmt.get("Resource")) if r not in resources)
    return {**_policy_summary(policy_name, info, users), "actions": actions, "resources": resources}


def get_policy(policy_name: str) -> dict:
    """Vollständiges Policy-Dokument mit `builtin` und den zugeordneten Usern."""
    _check(is_valid_policy_name(policy_name), "Policy", policy_name)
    info = _read_policy(policy_name)
    return {**_policy_summary(policy_name, info, None), "document": info.document}


POLICY_DETAIL_WORKERS = 8


def list_policy_details() -> list[dict]:
    """Details aller Policies. mc liefert das Dokument nur per `policy info`, einzeln
    pro Policy; die Aufrufe laufen deshalb parallel (Reihenfolge bleibt erhalten).
    Die User-Zuordnungen kommen aus einem einzigen `admin user list` für alle."""
    names = list_policies()
    if not names:
        return []
    users = policy_users()
    with ThreadPoolExecutor(max_workers=min(POLICY_DETAIL_WORKERS, len(names))) as pool:
        return list(pool.map(lambda name: get_policy_details(name, users), names))


def delete_policy(policy_name: str) -> str:
    """Löscht eine Policy."""
    _check(is_valid_policy_name(policy_name), "Policy", policy_name)
    return run_mc_command(["admin", "policy", "remove", _alias(), policy_name])


def attach_policy(policy_name: str, user: str) -> str:
    """Weist einem Benutzer eine Policy zu."""
    _check(is_valid_policy_name(policy_name), "Policy", policy_name)
    _check(is_valid_access_key(user), "Benutzer", user)
    return run_mc_command(["admin", "policy", "attach", _alias(), policy_name, "--user", user])


def detach_policy(policy_name: str, user: str) -> str:
    """Entfernt eine Policy von einem Benutzer."""
    _check(is_valid_policy_name(policy_name), "Policy", policy_name)
    _check(is_valid_access_key(user), "Benutzer", user)
    return run_mc_command(["admin", "policy", "detach", _alias(), policy_name, "--user", user])


@dataclass
class AccessChange:
    """Ergebnis von set_bucket_access."""

    policy: str
    already_attached: bool = False
    detached: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def set_bucket_access(bucket: str, user: str, policy_type: str) -> AccessChange:
    """Setzt die Zugriffsart eines Users auf einen Bucket („ersetzen“ statt „hinzufügen“).

    Erst die neue Policy zuordnen, dann die anderen eigenen Policies desselben Buckets
    lösen. So hat der User während des Wechsels nie weniger Rechte als vorher. Scheitert
    das Zuordnen, bleibt alles beim Alten. Fehler beim Lösen werden gesammelt.
    """
    _check(is_valid_access_key(user), "Benutzer", user)
    policy = ensure_bucket_policy(bucket, policy_type)
    current = [entry["policy"] for entry in get_bucket_policies(bucket) if entry["user"] == user]
    result = AccessChange(policy=policy, already_attached=policy in current)
    if not result.already_attached:
        attach_policy(policy, user)
    for other in current:
        if other == policy:
            continue
        try:
            detach_policy(other, user)
            result.detached.append(other)
        except McError as e:
            result.errors.append(f"{other} lösen: {e.message}")
    return result


@dataclass
class PolicyCleanup:
    """Ergebnis von remove_bucket_policies: gelöste Zuordnungen, gelöschte Policies, Fehler."""

    detached: int = 0
    removed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def remove_bucket_policies(bucket: str) -> PolicyCleanup:
    """Löst die eigenen Policies <bucket>-<typ> von allen Usern und löscht sie.

    Sonst bekämen die alten User sofort wieder Zugriff, sobald jemand einen
    Bucket gleichen Namens anlegt. Bricht bei einem Fehler nicht ab, sondern
    sammelt ihn und macht mit dem Rest weiter. MinIO löscht eine Policy nicht,
    solange sie noch zugeordnet ist, deshalb erst lösen, dann löschen.
    """
    _check(is_valid_bucket(bucket), "Bucket", bucket)
    result = PolicyCleanup()
    for entry in get_bucket_policies(bucket):
        try:
            detach_policy(entry["policy"], entry["user"])
            result.detached += 1
        except McError as e:
            result.errors.append(f"{entry['policy']} von {entry['user']} lösen: {e.message}")
    own = {bucket_policy_name(bucket, t) for t in POLICY_TYPES}
    for policy in list_policies():
        if policy not in own:
            continue
        try:
            delete_policy(policy)
            result.removed.append(policy)
        except McError as e:
            result.errors.append(f"{policy} löschen: {e.message}")
    return result
