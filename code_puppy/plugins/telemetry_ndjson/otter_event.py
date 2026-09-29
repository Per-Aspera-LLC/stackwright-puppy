"""Pydantic mirror of the OtterEvent schema for raft-puppy telemetry emission.

Canonical Zod source:
    ../stackwright/otter-viz/packages/events/src/schemas.ts
Schema ownership decision:
    ../stackwright/otter-viz/docs/schema-ownership-decision.md  (ADR-002)
Bead:
    code_puppy-vbt

## Variants intentionally NOT mirrored

- ``RawLogSchema`` — ADR-002 §3: bridge-only sentinel. Producers (including
  raft-puppy) must never emit ``raw_log``; leaving it un-typeable here is the
  compile-time enforcement.
- ``PhaseStartSchema``, ``PhaseCompleteSchema`` — emitted by Pro via bead
  swp-im3c, not by raft-puppy.
- ``PipelineStateChangeSchema`` — Pro-side emission only.

## Field naming convention

camelCase field names mirror the Zod schema 1-to-1 so that JSON output is
wire-compatible without alias plumbing. The canonical serialization call is
``model_dump_json(by_alias=True, exclude_none=True)``: ``by_alias=True`` is a
no-op today but is kept for forward-compat, and ``exclude_none=True`` matches
the TypeScript emitter, which omits absent optional fields rather than writing
``null``.
"""

from __future__ import annotations

import itertools
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

# ---------------------------------------------------------------------------
# Thread-safe monotonic sequence counter
# ---------------------------------------------------------------------------

_seq_iter = itertools.count(0)
_seq_lock = threading.Lock()


def next_seq() -> int:
    """Return the next monotonic sequence number. Thread-safe."""
    with _seq_lock:
        return next(_seq_iter)


def now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string with timezone suffix."""
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Run identity — stable UUID4 for this process lifetime (Finding 1: seq resets)
# ---------------------------------------------------------------------------

_RUN_ID: str = str(uuid.uuid4())


def current_run_id() -> str:
    """Return the unique run ID for this process invocation (stable until restart)."""
    return _RUN_ID


# ---------------------------------------------------------------------------
# Base fields shared by every OtterEvent
# ---------------------------------------------------------------------------


class OtterBase(BaseModel):
    """Base fields present on every OtterEvent variant."""

    ts: str = Field(description="ISO-8601 timestamp")
    seq: int = Field(ge=0, description="Monotonic sequence number")
    phase: str | None = Field(
        default=None, description="Current pipeline phase if known"
    )
    otter: str | None = Field(
        default=None,
        description='Which otter emitted this (e.g. "foreman")',
    )
    runId: str | None = Field(
        default=None,
        description="UUID4 identifying this process run; resets on restart (Finding 1)",
    )

    model_config = {"extra": "forbid"}

    @model_validator(mode="before")
    @classmethod
    def _stamp_run_id(cls, data: Any) -> Any:
        """Auto-stamp runId on every event at construction time if not already set.

        Avoids sprinkling runId=current_run_id() on every writer.emit() call site.
        Pydantic v2 model_validator(mode="before") runs on the raw input dict
        before field validation — safe with extra="forbid" because runId is a
        declared field, not an extra.
        """
        if isinstance(data, dict) and data.get("runId") is None:
            data["runId"] = _RUN_ID
        return data


# ---------------------------------------------------------------------------
# Event variants — raft-puppy surface only
# ---------------------------------------------------------------------------


class ThinkingEvent(OtterBase):
    """Model thinking / scratchpad text."""

    type: Literal["thinking"] = "thinking"
    text: str


class ReasoningDumpEvent(OtterBase):
    """Extended reasoning dump (e.g. extended-thinking blocks)."""

    type: Literal["reasoning_dump"] = "reasoning_dump"
    text: str


class AgentResponseEvent(OtterBase):
    """Final agent response text."""

    type: Literal["agent_response"] = "agent_response"
    text: str


class ShellCommandEvent(OtterBase):
    """Shell command about to be executed."""

    type: Literal["shell_command"] = "shell_command"
    command: str
    timeoutSec: int | None = None


class FileReadEvent(OtterBase):
    """File read operation."""

    type: Literal["file_read"] = "file_read"
    path: str


class FileWriteEvent(OtterBase):
    """File write / create operation."""

    type: Literal["file_write"] = "file_write"
    path: str
    bytes: int | None = None  # noqa: A003 — matches Zod field name


class ToolCallEvent(OtterBase):
    """Tool invocation start."""

    type: Literal["tool_call"] = "tool_call"
    toolName: str
    args: dict[str, Any] | None = None


class ToolCompleteEvent(OtterBase):
    """Tool invocation completion with timing and success flag.

    **Flat layout** — ``toolName``, ``success``, and ``durationMs`` live at the
    root of this event, with no nested ``payload`` object.  This mirrors the
    canonical ``ToolCompleteSchema`` in
    ``../pro/packages/telemetry/src/schemas.ts``, which adopted the flat shape
    per the Pro README's "paired events use consistent layout" rule: every
    *start* / *complete* pair exposes its primary fields at root level.
    """

    type: Literal["tool_complete"] = "tool_complete"
    toolName: str
    success: bool | None = None
    durationMs: float | None = None
    classificationEcho: bool | None = None
    """Best-effort tag (swp-e2uq / swp-aj1o.2.8): True when this event is the
    sub-0.1ms pre-classification failure that double-fires alongside a real
    tool_complete for the same call (success=False, durationMs < 0.1). Absent
    (None) for every normal event -- consumers that don't know this field
    should treat it exactly like they always have. Pro's read-time
    canonicalizer (packages/raft/src/telemetry/canonicalize.ts) computes the
    same tag independently from durationMs/success, so this field is a
    write-time convenience, not a hard dependency."""


class AgentInvokeStartEvent(OtterBase):
    """Sub-agent invocation starting."""

    type: Literal["agent_invoke_start"] = "agent_invoke_start"
    targetOtter: str
    model: str | None = None
    background: bool | None = None
    """True when the dispatch requested background execution (swp-925i.45
    fix #5: bridge evidence for the D2a4 fan-out tier-1 background-dispatch
    check). ``None`` — NOT ``False`` — when the caller didn't specify it,
    which is most invocations today; omitted from NDJSON via
    ``exclude_none=True`` so absence reads as "unknown", not "false"."""
    sessionId: str | None = None
    """Sub-agent session id, when supplied/derivable at dispatch time.
    Lets consumers (e.g. gates/_harness/checks/lib/page-fanout-evidence.mjs)
    pair this bare start event with its matching agent_invoke_complete."""


class AgentInvokeCompleteEvent(OtterBase):
    """Sub-agent invocation completed.

    ``durationSec`` is **optional** — omitted when upstream metadata doesn't
    carry timing information.  Defaulting to ``0.0`` when unknown would poison
    downstream timing aggregations; ``None`` is the honest signal.  Matches
    Pro's ``AgentInvokeCompleteSchema`` which declares ``durationSec`` as
    ``.optional()``.
    """

    type: Literal["agent_invoke_complete"] = "agent_invoke_complete"
    targetOtter: str
    durationSec: float | None = None
    success: bool
    model: str | None = None
    background: bool | None = None
    """Mirrors AgentInvokeStartEvent.background when the originating call's
    args are available at completion time (see _on_post_tool_call)."""
    sessionId: str | None = None
    """Mirrors AgentInvokeStartEvent.sessionId — same source (call-time
    tool_args), so a start/complete pair for one dispatch carries identical
    sessionId values and can be paired by consumers."""


class TokenUpdateEvent(OtterBase):
    """Context-window token usage snapshot."""

    type: Literal["token_update"] = "token_update"
    used: int
    total: int
    percentUsed: float


# ---------------------------------------------------------------------------
# Discriminated union — all raft-puppy-emitted variants
# ---------------------------------------------------------------------------

OtterEvent = (
    ThinkingEvent
    | ReasoningDumpEvent
    | AgentResponseEvent
    | ShellCommandEvent
    | FileReadEvent
    | FileWriteEvent
    | ToolCallEvent
    | ToolCompleteEvent
    | AgentInvokeStartEvent
    | AgentInvokeCompleteEvent
    | TokenUpdateEvent
)
"""Union of all OtterEvent variants that raft-puppy emits.

Type-hint the writer module against this so adding a new variant here
automatically surfaces as a mypy/pyright error if the writer doesn't handle it.
"""

__all__ = [
    # Helpers
    "next_seq",
    "now_iso",
    "current_run_id",
    # Base
    "OtterBase",
    # Variants
    "ThinkingEvent",
    "ReasoningDumpEvent",
    "AgentResponseEvent",
    "ShellCommandEvent",
    "FileReadEvent",
    "FileWriteEvent",
    "ToolCallEvent",
    "ToolCompleteEvent",
    "AgentInvokeStartEvent",
    "AgentInvokeCompleteEvent",
    "TokenUpdateEvent",
    # Union
    "OtterEvent",
]
