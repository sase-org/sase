"""What runs inside the virtual machine of ``tools/reboot_vm_proof``.

It sets the machine up, puts an agent in every state that a restart can meet, and
says how things stand. It never says what should be: the comparison is made outside.

SASE itself is used as a person would use it, with its real service, scheduler and
detached runners. Only the model is scripted. It writes down each turn that it is
asked for together with the boot, so nobody has to trust what SASE says about that.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

#: What the firmware of the virtual machine says it is. Nothing here runs anywhere
#: else, because it would launch agents and change the home of whoever runs it.
PRODUCT = "sase-reboot-proof"
_FIRMWARE = Path("/sys/class/dmi/id/product_name")

PASSWORD = "open sesame"

_HOME = Path("/home/tester")
_ROOT = _HOME / "proof"
_PRIMARY = _HOME / "demo"
_REMOTE = _HOME / "demo.git"
_BEADS = _HOME / "beads.git"
_ELSEWHERE = _HOME / "elsewhere"
_PROJECT = "demo"
_BIN = Path(sys.executable).parent
_RUN_SILENT = Path(__file__).with_name("run_silent")
_SIZES = ("xsmall", "small", "medium", "large", "xlarge")

#: Longer than any run of the proof, on a machine that is emulated.
_FOREVER = 6 * 3600

#: A turn that has a ``<name>.sh`` file runs it, and one that has a ``<name>.hold``
#: file works for as long as that is there.
_MODEL = f"""\
#!{sys.executable} -S
import os, pathlib, subprocess, sys, time
root = pathlib.Path({str(_ROOT)!r})
name = os.environ["SASE_AGENT_NAME"]
prompt = sys.stdin.read()
boot = open("/proc/sys/kernel/random/boot_id").read().strip()
(root / (name + ".prompt")).write_text(prompt)
with open(root / "turns", "a") as ledger:
    ledger.write(boot + " " + name + "\\n")
if (root / (name + ".sh")).exists():
    with open(root / (name + ".log"), "a") as log:
        subprocess.run(["sh", "-ex", root / (name + ".sh")], stdout=log, stderr=log)
while (root / (name + ".hold")).exists():
    time.sleep(0.2)
done = subprocess.run([{str(_BIN / "fakey")!r}, *sys.argv[1:]], input="", text=True)
sys.exit(done.returncode)
"""

_UNSAVED = (
    "echo index > work; git add work; echo unstaged > work; echo untracked > notes"
)

#: Declares a commit of all that changed: now, or once ``just check`` has passed.
_DECLARE = """\
import json, subprocess, sys

def sase(*argv, **options):
    done = subprocess.run(["sase", *argv], text=True, stdout=subprocess.PIPE, **options)
    print(done.stdout)
    if done.returncode:
        sys.exit(done.returncode)
    return done.stdout

manifest = json.loads(sase("final", "context", "-f", "json"))["manifest_template"]
for payload in manifest["payloads"]:
    for repository in payload["payload"].get("repositories", []):
        repository.update(
            action="commit", message="fix: do the work", bead_action="keep"
        )
if sys.argv[1] == "submit":
    sase("final", "submit", "-", input=json.dumps(manifest))
else:
    wrapper = {"success_message": "Done.", "declaration": manifest,
               "verification": {"command": ["just", "check"]}}
    prepared = json.loads(sase("final", "prepare", "-", "-j", input=json.dumps(wrapper)))
    sase("monitor", "start", "-p", "verify", "-f", prepared["intent_ref"],
         "-r", "verify", "--", "just", "check")
"""

#: Somebody cancels a bead on another machine while this one is off. The change is
#: there before the first process of the person starts, and nobody here made it.
_CANCEL_UNIT = f"""\
[Unit]
Before=user@1000.service systemd-user-sessions.service
ConditionPathExists={_ROOT}/canceled-elsewhere
[Service]
Type=oneshot
User=tester
ExecStart=/usr/bin/git -C {_ELSEWHERE} pull --rebase
ExecStart=/usr/bin/git -C {_ELSEWHERE} push
ExecStart=/usr/bin/rm {_ROOT}/canceled-elsewhere
[Install]
WantedBy=multi-user.target
"""


# --- Setup ------------------------------------------------------------------


def _run(*argv: str | Path, cwd: Path | None = None, **options: Any) -> str:
    done = subprocess.run(
        list(map(str, argv)), cwd=cwd, text=True, capture_output=True,
        stdin=subprocess.DEVNULL, **options,
    )  # fmt: skip
    if done.returncode:
        sys.exit(f"{argv} failed:\n{done.stdout}{done.stderr}")
    return done.stdout


def _git(root: Path, *argv: str) -> str:
    return _run("git", "-C", root, *argv).rstrip("\n")


def _sase(*argv: str) -> str:
    return _run(_BIN / "sase", *argv, cwd=_PRIMARY)


def prepare_machine() -> None:
    """As root: create the person, who may use sudo with a password."""
    _run("useradd", "-m", "-s", "/bin/bash", "-u", "1000", "-G", "sudo", "tester")
    subprocess.run(["chpasswd"], input=f"tester:{PASSWORD}", text=True, check=True)
    keys = _HOME / ".ssh" / "authorized_keys"
    keys.parent.mkdir(mode=0o700)
    keys.write_bytes(Path("/root/.ssh/authorized_keys").read_bytes())
    (_HOME / ".profile").write_text(
        f"export PATH={_BIN}:/usr/bin:/bin\n"
        f"export SASE_FAKEY_PATH={_HOME}/model FAKEY_STATE_DIR={_HOME}/fakey\n"
    )
    _run("chown", "-R", "tester:", _HOME)
    unit = Path("/etc/systemd/system/canceled-elsewhere.service")
    unit.write_text(_CANCEL_UNIT)
    _run("systemctl", "enable", unit.name)
    _run("loginctl", "enable-linger", "tester")


def _repository(root: Path, remote: Path) -> None:
    root.mkdir(exist_ok=True)
    _run("git", "init", "-q", "--bare", "-b", "main", remote)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "remote", "add", "origin", str(remote))


def _publish(root: Path, message: str) -> None:
    _git(root, "add", ".")
    _git(root, "commit", "-qm", message)
    _git(root, "push", "-qu", "origin", "HEAD")


def _configure(limit: int) -> None:
    import yaml  # type: ignore[import-untyped]

    aliases = dict.fromkeys(_SIZES, "fakey/fakey-large")
    path = _HOME / ".config" / "sase" / "sase.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    owner = {"id": {"username": "tester", "machine_name": "proof"}}
    path.with_name("sase_proof.yml").write_text(yaml.safe_dump(owner))
    config = {
        "max_running_agents": limit,
        "llm_provider": {
            "provider": "fakey",
            "model_aliases": {"builtin": aliases},
        },
    }
    path.write_text(yaml.safe_dump(config))


def prepare_sase() -> None:
    """As the person: create a project with beads, and install the service."""
    import yaml  # type: ignore[import-untyped]

    from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
    from sase.sdd.store import ensure_beads_sidecar_clone, write_sdd_store_record

    _ROOT.mkdir()
    _run("git", "config", "--global", "user.name", "Tester")
    _run("git", "config", "--global", "user.email", "tester@example.invalid")
    _configure(20)
    (_HOME / ".sase").mkdir()
    (_HOME / ".sase" / "machine_name").write_text("proof\n")
    for path, text in (("model", _MODEL), ("declare.py", _DECLARE)):
        (_HOME / path).write_text(text)
        (_HOME / path).chmod(0o755)

    _repository(_PRIMARY, _REMOTE)
    config = {
        "finalizers": {"defaults": ["commit"]},
        "tools": {
            "check": {
                "description": "Check it",
                "argv": ["just", "check"],
                "stages": "run_silent",
            }
        },
        "repos": {
            "sidecar": {"builtin": {"beads": {"repo": "beads", "auto_sync": True}}}
        },
    }
    (_PRIMARY / "sase.yml").write_text(yaml.safe_dump(config))
    (_PRIMARY / "Justfile").write_text(
        f"check:\n    @{_RUN_SILENT} check sleep {_FOREVER}\n"
    )
    (_PRIMARY / ".gitignore").write_text(".sase/\nsase/repos/\n")
    _publish(_PRIMARY, "a project")
    project = _HOME / ".sase" / "projects" / _PROJECT / f"{_PROJECT}.sase"
    project.parent.mkdir(parents=True)
    project.write_text(f"BARE_REPO_DIR: {_REMOTE}\nWORKSPACE_DIR: {_PRIMARY}\n")

    seed = _HOME / "seed"
    _repository(seed, _BEADS)
    (seed / ".gitignore").write_text("beads.db*\nissues.jsonl\n")
    BeadProject.init(seed, beads_dirname=BEADS_DIRNAME_ROOT).__enter__()
    _publish(seed, "a bead store")
    remote = {"remote_url": str(_BEADS)}
    write_sdd_store_record(
        _PRIMARY,
        {
            "schema_version": 3,
            "storage": "sidecar_repos",
            "provider": "bare_git",
            "sidecars": {
                "plans": {"repo": "plans", **remote},
                "beads": {"repo": "beads", **remote},
            },
        },
    )
    ensure_beads_sidecar_clone(_PRIMARY, 0)
    _sase("service", "init", "--yes")


# --- An agent in every state ------------------------------------------------


def _agents() -> dict[str, dict[str, Any]]:
    """Return the newest turn of each agent by its name, from its own files."""
    from sase.core.agent_artifact_paths import iter_agent_artifact_dirs

    found = {}
    for project in (_PROJECT, "home"):
        for turn in iter_agent_artifact_dirs(project, newest_first=False):
            meta = _read(turn / "agent_meta.json")
            if name := meta.get("name"):
                found[str(name)] = {**meta, "turn": turn}
    return found


def _read(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _is_alive(meta: dict[str, Any]) -> bool:
    try:
        command = Path(f"/proc/{meta.get('pid')}/cmdline").read_bytes()
    except OSError:
        return False
    return meta["turn"].name[2:8].encode() in command or b"sase" in command


def _turns() -> list[list[str]]:
    path = _ROOT / "turns"
    return (
        [line.split() for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def _wait(what: str, condition: Callable[[], object], seconds: float = 600) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            sys.exit(f"waited too long for {what}\n{json.dumps(facts(), indent=1)}")
        time.sleep(1)


def _is_working(name: str) -> bool:
    return any(turn[1] == name for turn in _turns())


def _is_waiting(name: str) -> bool:
    turn = _agents().get(name)
    return turn is not None and (turn["turn"] / "waiting.json").exists()


def _is_watching(name: str) -> bool:
    agents = _agents()
    watcher, starter = agents.get(f"{name}--mon"), agents.get(f"{name}--0")
    return (
        watcher is not None
        and starter is not None
        and watcher.get("monitor_state") == "running"
        and (starter["turn"] / "done.json").exists()
    )


def _script(name: str, *commands: str) -> None:
    (_ROOT / f"{name}.sh").write_text("\n".join(commands) + "\n")


def _launch(*prompts: str) -> None:
    _sase(
        "run",
        "\n---\n".join(
            f"#git:{_PROJECT}\n%model:fakey-large\n{prompt}" for prompt in prompts
        ),
    )


def _drop_claim(name: str) -> None:
    """Take the workspace of a working agent away, as if its claim got lost.

    Every launch gets a workspace today, so there is no other way to be without.
    """
    from sase.running_field import get_claimed_workspaces, release_workspace

    turn = _agents()[name]["turn"]
    project = next(turn.parents[4].glob("*.sase"))
    (claim,) = [
        claim
        for claim in get_claimed_workspaces(str(project))
        if claim.artifacts_timestamp == turn.name
    ]
    release_workspace(str(project), claim.workspace_num, artifacts_timestamp=turn.name)


def stage() -> dict[str, Any]:
    """Put an agent in every state, and return how things stand."""
    from sase.bead.changes import bead_event_origin
    from sase.bead.model import BeadTier, IssueType
    from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject

    store = _PRIMARY / "sase" / "repos" / "beads"
    with BeadProject(store, beads_dirname=BEADS_DIRNAME_ROOT) as beads:
        shared = beads.create("Not needed", IssueType.PLAN, tier=BeadTier.EPIC).id
        epic = beads.create("Shared epic", IssueType.PLAN, tier=BeadTier.EPIC).id
        phases = [
            beads.create(title, IssueType.PHASE, parent_id=epic).id
            for title in ("First", "Second", "Third")
        ]
        for later in phases[1:]:
            beads.add_dependency(later, phases[0])
    _publish(store, "an epic")

    stay = [phases[0], f"{phases[0]}--1", "writer", "writer--1", "homey", "finisher--1"]
    for name in stay:
        (_ROOT / f"{name}.hold").touch()
    _script("writer", _UNSAVED)
    _script(
        "finisher",
        "echo draft > draft.txt",
        "cat > .git/hooks/pre-push <<'EOF'",
        "#!/bin/sh",
        f"touch {_ROOT}/pushing",
        f"while [ ! -e {_ROOT}/pushed ]; do sleep 0.2; done",
        "EOF",
        "chmod +x .git/hooks/pre-push",
        f"python {_HOME}/declare.py submit",
    )
    _script(
        "builder",
        "sase monitor start -r 'see how it goes' --next 'Report the build.'"
        f" -s WATCHING -S WATCHED -- 'echo half way; sleep {_FOREVER}'",
    )
    _script(
        "checker", "echo checked > checked.txt", f"python {_HOME}/declare.py prepare"
    )
    question = [{"question": "Which way?", "options": [{"label": "A"}, {"label": "B"}]}]
    _script("asker", f"sase questions '{json.dumps(question)}'")

    launches: list[Callable[[], object]] = [
        lambda: _sase("bead", "work", epic, "--yes-to-all"),
        lambda: _launch(
            "%id:writer\nWrite it.",
            "%id:finisher\nFinish it.",
            "%id:builder\nBuild it.",
            "%id:checker\nCheck it.",
            "%id:asker\nAsk.",
            "%id:waiter\n%wait:anchor\nGo second.",
            "%id:timer\n%wait(time=2h)\nDo it later.",
            "%id:stopped\n%wait:anchor\nGo second.",
            f"%id(dropped, bead={shared})\n%wait:anchor\nDo the work.",
        ),
        # Outside of the project, and it loses its workspace below.
        lambda: _run(
            _BIN / "sase",
            "run",
            "%id:homey\n%model:fakey-large\nLook around.",
            cwd=_HOME,
        ),
    ]
    with ThreadPoolExecutor() as pool:
        for launch in [pool.submit(launch) for launch in launches]:
            launch.result()
    waiting = [*phases[1:], f"{epic}.land", "waiter", "timer", "stopped", "dropped"]
    _wait("the waiting agents", lambda: all(map(_is_waiting, waiting)))
    _wait(
        "the working agents",
        lambda: all(map(_is_working, (phases[0], "writer", "homey", "asker"))),
    )
    _wait("the push", (_ROOT / "pushing").exists)
    _wait("the monitors", lambda: _is_watching("builder") and _is_watching("checker"))
    _sase("agent", "kill", "-n", "stopped")
    _drop_claim("homey")
    # Every place is taken now, so the next one has to queue.
    _configure(1)
    _launch("%id:queued\nTake your turn.")
    _wait("the queued agent", lambda: _is_waiting("queued"))

    _run("git", "clone", "-q", _BEADS, _ELSEWHERE)
    with (
        bead_event_origin("human"),
        BeadProject(_ELSEWHERE, beads_dirname=BEADS_DIRNAME_ROOT) as beads,
    ):
        beads.close([shared], reason="Not needed", resolution="canceled")
    _git(_ELSEWHERE, "add", ".")
    _git(_ELSEWHERE, "commit", "-qm", "cancel")
    (_ROOT / "canceled-elsewhere").touch()
    # A power cut loses the last seconds of what was written. They should be about
    # the agents, and not about this script.
    os.sync()
    return {**facts(), "epic": epic}


def stage_workers() -> dict[str, Any]:
    """Start two agents that work, one of them with unsaved work."""
    for name in ("writer", "reader"):
        for turn in (name, f"{name}--1"):
            (_ROOT / f"{turn}.hold").touch()
    _script("writer", _UNSAVED)
    _launch("%id:writer\nWrite it.", "%id:reader\nRead it.")
    _wait("the working agents", lambda: all(map(_is_working, ("writer", "reader"))))
    workspace = Path(_agents()["writer"]["workspace_dir"])
    _wait("the unsaved work", (workspace / "notes").exists)
    return facts()


def let_everybody_start() -> None:
    """Give every agent that comes back a place."""
    _configure(20)


# --- How things stand -------------------------------------------------------


def facts() -> dict[str, Any]:
    from sase.notifications.store import load_notifications

    agents = {}
    for name, meta in _agents().items():
        done = _read(meta["turn"] / "done.json")
        workspace = Path(meta.get("workspace_dir") or "/nonexistent")
        agents[name] = {
            "turn": meta["turn"].name,
            "alive": _is_alive(meta),
            "waiting": (meta["turn"] / "waiting.json").exists(),
            "done": done.get("outcome") if done else None,
            "workspace": meta.get("workspace_num"),
            "monitor": meta.get("monitor_state"),
            "work": _work(workspace) if name.startswith("writer") else None,
        }
    status = subprocess.run(
        [_BIN / "sase", "reboot", "status", "-j"],
        cwd=_PRIMARY, capture_output=True, text=True,
    )  # fmt: skip
    return {
        "boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "agents": agents,
        "turns": _turns(),
        "status": json.loads(status.stdout or "null"),
        "commits": _git(_REMOTE, "log", "--all", "--format=%s").splitlines(),
        "summaries": [
            row.notes
            for row in load_notifications(include_dismissed=True)
            if row.sender == "reboot_recovery"
        ],
        "canceled_elsewhere": not (_ROOT / "canceled-elsewhere").exists(),
    }


def _work(root: Path) -> list[str] | None:
    if not (root / "notes").exists():
        return None
    return [
        _git(root, "show", ":work"),
        (root / "work").read_text().strip(),
        (root / "notes").read_text().strip(),
    ]


def main() -> int:
    if not _FIRMWARE.exists() or _FIRMWARE.read_text().strip() != PRODUCT:
        print(
            "This only runs in the machine of tools/reboot_vm_proof.", file=sys.stderr
        )
        return 2
    commands: dict[str, Callable[[], object]] = {
        "prepare-machine": prepare_machine,
        "prepare-sase": prepare_sase,
        "stage": stage,
        "stage-workers": stage_workers,
        "let-everybody-start": let_everybody_start,
        "facts": facts,
    }
    (name,) = sys.argv[1:]
    answer = commands[name]()
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
