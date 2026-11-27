"""Hands stdio server — the sandboxed tool executor.

Spec references: Section 4.2, 4.3.

Reads JSON-lines requests from stdin, dispatches to tool handlers,
writes JSON-lines responses to stdout.  Validates every request
(double validation — Brain validates first, Hands validates again).

Runs as a subprocess inside a Docker container (or Windows sandbox).
"""

from __future__ import annotations

import json
import sys

from carlos.hands.fs_tools import TOOL_REGISTRY
from carlos.hands.path_policy import PathPolicy
from carlos.ipc.protocol import (
    MAX_MESSAGE_BYTES,
    ErrorCodes,
    ToolRequest,
    ToolResponse,
)


def _make_policy_from_env() -> PathPolicy:
    """Build a PathPolicy from environment / mount points.

    Inside Docker, allowed folders are mounted at /mnt/ro/<name>:ro.
    We discover them by listing /mnt/ro/.
    """
    import os
    from pathlib import Path

    allowed: list[str] = []
    mnt_ro = Path("/mnt/ro")
    if mnt_ro.is_dir():
        for child in mnt_ro.iterdir():
            if child.is_dir():
                allowed.append(str(child))

    max_read = int(os.environ.get("CARLOS_MAX_READ_BYTES", "1048576"))
    return PathPolicy(allowed_folders=allowed, max_read_bytes=max_read)


def handle_request(
    line: str,
    session_token: str,
    policy: PathPolicy,
) -> ToolResponse:
    """Parse and dispatch a single request line.

    Returns a ToolResponse (never raises).
    """
    # Size guard.
    if len(line.encode("utf-8")) > MAX_MESSAGE_BYTES:
        return ToolResponse.failure(
            "unknown", ErrorCodes.MESSAGE_TOO_LARGE, "request exceeds 1 MB"
        )

    # Parse JSON.
    try:
        data = json.loads(line)
    except json.JSONDecodeError as exc:
        return ToolResponse.failure(
            "unknown", ErrorCodes.INVALID_ARGS, f"invalid JSON: {exc}"
        )

    # Validate against schema.
    try:
        req = ToolRequest.model_validate(data)
    except Exception as exc:
        req_id = data.get("id", "unknown") if isinstance(data, dict) else "unknown"
        return ToolResponse.failure(
            req_id, ErrorCodes.INVALID_ARGS, f"schema validation failed: {exc}"
        )

    # Session check.
    if req.session != session_token:
        return ToolResponse.failure(
            req.id, ErrorCodes.SESSION_MISMATCH, "invalid session token"
        )

    # Tool dispatch.
    handler = TOOL_REGISTRY.get(req.tool)
    if handler is None:
        return ToolResponse.failure(
            req.id, ErrorCodes.UNKNOWN_TOOL, f"unknown tool: {req.tool}"
        )

    # Execute.
    try:
        return handler(req.id, req.args, policy)
    except Exception as exc:
        return ToolResponse.failure(
            req.id, ErrorCodes.INTERNAL_ERROR, f"tool error: {exc}"
        )


def serve(session_token: str, policy: PathPolicy | None = None) -> None:
    """Main server loop — read stdin, dispatch, write stdout.

    Designed to run as the entrypoint inside a Docker container.
    """
    if policy is None:
        policy = _make_policy_from_env()

    # Unbuffered stdout for JSON-lines.
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue

        resp = handle_request(line, session_token, policy)
        sys.stdout.write(resp.model_dump_json() + "\n")
        sys.stdout.flush()


def main() -> None:
    """CLI entrypoint for the Hands server."""
    import os

    session_token = os.environ.get("CARLOS_SESSION", "")
    if not session_token:
        print("ERROR: CARLOS_SESSION environment variable not set", file=sys.stderr)
        sys.exit(1)

    serve(session_token)


if __name__ == "__main__":
    main()
