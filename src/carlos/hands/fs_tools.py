"""Filesystem tools for Hands.

Spec references: Section 7.

Implements the read-only T1 tools that run inside Hands:
  - fs.list_dir  — list files and folders at a path
  - fs.stat      — get file metadata
  - fs.search_names — find files by name pattern
  - fs.read_text — read a text file (size capped)
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Any

from carlos.hands.path_policy import PathPolicy
from carlos.ipc.protocol import ErrorCodes, ToolResponse


def _denied(request_id: str, reason: str) -> ToolResponse:
    return ToolResponse.failure(request_id, ErrorCodes.DENIED_PATH, reason)


def _not_found(request_id: str, path: str) -> ToolResponse:
    return ToolResponse.failure(request_id, ErrorCodes.FILE_NOT_FOUND, f"not found: {path}")


def _too_large(request_id: str, reason: str) -> ToolResponse:
    return ToolResponse.failure(request_id, ErrorCodes.FILE_TOO_LARGE, reason)


def _invalid_args(request_id: str, msg: str) -> ToolResponse:
    return ToolResponse.failure(request_id, ErrorCodes.INVALID_ARGS, msg)


# ---------------------------------------------------------------------------
# fs.list_dir
# ---------------------------------------------------------------------------

def fs_list_dir(
    request_id: str,
    args: dict[str, Any],
    policy: PathPolicy,
) -> ToolResponse:
    """List files and folders at the given path."""
    raw_path = args.get("path")
    if not raw_path:
        return _invalid_args(request_id, "missing 'path' argument")

    allowed, reason, resolved = policy.check(raw_path)
    if not allowed:
        return _denied(request_id, reason)

    assert resolved is not None

    if not resolved.is_dir():
        return _not_found(request_id, raw_path)

    entries: list[dict[str, str]] = []
    try:
        for entry in sorted(resolved.iterdir()):
            # Re-check each child against the policy (deny rules).
            child_ok, _, _ = policy.check(str(entry))
            if not child_ok:
                continue
            entries.append({
                "name": entry.name,
                "type": "dir" if entry.is_dir() else "file",
            })
    except PermissionError:
        return ToolResponse.failure(
            request_id, ErrorCodes.PERMISSION_ERROR, "permission denied"
        )

    truncated = len(entries) > 500
    if truncated:
        entries = entries[:500]

    return ToolResponse.success(
        request_id, {"entries": entries}, truncated=truncated
    )


# ---------------------------------------------------------------------------
# fs.stat
# ---------------------------------------------------------------------------

def fs_stat(
    request_id: str,
    args: dict[str, Any],
    policy: PathPolicy,
) -> ToolResponse:
    """Get file metadata (size, modified time)."""
    raw_path = args.get("path")
    if not raw_path:
        return _invalid_args(request_id, "missing 'path' argument")

    allowed, reason, resolved = policy.check(raw_path)
    if not allowed:
        return _denied(request_id, reason)

    assert resolved is not None

    if not resolved.exists():
        return _not_found(request_id, raw_path)

    try:
        stat = resolved.stat()
    except OSError as exc:
        return ToolResponse.failure(
            request_id, ErrorCodes.INTERNAL_ERROR, str(exc)
        )

    return ToolResponse.success(request_id, {
        "path": str(resolved),
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "is_dir": resolved.is_dir(),
        "is_file": resolved.is_file(),
    })


# ---------------------------------------------------------------------------
# fs.search_names
# ---------------------------------------------------------------------------

def fs_search_names(
    request_id: str,
    args: dict[str, Any],
    policy: PathPolicy,
) -> ToolResponse:
    """Search for files by name pattern under a root directory."""
    query = args.get("query")
    root = args.get("root")
    if not query:
        return _invalid_args(request_id, "missing 'query' argument")
    if not root:
        return _invalid_args(request_id, "missing 'root' argument")

    allowed, reason, resolved_root = policy.check(root)
    if not allowed:
        return _denied(request_id, reason)

    assert resolved_root is not None

    if not resolved_root.is_dir():
        return _not_found(request_id, root)

    query_lower = query.lower()
    matches: list[dict[str, str]] = []
    max_results = 100

    try:
        for dirpath, _dirnames, filenames in os.walk(resolved_root):
            dir_path = Path(dirpath)
            # Check parent dir against policy.
            dir_ok, _, _ = policy.check(str(dir_path))
            if not dir_ok:
                continue

            for fname in filenames:
                if query_lower in fname.lower() or fnmatch.fnmatch(fname.lower(), query_lower):
                    full = dir_path / fname
                    child_ok, _, _ = policy.check(str(full))
                    if child_ok:
                        matches.append({
                            "path": str(full),
                            "name": fname,
                        })
                        if len(matches) >= max_results:
                            return ToolResponse.success(
                                request_id, {"matches": matches}, truncated=True
                            )
    except PermissionError:
        pass  # Skip inaccessible subdirs.

    return ToolResponse.success(request_id, {"matches": matches})


# ---------------------------------------------------------------------------
# fs.read_text
# ---------------------------------------------------------------------------

def fs_read_text(
    request_id: str,
    args: dict[str, Any],
    policy: PathPolicy,
) -> ToolResponse:
    """Read a text file's content (size capped)."""
    raw_path = args.get("path")
    if not raw_path:
        return _invalid_args(request_id, "missing 'path' argument")

    allowed, reason, resolved = policy.check(raw_path)
    if not allowed:
        return _denied(request_id, reason)

    assert resolved is not None

    if not resolved.is_file():
        return _not_found(request_id, raw_path)

    # Size check.
    ok, size_reason = policy.check_size(resolved)
    if not ok:
        return _too_large(request_id, size_reason)

    try:
        text = resolved.read_text(encoding="utf-8", errors="replace")
    except PermissionError:
        return ToolResponse.failure(
            request_id, ErrorCodes.PERMISSION_ERROR, "permission denied"
        )
    except OSError as exc:
        return ToolResponse.failure(
            request_id, ErrorCodes.INTERNAL_ERROR, str(exc)
        )

    return ToolResponse.success(request_id, {
        "path": str(resolved),
        "text": text,
        "size": len(text),
    })


# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------

# Maps tool names to handler functions.
TOOL_REGISTRY: dict[str, Any] = {
    "fs.list_dir": fs_list_dir,
    "fs.stat": fs_stat,
    "fs.search_names": fs_search_names,
    "fs.read_text": fs_read_text,
}
