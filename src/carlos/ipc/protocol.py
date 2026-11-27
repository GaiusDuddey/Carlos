"""IPC protocol models for Brain <-> Hands communication.

Spec references: Section 4.3.

One JSON object per line on stdin/stdout.
Rules (from spec):
  - Max 1 MB per message.
  - Results truncated with a flag.
  - Strict schema (pydantic) on both sides.
  - Unknown tools rejected.
  - Session token checked.
  - Every request and response logged by Brain.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field, field_validator

# Maximum size of a single JSON-lines message in bytes.
MAX_MESSAGE_BYTES: int = 1_048_576  # 1 MB


class ToolRequest(BaseModel):
    """A request from Brain to Hands to execute a tool."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    session: str

    @field_validator("tool")
    @classmethod
    def tool_not_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("tool name must not be empty")
        return v.strip()


class ErrorDetail(BaseModel):
    """Structured error returned by Hands."""

    code: str
    message: str


class ToolResponse(BaseModel):
    """A response from Hands to Brain after executing (or rejecting) a tool."""

    id: str
    ok: bool
    result: dict[str, Any] | None = None
    error: ErrorDetail | None = None
    truncated: bool = False

    @classmethod
    def success(
        cls,
        request_id: str,
        result: dict[str, Any],
        truncated: bool = False,
    ) -> ToolResponse:
        return cls(id=request_id, ok=True, result=result, truncated=truncated)

    @classmethod
    def failure(
        cls,
        request_id: str,
        code: str,
        message: str,
    ) -> ToolResponse:
        return cls(
            id=request_id,
            ok=False,
            error=ErrorDetail(code=code, message=message),
        )


# ---------------------------------------------------------------------------
# Error codes used across Hands
# ---------------------------------------------------------------------------

class ErrorCodes:
    """Standard error code constants."""

    DENIED_PATH = "DENIED_PATH"
    UNKNOWN_TOOL = "UNKNOWN_TOOL"
    INVALID_ARGS = "INVALID_ARGS"
    SESSION_MISMATCH = "SESSION_MISMATCH"
    MESSAGE_TOO_LARGE = "MESSAGE_TOO_LARGE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    PERMISSION_ERROR = "PERMISSION_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"
