"""Runner interface and DockerRunner for Hands.

Spec references: Section 4.2.

DockerRunner starts Hands with exactly:
  docker run -i --network none --read-only --cap-drop ALL
    --security-opt no-new-privileges --pids-limit 128 --memory 1g
    --tmpfs /tmp
    -v <allowed>:/mnt/ro/<name>:ro
    -v <work>:/work -v <data>:/data
"""

from __future__ import annotations

import abc
import subprocess
import uuid
from pathlib import Path
from typing import Any

from carlos.ipc.protocol import ToolRequest, ToolResponse


class HandsRunner(abc.ABC):
    """Abstract interface for starting and communicating with Hands."""

    @abc.abstractmethod
    def start(self) -> None:
        """Start the Hands process."""

    @abc.abstractmethod
    def call(self, tool: str, args: dict[str, Any]) -> ToolResponse:
        """Send a tool request and return the response."""

    @abc.abstractmethod
    def stop(self) -> None:
        """Stop the Hands process."""

    @abc.abstractmethod
    def is_running(self) -> bool:
        """Return True if Hands is currently running."""


class DockerRunner(HandsRunner):
    """Runs Hands inside a Docker container with strict isolation.

    Container flags (from spec Section 4.2):
      --network none          : no network access
      --read-only             : read-only root filesystem
      --cap-drop ALL          : drop all Linux capabilities
      --security-opt no-new-privileges : prevent privilege escalation
      --pids-limit 128        : limit number of processes
      --memory 1g             : memory limit
      --tmpfs /tmp            : writable tmpfs for temp files
      -v <folder>:/mnt/ro/<name>:ro : allowed folders read-only
      -v <work>:/work         : writable work folder
      -v <data>:/data         : writable data folder
    """

    def __init__(
        self,
        image: str = "carlos-hands",
        allowed_folders: dict[str, str] | None = None,
        work_dir: str | None = None,
        data_dir: str | None = None,
        memory_limit: str = "1g",
        pids_limit: int = 128,
    ) -> None:
        self._image = image
        self._allowed = allowed_folders or {}  # {name: host_path}
        self._work_dir = work_dir
        self._data_dir = data_dir
        self._memory_limit = memory_limit
        self._pids_limit = pids_limit
        self._session = str(uuid.uuid4())
        self._proc: subprocess.Popen[str] | None = None

    @property
    def session_token(self) -> str:
        return self._session

    def _build_command(self) -> list[str]:
        cmd = [
            "docker", "run",
            "-i",                       # interactive (stdin open)
            "--rm",                     # clean up container on exit
            "--network", "none",        # R14: no network
            "--read-only",              # R15: read-only rootfs
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", str(self._pids_limit),
            "--memory", self._memory_limit,
            "--tmpfs", "/tmp",
            "-e", f"CARLOS_SESSION={self._session}",
        ]

        # Mount allowed folders as read-only.
        for name, host_path in self._allowed.items():
            resolved = str(Path(host_path).resolve())
            cmd.extend(["-v", f"{resolved}:/mnt/ro/{name}:ro"])

        # Mount work and data as writable.
        if self._work_dir:
            cmd.extend(["-v", f"{self._work_dir}:/work"])
        if self._data_dir:
            cmd.extend(["-v", f"{self._data_dir}:/data"])

        cmd.append(self._image)
        return cmd

    def start(self) -> None:
        """Start the Docker container running the Hands server."""
        if self._proc is not None and self._proc.poll() is None:
            return  # Already running.

        cmd = self._build_command()
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,  # line buffered
        )

    def call(self, tool: str, args: dict[str, Any]) -> ToolResponse:
        """Send a tool request to the running Hands container."""
        if self._proc is None or self._proc.poll() is not None:
            raise RuntimeError("Hands is not running")

        req = ToolRequest(tool=tool, args=args, session=self._session)
        line = req.model_dump_json() + "\n"

        assert self._proc.stdin is not None
        assert self._proc.stdout is not None

        self._proc.stdin.write(line)
        self._proc.stdin.flush()

        resp_line = self._proc.stdout.readline()
        if not resp_line:
            raise RuntimeError("Hands returned empty response (process may have crashed)")

        return ToolResponse.model_validate_json(resp_line)

    def stop(self) -> None:
        """Stop the Hands container."""
        if self._proc is None:
            return

        try:
            if self._proc.stdin:
                self._proc.stdin.close()
            self._proc.terminate()
            self._proc.wait(timeout=10)
        except Exception:
            self._proc.kill()
        finally:
            self._proc = None

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None
