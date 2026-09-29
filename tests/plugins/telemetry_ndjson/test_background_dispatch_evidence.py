"""Tests for background/sessionId bridge evidence on agent_invoke_* events.

Covers swp-925i.45 fix #5: page-fanout-evidence.mjs's "background dispatch"
tier-1 criterion needs a bare agent_invoke_start event (no toolName, since
_on_pre_tool_call suppresses ToolCallEvent for invoke_agent/
invoke_agent_with_model) carrying background=True and a sessionId. Before
this fix, AgentInvokeStartEvent/AgentInvokeCompleteEvent had neither field,
so a genuinely-working background dispatch could never satisfy that check.

These tests are deliberately separate from test_callbacks.py (an
architectural lock-in file) and test_subagent_response_capture.py (JSON
string result deserialization), matching that file-per-concern convention.

Invocation pattern mirrors test_subagent_response_capture.py:
    asyncio.run(rc._on_pre_tool_call("invoke_agent", tool_args))
    asyncio.run(rc._on_post_tool_call("invoke_agent", tool_args, result, 123.0))
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest


def _call_pre(rc, tool_args, tool_name="invoke_agent"):
    """Invoke _on_pre_tool_call with positional args matching the hook signature.

    Signature: (tool_name, tool_args)
    """
    return asyncio.run(rc._on_pre_tool_call(tool_name, tool_args))


def _call_post(rc, tool_args, result, duration_ms=123.0, tool_name="invoke_agent"):
    """Invoke _on_post_tool_call with positional args matching the hook signature.

    Signature: (tool_name, tool_args, result, duration_ms, context=None)
    """
    return asyncio.run(rc._on_post_tool_call(tool_name, tool_args, result, duration_ms))


def _emit_and_capture(fn):
    """Run fn() with writer.emit patched to collect events; return the list."""
    emitted: list = []
    with patch(
        "code_puppy.plugins.telemetry_ndjson.writer.emit",
        side_effect=emitted.append,
    ):
        fn()
    return emitted


# ---------------------------------------------------------------------------
# AgentInvokeStartEvent — background/sessionId present when the caller sent them
# ---------------------------------------------------------------------------


def test_pre_tool_call_background_true_sets_background_and_session(
    reloaded_telemetry,
):
    """A background:true dispatch with an explicit session_id stamps both fields."""
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {
        "agent_name": "geo-otter",
        "background": True,
        "session_id": "fanout-geo-denver",
    }
    emitted = _emit_and_capture(lambda: _call_pre(rc, tool_args))

    start_events = [e for e in emitted if e.type == "agent_invoke_start"]
    assert len(start_events) == 1, (
        f"Expected 1 AgentInvokeStartEvent, got {len(start_events)}. "
        f"All emitted types: {[e.type for e in emitted]}"
    )
    assert start_events[0].background is True
    assert start_events[0].sessionId == "fanout-geo-denver"
    assert start_events[0].targetOtter == "geo-otter"


def test_pre_tool_call_no_background_key_leaves_field_none_not_false(
    reloaded_telemetry,
):
    """Absent 'background' key -> None (unknown), never a fabricated False.

    Also asserts the field is entirely absent from the serialized JSON
    (exclude_none=True), matching every other optional field's convention.
    """
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {"agent_name": "designer-otter"}
    emitted = _emit_and_capture(lambda: _call_pre(rc, tool_args))

    start_events = [e for e in emitted if e.type == "agent_invoke_start"]
    assert len(start_events) == 1
    assert start_events[0].background is None
    assert start_events[0].sessionId is None

    json_str = start_events[0].model_dump_json(by_alias=True, exclude_none=True)
    assert '"background"' not in json_str, (
        f"background must be absent from JSON when unset; got: {json_str}"
    )
    assert '"sessionId"' not in json_str, (
        f"sessionId must be absent from JSON when unset; got: {json_str}"
    )


def test_pre_tool_call_background_false_explicit_is_preserved(reloaded_telemetry):
    """An explicit background:false must serialize as false, not be dropped as None."""
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {"agent_name": "polish-otter", "background": False}
    emitted = _emit_and_capture(lambda: _call_pre(rc, tool_args))

    start_events = [e for e in emitted if e.type == "agent_invoke_start"]
    assert len(start_events) == 1
    assert start_events[0].background is False

    json_str = start_events[0].model_dump_json(by_alias=True, exclude_none=True)
    assert '"background":false' in json_str, (
        f"explicit background=False must serialize, got: {json_str}"
    )


def test_pre_tool_call_still_suppresses_tool_call_event(reloaded_telemetry):
    """Regression guard: invoke_agent must still never emit a bare ToolCallEvent.

    The whole point of fix #5 is that the bridge shape is a BARE
    agent_invoke_start (no toolName) -- if this regresses back to emitting
    ToolCallEvent too, the harness's tolerant-OR detection would mask it.
    """
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {"agent_name": "geo-otter", "background": True}
    emitted = _emit_and_capture(lambda: _call_pre(rc, tool_args))

    types = [e.type for e in emitted]
    assert "tool_call" not in types, f"tool_call must not fire for invoke_agent: {types}"
    assert types == ["agent_invoke_start"], types


# ---------------------------------------------------------------------------
# AgentInvokeCompleteEvent — mirrors the same call-time args
# ---------------------------------------------------------------------------


def test_post_tool_call_mirrors_background_and_session_from_call_args(
    reloaded_telemetry,
):
    """_on_post_tool_call mirrors background/sessionId from its own tool_args.

    Uses the SAME source as the start event (call-time tool_args, not the
    result payload) so a start/complete pair for one dispatch carries
    identical sessionId values and can be paired by consumers.
    """
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {
        "agent_name": "geo-otter",
        "background": True,
        "session_id": "fanout-geo-denver",
    }
    result = {"response": "done", "agent_name": "geo-otter", "error": None}
    emitted = _emit_and_capture(lambda: _call_post(rc, tool_args, result))

    complete_events = [e for e in emitted if e.type == "agent_invoke_complete"]
    assert len(complete_events) == 1, (
        f"Expected 1 AgentInvokeCompleteEvent, got {len(complete_events)}. "
        f"All emitted types: {[e.type for e in emitted]}"
    )
    assert complete_events[0].background is True
    assert complete_events[0].sessionId == "fanout-geo-denver"


def test_post_tool_call_no_background_key_leaves_field_none(reloaded_telemetry):
    """Absent 'background' on the completing call -> None, not False."""
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {"agent_name": "designer-otter"}
    result = {"response": "done", "agent_name": "designer-otter", "error": None}
    emitted = _emit_and_capture(lambda: _call_post(rc, tool_args, result))

    complete_events = [e for e in emitted if e.type == "agent_invoke_complete"]
    assert len(complete_events) == 1
    assert complete_events[0].background is None
    assert complete_events[0].sessionId is None


# ---------------------------------------------------------------------------
# _coerce_background — explicit string/int matching, NOT Python truthiness
# (Phase 2 review BLOCKER: bool("false") is True in Python -- call.args at
# these hooks is the RAW, pre-validation model-emitted payload, which can be
# a string like "true"/"false" -- naive bool() would fabricate background:
# True from the string "false", exactly the false-positive evidence this
# bead exists to prevent. Mirrors packages/mcp/src/coerce.ts's boolCoerce.)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        (True, True),
        (False, False),
        ("true", True),
        ("True", True),
        ("TRUE", True),
        ("1", True),
        ("false", False),
        ("False", False),
        ("FALSE", False),
        ("0", False),
        (1, True),
        (0, False),
        (None, None),
        ("garbage", None),
        (2, None),
        (3.14, None),
    ],
)
def test_coerce_background_explicit_matching(reloaded_telemetry, raw, expected):
    """Direct unit coverage of the coercion helper across the quirky-input matrix."""
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    assert rc._coerce_background(raw) is expected


def test_pre_tool_call_string_false_does_not_fabricate_true(reloaded_telemetry):
    """End-to-end regression for the exact BLOCKER scenario: a model/provider
    that serializes background as the STRING "false" must yield
    background=False on the emitted event, never True.
    """
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {"agent_name": "geo-otter", "background": "false"}
    emitted = _emit_and_capture(lambda: _call_pre(rc, tool_args))

    start_events = [e for e in emitted if e.type == "agent_invoke_start"]
    assert len(start_events) == 1
    assert start_events[0].background is False


def test_pre_tool_call_string_true_sets_true(reloaded_telemetry):
    """End-to-end: a model that serializes background as the STRING "true"."""
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {"agent_name": "geo-otter", "background": "true"}
    emitted = _emit_and_capture(lambda: _call_pre(rc, tool_args))

    start_events = [e for e in emitted if e.type == "agent_invoke_start"]
    assert len(start_events) == 1
    assert start_events[0].background is True


def test_pre_tool_call_unrecognized_string_is_none_not_fabricated(reloaded_telemetry):
    """An unrecognized value ("garbage") must be the honest None, not a guess."""
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {"agent_name": "geo-otter", "background": "garbage"}
    emitted = _emit_and_capture(lambda: _call_pre(rc, tool_args))

    start_events = [e for e in emitted if e.type == "agent_invoke_start"]
    assert len(start_events) == 1
    assert start_events[0].background is None


def test_post_tool_call_string_false_does_not_fabricate_true(reloaded_telemetry):
    """Same regression, mirrored on the post_tool_call/complete-event path."""
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {"agent_name": "geo-otter", "background": "false"}
    result = {"response": "done", "agent_name": "geo-otter", "error": None}
    emitted = _emit_and_capture(lambda: _call_post(rc, tool_args, result))

    complete_events = [e for e in emitted if e.type == "agent_invoke_complete"]
    assert len(complete_events) == 1
    assert complete_events[0].background is False


def test_start_and_complete_pair_carry_identical_session_id(reloaded_telemetry):
    """End-to-end: a start/complete pair for the same dispatch matches on sessionId.

    This is exactly what gates/_harness/checks/lib/page-fanout-evidence.mjs
    needs to pair evidence for the background-dispatch tier-1 criterion.
    """
    import code_puppy.plugins.telemetry_ndjson.register_callbacks as rc

    tool_args = {
        "agent_name": "geo-otter",
        "background": True,
        "session_id": "fanout-geo-austin",
    }
    result = {"response": "done", "agent_name": "geo-otter", "error": None}

    emitted: list = []
    with patch(
        "code_puppy.plugins.telemetry_ndjson.writer.emit",
        side_effect=emitted.append,
    ):
        _call_pre(rc, tool_args)
        _call_post(rc, tool_args, result)

    start_events = [e for e in emitted if e.type == "agent_invoke_start"]
    complete_events = [e for e in emitted if e.type == "agent_invoke_complete"]
    assert len(start_events) == 1
    assert len(complete_events) == 1
    assert start_events[0].sessionId == complete_events[0].sessionId == "fanout-geo-austin"
    assert start_events[0].background == complete_events[0].background is True
