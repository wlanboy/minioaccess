import json
import os
import subprocess
import sys
from unittest.mock import patch

import pytest

import mc_commands
from mc_commands import (
    AccessChange,
    McError,
    bucket_usage,
    change_password,
    check_connection,
    create_bucket,
    create_bucket_policy,
    create_user,
    delete_bucket,
    ensure_bucket_policy,
    get_bucket_policies,
    get_policy,
    get_policy_details,
    is_builtin_policy,
    is_valid_bucket,
    list_buckets,
    list_policy_details,
    list_users,
    load_settings,
    policy_statements,
    policy_users,
    remove_bucket_policies,
    run_mc_command,
    set_bucket_access,
)

MC = "/opt/mc-test"  # mc_binary aus tests/conftest.py

REFUSED = McError("connection refused")

# ---------------------------------------------------------------------------
# policy_statements
# ---------------------------------------------------------------------------

def _by_resource(statements: list[dict]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for stmt in statements:
        assert stmt["Effect"] == "Allow"
        for resource in stmt["Resource"]:
            result.setdefault(resource, set()).update(stmt["Action"])
    return result


class TestPolicyStatements:
    def test_readonly(self):
        assert _by_resource(policy_statements("data", "readonly")) == {
            "arn:aws:s3:::data": {"s3:GetBucketLocation", "s3:ListBucket"},
            "arn:aws:s3:::data/*": {"s3:GetObject"},
        }

    def test_readwrite(self):
        assert _by_resource(policy_statements("data", "readwrite")) == {
            "arn:aws:s3:::data": {"s3:*"},
            "arn:aws:s3:::data/*": {"s3:*"},
        }

    def test_writeonly_allows_multipart(self):
        assert _by_resource(policy_statements("data", "writeonly")) == {
            "arn:aws:s3:::data": {"s3:GetBucketLocation", "s3:ListBucketMultipartUploads"},
            "arn:aws:s3:::data/*": {"s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"},
        }

    def test_writeonly_cannot_read(self):
        actions = set().union(*_by_resource(policy_statements("data", "writeonly")).values())
        assert "s3:GetObject" not in actions
        assert "s3:ListBucket" not in actions

    @pytest.mark.parametrize("policy_type", ["admin", "", "data"])
    def test_unknown_type_raises(self, policy_type):
        with pytest.raises(ValueError):
            policy_statements("data", policy_type)


# ---------------------------------------------------------------------------
# list_users
# ---------------------------------------------------------------------------

def _user_json(access_key: str, enabled: bool, policies: str | None = None) -> str:
    status = "enabled" if enabled else "disabled"
    entry = {"status": "success", "accessKey": access_key, "userStatus": status}
    if policies is not None:
        entry["policyName"] = policies
    return json.dumps(entry)


def _user(name: str, enabled: bool = True, policies: list[str] | None = None) -> dict:
    return {"name": name, "enabled": enabled, "policies": policies or []}


class TestListUsers:
    def test_parses_two_users(self):
        output = f"{_user_json('alice', True)}\n{_user_json('bob', True)}"
        with patch("mc_commands.run_mc_command", return_value=output):
            assert list_users() == [_user("alice"), _user("bob")]

    def test_parses_disabled_user(self):
        output = f"{_user_json('alice', True)}\n{_user_json('bob', False)}"
        with patch("mc_commands.run_mc_command", return_value=output):
            assert list_users() == [_user("alice"), _user("bob", enabled=False)]

    def test_policies(self):
        """mc liefert mehrere Policies kommasepariert in policyName."""
        output = f"{_user_json('alice', True, 'diagnostics,readonly')}\n{_user_json('bob', True, '')}"
        with patch("mc_commands.run_mc_command", return_value=output):
            assert list_users() == [_user("alice", policies=["diagnostics", "readonly"]), _user("bob")]

    def test_error_is_raised(self):
        """Regression 2.3: MinIO nicht erreichbar darf nicht als leere Liste erscheinen."""
        with patch("mc_commands.run_mc_command", side_effect=REFUSED), pytest.raises(McError):
            list_users()

    def test_ignores_empty_lines(self):
        output = f"{_user_json('alice', True)}\n\n{_user_json('bob', True)}\n"
        with patch("mc_commands.run_mc_command", return_value=output):
            assert list_users() == [_user("alice"), _user("bob")]

    def test_single_user(self):
        with patch("mc_commands.run_mc_command", return_value=_user_json("charlie", True)):
            assert list_users() == [_user("charlie")]


class TestPolicyUsers:
    def test_maps_policy_to_users(self):
        output = "\n".join([
            _user_json("alice", True, "data-readonly,diagnostics"),
            _user_json("bob", False, "data-readonly"),
            _user_json("carol", True),
        ])
        with patch("mc_commands.run_mc_command", return_value=output):
            assert policy_users() == {"data-readonly": ["alice", "bob"], "diagnostics": ["alice"]}


# ---------------------------------------------------------------------------
# list_buckets
# ---------------------------------------------------------------------------

CREATED = "2026-11-18T10:27:06.732+01:00"


def _bucket_json(name: str) -> str:
    """Ausgabe von `mc --json ls ALIAS` pro Bucket (gegen MinIO RELEASE.2026-08-04 geprüft)."""
    return json.dumps({"status": "success", "type": "folder", "lastModified": CREATED, "size": 0,
                       "key": f"{name}/", "etag": "", "url": "http://127.0.0.1:9000/", "versionOrdinal": 1})


class TestListBuckets:
    def test_parses_bucket_names(self):
        output = f"{_bucket_json('mybucket')}\n{_bucket_json('other')}"
        with patch("mc_commands.run_mc_command", return_value=output):
            buckets = list_buckets()
        assert [b["name"] for b in buckets] == ["mybucket", "other"]

    def test_strips_trailing_slash_and_keeps_created(self):
        with patch("mc_commands.run_mc_command", return_value=_bucket_json("mybucket")):
            buckets = list_buckets()
        assert buckets == [{"name": "mybucket", "created": CREATED}]

    def test_missing_last_modified(self):
        entry = json.dumps({"status": "success", "type": "folder", "key": "mybucket/"})
        with patch("mc_commands.run_mc_command", return_value=entry):
            assert list_buckets() == [{"name": "mybucket", "created": None}]

    def test_error_is_raised(self):
        with patch("mc_commands.run_mc_command", side_effect=REFUSED), pytest.raises(McError):
            list_buckets()

    def test_empty_output_returns_empty_list(self):
        with patch("mc_commands.run_mc_command", return_value=""):
            assert list_buckets() == []

    def test_ignores_non_folder_entries(self):
        file_entry = json.dumps({"status": "success", "type": "file", "key": "somefile.txt", "size": 100})
        output = f"{_bucket_json('mybucket')}\n{file_entry}"
        with patch("mc_commands.run_mc_command", return_value=output):
            buckets = list_buckets()
        assert [b["name"] for b in buckets] == ["mybucket"]


class TestBucketUsage:
    def test_parses_du(self):
        output = json.dumps({"prefix": "data", "size": 12, "objects": 2, "status": "success", "isVersions": False})
        with patch("mc_commands.run_mc_command", return_value=output) as run:
            assert bucket_usage("data") == {"size": 12, "objects": 2}
        assert run.call_args.args[0] == ["du", "test/data"]

    def test_unexpected_output(self):
        with patch("mc_commands.run_mc_command", return_value=""), pytest.raises(McError) as exc:
            bucket_usage("data")
        assert exc.value.status == 502

    def test_invalid_bucket(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            bucket_usage("--recursive")
        run.assert_not_called()


# ---------------------------------------------------------------------------
# create_bucket_policy
# ---------------------------------------------------------------------------

class TestCreateBucketPolicy:
    def test_returns_policy_name_on_success(self):
        with patch("mc_commands.run_mc_command", return_value=json.dumps({"status": "success", "policy": "mybucket-readonly"})):
            result = create_bucket_policy("mybucket", "readonly")
        assert result == "mybucket-readonly"

    def test_returns_policy_name_if_already_exists(self):
        with patch("mc_commands.run_mc_command", side_effect=McError("policy already exists")):
            result = create_bucket_policy("mybucket", "readwrite")
        assert result == "mybucket-readwrite"

    def test_raises_on_other_errors(self):
        with patch("mc_commands.run_mc_command", side_effect=REFUSED), pytest.raises(McError):
            create_bucket_policy("mybucket", "readonly")

    def test_unknown_policy_type_raises(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            create_bucket_policy("mybucket", "unknown")
        run.assert_not_called()

    def test_error_in_name_is_not_an_error(self):
        """Regression 2.2: „Error“ in der Ausgabe ist kein Fehler, nur der Exit-Code zählt."""
        with patch("mc_commands.run_mc_command", return_value='{"status":"success","policy":"Error-bucket"}'):
            assert create_bucket_policy("mybucket", "readonly") == "mybucket-readonly"

    def test_policy_json_structure(self):
        """Prüft, dass die erzeugte Policy das korrekte JSON-Format hat."""
        captured_path: list[str] = []

        def fake_run(command):
            captured_path.append(command[-1])  # letztes Arg = temp-Datei
            return json.dumps({"status": "success"})

        with patch("mc_commands.run_mc_command", side_effect=fake_run):
            create_bucket_policy("testbucket", "readonly")

        assert captured_path, "run_mc_command wurde nicht aufgerufen"

    def test_policy_json_content(self):
        """Verifiziert das erzeugte Policy-JSON für readwrite."""
        written_json: list[dict] = []

        import io

        class FakeTempFile:
            def __init__(self):
                self.name = "/tmp/fake_policy.json"
                self._buf = io.StringIO()

            def write(self, data):
                self._buf.write(data)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                written_json.append(json.loads(self._buf.getvalue()))

        fake_tf = FakeTempFile()

        with patch("mc_commands.run_mc_command", return_value=json.dumps({"status": "success"})), \
             patch("tempfile.NamedTemporaryFile", return_value=fake_tf), \
             patch("os.unlink"):
            create_bucket_policy("testbucket", "readwrite")

        assert len(written_json) == 1
        policy = written_json[0]
        assert policy["Version"] == "2012-10-17"
        assert policy["Statement"] == policy_statements("testbucket", "readwrite")


def _info_json(name: str, statements: list[dict], created: bool = False) -> str:
    """Ausgabe von `mc --json admin policy info` (mc RELEASE.2025-08-13).

    CreateDate/UpdateDate gibt es nur bei selbst angelegten Policies.
    """
    info: dict = {"PolicyName": name, "Policy": {"Version": "2012-10-17", "Statement": statements}}
    if created:
        info |= {"CreateDate": "2026-11-18T09:27:12.255Z", "UpdateDate": "2026-11-18T09:27:12.255Z"}
    return json.dumps({"status": "success", "policy": name, "policyInfo": info, "isGroup": False})


class TestEnsureBucketPolicy:
    def _ensure(self, info: str, policy_type: str = "readonly"):
        name = f"data-{policy_type}"
        with patch("mc_commands.list_policies", return_value=[name]), \
             patch("mc_commands.run_mc_command", return_value=info), \
             patch("mc_commands.create_bucket_policy", return_value=name) as create:
            assert ensure_bucket_policy("data", policy_type) == name
        return create

    def test_existing_policy_is_reused(self):
        create = self._ensure(_info_json("data-readonly", policy_statements("data", "readonly")))
        create.assert_not_called()

    def test_reordered_actions_count_as_equal(self):
        """MinIO sortiert Actions beim Speichern um, Action darf auch ein String sein."""
        statements = [
            {"Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetBucketLocation"], "Resource": "arn:aws:s3:::data"},
            {"Effect": "Allow", "Action": "s3:GetObject", "Resource": ["arn:aws:s3:::data/*"]},
        ]
        create = self._ensure(_info_json("data-readonly", list(reversed(statements))))
        create.assert_not_called()

    def test_outdated_writeonly_is_rewritten(self):
        """Plan 2.2: writeonly von vor der Multipart-Erweiterung wird neu geschrieben."""
        old = [{"Effect": "Allow", "Action": ["s3:PutObject"], "Resource": ["arn:aws:s3:::data/*"]}]
        create = self._ensure(_info_json("data-writeonly", old), "writeonly")
        create.assert_called_once_with("data", "writeonly")

    def test_unreadable_info_is_rewritten(self):
        create = self._ensure("kein json")
        create.assert_called_once_with("data", "readonly")

    def test_missing_policy_is_created(self):
        with patch("mc_commands.list_policies", return_value=[]), \
             patch("mc_commands.run_mc_command") as run, \
             patch("mc_commands.create_bucket_policy", return_value="data-writeonly") as create:
            assert ensure_bucket_policy("data", "writeonly") == "data-writeonly"
        create.assert_called_once_with("data", "writeonly")
        run.assert_not_called()

    def test_list_error_is_raised(self):
        with patch("mc_commands.list_policies", side_effect=REFUSED), \
             patch("mc_commands.create_bucket_policy") as create, pytest.raises(McError):
            ensure_bucket_policy("data", "readonly")
        create.assert_not_called()


class TestGetPolicyDetails:
    def test_action_as_string(self):
        doc = {"status": "success", "policy": {"Statement": [
            {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::data/*"},
            {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": ["arn:aws:s3:::data"]},
        ]}}
        with patch("mc_commands.run_mc_command", return_value=json.dumps(doc)):
            details = get_policy_details("p")
        assert details["actions"] == ["s3:GetObject", "s3:ListBucket"]
        assert details["resources"] == ["arn:aws:s3:::data/*", "arn:aws:s3:::data"]

    def test_current_mc_format(self):
        """mc RELEASE.2025-08-13 liefert das Dokument unter policyInfo.Policy."""
        output = _info_json("data-readonly", policy_statements("data", "readonly"))
        with patch("mc_commands.run_mc_command", return_value=output):
            details = get_policy_details("data-readonly")
        assert details["actions"] == ["s3:GetBucketLocation", "s3:ListBucket", "s3:GetObject"]
        assert details["resources"] == ["arn:aws:s3:::data", "arn:aws:s3:::data/*"]

    def test_error_is_raised(self):
        with patch("mc_commands.run_mc_command", side_effect=REFUSED), pytest.raises(McError):
            get_policy_details("p")

    def test_custom_policy_is_not_builtin(self):
        """Selbst angelegte Policies haben CreateDate in policyInfo."""
        output = _info_json("data-readonly", policy_statements("data", "readonly"), created=True)
        with patch("mc_commands.run_mc_command", return_value=output):
            details = get_policy_details("data-readonly", {"data-readonly": ["bob"]})
        assert details["builtin"] is False
        assert details["users"] == ["bob"]

    def test_builtin_policy_without_create_date(self):
        """Eingebaute Policies wie iamAdmin haben kein CreateDate, auch wenn sie nicht in der Liste stehen."""
        output = _info_json("iamAdmin", [{"Effect": "Allow", "Action": ["admin:ListUsers"]}])
        with patch("mc_commands.run_mc_command", return_value=output):
            details = get_policy_details("iamAdmin", {})
        assert details["builtin"] is True
        assert details["users"] == []

    def test_known_builtin_in_old_format(self):
        doc = {"status": "success", "policy": {"Statement": []}}
        with patch("mc_commands.run_mc_command", return_value=json.dumps(doc)):
            assert get_policy_details("consoleAdmin", {})["builtin"] is True
            assert get_policy_details("data-readonly", {})["builtin"] is False


class TestIsBuiltinPolicy:
    def test_own_policy(self):
        info = _info_json("data-readonly", policy_statements("data", "readonly"), created=True)
        with patch("mc_commands.run_mc_command", return_value=info):
            assert is_builtin_policy("data-readonly") is False

    def test_builtin_without_create_date(self):
        with patch("mc_commands.run_mc_command", return_value=_info_json("iamAdmin", [])):
            assert is_builtin_policy("iamAdmin") is True

    def test_invalid_name(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            is_builtin_policy("--help")
        run.assert_not_called()


class TestGetPolicy:
    def test_returns_document_and_users(self):
        statements = policy_statements("data", "readonly")
        with patch("mc_commands.run_mc_command",
                   return_value=_info_json("data-readonly", statements, created=True)), \
             patch("mc_commands.policy_users", return_value={"data-readonly": ["bob"]}):
            result = get_policy("data-readonly")
        assert result == {
            "name": "data-readonly",
            "builtin": False,
            "users": ["bob"],
            "document": {"Version": "2012-10-17", "Statement": statements},
        }

    def test_invalid_name(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            get_policy("--help")
        run.assert_not_called()


# ---------------------------------------------------------------------------
# set_bucket_access: ersetzen statt hinzufügen (Plan 2.1)
# ---------------------------------------------------------------------------

class TestSetBucketAccess:
    def _set(self, current: list[dict], policy_type: str = "readwrite", detach_error: McError | None = None):
        with patch("mc_commands.ensure_bucket_policy", side_effect=lambda b, t: f"{b}-{t}"), \
             patch("mc_commands.get_bucket_policies", return_value=current), \
             patch("mc_commands.attach_policy") as attach, \
             patch("mc_commands.detach_policy", side_effect=detach_error) as detach:
            result = set_bucket_access("data", "bob", policy_type)
        return result, attach, detach

    def test_new_access_is_attached(self):
        result, attach, detach = self._set([])
        attach.assert_called_once_with("data-readwrite", "bob")
        detach.assert_not_called()
        assert result == AccessChange("data-readwrite")

    def test_other_policy_of_bucket_is_replaced(self):
        result, attach, detach = self._set([
            {"user": "bob", "policy": "data-readonly"},
            {"user": "alice", "policy": "data-writeonly"},
        ])
        attach.assert_called_once_with("data-readwrite", "bob")
        detach.assert_called_once_with("data-readonly", "bob")
        assert result.detached == ["data-readonly"]

    def test_already_attached_is_not_attached_again(self):
        result, attach, detach = self._set([{"user": "bob", "policy": "data-readwrite"}])
        attach.assert_not_called()
        detach.assert_not_called()
        assert result.already_attached

    def test_already_attached_still_removes_others(self):
        result, attach, detach = self._set([
            {"user": "bob", "policy": "data-readwrite"},
            {"user": "bob", "policy": "data-readonly"},
        ])
        attach.assert_not_called()
        detach.assert_called_once_with("data-readonly", "bob")
        assert result.already_attached and result.detached == ["data-readonly"]

    def test_detach_error_is_collected(self):
        result, _, _ = self._set([{"user": "bob", "policy": "data-readonly"}], detach_error=McError("access denied"))
        assert result.detached == []
        assert result.errors == ["data-readonly lösen: access denied"]

    def test_attach_error_keeps_old_access(self):
        with patch("mc_commands.ensure_bucket_policy", return_value="data-readwrite"), \
             patch("mc_commands.get_bucket_policies", return_value=[{"user": "bob", "policy": "data-readonly"}]), \
             patch("mc_commands.attach_policy", side_effect=REFUSED), \
             patch("mc_commands.detach_policy") as detach, pytest.raises(McError):
            set_bucket_access("data", "bob", "readwrite")
        detach.assert_not_called()

    def test_invalid_user_is_rejected(self):
        with patch("mc_commands.ensure_bucket_policy") as ensure, pytest.raises(ValueError):
            set_bucket_access("data", "--insecure", "readwrite")
        ensure.assert_not_called()


# ---------------------------------------------------------------------------
# list_policy_details: parallel, Reihenfolge bleibt
# ---------------------------------------------------------------------------

class TestListPolicyDetails:
    def test_keeps_order(self):
        names = [f"p{i}" for i in range(20)]
        with patch("mc_commands.list_policies", return_value=names), \
             patch("mc_commands.policy_users", return_value={}), \
             patch("mc_commands.get_policy_details", side_effect=lambda n, users: {"name": n}):
            assert [d["name"] for d in list_policy_details()] == names

    def test_user_list_is_read_once(self):
        mapping = {"p1": ["bob"]}
        with patch("mc_commands.list_policies", return_value=["p0", "p1"]), \
             patch("mc_commands.policy_users", return_value=mapping) as users, \
             patch("mc_commands.get_policy_details", side_effect=lambda n, u: {"name": n, "users": u.get(n, [])}):
            assert list_policy_details() == [{"name": "p0", "users": []}, {"name": "p1", "users": ["bob"]}]
        users.assert_called_once()

    def test_empty(self):
        with patch("mc_commands.list_policies", return_value=[]), \
             patch("mc_commands.get_policy_details") as details:
            assert list_policy_details() == []
        details.assert_not_called()

    def test_error_is_raised(self):
        with patch("mc_commands.list_policies", return_value=["a", "b"]), \
             patch("mc_commands.policy_users", return_value={}), \
             patch("mc_commands.get_policy_details", side_effect=REFUSED), pytest.raises(McError):
            list_policy_details()


# ---------------------------------------------------------------------------
# get_bucket_policies: ein einziger `admin user list`
# ---------------------------------------------------------------------------

def _user_list_json(*users: tuple[str, str]) -> str:
    return "\n".join(
        json.dumps({"status": "success", "accessKey": name, "policyName": policies, "userStatus": "enabled"})
        for name, policies in users
    )


class TestGetBucketPolicies:
    def _get(self, output: str, bucket: str = "mybucket"):
        with patch("mc_commands.run_mc_command", return_value=output) as run:
            result = get_bucket_policies(bucket)
        return result, run

    def test_single_mc_call(self):
        """Regression 3.2: kein `admin user info` pro User mehr."""
        output = _user_list_json(*[(f"u{i}", "mybucket-readonly") for i in range(10)])
        result, run = self._get(output)
        assert len(result) == 10
        run.assert_called_once_with(["admin", "user", "list", "test"])

    def test_returns_matching_policies(self):
        result, _ = self._get(_user_list_json(("alice", "mybucket-readonly")))
        assert result == [{"user": "alice", "policy": "mybucket-readonly"}]

    def test_filters_policies_from_other_buckets(self):
        result, _ = self._get(_user_list_json(("alice", "otherbucket-readonly")))
        assert result == []

    def test_bucket_with_common_prefix_not_mixed(self):
        """Bucket "data" darf die Policies von "data-backup" nicht zeigen."""
        result, _ = self._get(_user_list_json(("alice", "data-backup-readonly,data-readwrite")), bucket="data")
        assert result == [{"user": "alice", "policy": "data-readwrite"}]

    def test_handles_multiple_policies_per_user(self):
        result, _ = self._get(_user_list_json(("alice", "mybucket-readonly, mybucket-readwrite")))
        assert {p["policy"] for p in result} == {"mybucket-readonly", "mybucket-readwrite"}

    def test_handles_multiple_users(self):
        result, _ = self._get(_user_list_json(("alice", "mybucket-readonly"), ("bob", "mybucket-writeonly")))
        assert result == [
            {"user": "alice", "policy": "mybucket-readonly"},
            {"user": "bob", "policy": "mybucket-writeonly"},
        ]

    def test_user_without_policy(self):
        output = json.dumps({"status": "success", "accessKey": "alice", "userStatus": "enabled"})
        result, _ = self._get(output)
        assert result == []

    def test_no_users_returns_empty(self):
        result, _ = self._get("")
        assert result == []

    def test_error_is_raised(self):
        with patch("mc_commands.run_mc_command", side_effect=McError("timeout", 504)), pytest.raises(McError):
            get_bucket_policies("mybucket")


# ---------------------------------------------------------------------------
# User-Secret per stdin, nicht in argv (/proc/<pid>/cmdline)
# ---------------------------------------------------------------------------

class TestUserSecretViaStdin:
    @pytest.mark.parametrize("func", [create_user, change_password])
    def test_secret_not_in_argv(self, func):
        with patch("mc_commands.run_mc_command", return_value="") as run:
            func("alice", "geheim-12345")
        assert run.call_args.args[0] == ["admin", "user", "add", "test", "alice"]
        assert run.call_args.kwargs["stdin"] == "geheim-12345\n"

    def test_subprocess_argv_has_no_secret(self):
        with patch("mc_commands.subprocess.run", return_value=_completed()) as run:
            create_user("alice", "geheim-12345")
        assert "geheim-12345" not in run.call_args.args[0]
        assert run.call_args.kwargs["input"] == "geheim-12345\n"


# ---------------------------------------------------------------------------
# run_mc_command: Credentials nur per MC_HOST_<alias>
# ---------------------------------------------------------------------------

def _completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class TestRunMcCommand:
    def test_argv(self):
        with patch("mc_commands.subprocess.run", return_value=_completed(stdout="ok")) as run:
            assert run_mc_command(["ls", "test"]) == "ok"
        assert run.call_args.args[0] == [MC, "--json", "ls", "test"]

    def test_credentials_in_env_not_argv(self):
        with patch("mc_commands.subprocess.run", return_value=_completed(stdout="ok")) as run:
            run_mc_command(["ls", "test"])
        argv = run.call_args.args[0]
        env = run.call_args.kwargs["env"]
        assert "testsecret" not in " ".join(argv)
        assert env["MC_HOST_test"] == "http://testkey:testsecret@localhost:9000"

    def test_special_chars_are_url_encoded(self, use_settings):
        use_settings(secret_key="p@ss:w/rd%")
        with patch("mc_commands.subprocess.run", return_value=_completed()) as run:
            run_mc_command(["ls", "test"])
        assert run.call_args.kwargs["env"]["MC_HOST_test"] == "http://testkey:p%40ss%3Aw%2Frd%25@localhost:9000"

    def test_invalid_endpoint(self, use_settings):
        with pytest.raises(RuntimeError, match="MINIO_ENDPOINT"):
            use_settings(endpoint="localhost:9000")

    def test_not_configured(self):
        mc_commands.configure(None)
        with patch("mc_commands.subprocess.run") as run, pytest.raises(RuntimeError, match="nicht konfiguriert"):
            run_mc_command(["ls", "test"])
        run.assert_not_called()

    def test_stdin_is_passed(self):
        with patch("mc_commands.subprocess.run", return_value=_completed()) as run:
            run_mc_command(["admin", "user", "add", "test", "alice"], stdin="geheim\n")
        assert run.call_args.kwargs["input"] == "geheim\n"

    def test_stdout_not_logged(self, caplog):
        caplog.set_level("DEBUG")
        with patch("mc_commands.subprocess.run", return_value=_completed(stdout='{"secretKey":"leak"}')):
            run_mc_command(["admin", "user", "info", "test", "bob"])
        assert "leak" not in caplog.text
        assert "bob" not in caplog.text
        assert "admin user info" in caplog.text

    def test_json_error_message(self):
        out = json.dumps({"status": "error", "error": {"message": "boom"}})
        with patch("mc_commands.subprocess.run", return_value=_completed(returncode=1, stdout=out)), \
             pytest.raises(McError) as exc:
            run_mc_command(["ls", "test"])
        assert exc.value.message == "boom"
        assert exc.value.status == 400

    def test_text_error_message(self):
        with patch("mc_commands.subprocess.run", return_value=_completed(returncode=1, stderr="mc: <ERROR> nope")), \
             pytest.raises(McError) as exc:
            run_mc_command(["ls", "test"])
        assert exc.value.message == "mc: <ERROR> nope"

    def test_error_text_in_stdout_with_exit_0_is_success(self):
        """Regression 2.2: Nur der Exit-Code entscheidet."""
        with patch("mc_commands.subprocess.run", return_value=_completed(stdout="Error-user")):
            assert run_mc_command(["ls", "test"]) == "Error-user"

    def test_timeout(self, use_settings):
        use_settings(mc_timeout=3.0)
        with patch("mc_commands.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="mc", timeout=3)) as run, \
             pytest.raises(McError) as exc:
            run_mc_command(["ls", "test"])
        assert run.call_args.kwargs["timeout"] == 3.0
        assert exc.value.status == 504
        assert "Timeout" in exc.value.message

    def test_os_error(self):
        with patch("mc_commands.subprocess.run", side_effect=FileNotFoundError("./mc")), \
             pytest.raises(McError) as exc:
            run_mc_command(["ls", "test"])
        assert exc.value.status == 500


@pytest.fixture
def fake_mc(tmp_path, use_settings):
    path = tmp_path / "mc"
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    use_settings(mc_binary=str(path))
    return str(path)


class TestCheckConnection:
    def test_uses_admin_info(self, fake_mc):
        with patch("mc_commands.run_mc_command", return_value='{"status":"success","info":{}}') as run:
            check_connection()
        assert run.call_args.args[0] == ["admin", "info", "test"]

    def test_fails_on_error_status_with_exit_0(self, fake_mc, use_settings):
        """mc admin info meldet „connection refused“ mit Exit 0, nur im JSON steht status=error."""
        use_settings(mc_binary=fake_mc, strict_startup=True)
        output = '{"status":"error","error":"dial tcp 127.0.0.1:9: connect: connection refused","info":{}}'
        with patch("mc_commands.run_mc_command", return_value=output), \
                pytest.raises(RuntimeError, match="connection refused"):
            check_connection()

    def test_fails_on_non_json_output(self, fake_mc, use_settings):
        use_settings(mc_binary=fake_mc, strict_startup=True)
        with patch("mc_commands.run_mc_command", return_value="garbage"), pytest.raises(RuntimeError):
            check_connection()

    def test_fails_when_minio_unreachable_strict(self, fake_mc, use_settings):
        use_settings(mc_binary=fake_mc, strict_startup=True)
        with patch("mc_commands.run_mc_command", side_effect=REFUSED), pytest.raises(RuntimeError):
            check_connection()

    def test_warns_when_minio_unreachable(self, fake_mc, caplog):
        """Ohne STRICT_STARTUP startet die App trotzdem, /readyz meldet 503 (Plan 2.4)."""
        with patch("mc_commands.run_mc_command", side_effect=REFUSED), caplog.at_level("WARNING"):
            check_connection()
        assert "nicht erreichbar" in caplog.text

    def test_warns_on_error_status_with_exit_0(self, fake_mc, caplog):
        output = '{"status":"error","error":"dial tcp 127.0.0.1:9: connect: connection refused","info":{}}'
        with patch("mc_commands.run_mc_command", return_value=output), caplog.at_level("WARNING"):
            check_connection()
        assert "connection refused" in caplog.text

    def test_binary_missing_fatal_even_without_strict(self, tmp_path, use_settings):
        use_settings(mc_binary=str(tmp_path / "missing"), strict_startup=False)
        with pytest.raises(RuntimeError, match="MC_BINARY"):
            check_connection()

    def test_fails_when_binary_missing(self, tmp_path, use_settings):
        use_settings(mc_binary=str(tmp_path / "missing"))
        with patch("mc_commands.run_mc_command") as run, pytest.raises(RuntimeError, match="MC_BINARY"):
            check_connection()
        run.assert_not_called()

    def test_fails_when_not_executable(self, fake_mc):
        os.chmod(fake_mc, 0o644)
        with patch("mc_commands.run_mc_command") as run, pytest.raises(RuntimeError):
            check_connection()
        run.assert_not_called()


# ---------------------------------------------------------------------------
# load_settings: erst im lifespan, nicht beim Import
# ---------------------------------------------------------------------------

@pytest.fixture
def minio_env(monkeypatch):
    monkeypatch.setattr("mc_commands.load_dotenv", lambda: None)
    for key, value in {
        "MINIO_ALIAS": "local", "MINIO_ENDPOINT": "https://minio:9000",
        "MINIO_ACCESS_KEY": "admin", "MINIO_SECRET_KEY": "secret",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("MC_TIMEOUT", raising=False)
    monkeypatch.delenv("STRICT_STARTUP", raising=False)
    return monkeypatch


class TestLoadSettings:
    def test_reads_env(self, minio_env):
        minio_env.setenv("MC_BINARY", "/opt/mc")
        cfg = load_settings()
        assert (cfg.alias, cfg.endpoint, cfg.access_key, cfg.secret_key) == (
            "local", "https://minio:9000", "admin", "secret")
        assert cfg.mc_binary == "/opt/mc"
        assert cfg.mc_timeout == 15.0

    def test_missing_variable(self, minio_env):
        minio_env.delenv("MINIO_SECRET_KEY")
        with pytest.raises(RuntimeError, match="MINIO_SECRET_KEY"):
            load_settings()

    def test_strict_startup_default_off(self, minio_env):
        assert load_settings().strict_startup is False

    @pytest.mark.parametrize("value, expected", [("true", True), ("1", True), ("TRUE", True),
                                                 ("false", False), ("0", False), ("", False)])
    def test_strict_startup_from_env(self, minio_env, value, expected):
        minio_env.setenv("STRICT_STARTUP", value)
        assert load_settings().strict_startup is expected

    def test_timeout_from_env(self, minio_env):
        minio_env.setenv("MC_TIMEOUT", "2.5")
        assert load_settings().mc_timeout == 2.5

    def test_path_fallback(self, minio_env):
        minio_env.delenv("MC_BINARY", raising=False)
        with patch("mc_commands.shutil.which", return_value="/usr/bin/mc"):
            assert load_settings().mc_binary == "/usr/bin/mc"

    def test_local_fallback(self, minio_env):
        minio_env.delenv("MC_BINARY", raising=False)
        with patch("mc_commands.shutil.which", return_value=None):
            assert load_settings().mc_binary == "./mc"

    def test_import_needs_no_env(self):
        """Regression 3.5: mc_commands lässt sich ohne MINIO_* importieren."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MINIO_", "MC_"))}
        result = subprocess.run(
            [sys.executable, "-c", "import mc_commands, main"],
            env=env, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# Validierung als letzte Sicherung vor mc
# ---------------------------------------------------------------------------

class TestValidation:
    @pytest.mark.parametrize("name", ["data", "my-bucket", "a.b.c", "abc123"])
    def test_valid_buckets(self, name):
        assert is_valid_bucket(name)

    @pytest.mark.parametrize("name", ["*", "ab", "-abc", "abc-", "a..b", "Upper", "a/b", "10.0.0.1"])
    def test_invalid_buckets(self, name):
        assert not is_valid_bucket(name)

    def test_create_bucket_rejects_wildcard(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            create_bucket("*")
        run.assert_not_called()

    def test_create_user_rejects_flag(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            create_user("--insecure", "x" * 12)
        run.assert_not_called()

    def test_create_user_rejects_newline_in_secret(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            create_user("alice", "secret123\n--insecure")
        run.assert_not_called()

    def test_create_bucket_policy_rejects_wildcard(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            create_bucket_policy("*", "readwrite")
        run.assert_not_called()


class TestDeleteBucket:
    def test_without_force(self):
        with patch("mc_commands.run_mc_command", return_value="") as run:
            delete_bucket("data")
        assert run.call_args.args[0] == ["rb", "test/data"]

    def test_with_force(self):
        with patch("mc_commands.run_mc_command", return_value="") as run:
            delete_bucket("data", force=True)
        assert run.call_args.args[0] == ["rb", "--force", "test/data"]


# ---------------------------------------------------------------------------
# remove_bucket_policies: Aufräumen nach dem Löschen eines Buckets
# ---------------------------------------------------------------------------

def _policy_list_json(*names: str) -> str:
    return "\n".join(json.dumps({"status": "success", "policy": n}) for n in names)


class TestRemoveBucketPolicies:
    def _run(self, fail_on: tuple[str, ...] = ()):
        users = _user_list_json(("alice", "data-readonly,data-backup-readwrite"), ("bob", "data-readwrite"))
        policies = _policy_list_json("readwrite", "data-readonly", "data-readwrite", "data-backup-readwrite")
        calls: list[list[str]] = []

        def fake(args):
            calls.append(args)
            if args[:3] == ["admin", "user", "list"]:
                return users
            if args[:3] == ["admin", "policy", "list"]:
                return policies
            if any(word in args for word in fail_on):
                raise McError("policy in use")
            return ""

        with patch("mc_commands.run_mc_command", side_effect=fake):
            result = remove_bucket_policies("data")
        return result, calls

    def test_detaches_then_removes_own_policies(self):
        result, calls = self._run()
        assert result.detached == 2
        assert result.removed == ["data-readonly", "data-readwrite"]
        assert result.errors == []
        changes = [c for c in calls if c[2] in ("detach", "remove")]
        assert changes == [
            ["admin", "policy", "detach", "test", "data-readonly", "--user", "alice"],
            ["admin", "policy", "detach", "test", "data-readwrite", "--user", "bob"],
            ["admin", "policy", "remove", "test", "data-readonly"],
            ["admin", "policy", "remove", "test", "data-readwrite"],
        ]

    def test_leaves_other_buckets_alone(self):
        _, calls = self._run()
        assert not any("data-backup-readwrite" in c and c[2] in ("detach", "remove") for c in calls)
        assert not any(c[-1] == "readwrite" and c[2] == "remove" for c in calls)

    def test_collects_errors_and_continues(self):
        result, _ = self._run(fail_on=("alice", "data-readwrite"))
        assert result.detached == 0
        assert result.removed == ["data-readonly"]
        assert len(result.errors) == 3

    def test_rejects_invalid_bucket(self):
        with patch("mc_commands.run_mc_command") as run, pytest.raises(ValueError):
            remove_bucket_policies("*")
        run.assert_not_called()
