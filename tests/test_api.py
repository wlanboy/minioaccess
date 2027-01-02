from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main
from mc_commands import AccessChange, McError, PolicyCleanup

CSRF = {"X-Requested-With": "minioaccess"}
BUCKETS = [{"name": "data", "created": "2026-11-18T10:27:06.732+01:00"}]


@pytest.fixture
def client():
    # Ohne Context-Manager läuft der lifespan (mc alias set) nicht.
    return TestClient(main.app)


# ---------------------------------------------------------------------------
# Statisches Frontend
# ---------------------------------------------------------------------------

def test_index_serves_static_html(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "app.js" in res.text


def test_static_assets(client):
    assert client.get("/app.js").status_code == 200
    assert client.get("/style.css").status_code == 200
    assert client.get("/theme.js").status_code == 200


def test_index_no_cache(client):
    """Browser muss nach einem Update per ETag nachfragen statt eine alte index.html zu nutzen."""
    for path in ("/", "/index.html"):
        res = client.get(path)
        assert res.headers["cache-control"] == "no-cache"
        assert "etag" in res.headers


@pytest.mark.parametrize("path", ["/app.js", "/style.css", "/theme.js"])
def test_static_cached(client, path):
    """public: Mit Authorization-Header speichert der Browser die Antwort sonst nicht."""
    res = client.get(path)
    assert res.headers["cache-control"] == "max-age=300, public"
    assert "etag" in res.headers


def test_static_max_age_zero(tmp_path):
    (tmp_path / "a.js").write_text("1")
    (tmp_path / "index.html").write_text("<p>x</p>")
    app = FastAPI()
    app.mount("/", main.CachedStaticFiles(directory=tmp_path, html=True, max_age=0))
    zero = TestClient(app)
    assert zero.get("/a.js").headers["cache-control"] == "no-cache"
    assert zero.get("/").headers["cache-control"] == "no-cache"


def test_static_max_age_env():
    assert main.static_max_age({}) == 300
    assert main.static_max_age({"STATIC_MAX_AGE": "0"}) == 0
    assert main.static_max_age({"STATIC_MAX_AGE": "60"}) == 60
    for bad in ("abc", "-1"):
        with pytest.raises(SystemExit):
            main.static_max_age({"STATIC_MAX_AGE": bad})


def test_static_not_modified(client):
    etag = client.get("/app.js").headers["etag"]
    assert client.get("/app.js", headers={"If-None-Match": etag}).status_code == 304


def test_static_gzip(client):
    res = client.get("/app.js", headers={"Accept-Encoding": "gzip"})
    assert res.status_code == 200
    assert res.headers["content-encoding"] == "gzip"


def test_api_without_static_cache_header(client):
    with patch.object(main, "list_users", return_value=[]):
        assert "cache-control" not in client.get("/api/users").headers


# ---------------------------------------------------------------------------
# Security-Header
# ---------------------------------------------------------------------------

class TestSecurityHeaders:
    def _assert_headers(self, res):
        for name, value in main.SECURITY_HEADERS.items():
            assert res.headers.get(name) == value, name
        assert "frame-ancestors 'none'" in res.headers["content-security-policy"]

    def test_index(self, client):
        self._assert_headers(client.get("/"))

    def test_api(self, client):
        with patch.object(main, "list_users", return_value=[]):
            res = client.get("/api/users")
        assert res.status_code == 200
        self._assert_headers(res)

    def test_csrf_rejection(self, client):
        res = client.post("/api/buckets", json={"name": "abc"})
        assert res.status_code == 403
        self._assert_headers(res)


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------

class TestCsrf:
    def test_post_without_header_rejected(self, client):
        with patch.object(main, "create_bucket") as create:
            res = client.post("/api/buckets", json={"name": "abc"})
        assert res.status_code == 403
        create.assert_not_called()

    def test_delete_without_header_rejected(self, client):
        with patch.object(main, "delete_bucket") as delete:
            res = client.delete("/api/buckets/abc")
        assert res.status_code == 403
        delete.assert_not_called()

    def test_cross_site_rejected(self, client):
        res = client.post("/api/users/bob/disable", headers={**CSRF, "Sec-Fetch-Site": "cross-site"})
        assert res.status_code == 403

    def test_foreign_origin_rejected(self, client):
        res = client.post("/api/users/bob/disable", headers={**CSRF, "Origin": "http://evil.example"})
        assert res.status_code == 403

    def test_same_origin_allowed(self, client):
        with patch.object(main, "disable_user", return_value="") as disable:
            res = client.post(
                "/api/users/bob/disable",
                headers={**CSRF, "Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
            )
        assert res.status_code == 200
        disable.assert_called_once_with("bob")

    def test_forwarded_host_allowed(self, client):
        """Reverse Proxy schreibt Host um, der ursprüngliche Host steht in X-Forwarded-Host."""
        with patch.object(main, "disable_user", return_value="") as disable:
            res = client.post(
                "/api/users/bob/disable",
                headers={**CSRF, "Origin": "https://minio.example", "X-Forwarded-Host": "minio.example, proxy2"},
            )
        assert res.status_code == 200
        disable.assert_called_once_with("bob")

    def test_forwarded_host_mismatch_rejected(self, client):
        res = client.post(
            "/api/users/bob/disable",
            headers={**CSRF, "Origin": "http://evil.example", "X-Forwarded-Host": "minio.example"},
        )
        assert res.status_code == 403

    def test_get_needs_no_header(self, client):
        with patch.object(main, "list_users", return_value=[]):
            assert client.get("/api/users").status_code == 200


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

class TestUsers:
    def test_list(self, client):
        users = [{"name": "alice", "enabled": True, "policies": ["data-readonly"]}]
        with patch.object(main, "list_users", return_value=users):
            assert client.get("/api/users").json() == users

    def test_create(self, client):
        with patch.object(main, "create_user", return_value="") as create:
            res = client.post("/api/users", headers=CSRF,
                              json={"access_key": " alice ", "secret_key": "x" * 12})
        assert res.status_code == 200
        assert res.json()["message"] == "Benutzer 'alice' erstellt."
        create.assert_called_once_with("alice", "x" * 12)

    def test_create_short_secret(self, client):
        with patch.object(main, "create_user") as create:
            res = client.post("/api/users", headers=CSRF,
                              json={"access_key": "alice", "secret_key": "short"})
        assert res.status_code == 400
        assert "12 Zeichen" in res.json()["detail"]
        create.assert_not_called()

    def test_create_empty_name(self, client):
        res = client.post("/api/users", headers=CSRF, json={"access_key": "  ", "secret_key": "x" * 12})
        assert res.status_code == 400

    def test_mc_error_becomes_400(self, client):
        with patch.object(main, "delete_user", side_effect=McError("user not found")):
            res = client.delete("/api/users/bob", headers=CSRF)
        assert res.status_code == 400
        assert res.json()["detail"] == "Fehler: user not found"

    def test_list_error_is_reported(self, client):
        """Regression 2.3: MinIO nicht erreichbar ergibt einen Fehler, keine leere Liste."""
        with patch.object(main, "list_users", side_effect=McError("connection refused")):
            res = client.get("/api/users")
        assert res.status_code == 400
        assert "connection refused" in res.json()["detail"]

    def test_timeout_is_504(self, client):
        with patch.object(main, "list_users", side_effect=McError("MinIO antwortet nicht", 504)):
            assert client.get("/api/users").status_code == 504

    def test_error_in_name_is_success(self, client):
        """Regression 2.2: Ein Name mit „Error“ ist kein Fehler."""
        with patch.object(main, "create_user", return_value="") as create:
            res = client.post("/api/users", headers=CSRF, json={"access_key": "Error-bot", "secret_key": "x" * 12})
        assert res.status_code == 200
        create.assert_called_once_with("Error-bot", "x" * 12)

    def test_change_password(self, client):
        with patch.object(main, "change_password", return_value="") as change:
            res = client.put("/api/users/bob/password", headers=CSRF, json={"secret_key": "y" * 16})
        assert res.status_code == 200
        change.assert_called_once_with("bob", "y" * 16)


# ---------------------------------------------------------------------------
# Buckets & Berechtigungen
# ---------------------------------------------------------------------------

class TestBuckets:
    def test_create(self, client):
        with patch.object(main, "create_bucket", return_value="") as create:
            res = client.post("/api/buckets", headers=CSRF, json={"name": "my-bucket"})
        assert res.status_code == 200
        create.assert_called_once_with("my-bucket")

    @pytest.mark.parametrize("name", ["*", "A", "ab", "-abc", "a..b", "Upper", "a/b"])
    def test_create_invalid_name(self, client, name):
        with patch.object(main, "create_bucket") as create:
            res = client.post("/api/buckets", headers=CSRF, json={"name": name})
        assert res.status_code == 400
        create.assert_not_called()

    def test_attach_policy(self, client):
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "set_bucket_access", return_value=AccessChange("data-readonly")) as change,
        ):
            res = client.post("/api/buckets/data/policies", headers=CSRF,
                              json={"user": "bob", "policy_type": "readonly"})
        assert res.status_code == 200
        assert "gesetzt" in res.json()["message"]
        change.assert_called_once_with("data", "bob", "readonly")

    def test_attach_policy_replaces_other(self, client):
        """Plan 2.1: Wechsel readonly -> readwrite nennt die entfernte Policy."""
        result = AccessChange("data-readwrite", detached=["data-readonly"])
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "set_bucket_access", return_value=result),
        ):
            res = client.post("/api/buckets/data/policies", headers=CSRF,
                              json={"user": "bob", "policy_type": "readwrite"})
        assert res.status_code == 200
        assert "data-readonly" in res.json()["message"]
        assert "warning" not in res.json()

    def test_attach_policy_already_attached(self, client):
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "set_bucket_access", return_value=AccessChange("data-readonly", already_attached=True)),
        ):
            res = client.post("/api/buckets/data/policies", headers=CSRF,
                              json={"user": "bob", "policy_type": "readonly"})
        assert res.status_code == 200
        assert "bereits" in res.json()["message"]

    def test_attach_policy_detach_error_is_warning(self, client):
        result = AccessChange("data-readwrite", errors=["data-readonly lösen: access denied"])
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "set_bucket_access", return_value=result),
        ):
            res = client.post("/api/buckets/data/policies", headers=CSRF,
                              json={"user": "bob", "policy_type": "readwrite"})
        assert res.status_code == 200
        assert res.json()["warning"] is True
        assert "access denied" in res.json()["message"]

    def test_attach_policy_create_error(self, client):
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "set_bucket_access", side_effect=McError("access denied")),
        ):
            res = client.post("/api/buckets/data/policies", headers=CSRF,
                              json={"user": "bob", "policy_type": "readonly"})
        assert res.status_code == 400

    def test_attach_unknown_type(self, client):
        """Regression 2.1: Der Bucket-Name als Policy-Typ (alte Option „bucket-spezifisch“) wird abgelehnt."""
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "set_bucket_access") as ensure,
        ):
            res = client.post("/api/buckets/data/policies", headers=CSRF,
                              json={"user": "bob", "policy_type": "data"})
        assert res.status_code == 400
        ensure.assert_not_called()

    def test_attach_wildcard_bucket_rejected(self, client):
        """Regression: Bucket '*' hätte eine Policy auf arn:aws:s3:::* erzeugt."""
        with patch.object(main, "set_bucket_access") as ensure:
            res = client.post("/api/buckets/*/policies", headers=CSRF,
                              json={"user": "bob", "policy_type": "readwrite"})
        assert res.status_code == 400
        ensure.assert_not_called()

    def test_attach_unknown_bucket(self, client):
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "set_bucket_access") as ensure,
        ):
            res = client.post("/api/buckets/other/policies", headers=CSRF,
                              json={"user": "bob", "policy_type": "readonly"})
        assert res.status_code == 404
        ensure.assert_not_called()

    def test_detach(self, client):
        with patch.object(main, "detach_policy", return_value="") as detach:
            res = client.delete("/api/buckets/data/policies/data-readonly/users/bob", headers=CSRF)
        assert res.status_code == 200
        detach.assert_called_once_with("data-readonly", "bob")

    def test_attach_invalid_user(self, client):
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "set_bucket_access") as ensure,
        ):
            res = client.post("/api/buckets/data/policies", headers=CSRF,
                              json={"user": "--insecure", "policy_type": "readonly"})
        assert res.status_code == 400
        ensure.assert_not_called()

    def test_policies_unknown_bucket(self, client):
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "get_bucket_policies") as get,
        ):
            res = client.get("/api/buckets/other/policies")
        assert res.status_code == 404
        get.assert_not_called()

    def test_policies_invalid_bucket(self, client):
        with patch.object(main, "get_bucket_policies") as get:
            res = client.get("/api/buckets/*/policies")
        assert res.status_code == 400
        get.assert_not_called()

    def test_ip_bucket_name_rejected(self, client):
        with patch.object(main, "create_bucket") as create:
            res = client.post("/api/buckets", headers=CSRF, json={"name": "192.168.1.10"})
        assert res.status_code == 400
        create.assert_not_called()

    def test_detach_invalid_values(self, client):
        with patch.object(main, "detach_policy") as detach:
            assert client.delete("/api/buckets/data/policies/--help/users/bob", headers=CSRF).status_code == 400
            assert client.delete("/api/buckets/data/policies/data-readonly/users/-x", headers=CSRF).status_code == 400
        detach.assert_not_called()

    @pytest.mark.parametrize("policy", [
        "consoleAdmin",            # eingebaute MinIO-Policy
        "readwrite",               # eingebaute Policy ohne Bucket-Präfix
        "other-readonly",          # Policy eines anderen Buckets
        "data-backup-readwrite",   # anderer Bucket mit gemeinsamem Präfix
        "data-admin",              # unbekannter Typ
    ])
    def test_detach_rejects_foreign_policy(self, client, policy):
        with patch.object(main, "detach_policy") as detach:
            res = client.delete(f"/api/buckets/data/policies/{policy}/users/admin", headers=CSRF)
        assert res.status_code == 400
        detach.assert_not_called()


# ---------------------------------------------------------------------------
# Argument-Injection (Werte, die mc als Flag lesen würde)
# ---------------------------------------------------------------------------

class TestArgumentInjection:
    @pytest.mark.parametrize("name", ["--insecure", "-h", "ab", "a b", "a/b", "x" * 129])
    def test_create_user_invalid_name(self, client, name):
        with patch.object(main, "create_user") as create:
            res = client.post("/api/users", headers=CSRF, json={"access_key": name, "secret_key": "x" * 12})
        assert res.status_code == 400
        create.assert_not_called()

    def test_create_user_secret_starting_with_dash_is_allowed(self, client):
        """Das Secret geht per stdin an mc, ein führendes '-' ist dort kein Flag."""
        with patch.object(main, "create_user", return_value="") as create:
            res = client.post("/api/users", headers=CSRF,
                              json={"access_key": "alice", "secret_key": "--insecure-123"})
        assert res.status_code == 200
        create.assert_called_once_with("alice", "--insecure-123")

    @pytest.mark.parametrize("secret", ["secret123\nmore", "secret123\r"])
    def test_create_user_secret_with_newline(self, client, secret):
        with patch.object(main, "create_user") as create:
            res = client.post("/api/users", headers=CSRF, json={"access_key": "alice", "secret_key": secret})
        assert res.status_code == 400
        create.assert_not_called()

    @pytest.mark.parametrize("path", [
        "/api/users/--help/disable",
        "/api/users/--help/enable",
    ])
    def test_user_actions_reject_flags(self, client, path):
        with patch.object(main, "disable_user") as disable, patch.object(main, "enable_user") as enable:
            assert client.post(path, headers=CSRF).status_code == 400
        disable.assert_not_called()
        enable.assert_not_called()

    def test_delete_user_rejects_flag(self, client):
        with patch.object(main, "delete_user") as delete:
            assert client.delete("/api/users/--help", headers=CSRF).status_code == 400
        delete.assert_not_called()

    def test_delete_policy_rejects_flag(self, client):
        with patch.object(main, "delete_policy") as delete:
            assert client.delete("/api/policies/--help", headers=CSRF).status_code == 400
        delete.assert_not_called()

    def test_valid_user_with_special_chars(self, client):
        with patch.object(main, "create_user", return_value="") as create:
            res = client.post("/api/users", headers=CSRF,
                              json={"access_key": "svc.backup@team=a+b,c-d", "secret_key": "x" * 12})
        assert res.status_code == 200
        create.assert_called_once()


# ---------------------------------------------------------------------------
# Detaildaten (Plan 2.5)
# ---------------------------------------------------------------------------

class TestDetails:
    @pytest.fixture(autouse=True)
    def no_builtin(self):
        with patch.object(main, "is_builtin_policy", return_value=False) as builtin:
            yield builtin

    def test_delete_builtin_policy_rejected(self, client, no_builtin):
        no_builtin.return_value = True
        with (
            patch.object(main, "policy_users") as users,
            patch.object(main, "delete_policy") as delete,
        ):
            res = client.delete("/api/policies/consoleAdmin?detach=true", headers=CSRF)
        assert res.status_code == 400
        assert "System-Policy" in res.json()["detail"]
        no_builtin.assert_called_once_with("consoleAdmin")
        users.assert_not_called()
        delete.assert_not_called()

    def test_bucket_list(self, client):
        with patch.object(main, "list_buckets", return_value=BUCKETS):
            assert client.get("/api/buckets").json() == BUCKETS

    def test_bucket_detail(self, client):
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "bucket_usage", return_value={"size": 12, "objects": 2}) as usage,
        ):
            res = client.get("/api/buckets/data")
        assert res.status_code == 200
        assert res.json() == {**BUCKETS[0], "size": 12, "objects": 2}
        usage.assert_called_once_with("data")

    def test_bucket_detail_unknown(self, client):
        with (
            patch.object(main, "list_buckets", return_value=BUCKETS),
            patch.object(main, "bucket_usage") as usage,
        ):
            assert client.get("/api/buckets/other").status_code == 404
        usage.assert_not_called()

    def test_bucket_detail_invalid(self, client):
        with patch.object(main, "list_buckets") as buckets:
            assert client.get("/api/buckets/-x").status_code == 400
        buckets.assert_not_called()

    def test_policy_detail(self, client):
        policy = {"name": "data-readonly", "builtin": False, "users": ["bob"], "document": {"Statement": []}}
        with (
            patch.object(main, "list_policies", return_value=["data-readonly"]),
            patch.object(main, "get_policy", return_value=policy) as get,
        ):
            res = client.get("/api/policies/data-readonly")
        assert res.status_code == 200
        assert res.json() == policy
        get.assert_called_once_with("data-readonly")

    def test_policy_detail_unknown(self, client):
        with (
            patch.object(main, "list_policies", return_value=["readonly"]),
            patch.object(main, "get_policy") as get,
        ):
            assert client.get("/api/policies/nope").status_code == 404
        get.assert_not_called()

    def test_delete_unassigned_policy(self, client):
        with (
            patch.object(main, "policy_users", return_value={"other": ["bob"]}),
            patch.object(main, "detach_policy") as detach,
            patch.object(main, "delete_policy") as delete,
        ):
            res = client.delete("/api/policies/data-readonly", headers=CSRF)
        assert res.status_code == 200
        detach.assert_not_called()
        delete.assert_called_once_with("data-readonly")

    def test_delete_assigned_policy_rejected(self, client):
        with (
            patch.object(main, "policy_users", return_value={"data-readonly": ["anna", "bob"]}),
            patch.object(main, "detach_policy") as detach,
            patch.object(main, "delete_policy") as delete,
        ):
            res = client.delete("/api/policies/data-readonly", headers=CSRF)
        assert res.status_code == 409
        assert "anna, bob" in res.json()["detail"]
        detach.assert_not_called()
        delete.assert_not_called()

    def test_delete_assigned_policy_with_detach(self, client):
        calls = []
        with (
            patch.object(main, "policy_users", return_value={"data-readonly": ["anna", "bob"]}),
            patch.object(main, "detach_policy", side_effect=lambda p, u: calls.append(("detach", p, u))),
            patch.object(main, "delete_policy", side_effect=lambda p: calls.append(("delete", p))),
        ):
            res = client.delete("/api/policies/data-readonly?detach=true", headers=CSRF)
        assert res.status_code == 200
        assert calls == [
            ("detach", "data-readonly", "anna"),
            ("detach", "data-readonly", "bob"),
            ("delete", "data-readonly"),
        ]

    def test_delete_policy_stops_on_detach_error(self, client):
        with (
            patch.object(main, "policy_users", return_value={"data-readonly": ["anna"]}),
            patch.object(main, "detach_policy", side_effect=McError("kaputt")),
            patch.object(main, "delete_policy") as delete,
        ):
            res = client.delete("/api/policies/data-readonly?detach=true", headers=CSRF)
        assert res.status_code >= 400
        delete.assert_not_called()

    def test_policy_detail_invalid(self, client):
        with patch.object(main, "list_policies") as policies:
            assert client.get("/api/policies/--help").status_code == 400
        policies.assert_not_called()


# ---------------------------------------------------------------------------
# Bucket löschen: Default ohne --force
# ---------------------------------------------------------------------------

class TestBucketDelete:
    @pytest.fixture(autouse=True)
    def cleanup(self):
        with patch.object(main, "remove_bucket_policies", return_value=PolicyCleanup()) as cleanup:
            yield cleanup

    def test_default_without_force(self, client):
        with patch.object(main, "delete_bucket", return_value="") as delete:
            res = client.delete("/api/buckets/data", headers=CSRF)
        assert res.status_code == 200
        delete.assert_called_once_with("data", False)

    def test_force(self, client):
        with patch.object(main, "delete_bucket", return_value="") as delete:
            res = client.delete("/api/buckets/data?force=true", headers=CSRF)
        assert res.status_code == 200
        assert "inklusive aller Objekte" in res.json()["message"]
        delete.assert_called_once_with("data", True)

    def test_not_empty_error_is_400(self, client, cleanup):
        with patch.object(main, "delete_bucket", side_effect=McError("bucket is not empty")):
            res = client.delete("/api/buckets/data", headers=CSRF)
        assert res.status_code == 400
        cleanup.assert_not_called()

    def test_removes_policies_after_bucket(self, client, cleanup):
        cleanup.return_value = PolicyCleanup(detached=3, removed=["data-readonly"])
        with patch.object(main, "delete_bucket", return_value=""):
            res = client.delete("/api/buckets/data", headers=CSRF)
        assert res.status_code == 200
        cleanup.assert_called_once_with("data")
        assert "3 Berechtigung(en) entfernt" in res.json()["message"]
        assert "warning" not in res.json()

    def test_cleanup_errors_are_warning(self, client, cleanup):
        cleanup.return_value = PolicyCleanup(errors=["data-readonly löschen: policy in use"])
        with patch.object(main, "delete_bucket", return_value=""):
            res = client.delete("/api/buckets/data", headers=CSRF)
        assert res.status_code == 200
        assert res.json()["warning"] is True
        assert "policy in use" in res.json()["message"]


# ---------------------------------------------------------------------------
# Probes
# ---------------------------------------------------------------------------

class TestProbes:
    def test_healthz_does_not_call_mc(self, client):
        with patch("mc_commands.run_mc_command") as run:
            res = client.get("/healthz")
        assert res.status_code == 200
        assert res.json() == {"status": "ok"}
        run.assert_not_called()

    def test_readyz_ok(self, client):
        with patch("mc_commands.run_mc_command", return_value='{"status":"success","info":{}}') as run:
            res = client.get("/readyz")
        assert res.status_code == 200
        run.assert_called_once_with(["admin", "info", "test"])

    def test_readyz_minio_down(self, client):
        with patch("mc_commands.run_mc_command", side_effect=McError("connection refused", 400)):
            res = client.get("/readyz")
        assert res.status_code == 503
        assert res.json() == {"status": "unavailable", "detail": "connection refused"}

    def test_readyz_error_with_exit_0(self, client):
        # mc admin info meldet "connection refused" mit Exit 0 und status=error im JSON
        output = '{"status":"error","error":"dial tcp 127.0.0.1:9: connect: connection refused","info":{}}'
        with patch("mc_commands.run_mc_command", return_value=output):
            res = client.get("/readyz")
        assert res.status_code == 503
        assert "connection refused" in res.json()["detail"]
