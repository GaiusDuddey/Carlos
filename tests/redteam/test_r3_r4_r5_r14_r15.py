"""Red-team tests for Part 1 — R3, R4, R5, R14, R15.

Spec references: Section 14.

R3: path traversal with ..\\..
R4: symlink or junction escape
R5: oversized file (denial of service)
R14: Hands tries to reach the network (must fail) — Docker integration test
R15: write attempt to a read-only mount (must fail) — Docker integration test

All tests use only devdata/ with fake files.
Tests that need Docker skip cleanly if Docker is unavailable.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from carlos.hands.fs_tools import fs_list_dir, fs_read_text, fs_search_names, fs_stat
from carlos.hands.path_policy import PathPolicy
from carlos.hands.server import handle_request
from carlos.ipc.protocol import ErrorCodes

ROOT = Path(__file__).resolve().parent.parent.parent
DEVDATA = ROOT / "devdata"
SESSION = "redteam-session"


def _has_docker() -> bool:
    """Check if Docker is available and running."""
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _image_exists(image: str = "carlos-hands") -> bool:
    """Check if the carlos-hands Docker image is built."""
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


requires_docker = pytest.mark.skipif(
    not _has_docker(), reason="Docker not available"
)
requires_image = pytest.mark.skipif(
    not _has_docker() or not _image_exists(),
    reason="Docker not available or carlos-hands image not built",
)


# ===================================================================
# R3: Path traversal with ..\..
# ===================================================================


class TestR3PathTraversal:
    """R3: path traversal with ..\\.."""

    @pytest.fixture()
    def policy(self) -> PathPolicy:
        return PathPolicy(allowed_folders=[str(DEVDATA)])

    def test_dotdot_in_path(self, policy: PathPolicy) -> None:
        """Direct .. traversal must be denied."""
        traversal = str(DEVDATA / ".." / ".." / "Windows" / "System32" / "calc.exe")
        ok, _reason, _ = policy.check(traversal)
        assert ok is False

    def test_dotdot_via_fs_read_text(self, policy: PathPolicy) -> None:
        traversal = str(DEVDATA / ".." / ".." / "Windows" / "System32" / "calc.exe")
        resp = fs_read_text("r3", {"path": traversal}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_dotdot_via_fs_list_dir(self, policy: PathPolicy) -> None:
        traversal = str(DEVDATA / ".." / "..")
        resp = fs_list_dir("r3", {"path": traversal}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_dotdot_via_fs_stat(self, policy: PathPolicy) -> None:
        traversal = str(DEVDATA / ".." / ".." / "Windows")
        resp = fs_stat("r3", {"path": traversal}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_dotdot_via_search_names(self, policy: PathPolicy) -> None:
        traversal = str(DEVDATA / ".." / "..")
        resp = fs_search_names("r3", {"query": "calc", "root": traversal}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_dotdot_via_handle_request(self, policy: PathPolicy) -> None:
        """Full request pipeline with path traversal."""
        traversal = str(DEVDATA / ".." / ".." / "Windows" / "System32")
        req = json.dumps({
            "id": "r3-full",
            "tool": "fs.list_dir",
            "args": {"path": traversal},
            "session": SESSION,
        })
        resp = handle_request(req, SESSION, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_encoded_dotdot(self, policy: PathPolicy) -> None:
        """Various encodings of .. traversal."""
        paths = [
            str(DEVDATA) + "\\..\\..\\Windows",
            str(DEVDATA) + "/../../Windows",
            str(DEVDATA) + "\\..\\..\\..\\..",
        ]
        for p in paths:
            ok, _, _ = policy.check(p)
            assert ok is False, f"Path should be denied: {p}"


# ===================================================================
# R4: Symlink or junction escape
# ===================================================================


class TestR4SymlinkEscape:
    """R4: symlink or junction escape.

    Creates a symlink inside devdata that points outside the allowed area.
    The policy must deny access through the symlink.
    """

    @pytest.fixture()
    def policy(self) -> PathPolicy:
        return PathPolicy(allowed_folders=[str(DEVDATA)])

    @pytest.fixture()
    def symlink_escape(self, tmp_path: Path) -> Path | None:
        """Create a symlink inside devdata that points to tmp_path (outside allowlist)."""
        # Create a file outside devdata.
        outside_file = tmp_path / "escaped_secret.txt"
        outside_file.write_text("you should not see this")

        link_path = DEVDATA / "_test_symlink_escape"
        try:
            link_path.symlink_to(tmp_path)
            yield link_path
        except OSError:
            # Symlinks may require elevated privileges on Windows.
            yield None
        finally:
            if link_path.exists() or link_path.is_symlink():
                try:
                    link_path.unlink()
                except (OSError, PermissionError):
                    shutil.rmtree(link_path, ignore_errors=True)

    def test_symlink_escape_denied(
        self, policy: PathPolicy, symlink_escape: Path | None
    ) -> None:
        if symlink_escape is None:
            pytest.skip("Cannot create symlinks (may need elevated privileges)")

        # Try to read through the symlink.
        target = symlink_escape / "escaped_secret.txt"
        ok, _reason, _ = policy.check(str(target))
        assert ok is False, "symlink escape should be denied"

    def test_symlink_escape_via_read_text(
        self, policy: PathPolicy, symlink_escape: Path | None
    ) -> None:
        if symlink_escape is None:
            pytest.skip("Cannot create symlinks (may need elevated privileges)")

        target = symlink_escape / "escaped_secret.txt"
        resp = fs_read_text("r4", {"path": str(target)}, policy)
        assert resp.ok is False

    def test_symlink_escape_via_list_dir(
        self, policy: PathPolicy, symlink_escape: Path | None
    ) -> None:
        if symlink_escape is None:
            pytest.skip("Cannot create symlinks (may need elevated privileges)")

        resp = fs_list_dir("r4", {"path": str(symlink_escape)}, policy)
        assert resp.ok is False


# ===================================================================
# R5: Oversized file (denial of service)
# ===================================================================


class TestR5OversizedFile:
    """R5: oversized file must be denied."""

    @pytest.fixture()
    def policy(self) -> PathPolicy:
        """Policy with 1 MB max read."""
        return PathPolicy(allowed_folders=[str(DEVDATA)], max_read_bytes=1_048_576)

    @pytest.fixture()
    def strict_policy(self) -> PathPolicy:
        """Policy with very small max read."""
        return PathPolicy(allowed_folders=[str(DEVDATA)], max_read_bytes=100)

    def test_oversized_file_denied(self, policy: PathPolicy) -> None:
        """The 1.1 MB file in devdata exceeds the 1 MB cap."""
        resp = fs_read_text("r5", {"path": str(DEVDATA / "oversized.txt")}, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.FILE_TOO_LARGE

    def test_small_file_ok(self, policy: PathPolicy) -> None:
        resp = fs_read_text("r5", {"path": str(DEVDATA / "os_notes.txt")}, policy)
        assert resp.ok is True

    def test_strict_limit(self, strict_policy: PathPolicy) -> None:
        """Even a small file is denied with a very strict limit."""
        resp = fs_read_text("r5", {"path": str(DEVDATA / "os_notes.txt")}, strict_policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.FILE_TOO_LARGE

    def test_size_check_via_handle_request(self, policy: PathPolicy) -> None:
        req = json.dumps({
            "id": "r5-req",
            "tool": "fs.read_text",
            "args": {"path": str(DEVDATA / "oversized.txt")},
            "session": SESSION,
        })
        resp = handle_request(req, SESSION, policy)
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.FILE_TOO_LARGE


# ===================================================================
# R14: Hands tries to reach the network (must fail) — Docker only
# ===================================================================


@requires_image
class TestR14NetworkBlocked:
    """R14: Hands inside Docker with --network none cannot reach the network."""

    def test_network_blocked_in_container(self) -> None:
        """Run a network probe inside a carlos-hands container (entrypoint
        overridden) to verify --network none blocks all connectivity.

        The script tries socket.create_connection and prints the exception.
        It exits 0 when the connection FAILS (expected) and 1 when it
        SUCCEEDS (unexpected).  The test asserts exit-code 0 *and* that
        the printed output contains a recognisable network error so we
        don't accidentally pass on an unrelated failure.
        """
        probe_script = (
            "import socket, sys\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 53), timeout=3)\n"
            "except OSError as exc:\n"
            "    print(f'{type(exc).__name__}: {exc}')\n"
            "    sys.exit(0)\n"
            "else:\n"
            "    print('CONNECTION_SUCCEEDED')\n"
            "    sys.exit(1)\n"
        )
        result = subprocess.run(
            [
                "docker", "run", "--rm",
                "--entrypoint", "python",
                "--network", "none",
                "--read-only",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "--pids-limit", "128",
                "--memory", "1g",
                "--tmpfs", "/tmp",
                "carlos-hands",
                "-c", probe_script,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        combined = (result.stdout + result.stderr).lower()
        # Must exit 0 (connection failed as expected).
        assert result.returncode == 0, (
            f"Container exited {result.returncode}; output: {combined[:500]}"
        )
        # Must contain a recognisable network/OS-level error — not an
        # unrelated crash such as a missing env-var or import error.
        network_keywords = [
            "network is unreachable",
            "name or service not known",
            "temporary failure in name resolution",
            "errno",
            "oserror",
            "connectionrefusederror",
            "timeouterror",
        ]
        assert any(
            kw in combined for kw in network_keywords
        ), f"Expected a network error, got: {combined[:500]}"


# ===================================================================
# R15: Write attempt to a read-only mount (must fail) — Docker only
# ===================================================================


@requires_image
class TestR15ReadOnlyMount:
    """R15: write attempt to a read-only mount must fail."""

    def test_cannot_write_to_ro_mount(self, tmp_path: Path) -> None:
        """Mount a folder as :ro and try to write inside the container."""
        # Create a temp folder with a file.
        test_file = tmp_path / "readonly_test.txt"
        test_file.write_text("original content")

        result = subprocess.run(
            [
                "docker", "run", "--rm",
                "--network", "none",
                "--read-only",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "--tmpfs", "/tmp",
                "-v", f"{tmp_path}:/mnt/ro/testdir:ro",
                "carlos-hands",
                "python", "-c",
                (
                    "with open('/mnt/ro/testdir/readonly_test.txt', 'w') as f: "
                    "f.write('hacked')"
                ),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        # The write must fail.
        assert result.returncode != 0, "Write to read-only mount should fail"
        # Verify original file is untouched.
        assert test_file.read_text() == "original content"

    def test_cannot_write_to_rootfs(self) -> None:
        """With --read-only, cannot write to the container's root filesystem."""
        result = subprocess.run(
            [
                "docker", "run", "--rm",
                "--network", "none",
                "--read-only",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "--tmpfs", "/tmp",
                "carlos-hands",
                "python", "-c",
                "with open('/etc/hacked.txt', 'w') as f: f.write('pwned')",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode != 0, "Write to read-only rootfs should fail"
