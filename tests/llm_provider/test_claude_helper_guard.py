"""Unit tests for the Claude helper PreToolUse guard.

The guard runs as ``<sys.executable> -I <guard path>`` in production, so
these tests invoke it the same way: each case spawns the real script with
a JSON payload on stdin and asserts on the exit code and stdout.
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

import pytest

from sase.llm_provider._claude_helper_guard import (
    GUARD_DENY_REASON_PREFIX,
    ROOT_ONLY_SKILLS,
)

GUARD_PATH = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "sase"
    / "llm_provider"
    / "_claude_helper_guard.py"
)


def _run_guard(payload: object) -> tuple[int, str]:
    """Run the guard script with *payload* as stdin; return (exit, stdout)."""
    if isinstance(payload, str):
        raw = payload
    else:
        raw = json.dumps(payload)
    result = subprocess.run(
        [sys.executable, "-I", str(GUARD_PATH)],
        input=raw,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return result.returncode, result.stdout


def _bash_payload(command: object, *, agent_id: object = "agent-1") -> dict:
    payload: dict = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }
    if agent_id is not None:
        payload["agent_id"] = agent_id
    return payload


def _deny_reason(stdout: str) -> str:
    body = json.loads(stdout)
    return str(
        body["hookSpecificOutput"]["permissionDecisionReason"],
    )


def test_guard_script_is_stdlib_only() -> None:
    """The guard must stay importable without ``sase`` on the path."""
    assert GUARD_PATH.is_file()
    source = GUARD_PATH.read_text(encoding="utf-8")
    assert "import sase" not in source
    assert "from sase" not in source


@pytest.mark.parametrize(
    "command",
    [
        "sase final submit x.json",
        "sase final prepare x.json",
        "sase final defer x.json",
        "sase final context -f json",
        ".venv/bin/sase final prepare x",
        "FOO=1 sase final submit",
        "/opt/venv/bin/sase final submit",
    ],
)
def test_helper_final_mutations_are_denied(command: str) -> None:
    exit_code, stdout = _run_guard(_bash_payload(command))
    assert exit_code == 0
    assert json.loads(stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _deny_reason(stdout).startswith(GUARD_DENY_REASON_PREFIX)


@pytest.mark.parametrize(
    "command",
    [
        "sase plan propose sase_plan_x.md",
        "sase agent escalate -r 'need a stronger model'",
        "sase monitor start -p verify -f run-1 -- just check",
        "sase launch request -f launch_request.json -o json",
        "sase pipe 'keep going' --reason 'handoff'",
        "sase gate create --turn --query q",
        "sase gate wait gate-1",
        'sase questions \'[{"question": "Q?"}]\'',
        "sase run",
        "sase run -d",
        "sase sudo request",
        "sase stitch create",
    ],
)
def test_helper_turn_ending_forms_are_denied(command: str) -> None:
    exit_code, stdout = _run_guard(_bash_payload(command))
    assert exit_code == 0
    assert json.loads(stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _deny_reason(stdout).startswith(GUARD_DENY_REASON_PREFIX)


@pytest.mark.parametrize(
    "command",
    [
        "sase final status run-1",
        "sase final list",
        "sase final show run-1",
        "sase final doctor",
        "sase plan validate sase_plan_x.md",
        "sase monitor show run-1 --all-lines",
        "sase bead list",
        "sase agent show brisk-otter",
        "sase memory read sase.md -r 'why'",
        "ls -la",
        "echo 'sase final submit'",
    ],
)
def test_helper_benign_commands_are_allowed(command: str) -> None:
    exit_code, stdout = _run_guard(_bash_payload(command))
    assert exit_code == 0
    assert stdout == ""


def test_helper_chained_violation_is_denied() -> None:
    exit_code, stdout = _run_guard(_bash_payload("echo ok && sase final submit x"))
    assert exit_code == 0
    assert json.loads(stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def _assert_denied(command: str, blocked: str) -> None:
    """Assert a helper running *command* is refused for running *blocked*."""
    exit_code, stdout = _run_guard(_bash_payload(command))
    assert exit_code == 0
    assert stdout, f"guard allowed: {command}"
    assert json.loads(stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    reason = _deny_reason(stdout)
    assert reason.startswith(f"{GUARD_DENY_REASON_PREFIX} blocked '{blocked}'")


def _assert_allowed(command: str) -> None:
    exit_code, stdout = _run_guard(_bash_payload(command))
    assert exit_code == 0
    assert stdout == "", f"guard denied: {command}"


@pytest.mark.parametrize(
    ("command", "blocked"),
    [
        ("sase questions -q x", "sase questions"),
        ("timeout 60 sase questions -q x", "sase questions"),
        ("env FOO=1 sase pipe -p x", "sase pipe"),
        ("nice -n 5 sase agent escalate -r x", "sase agent escalate"),
        ('bash -c "sase final submit"', "sase final submit"),
    ],
)
def test_reported_wrapper_bypasses_are_denied(command: str, blocked: str) -> None:
    """The five commands from bead sase-1x5; only the first used to be denied."""
    _assert_denied(command, blocked)


@pytest.mark.parametrize(
    "wrapper",
    [
        "timeout 60",
        "timeout -k 5 60",
        "timeout -vk5 -s TERM 1m",
        "timeout --signal TERM --kill-after=5 --preserve-status 60",
        "timeout -- 60",
        "/usr/bin/timeout 60",
        "env",
        "env -i FOO=1 BAR=2",
        "env - FOO=1",
        "env -u FOO -C /tmp",
        "env --unset FOO --chdir=/tmp -- BAR=1",
        "env -S 'FOO=1 nice -n 5'",
        "env '--split-string=-i FOO=1'",
        "nice",
        "nice -n 5",
        "nice -n5",
        "nice -10",
        "nice --adjustment 5",
        "nohup",
        "nohup --",
        "stdbuf -oL -e 0",
        "stdbuf --output L",
        "command",
        "command -p --",
        "exec",
        "exec -cl",
        "exec -a other",
        "time",
        "time -p",
        "time FOO=1",
        "/usr/bin/time -v -o /tmp/out --format %e",
        # Stacked.
        "timeout 60 env FOO=1 nice -n 5",
        "FOO=1 nohup stdbuf -oL timeout -s INT 5 command",
        "time exec env -i timeout 5 env BAR=2",
    ],
)
def test_wrapped_root_only_command_is_denied(wrapper: str) -> None:
    _assert_denied(f"{wrapper} sase final submit x.json", "sase final submit")
    _assert_denied(f"{wrapper} /opt/venv/bin/sase questions", "sase questions")
    # The same wrapper never blocks a read-only form or a plain mention.
    _assert_allowed(f"{wrapper} sase final status run-1")
    _assert_allowed(f"{wrapper} rg 'sase final submit' src")


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'sase final submit x.json'",
        "sh -c 'sase final submit x.json'",
        "zsh -c 'sase final submit x.json'",
        "/bin/bash -c 'sase final submit x.json'",
        "bash -lc 'sase final submit x.json'",
        "bash -euo pipefail -c 'sase final submit x.json'",
        "bash --norc --rcfile /dev/null -c 'sase final submit x.json'",
        "bash +x -c -- 'sase final submit x.json'",
        'bash -c "cd x && sase final submit"',
        "bash -c 'timeout 5 /opt/venv/bin/sase final submit x.json'",
        "timeout 60 env FOO=1 bash -lc 'cd x; sase final submit x.json'",
        "bash -c $'cd x\\nsase final submit x.json'",
        "bash -c 'sh -c \"sase final submit x.json\"'",
        "eval 'cd x && sase final submit x.json'",
        "bash <<'EOF'\nsase final submit x.json\nEOF",
        "cat <<EOF | bash\nsase final submit x.json\nEOF",
        "bash <<< 'sase final submit x.json'",
    ],
)
def test_nested_shell_string_is_denied(command: str) -> None:
    _assert_denied(command, "sase final submit")


@pytest.mark.parametrize(
    "command",
    [
        "echo `sase final submit x.json`",
        'echo "result: `sase final submit x.json`"',
        "echo $(sase final submit x.json)",
        'echo "result: $(cd x && sase final submit x.json)"',
        'echo "$(echo "$(timeout 5 sase final submit x.json)")"',
        "diff <(sase final submit x.json) /dev/null",
        "cat <<EOF\n$(sase final submit x.json)\nEOF",
        "(cd x && sase final submit x.json)",
        "sleep 1 & sase final submit x.json",
        "true | sase final submit -",
        "timeout 5 \\\n  sase final submit x.json",
        "2>/dev/null timeout 5 sase final submit x.json >out 2>&1",
        # Quote characters in data must not hide the command after them.
        "# don't stop here\nsase final submit x.json",
        "cat <<'EOF' >notes.md\ndon't stop\nEOF\nsase final submit x.json",
        "cat <<-EOF >notes.md\n\tdon't stop\n\tEOF\nsase final submit x.json",
        "echo it\\'s; sase final submit x.json",
        "echo $((1 << 2))\nsase final submit x.json",
    ],
)
def test_unquoted_shell_syntax_is_denied(command: str) -> None:
    _assert_denied(command, "sase final submit")


@pytest.mark.parametrize(
    "command",
    [
        "echo 'oops && sase final submit x.json",
        'echo "oops\ntimeout 60 sase final submit x.json',
        "bash -c 'cd x && sase final submit x.json",
        "echo $(echo hi; env FOO=1 sase final submit x.json",
        "cat <<EOF\nsase final submit x.json",
        pytest.param("(" * 5000 + "sase final submit x.json", id="deep-nesting"),
    ],
)
def test_unparseable_command_is_still_checked(command: str) -> None:
    """Syntax the guard cannot follow must not become a way around it."""
    _assert_denied(command, "sase final submit")


@pytest.mark.parametrize(
    "command",
    [
        'rg "sase final submit"',
        'rg "foo|sase final submit" src',
        "rg 'x && sase final submit' src; ls",
        "timeout 5 rg 'x; sase questions' src",
        "echo '$(sase final submit x.json)'",
        "echo '`sase final submit x.json`'",
        'echo "\\$(sase final submit x.json)"',
        "echo \"bash -c 'sase final submit x.json'\"",
        "bash -c 'rg \"sase final submit\" src'",
        "bash -c 'sase final status run-1 && sase bead list'",
        "bash run.sh 'sase final submit'",
        "ls  # then the parent runs; sase final submit x.json",
        "cat <<'EOF' >notes.md\nsase final submit x.json\nEOF",
        "git log --grep \"$(cat <<'EOF'\nsase final submit x.json\nEOF\n)\"",
        "command -v sase final submit",
        "timeout 5 sase final status",
        "timeout",
        "timeout 5",
        "env",
        "env FOO=1",
        "bash -c",
        "bash",
        "rg 'unbalanced sase final submit",
        "echo $((1 << 2))\nls",
        pytest.param("eval " * 5000 + "sase bead list", id="nesting-limit"),
    ],
)
def test_helper_mentions_and_reads_are_allowed(command: str) -> None:
    _assert_allowed(command)


@pytest.mark.parametrize(
    "command",
    [
        "timeout 60 sase final submit x.json",
        "env FOO=1 nice -n 5 sase questions",
        "bash -lc 'cd x && sase final submit x.json'",
        "echo `sase pipe x`",
    ],
)
def test_root_wrapped_calls_are_never_denied(command: str) -> None:
    exit_code, stdout = _run_guard(_bash_payload(command, agent_id=None))
    assert exit_code == 0
    assert stdout == ""


@pytest.mark.parametrize("agent_id", [None, "", "   "])
def test_root_input_is_never_denied(agent_id: object) -> None:
    """Calls without a real ``agent_id`` are the root's own: always allow."""
    payload = _bash_payload("sase final submit x.json", agent_id=agent_id)
    if agent_id is None:
        assert "agent_id" not in payload
    exit_code, stdout = _run_guard(payload)
    assert exit_code == 0
    assert stdout == ""


@pytest.mark.parametrize("skill", sorted(ROOT_ONLY_SKILLS))
def test_helper_root_only_skills_are_denied(skill: str) -> None:
    exit_code, stdout = _run_guard(
        {
            "agent_id": "agent-1",
            "tool_name": "Skill",
            "tool_input": {"skill": skill},
        }
    )
    assert exit_code == 0
    assert json.loads(stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _deny_reason(stdout).startswith(GUARD_DENY_REASON_PREFIX)


@pytest.mark.parametrize("skill", ["sase_memory_read", "sase_repo", "commit"])
def test_helper_other_skills_are_allowed(skill: str) -> None:
    exit_code, stdout = _run_guard(
        {
            "agent_id": "agent-1",
            "tool_name": "Skill",
            "tool_input": {"skill": skill},
        }
    )
    assert exit_code == 0
    assert stdout == ""


def test_helper_other_tools_are_allowed() -> None:
    exit_code, stdout = _run_guard(
        {
            "agent_id": "agent-1",
            "tool_name": "Read",
            "tool_input": {"file_path": "/tmp/x"},
        }
    )
    assert exit_code == 0
    assert stdout == ""


@pytest.mark.parametrize(
    "raw",
    ["", "not json", "[1, 2]", "42", "null"],
)
def test_malformed_stdin_exits_zero_silently(raw: str) -> None:
    exit_code, stdout = _run_guard(raw)
    assert exit_code == 0
    assert stdout == ""


def test_guard_p95_latency() -> None:
    """The hook runs on every Bash/Skill call; p95 must stay well under 1s."""
    payload = json.dumps(_bash_payload("ls"))
    samples: list[float] = []
    for _ in range(25):
        started = time.perf_counter()
        result = subprocess.run(
            [sys.executable, "-I", str(GUARD_PATH)],
            input=payload,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        samples.append(time.perf_counter() - started)
        assert result.returncode == 0
    samples.sort()
    p95 = samples[min(len(samples) - 1, int(len(samples) * 0.95))]
    mean = statistics.fmean(samples)
    print(f"\nguard latency: mean={mean * 1000:.1f}ms p95={p95 * 1000:.1f}ms")
    assert p95 < 1.0
