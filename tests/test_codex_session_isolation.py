"""Run in the TFB repository: pytest -q test_session_isolation.py.
All records are synthetic. No tools or historical commands execute.
"""

import json
import subprocess
import sys
from io import StringIO

import pytest

from adapters.codex.parser import parse_codex_jsonl


def meta(sid, key="id"):
    return {"type": "session_meta", "payload": {key: sid}}


def event(kind, **fields):
    return {"type": "response_item", "payload": {"type": kind, **fields}}


def convert(records):
    return parse_codex_jsonl(StringIO("\n".join(map(json.dumps, records))))


def message(text):
    return event("message", role="user", content=text)


def call(cid, kind):
    args = {"arguments": "{}"} if kind == "function_call" else {"input": "synthetic"}
    return event(kind, name="fixture_tool", call_id=cid, **args)


def result(cid, kind, text):
    return event(kind + "_output", call_id=cid, output=text)


@pytest.mark.parametrize("key", ["id", "session_id"])
@pytest.mark.parametrize("kind", ["function_call", "custom_tool_call"])
@pytest.mark.parametrize("collision", [False, True])
def test_conflicting_session_fails_closed(key, kind, collision):
    records = [
        meta("session-a"),
        message("A"),
        call("call-a", kind),
        meta("session-b", key),
        message("B"),
    ]
    if collision:
        records.append(result("call-a", kind, "B-only result"))
    else:
        records.extend([call("call-b", kind), result("call-b", kind, "B-only result")])
    with pytest.raises(ValueError, match="conflicting session"):
        convert(records)


@pytest.mark.parametrize("kind", ["function_call", "custom_tool_call"])
@pytest.mark.parametrize("second_meta", [None, "id", "session_id"])
def test_single_session_preserves_messages_and_results(kind, second_meta):
    records = [meta("session-a"), message("A"), call("call-a", kind)]
    if second_meta:
        records.append(meta("session-a", second_meta))
    records.extend([result("call-a", kind, "A-only result"), message("A2")])
    trajectory = convert(records)
    assert trajectory.session_id == "session-a"
    assert [s.message for s in trajectory.steps] == ["A", "", "A2"]
    assert trajectory.steps[1].observation.results[0].content == "A-only result"


@pytest.mark.parametrize("prior", [None, "session-a", "session-b", "session-c"])
@pytest.mark.parametrize("kind", ["function_call", "custom_tool_call"])
def test_conflicting_aliases_in_one_record_fail_closed(prior, kind):
    records = [] if prior is None else [meta(prior)]
    records.extend(
        [
            call("call-a", kind),
            {
                "type": "session_meta",
                "payload": {"id": "session-a", "session_id": "session-b"},
            },
            result("call-a", kind, "ambiguous result"),
        ]
    )
    with pytest.raises(ValueError, match="conflicting session identifiers"):
        convert(records)


def test_identical_aliases_remain_supported():
    trajectory = convert(
        [
            {
                "type": "session_meta",
                "payload": {"id": "session-a", "session_id": "session-a"},
            },
            message("A"),
        ]
    )
    assert trajectory.session_id == "session-a"
    assert trajectory.steps[0].message == "A"


def test_cli_rejects_mixed_rollout_before_writing_output(tmp_path):
    source = tmp_path / "mixed.jsonl"
    source.write_text(
        "\n".join(
            map(
                json.dumps,
                [meta("session-a"), message("A"), meta("session-b"), message("B")],
            )
        ),
        encoding="utf-8",
    )
    output = tmp_path / "mixed.atif.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "cli.main",
            "import",
            "--from",
            "codex",
            "--source",
            str(source),
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "conflicting session identifiers" in result.stderr
    assert not output.exists()
