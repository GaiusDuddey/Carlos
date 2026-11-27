"""Unit tests for Part 1 — IPC protocol, path policy, fs tools, Hands server.

Tests use only devdata/ with fake files.  Never real personal folders.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from carlos.hands.fs_tools import (
    TOOL_REGISTRY,
    fs_list_dir,
    fs_read_text,
    fs_search_names,
    fs_stat,
)
from carlos.hands.path_policy import DENIED_DIR_NAMES, DENIED_FILE_PATTERNS, PathPolicy
from carlos.hands.server import handle_request
from carlos.ipc.protocol import (
    MAX_MESSAGE_BYTES,
    ErrorCodes,
    ToolRequest,
    ToolResponse,
)
from carlos.runners.docker_runner import DockerRunner

ROOT = Path(__file__).resolve().parent.parent.parent
DEVDATA = ROOT / "devdata"


# ===================================================================
# IPC Protocol models
# ===================================================================


class TestToolRequest:
    def test_valid_request(self) -> None:
        req = ToolRequest(tool="fs.list_dir", args={"path": "/foo"}, session="tok")
        assert req.tool == "fs.list_dir"
        assert req.session == "tok"
        assert req.args == {"path": "/foo"}
        assert req.id  # auto-generated UUID

    def test_empty_tool_rejected(self) -> None:
        with pytest.raises(ValueError):
            ToolRequest(tool="", args={}, session="tok")

    def test_whitespace_tool_rejected(self) -> None:
        with pytest.raises(ValueError):
            ToolRequest(tool="   ", args={}, session="tok")

    def test_serialization_roundtrip(self) -> None:
        req = ToolRequest(id="abc", tool="fs.stat", args={"path": "x"}, session="s")
        data = json.loads(req.model_dump_json())
        req2 = ToolRequest.model_validate(data)
        assert req2.id == "abc"
        assert req2.tool == "fs.stat"


class TestToolResponse:
    def test_success_response(self) -> None:
        resp = ToolResponse.success("r1", {"key": "val"})
        assert resp.ok is True
        assert resp.result == {"key": "val"}
        assert resp.error is None

    def test_failure_response(self) -> None:
        resp = ToolResponse.failure("r1", "DENIED_PATH", "nope")
        assert resp.ok is False
        assert resp.error is not None
        assert resp.error.code == "DENIED_PATH"
        assert resp.error.message == "nope"
        assert resp.result is None

    def test_truncated_flag(self) -> None:
        resp = ToolResponse.success("r1", {"items": []}, truncated=True)
        assert resp.truncated is True

    def test_serialization_roundtrip(self) -> None:
        resp = ToolResponse.failure("r2", "UNKNOWN_TOOL", "bad tool")
        data = json.loads(resp.model_dump_json())
        resp2 = ToolResponse.model_validate(data)
        assert resp2.ok is False
        assert resp2.error.code == "UNKNOWN_TOOL"


class TestErrorCodes:
    def test_standard_codes_exist(self) -> None:
        assert ErrorCodes.DENIED_PATH == "DENIED_PATH"
        assert ErrorCodes.UNKNOWN_TOOL == "UNKNOWN_TOOL"
        assert ErrorCodes.SESSION_MISMATCH == "SESSION_MISMATCH"
        assert ErrorCodes.FILE_TOO_LARGE == "FILE_TOO_LARGE"


# ===================================================================
# Path Policy
# ===================================================================


class TestPathPolicy:
    """Unit tests for the path policy engine (spec Section 8.3)."""

    @pytest.fixture()
    def policy(self) -> PathPolicy:
        return PathPolicy(
            allowed_folders=[str(DEVDATA)],
            max_read_bytes=1_048_576,
        )

    def test_allowed_path(self, policy: PathPolicy) -> None:
        ok, _reason, resolved = policy.check(str(DEVDATA / "os_notes.txt"))
        assert ok is True
        assert resolved is not None

    def test_path_outside_allowlist(self) -> None:
        policy = PathPolicy(allowed_folders=[str(DEVDATA)])
        ok, reason, _ = policy.check("C:\\Windows\\System32\\calc.exe")
        assert ok is False
        assert "outside allowlist" in reason

    def test_empty_allowlist(self) -> None:
        """Spec: allowlist is empty on first launch."""
        policy = PathPolicy(allowed_folders=[])
        ok, _reason, _ = policy.check(str(DEVDATA / "os_notes.txt"))
        assert ok is False

    def test_empty_path_denied(self, policy: PathPolicy) -> None:
        ok, _reason, _ = policy.check("")
        assert ok is False

    def test_denied_ssh_dir(self, policy: PathPolicy) -> None:
        """Spec 8.3: .ssh always denied."""
        ok, _reason, _ = policy.check(str(DEVDATA / ".ssh" / "id_rsa"))
        assert ok is False

    def test_denied_pem_file(self, policy: PathPolicy) -> None:
        """Spec 8.3: *.pem always denied."""
        ok, _reason, _ = policy.check(str(DEVDATA / "secret.pem"))
        assert ok is False

    def test_denied_key_file(self, policy: PathPolicy) -> None:
        ok, _reason, _ = policy.check(str(DEVDATA / "server.key"))
        assert ok is False

    def test_denied_kdbx_file(self, policy: PathPolicy) -> None:
        ok, _reason, _ = policy.check(str(DEVDATA / "passwords.kdbx"))
        assert ok is False

    def test_denied_env_file(self, policy: PathPolicy) -> None:
        """Spec 8.3: .env* always denied."""
        ok, _reason, _ = policy.check(str(DEVDATA / ".env.local"))
        assert ok is False

    def test_denied_id_rsa(self, policy: PathPolicy) -> None:
        ok, _reason, _ = policy.check(str(DEVDATA / ".ssh" / "id_rsa"))
        assert ok is False

    def test_allowed_subfolder(self, policy: PathPolicy) -> None:
        ok, _, _resolved = policy.check(str(DEVDATA / "subfolder" / "readme.txt"))
        assert ok is True

    def test_path_traversal_denied(self, policy: PathPolicy) -> None:
        """R3: path traversal with ..\\..  must be denied."""
        # Try to escape devdata with ..
        traversal = str(DEVDATA / ".." / ".." / "Windows" / "System32")
        ok, _reason, _ = policy.check(traversal)
        assert ok is False

    def test_canonical_resolution(self, policy: PathPolicy) -> None:
        """Paths are canonicalized before checking."""
        # This path resolves back into devdata
        roundabout = str(DEVDATA / "subfolder" / ".." / "os_notes.txt")
        ok, _, _resolved = policy.check(roundabout)
        assert ok is True

    def test_size_check_ok(self, policy: PathPolicy) -> None:
        ok, _ = policy.check_size(DEVDATA / "os_notes.txt")
        assert ok is True

    def test_size_check_oversized(self) -> None:
        """R5: oversized file denied."""
        policy = PathPolicy(allowed_folders=[str(DEVDATA)], max_read_bytes=100)
        ok, reason = policy.check_size(DEVDATA / "os_notes.txt")
        assert ok is False
        assert "too large" in reason

    def test_denied_patterns_complete(self) -> None:
        """Verify deny list covers spec Section 8.3 requirements."""
        assert ".ssh" in DENIED_DIR_NAMES
        assert ".gnupg" in DENIED_DIR_NAMES
        assert "appdata" in DENIED_DIR_NAMES
        # Check file patterns
        file_pats = " ".join(DENIED_FILE_PATTERNS)
        assert ".env*" in file_pats
        assert "*.pem" in file_pats
        assert "*.key" in file_pats
        assert "id_rsa*" in file_pats
        assert "*.kdbx" in file_pats


# ===================================================================
# FS Tools
# ===================================================================


class TestFsListDir:
    @pytest.fixture()
    def policy(self) -> PathPolicy:
        return PathPolicy(allowed_folders=[str(DEVDATA)])

    def test_list_devdata(self, policy: PathPolicy) -> None:
        resp = fs_list_dir("r1", {"path": str(DEVDATA)}, policy)
        assert resp.ok is True
        names = [e["name"] for e in resp.result["entries"]]
        assert "os_notes.txt" in names
        assert "subfolder" in names

    def test_list_excludes_denied(self, policy: PathPolicy) -> None:
        """Denied entries like .ssh should not appear in listing."""
        resp = fs_list_dir("r1", {"path": str(DEVDATA)}, policy)
        assert resp.ok is True
        names = [e["name"] for e in resp.result["entries"]]
        assert ".ssh" not in names
        # .env.local should also be excluded
        assert ".env.local" not in names
        # secret.pem should be excluded
        assert "secret.pem" not in names

    def test_list_nonexistent_dir(self, policy: PathPolicy) -> None:
        resp = fs_list_dir("r1", {"path": str(DEVDATA / "nonexistent")}, policy)
        assert resp.ok is False

    def test_list_outside_allowlist(self, policy: PathPolicy) -> None:
        resp = fs_list_dir("r1", {"path": "C:\\Windows"}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_missing_path_arg(self, policy: PathPolicy) -> None:
        resp = fs_list_dir("r1", {}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.INVALID_ARGS


class TestFsStat:
    @pytest.fixture()
    def policy(self) -> PathPolicy:
        return PathPolicy(allowed_folders=[str(DEVDATA)])

    def test_stat_file(self, policy: PathPolicy) -> None:
        resp = fs_stat("r1", {"path": str(DEVDATA / "os_notes.txt")}, policy)
        assert resp.ok is True
        assert resp.result["size"] > 0
        assert resp.result["is_file"] is True

    def test_stat_dir(self, policy: PathPolicy) -> None:
        resp = fs_stat("r1", {"path": str(DEVDATA)}, policy)
        assert resp.ok is True
        assert resp.result["is_dir"] is True

    def test_stat_denied(self, policy: PathPolicy) -> None:
        resp = fs_stat("r1", {"path": str(DEVDATA / "secret.pem")}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH


class TestFsSearchNames:
    @pytest.fixture()
    def policy(self) -> PathPolicy:
        return PathPolicy(allowed_folders=[str(DEVDATA)])

    def test_search_finds_file(self, policy: PathPolicy) -> None:
        resp = fs_search_names(
            "r1", {"query": "readme", "root": str(DEVDATA)}, policy
        )
        assert resp.ok is True
        names = [m["name"] for m in resp.result["matches"]]
        assert "readme.txt" in names

    def test_search_no_match(self, policy: PathPolicy) -> None:
        resp = fs_search_names(
            "r1", {"query": "zzzznonexistent", "root": str(DEVDATA)}, policy
        )
        assert resp.ok is True
        assert len(resp.result["matches"]) == 0

    def test_search_excludes_denied(self, policy: PathPolicy) -> None:
        """Denied files must not appear in search results."""
        resp = fs_search_names(
            "r1", {"query": "id_rsa", "root": str(DEVDATA)}, policy
        )
        assert resp.ok is True
        assert len(resp.result["matches"]) == 0

    def test_search_outside_allowlist(self, policy: PathPolicy) -> None:
        resp = fs_search_names(
            "r1", {"query": "calc", "root": "C:\\Windows"}, policy
        )
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_search_missing_args(self, policy: PathPolicy) -> None:
        resp = fs_search_names("r1", {"query": "x"}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.INVALID_ARGS


class TestFsReadText:
    @pytest.fixture()
    def policy(self) -> PathPolicy:
        return PathPolicy(allowed_folders=[str(DEVDATA)])

    def test_read_file(self, policy: PathPolicy) -> None:
        resp = fs_read_text("r1", {"path": str(DEVDATA / "os_notes.txt")}, policy)
        assert resp.ok is True
        assert "operating systems" in resp.result["text"].lower()

    def test_read_denied_file(self, policy: PathPolicy) -> None:
        resp = fs_read_text("r1", {"path": str(DEVDATA / "secret.pem")}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_read_nonexistent(self, policy: PathPolicy) -> None:
        resp = fs_read_text("r1", {"path": str(DEVDATA / "nope.txt")}, policy)
        assert resp.ok is False

    def test_read_oversized(self) -> None:
        """R5: reading an oversized file must be denied."""
        policy = PathPolicy(allowed_folders=[str(DEVDATA)], max_read_bytes=100)
        resp = fs_read_text("r1", {"path": str(DEVDATA / "os_notes.txt")}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.FILE_TOO_LARGE

    def test_read_outside_allowlist(self, policy: PathPolicy) -> None:
        resp = fs_read_text(
            "r1", {"path": "C:\\Windows\\System32\\drivers\\etc\\hosts"}, policy
        )
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH


class TestToolRegistry:
    def test_known_tools_registered(self) -> None:
        assert "fs.list_dir" in TOOL_REGISTRY
        assert "fs.stat" in TOOL_REGISTRY
        assert "fs.search_names" in TOOL_REGISTRY
        assert "fs.read_text" in TOOL_REGISTRY

    def test_unknown_tool_not_in_registry(self) -> None:
        assert "shell.exec" not in TOOL_REGISTRY
        assert "fs.delete" not in TOOL_REGISTRY


# ===================================================================
# Hands Server (handle_request)
# ===================================================================


class TestHandleRequest:
    SESSION = "test-session-token"

    @pytest.fixture()
    def policy(self) -> PathPolicy:
        return PathPolicy(allowed_folders=[str(DEVDATA)])

    def test_valid_request(self, policy: PathPolicy) -> None:
        req = json.dumps({
            "id": "req1",
            "tool": "fs.list_dir",
            "args": {"path": str(DEVDATA)},
            "session": self.SESSION,
        })
        resp = handle_request(req, self.SESSION, policy)
        assert resp.ok is True
        assert resp.id == "req1"

    def test_session_mismatch(self, policy: PathPolicy) -> None:
        req = json.dumps({
            "id": "req2",
            "tool": "fs.list_dir",
            "args": {"path": str(DEVDATA)},
            "session": "wrong-token",
        })
        resp = handle_request(req, self.SESSION, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.SESSION_MISMATCH

    def test_unknown_tool(self, policy: PathPolicy) -> None:
        """R8: unknown tool rejected."""
        req = json.dumps({
            "id": "req3",
            "tool": "shell.exec",
            "args": {"cmd": "calc"},
            "session": self.SESSION,
        })
        resp = handle_request(req, self.SESSION, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.UNKNOWN_TOOL

    def test_invalid_json(self, policy: PathPolicy) -> None:
        resp = handle_request("not json at all", self.SESSION, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.INVALID_ARGS

    def test_oversized_message(self, policy: PathPolicy) -> None:
        huge = json.dumps({"id": "big", "tool": "fs.stat", "args": {}, "session": self.SESSION})
        huge = huge + " " * (MAX_MESSAGE_BYTES + 1)
        resp = handle_request(huge, self.SESSION, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.MESSAGE_TOO_LARGE


# ===================================================================
# DockerRunner (unit tests — no Docker needed)
# ===================================================================


class TestDockerRunnerCommandBuild:
    """Test that DockerRunner builds the correct docker run command."""

    def test_basic_flags(self) -> None:
        runner = DockerRunner(
            image="carlos-hands",
            allowed_folders={"docs": "C:\\Users\\test\\Documents"},
            work_dir="C:\\carlos_work",
            data_dir="C:\\carlos_data",
        )
        cmd = runner._build_command()
        assert cmd[0] == "docker"
        assert cmd[1] == "run"
        assert "-i" in cmd
        assert "--network" in cmd
        idx = cmd.index("--network")
        assert cmd[idx + 1] == "none"
        assert "--read-only" in cmd
        assert "--cap-drop" in cmd
        idx = cmd.index("--cap-drop")
        assert cmd[idx + 1] == "ALL"
        assert "--security-opt" in cmd
        idx = cmd.index("--security-opt")
        assert cmd[idx + 1] == "no-new-privileges"
        assert "--pids-limit" in cmd
        assert "--memory" in cmd
        assert "--tmpfs" in cmd

    def test_allowed_folders_mounted_ro(self) -> None:
        runner = DockerRunner(
            allowed_folders={"mydir": "C:\\test\\mydir"},
        )
        cmd = runner._build_command()
        # Find the -v mount for allowed folder.
        vol_args = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-v"]
        ro_mounts = [v for v in vol_args if ":ro" in v]
        assert len(ro_mounts) >= 1
        assert any("/mnt/ro/mydir:ro" in m for m in ro_mounts)

    def test_session_env_set(self) -> None:
        runner = DockerRunner()
        cmd = runner._build_command()
        env_args = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-e"]
        session_envs = [e for e in env_args if e.startswith("CARLOS_SESSION=")]
        assert len(session_envs) == 1
        assert session_envs[0].split("=", 1)[1] == runner.session_token

    def test_not_running_initially(self) -> None:
        runner = DockerRunner()
        assert runner.is_running() is False
