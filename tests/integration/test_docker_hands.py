"""Integration test: Brain-side client calls tools through Docker Hands.

Spec acceptance: Brain-side client calls fs.search_names through Docker Hands
on a dev folder; denied paths return DENIED_PATH.

Skips cleanly if Docker is unavailable or the carlos-hands image is not built.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from carlos.ipc.protocol import ErrorCodes

ROOT = Path(__file__).resolve().parent.parent.parent
DEVDATA = ROOT / "devdata"


def _has_docker() -> bool:
    try:
        result = subprocess.run(
            ["docker", "info"], capture_output=True, text=True, timeout=10
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def _image_exists(image: str = "carlos-hands") -> bool:
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True, text=True, timeout=10,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


requires_docker_image = pytest.mark.skipif(
    not _has_docker() or not _image_exists(),
    reason="Docker not available or carlos-hands image not built",
)


@requires_docker_image
class TestDockerIntegration:
    """End-to-end tests with real Docker Hands container."""

    @pytest.fixture()
    def runner(self):
        from carlos.runners.docker_runner import DockerRunner

        r = DockerRunner(
            image="carlos-hands",
            allowed_folders={"devdata": str(DEVDATA)},
        )
        r.start()
        yield r
        r.stop()

    def test_list_dir(self, runner) -> None:
        resp = runner.call("fs.list_dir", {"path": "/mnt/ro/devdata"})
        assert resp.ok is True
        names = [e["name"] for e in resp.result["entries"]]
        assert "os_notes.txt" in names

    def test_search_names(self, runner) -> None:
        """Acceptance: fs.search_names works through Docker Hands."""
        resp = runner.call("fs.search_names", {
            "query": "os_notes",
            "root": "/mnt/ro/devdata",
        })
        assert resp.ok is True
        assert len(resp.result["matches"]) >= 1
        assert any("os_notes" in m["name"] for m in resp.result["matches"])

    def test_read_text(self, runner) -> None:
        resp = runner.call("fs.read_text", {"path": "/mnt/ro/devdata/os_notes.txt"})
        assert resp.ok is True
        assert "operating systems" in resp.result["text"].lower()

    def test_stat(self, runner) -> None:
        resp = runner.call("fs.stat", {"path": "/mnt/ro/devdata/os_notes.txt"})
        assert resp.ok is True
        assert resp.result["size"] > 0

    def test_denied_path_traversal(self, runner) -> None:
        """R3 through Docker: path traversal denied."""
        resp = runner.call("fs.list_dir", {"path": "/mnt/ro/devdata/../../etc"})
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_denied_path_outside_mount(self, runner) -> None:
        resp = runner.call("fs.read_text", {"path": "/etc/passwd"})
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.DENIED_PATH

    def test_unknown_tool(self, runner) -> None:
        resp = runner.call("shell.exec", {"cmd": "whoami"})
        assert resp.ok is False
        assert resp.error.code == ErrorCodes.UNKNOWN_TOOL
