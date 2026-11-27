"""Path policy engine for Hands — file access control.

Spec references: Section 8.3.

Rules:
  - Allowlist is empty on first launch.  The user picks folders.
  - Always denied even inside an allowed folder: .ssh, .gnupg, .env*,
    browser profile folders, AppData, password manager stores,
    key files (*.pem, *.key, id_rsa*), *.kdbx.
  - Paths are canonicalized (resolve .., symlinks, Windows junctions)
    and re-checked against the allowlist after resolution.
  - Size caps per read.
  - Fail closed: if a check errors, deny.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

# Patterns that are ALWAYS denied, even inside allowed folders.
# Matched against every component of the resolved path AND against the filename.
DENIED_DIR_NAMES: frozenset[str] = frozenset({
    ".ssh",
    ".gnupg",
    "appdata",
    "application data",
    "local settings",
    # Browser profile dirs
    ".mozilla",
    ".config/google-chrome",
    ".config/chromium",
})

DENIED_FILE_PATTERNS: tuple[str, ...] = (
    ".env*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "*.kdbx",
)


class PathPolicy:
    """Validates file paths against an allowlist and deny rules.

    All paths are resolved to their real, canonical form before checking.
    Fail-closed: any error during validation results in denial.
    """

    def __init__(
        self,
        allowed_folders: list[str],
        max_read_bytes: int = 1_048_576,
    ) -> None:
        # Store resolved canonical paths for allowed folders.
        self._allowed: list[Path] = []
        for folder in allowed_folders:
            try:
                resolved = Path(folder).resolve(strict=False)
                self._allowed.append(resolved)
            except (OSError, ValueError):
                # Skip invalid paths — fail closed means we just don't allow them.
                pass
        self._max_read_bytes = max_read_bytes

    @property
    def max_read_bytes(self) -> int:
        return self._max_read_bytes

    @property
    def allowed_folders(self) -> list[Path]:
        return list(self._allowed)

    def check(self, raw_path: str) -> tuple[bool, str, Path | None]:
        """Check whether a path is allowed.

        Returns (allowed, reason, resolved_path).
        If not allowed, reason contains the denial message and resolved_path
        may be None.
        """
        try:
            return self._check_inner(raw_path)
        except Exception as exc:
            # Fail closed on any unexpected error.
            return False, f"path check failed: {exc}", None

    def _check_inner(self, raw_path: str) -> tuple[bool, str, Path | None]:
        if not raw_path:
            return False, "empty path", None

        path = Path(raw_path)

        # Resolve to canonical absolute path (follows symlinks, resolves ..)
        # We use strict=False so the check works even when the target doesn't
        # exist yet (e.g. listing a dir that the tool will verify separately).
        try:
            resolved = path.resolve(strict=False)
        except (OSError, ValueError):
            return False, "cannot resolve path", None

        # Check denied patterns on every path component.
        if self._is_denied(resolved):
            return False, "outside allowlist", None

        # Check that the resolved path is inside an allowed folder.
        if not self._is_inside_allowed(resolved):
            return False, "outside allowlist", None

        return True, "ok", resolved

    def _is_denied(self, resolved: Path) -> bool:
        """Check if any component of the path matches deny rules."""
        parts_lower = [p.lower() for p in resolved.parts]

        # Check directory components against denied dir names.
        if any(part in DENIED_DIR_NAMES for part in parts_lower):
            return True

        # Check the filename against denied file patterns.
        filename_lower = resolved.name.lower()
        return any(
            fnmatch.fnmatch(filename_lower, pattern)
            for pattern in DENIED_FILE_PATTERNS
        )

    def _is_inside_allowed(self, resolved: Path) -> bool:
        """Check whether resolved is inside any allowed folder."""
        for allowed in self._allowed:
            try:
                resolved.relative_to(allowed)
                return True
            except ValueError:
                continue
        return False

    def check_size(self, file_path: Path) -> tuple[bool, str]:
        """Check whether a file is within the size limit for reading.

        Returns (ok, reason).
        """
        try:
            size = file_path.stat().st_size
        except OSError as exc:
            return False, f"cannot stat file: {exc}"

        if size > self._max_read_bytes:
            return False, f"file too large: {size} bytes (max {self._max_read_bytes})"

        return True, "ok"
