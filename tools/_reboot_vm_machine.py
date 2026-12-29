"""A disposable QEMU machine with systemd and this checkout of SASE.

Nothing here needs root, and nothing touches the machine it runs on. The network of
a machine under test reaches nothing: only the forwarded SSH port on the loopback
address of the host works. The one download is the Debian image, which is checked and
kept, as is the image with the few packages that it lacks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from typing import Any
import urllib.request

from _reboot_vm_guest import PRODUCT

REPO = Path(__file__).resolve().parents[1]
CACHE = Path(
    os.environ.get("SASE_REBOOT_VM_CACHE", "~/.cache/sase-reboot-vm")
).expanduser()

_IMAGE = "debian-13-genericcloud-amd64.qcow2"
_IMAGES = "https://cloud.debian.org/images/cloud/trixie/latest"
_PROGRAMS = (
    "qemu-system-x86_64",
    "qemu-img",
    "genisoimage",
    "mkfs.ext4",
    "ssh",
    "ssh-keygen",
)

#: Where the read-only image with SASE is mounted.
_SASE = "/opt/sase"
PYTHON = f"{_SASE}/venv/bin/python"
_GUEST = f"{_SASE}/repo/tools/_reboot_vm_guest.py"

#: Packages that only checks, documents or builds need.
_LEFT_OUT = re.compile(
    r"(babel|fontTools|material|mypy|mypyc|mkdocs|hypothesis|virtualenv|coverage"
    r"|_pytest|.*__mypyc\..*|__pycache__|_virtualenv\..*|a1_coverage\.pth)$"
)

_CLOUD_CONFIG = """\
#cloud-config
disable_root: false
users:
  - name: root
    ssh_authorized_keys: ["{key}"]
package_update: true
packages: [git, just]
runcmd:
  - touch /etc/cloud/cloud-init.disabled
  - systemctl disable apt-daily.timer apt-daily-upgrade.timer man-db.timer
  - mkdir -p {sase}
  - echo 'LABEL=sase {sase} ext4 ro 0 0' >> /etc/fstab
  - sync
power_state: {{mode: poweroff, delay: now, condition: true}}
"""

#: What differs in the copy of SASE. It continues nobody on a model that a person
#: could not pick, and Fakey, the only provider in there, is hidden from people.
_CHANGES = {
    "llm_provider/fakey.py": (
        r"(def llm_hidden_from_model_pickers\(self\) -> bool:\n(?:    .*\n)*?"
        r"        return) True",
        r"\1 False",
    ),
}
#: An emulated processor is about ten times slower. Then a command under watch gets
#: more time to start. No limit of the restart itself is changed.
_CHANGES_IF_EMULATED = {
    f"{package}/{module}.py": (rf"(?m)^({name} = )[0-9.]+$", rf"\g<1>{seconds}")
    for package, module, name, seconds in (
        ("procs", "spawn", "_SUPERVISOR_BOOTSTRAP_PID_TIMEOUT_SECONDS", 90.0),
        ("monitor", "spawn", "_SUPERVISOR_BOOTSTRAP_PID_TIMEOUT_SECONDS", 90.0),
        ("procs", "runtime", "_START_ACK_TIMEOUT_SECONDS", 120.0),
        ("monitor", "transaction", "MONITOR_START_ACK_TIMEOUT_SECONDS", 120.0),
    )
}


class ProofError(RuntimeError):
    """The machine did not get to where a check could be made."""


def _run(*argv: str | Path, timeout: float = 120) -> str:
    done = subprocess.run(
        list(map(str, argv)), capture_output=True, text=True, timeout=timeout
    )
    if done.returncode:
        raise ProofError(f"{argv[0]} failed:\n{done.stdout}{done.stderr}")
    return done.stdout


def missing_programs() -> list[str]:
    # Debian keeps the tools for file systems where only root looks.
    os.environ["PATH"] += os.pathsep + "/usr/sbin" + os.pathsep + "/sbin"
    return [name for name in _PROGRAMS if shutil.which(name) is None]


def is_fast() -> bool:
    """Return whether this user may use the processor directly."""
    return os.access("/dev/kvm", os.R_OK | os.W_OK)


# --- Images -----------------------------------------------------------------


@contextmanager
def _made_once(path: Path) -> Iterator[Path | None]:
    """Yield where to build *path*, or ``None`` if it is there already."""
    if path.exists():
        yield None
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f"{path.name}.{os.getpid()}")
    try:
        yield draft
        draft.rename(path)
    finally:
        draft.unlink(missing_ok=True)


def _debian() -> Path:
    path = CACHE / _IMAGE
    with _made_once(path) as draft:
        if draft is not None:
            with urllib.request.urlopen(f"{_IMAGES}/SHA512SUMS", timeout=60) as sums:
                expected = next(
                    line.split()[0]
                    for line in sums.read().decode().splitlines()
                    if line.endswith(f" {_IMAGE}")
                )
            digest = hashlib.sha512()
            with (
                urllib.request.urlopen(f"{_IMAGES}/{_IMAGE}", timeout=60) as source,
                draft.open("wb") as target,
            ):
                while part := source.read(1 << 20):
                    digest.update(part)
                    target.write(part)
            if digest.hexdigest() != expected:
                raise ProofError(f"{_IMAGE} has another checksum than Debian says")
    return path


def key() -> Path:
    path = CACHE / "key"
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        _run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path)
    return path


def base_image() -> Path:
    """Return Debian with Git, just, and our key. Only this one boots online."""
    config = _CLOUD_CONFIG.format(
        key=key().with_suffix(".pub").read_text().strip(), sase=_SASE
    )
    name = hashlib.sha256(config.encode()).hexdigest()[:12]
    path = CACHE / f"base-{name}.qcow2"
    debian = _debian()
    with _made_once(path) as draft:
        if draft is not None:
            seed = CACHE / f"seed-{os.getpid()}"
            seed.mkdir()
            try:
                (seed / "meta-data").write_text(
                    f"instance-id: {name}\nlocal-hostname: proof\n"
                )
                (seed / "user-data").write_text(config)
                iso = seed / "seed.iso"
                _run(
                    "genisoimage", "-quiet", "-o", iso, "-V", "cidata", "-J", "-r",
                    seed / "user-data", seed / "meta-data",
                )  # fmt: skip
                _overlay(debian, draft)
                _run(
                    *_qemu(draft, cpus=6),
                    "-drive", f"file={iso},if=virtio,format=raw,readonly=on",
                    "-nic", "user,model=virtio-net-pci",
                    timeout=900,
                )  # fmt: skip
            finally:
                shutil.rmtree(seed)
    return path


def _overlay(base: Path, path: Path) -> None:
    _run(
        "qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", path,
        "12G",
    )  # fmt: skip


def _qemu(disk: Path, *, cpus: int) -> list[str]:
    return [
        "qemu-system-x86_64", "-machine", "q35", "-accel", "kvm" if is_fast() else "tcg,thread=multi,tb-size=1024",
        "-cpu", "max", "-smp", str(cpus), "-m", "6144", "-display", "none",
        "-smbios", f"type=1,product={PRODUCT}",
        "-drive", f"file={disk},if=virtio,cache=writeback",
    ]  # fmt: skip


def sase_image(root: Path) -> Path:
    """Put this checkout, its packages and its Python in one read-only image."""
    tree = root / "sase"
    packages = Path(sysconfig.get_path("purelib"))
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    site = tree / "venv" / "lib" / version / "site-packages"

    def skipped(directory: str, names: list[str]) -> set[str]:
        if Path(directory) == packages:
            return {name for name in names if _LEFT_OUT.match(name)}
        return {name for name in names if name == "__pycache__"}

    shutil.copytree(sys.base_prefix, tree / "python", symlinks=True, ignore=skipped)
    shutil.copytree(packages, site, symlinks=True, ignore=skipped)
    shutil.copytree(REPO / "src", tree / "repo" / "src", ignore=skipped)
    shutil.copytree(REPO / "tools", tree / "repo" / "tools", ignore=skipped)
    shutil.copy(REPO / "pyproject.toml", tree / "repo")
    for path in site.glob("*.pth"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(str(REPO), f"{_SASE}/repo"), encoding="utf-8")
    changes = _CHANGES if is_fast() else {**_CHANGES, **_CHANGES_IF_EMULATED}
    for name, (old, new) in changes.items():
        path = tree / "repo" / "src" / "sase" / name
        text, count = re.subn(old, new, path.read_text(encoding="utf-8"))
        if count != 1:
            raise ProofError(f"{name} changed, and _CHANGES has to follow")
        path.write_text(text, encoding="utf-8")

    scripts = tree / "venv" / "bin"
    scripts.mkdir()
    (tree / "venv" / "pyvenv.cfg").write_text(
        f"home = {_SASE}/python/bin\ninclude-system-site-packages = false\n"
    )
    for name in ("python", "python3", version):
        (scripts / name).symlink_to(f"{_SASE}/python/bin/{version}")
    # The scheduler starts each of its jobs through a program of its own.
    for name, module, function in _programs_of_sase():
        (scripts / name).write_text(
            f"#!{PYTHON}\nimport sys\nfrom {module} import {function}\n"
            f"sys.exit({function}())\n"
        )
        (scripts / name).chmod(0o755)

    # The guest cannot write there, and compiling is much faster out here.
    subprocess.run(
        [
            sys.executable, "-m", "compileall", "-q", "-j", "8",
            "--invalidation-mode", "unchecked-hash", tree,
        ],
        capture_output=True,
    )  # fmt: skip
    image = root / "sase.img"
    with image.open("wb") as stream:
        stream.truncate(2 << 30)
    _run("mkfs.ext4", "-q", "-L", "sase", "-O", "^has_journal", "-d", tree, image)
    shutil.rmtree(tree)
    return image


def _programs_of_sase() -> list[tuple[str, str, str]]:
    programs = metadata.distribution("sase").entry_points.select(
        group="console_scripts"
    )
    return [(program.name, program.module, program.attr) for program in programs]


# --- The machine ------------------------------------------------------------


class Terminal:
    """A login of the person, with a terminal that a test types on."""

    def __init__(self, argv: list[str]) -> None:
        self._output, end = pty.openpty()
        self._process = subprocess.Popen(
            argv, stdin=end, stdout=end, stderr=end, start_new_session=True
        )
        os.close(end)
        self._printed = b""
        self._seen = 0

    def shown(self) -> str:
        while select.select([self._output], [], [], 0)[0]:
            try:
                part = os.read(self._output, 4096)
            except OSError:
                break
            if not part:
                break
            self._printed += part
        text = self._printed.decode(errors="replace").replace("\r\n", "\n")
        return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", text)

    def expect(self, text: str, *, seconds: float = 180) -> None:
        """Wait for *text* after what was expected before."""
        deadline = time.monotonic() + seconds
        while (at := self.shown().find(text, self._seen)) < 0:
            if time.monotonic() > deadline or self._process.poll() is not None:
                raise ProofError(f"the terminal never showed {text!r}:\n{self.shown()}")
            time.sleep(0.1)
        self._seen = at + len(text)

    def type(self, keys: str) -> None:
        os.write(self._output, keys.encode())

    def close(self) -> None:
        if self._process.poll() is None:
            self._process.kill()
        self._process.wait()
        os.close(self._output)


class Machine:
    """One virtual machine. It stays off after each time it goes down."""

    def __init__(
        self, name: str, root: Path, base: Path, sase: Path, *, cpus: int
    ) -> None:
        self.name = name
        self.root = root / name
        self.root.mkdir()
        #: Paths of sockets have to be short.
        self._sockets = Path(tempfile.mkdtemp(prefix="sase-vm-", dir="/tmp"))
        self._sase = sase
        self._cpus = cpus
        self._disk = self.root / "disk.qcow2"
        _overlay(base, self._disk)
        self._process: subprocess.Popen[bytes] | None = None
        self._events: list[dict[str, Any]] = []
        self._port = 0
        #: How far its clock is ahead, which is how a night passes while it is off.
        self.ahead = 0.0

    # --- Power --------------------------------------------------------------

    def boot(self) -> None:
        assert self._process is None
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self._port = probe.getsockname()[1]
        qmp = self._sockets / "qmp"
        clock = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + self.ahead)
        )
        self._events = []
        with (self.root / "console.log").open("ab") as log:
            self._process = subprocess.Popen(
                [
                    *_qemu(self._disk, cpus=self._cpus),
                    "-name", f"sase-reboot-{self.name}", "-no-reboot",
                    "-serial", "stdio", "-rtc", f"base={clock}",
                    "-qmp", f"unix:{qmp},server=on,wait=off",
                    "-drive", f"file={self._sase},if=virtio,format=raw,readonly=on",
                    "-nic", "user,model=virtio-net-pci,restrict=on,"
                    f"hostfwd=tcp:127.0.0.1:{self._port}-:22",
                ],
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                start_new_session=True,
            )  # fmt: skip
        threading.Thread(target=self._listen, args=(qmp,), daemon=True).start()
        self.wait_until(lambda: self._connect("root"), "SSH", seconds=400)

    def _listen(self, path: Path) -> None:
        """Keep what QEMU says, which tells a restart from other ways to end."""
        with socket.socket(socket.AF_UNIX) as control:
            for _ in range(100):
                try:
                    control.connect(str(path))
                    break
                except OSError:
                    time.sleep(0.1)
            path.unlink(missing_ok=True)
            try:
                control.sendall(b'{"execute": "qmp_capabilities"}')
                for line in control.makefile():
                    self._events.append(json.loads(line))
            except OSError:
                return

    def is_on(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def cut_power(self) -> None:
        assert self._process is not None
        self._process.kill()
        self._is_off()

    def wait_for_restart(self, *, seconds: float = 300) -> None:
        """Wait until the guest resets the machine, as a reboot does."""
        assert self._process is not None
        try:
            self._process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            raise ProofError("the machine did not restart") from None
        time.sleep(0.5)
        reasons = [
            event["data"].get("reason")
            for event in self._events
            if event.get("event") == "SHUTDOWN"
        ]
        self._is_off()
        if reasons != ["guest-reset"]:
            raise ProofError(f"the machine went down without a restart: {reasons}")

    def _is_off(self) -> None:
        assert self._process is not None
        self._process.wait()
        self._process = None
        for path in self._sockets.iterdir():
            path.unlink(missing_ok=True)

    def close(self, *, keep: bool = False) -> None:
        if self.is_on() and self._process is not None:
            os.killpg(self._process.pid, signal.SIGKILL)
            self._is_off()
        shutil.rmtree(self._sockets, ignore_errors=True)
        if not keep:
            self._disk.unlink(missing_ok=True)

    # --- What happens on it -------------------------------------------------

    def _connect(self, user: str) -> bool:
        """Open the one connection of *user*, because each new one is slow.

        It outlives its command, so it must not get the output of anybody.
        """
        done = subprocess.run(
            self._ssh(user, "-M", "-N", "-f"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        return done.returncode == 0

    def _ssh(self, user: str, *options: str) -> list[str]:
        return [
            "ssh", "-F", "/dev/null", "-i", str(key()), "-p", str(self._port), "-q",
            "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
            "-o", "ConnectTimeout=20", "-o", f"ControlPath={self._sockets}/ssh-%r",
            *options, f"{user}@127.0.0.1",
        ]  # fmt: skip

    def run(self, command: str, *, user: str = "tester", seconds: float = 300) -> str:
        if not (self._sockets / f"ssh-{user}").exists():
            self._connect(user)
        done = subprocess.run(
            [*self._ssh(user), command],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=seconds,
        )  # fmt: skip
        if done.returncode:
            raise ProofError(f"`{command}` failed:\n{done.stdout}{done.stderr}")
        return done.stdout

    def guest(self, *argv: str, user: str = "tester", seconds: float = 900) -> Any:
        """Run one command of the program inside, and return its answer."""
        words = " ".join(argv)
        shown = self.run(
            f"bash -lc '{PYTHON} {_GUEST} {words}'", user=user, seconds=seconds
        )
        return json.loads(shown.splitlines()[-1])

    def terminal(self, command: str) -> Terminal:
        return Terminal([*self._ssh("tester", "-tt"), f"bash -lc '{command}'"])

    def wait_until(
        self, condition: Callable[[], object], what: str, *, seconds: float
    ) -> None:
        deadline = time.monotonic() + seconds
        while not condition():
            if not self.is_on():
                raise ProofError(f"the machine went down before {what}")
            if time.monotonic() > deadline:
                raise ProofError(f"waited too long for {what}")
            time.sleep(1)
