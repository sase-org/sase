"""Test-only harness that runs the real Rust install recipes on fake builds.

It drives ``just rust-dev-install`` and ``just rust-install`` from this
checkout's Justfile against a throwaway venv and a fake sase-core checkout, so
the recipe wiring, the install tool, and uv are all real. Only the compilers
are fake: ``maturin`` and ``cargo`` are small scripts that emit prepared bytes.

The fake extension is a data file whose first bytes state its size. The fake
``sase_core_rs`` package maps that many bytes through libc, as the dynamic
loader maps segments by the sizes in the ELF headers, and touches every page.
An importer that meets a half-copied file therefore dies of SIGBUS, and one
that meets no file raises ``ModuleNotFoundError``, exactly as in the field.

Nothing here touches the live install: the venv, the checkout, the uv cache,
and the artifact cache all live under the test's temp dir.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import venv
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from tests._justfile_lint_helpers import ROOT, clean_sase_core_env
from tests.dev_update._swap_harness import HARNESS_TIMEOUT_SECONDS, HarnessError

EXTENSION = "sase_core_rs.abi3.so"
PACKAGE = "sase_core_rs"
DEFAULT_VERSION = "1.0.0"

_PACKAGE_INIT = '''\
"""Maps the extension by its declared size, as the dynamic loader does."""

import ctypes
import mmap
import os
from pathlib import Path

_PAGE = 16384
_path = Path(__file__).with_name("sase_core_rs.abi3.so")
try:
    _fd = os.open(_path, os.O_RDONLY)
except FileNotFoundError as exc:
    raise ModuleNotFoundError("No module named 'sase_core_rs.sase_core_rs'") from exc
_head = os.read(_fd, 16)
if len(_head) < 16:
    raise ImportError(f"{_path}: file too short")
_size = int(_head)
_libc = ctypes.CDLL(None, use_errno=True)
_libc.mmap.restype = ctypes.c_void_p
_libc.mmap.argtypes = [
    ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_long,
]
_addr = _libc.mmap(None, _size, mmap.PROT_READ, mmap.MAP_PRIVATE, _fd, 0)
assert _addr not in (None, ctypes.c_void_p(-1).value)
_tags = {ctypes.string_at(_addr + at, 16) for at in range(_PAGE, _size, _PAGE)}
if len(_tags) != 1:
    raise ImportError(f"{_path}: mixed contents {_tags}")
PAYLOAD = _tags.pop().decode().strip()
'''

# ``develop`` models maturin's editable install (1.16.0): it removes the module
# from the source tree, copies the new one over the final path, and registers
# the tree. ``build`` models ``maturin build``: it only writes a wheel.
_FAKE_MATURIN = """\
import base64
import hashlib
import json
import os
import sys
import time
import zipfile
from pathlib import Path

PAGE = 16384
PAGES = 64

args = sys.argv[1:]
if args == ["--version"]:
    print("maturin 0.0.0 (fake)")
    sys.exit(0)

crate = Path.cwd()
spec = json.loads((crate / "build.json").read_text(encoding="utf-8"))
if spec["fails"]:
    print("error: could not compile `sase_core_py`", file=sys.stderr)
    sys.exit(101)

page = spec["payload"].ljust(16).encode() * (PAGE // 16)
data = str(PAGE * PAGES).rjust(16).encode() + page[16:] + page * (PAGES - 1)
source = crate / "python" / "sase_core_rs"
if args[0] == "develop":
    live = source / "sase_core_rs.abi3.so"
    live.unlink(missing_ok=True)
    with open(live, "wb", buffering=0) as handle:
        for at in range(0, len(data), PAGE):
            handle.write(data[at : at + PAGE])
            time.sleep(0.005)
    site = next((Path(os.environ["VIRTUAL_ENV"]) / "lib").glob("python*")) / "site-packages"
    (site / "sase_core_rs.pth").write_text(str(source.parent), encoding="utf-8")
    sys.exit(0)

assert args[0] == "build", args
version = spec["version"]
info = f"sase_core_rs-{version}.dist-info"
scripts = "".join(f"{name}=sase_core_rs:main\\n" for name in spec["scripts"])
members = {
    f"sase_core_rs/{path.name}": path.read_bytes() for path in source.glob("*.py")
}
if spec["ships_extension"]:
    members["sase_core_rs/sase_core_rs.abi3.so"] = data
members |= {
    f"{info}/METADATA": f"Metadata-Version: 2.4\\nName: sase-core-rs\\nVersion: {version}\\n".encode(),
    f"{info}/WHEEL": b"Wheel-Version: 1.0\\nGenerator: fake\\nRoot-Is-Purelib: false\\nTag: py3-none-any\\n",
    f"{info}/entry_points.txt": f"[console_scripts]\\n{scripts}".encode(),
}
record = "".join(
    f"{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(body).digest()).rstrip(b'=').decode()},{len(body)}\\n"
    for name, body in members.items()
)
members[f"{info}/RECORD"] = f"{record}{info}/RECORD,,\\n".encode()
out = Path(args[args.index("--out") + 1])
out.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(out / f"sase_core_rs-{version}-py3-none-any.whl", "w") as archive:
    for name, body in members.items():
        archive.writestr(name, body)
"""

_FAKE_CARGO = """\
#!/bin/sh
profile=
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--profile" ]; then shift; profile="$1"; fi
  shift
done
mkdir -p "$CARGO_TARGET_DIR/$profile"
printf lsp > "$CARGO_TARGET_DIR/$profile/sase-macro-lsp"
"""

_IMPORT = "import sase_core_rs; print(sase_core_rs.PAYLOAD)"


@dataclass(frozen=True)
class ImportResult:
    returncode: int
    payload: str
    error: str


@dataclass
class ImportLog:
    """Every import attempted while a set of importers was running."""

    results: list[ImportResult] = field(default_factory=list)
    _changed: threading.Condition = field(default_factory=threading.Condition)

    @property
    def failures(self) -> set[tuple[int, str]]:
        return {
            (result.returncode, result.error)
            for result in self.results
            if result.returncode != 0
        }

    @property
    def payloads(self) -> set[str]:
        return {result.payload for result in self.results if result.returncode == 0}

    def record(self, result: ImportResult) -> None:
        with self._changed:
            self.results.append(result)
            self._changed.notify_all()

    def wait_for_payload(self, payload: str) -> None:
        """Block until an importer has loaded *payload*, however slow the host."""
        with self._changed:
            if not self._changed.wait_for(
                lambda: payload in self.payloads, HARNESS_TIMEOUT_SECONDS
            ):
                raise HarnessError(f"no importer loaded {payload}: {self.failures}")


@dataclass
class RustInstallSandbox:
    """A throwaway venv, a fake sase-core checkout, and fake compilers."""

    root: Path
    core: Path
    venv: Path
    env: dict[str, str]

    @property
    def python(self) -> Path:
        return self.venv / "bin" / "python"

    @property
    def crate(self) -> Path:
        return self.core / "crates" / "sase_core_py"

    @property
    def package(self) -> Path:
        return self.crate / "python" / PACKAGE

    @property
    def extension(self) -> Path:
        return self.package / EXTENSION

    @property
    def stamp(self) -> Path:
        return self.venv / ".sase-core-rs-source.json"

    @property
    def site_packages(self) -> Path:
        return next((self.venv / "lib").glob("python*")) / "site-packages"

    def dist_info(self, version: str = DEFAULT_VERSION) -> Path:
        return self.site_packages / f"{PACKAGE}-{version}.dist-info"

    def set_build(
        self,
        payload: str,
        *,
        version: str = DEFAULT_VERSION,
        scripts: tuple[str, ...] = ("sase_gateway",),
        fails: bool = False,
        ships_extension: bool = True,
    ) -> None:
        """Choose what the next ``maturin`` run does.

        The file is uncommitted, so it also gives each build its own source
        identity and keeps ``rust-install`` off its clean-tree wheel cache.
        """
        (self.crate / "build.json").write_text(
            json.dumps(
                {
                    "payload": payload,
                    "version": version,
                    "scripts": scripts,
                    "fails": fails,
                    "ships_extension": ships_extension,
                }
            ),
            encoding="utf-8",
        )

    def run(self, recipe: str = "rust-dev-install") -> subprocess.CompletedProcess[str]:
        """Run the real *recipe* against the sandbox venv."""
        return subprocess.run(
            [
                "just",
                "--justfile",
                str(ROOT / "Justfile"),
                "--set",
                "venv_dir",
                str(self.venv),
                "--set",
                "sase_core_dir",
                str(self.core),
                recipe,
                str(self.venv),
            ],
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=HARNESS_TIMEOUT_SECONDS,
            check=False,
        )

    def install(self, recipe: str = "rust-dev-install") -> None:
        """Run *recipe* and require success."""
        completed = self.run(recipe)
        assert completed.returncode == 0, completed.stdout + completed.stderr

    @contextmanager
    def broken_uv(self) -> Iterator[None]:
        """Make every ``uv`` call fail for the whole block."""
        shim = self.root / "fake-bin" / "uv"
        _write_script(shim, "#!/bin/sh\nexit 2\n")
        try:
            yield
        finally:
            shim.unlink()

    def install_wheel(self) -> None:
        """Install the next build as a regular wheel, as the wheel cache does."""
        dist = self.root / "dist"
        for command, cwd in (
            (
                (str(self.venv / "bin" / "maturin"), "build", "--out", str(dist)),
                self.crate,
            ),
            (("uv", "pip", "install", "--python", str(self.python), "--no-deps"), dist),
        ):
            wheels = [str(path) for path in dist.glob("*.whl")] if cwd == dist else []
            subprocess.run(
                [*command, *wheels],
                cwd=cwd,
                env=self.env,
                capture_output=True,
                timeout=HARNESS_TIMEOUT_SECONDS,
                check=True,
            )

    def import_once(self) -> ImportResult:
        """Import the extension in a fresh process, as an ad hoc CLI would."""
        completed = subprocess.run(
            [str(self.python), "-I", "-c", _IMPORT],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=HARNESS_TIMEOUT_SECONDS,
            check=False,
        )
        stderr = completed.stderr.strip().splitlines()
        return ImportResult(
            returncode=completed.returncode,
            payload=completed.stdout.strip(),
            error=stderr[-1] if stderr else "",
        )

    @contextmanager
    def importers(self, workers: int = 3) -> Iterator[ImportLog]:
        """Keep *workers* fresh-process importers looping for the whole block."""
        log = ImportLog()
        stop = threading.Event()
        running = [threading.Event() for _ in range(workers)]

        def loop(started: threading.Event) -> None:
            while not stop.is_set():
                log.record(self.import_once())
                started.set()

        threads = [
            threading.Thread(target=loop, args=(started,), daemon=True)
            for started in running
        ]
        for thread in threads:
            thread.start()
        try:
            for started in running:
                if not started.wait(HARNESS_TIMEOUT_SECONDS):
                    raise HarnessError("an importer never finished its first import")
            yield log
        finally:
            stop.set()
            for thread in threads:
                thread.join(HARNESS_TIMEOUT_SECONDS)


def make_rust_install_sandbox(root: Path) -> RustInstallSandbox:
    """Build the fake checkout, fake compilers, and an empty throwaway venv."""
    venv_dir = root / "venv"
    venv.EnvBuilder(symlinks=True, with_pip=False).create(venv_dir)
    _write_script(
        venv_dir / "bin" / "maturin",
        f'#!/bin/sh\nexec "{sys.executable}" -I -S "{root / "fake_maturin.py"}" "$@"\n',
    )
    (root / "fake_maturin.py").write_text(_FAKE_MATURIN, encoding="utf-8")
    fake_bin = root / "fake-bin"
    fake_bin.mkdir()
    _write_script(fake_bin / "cargo", _FAKE_CARGO)

    core = root / "sase-core"
    package = core / "crates" / "sase_core_py" / "python" / PACKAGE
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(_PACKAGE_INIT, encoding="utf-8")
    (core / "Cargo.toml").write_text(
        '[workspace]\n[workspace.package]\nversion = "1.0.0"\n', encoding="utf-8"
    )
    # The real checkout ignores the same build output.
    (core / ".gitignore").write_text(
        "/target\n**/*.abi3.so\n__pycache__/\n", encoding="utf-8"
    )
    for command in (
        ("init", "--quiet"),
        ("add", "."),
        ("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "x"),
    ):
        subprocess.run(["git", "-C", str(core), *command], check=True)

    env = clean_sase_core_env() | {
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "SASE_ALLOW_STALE_CORE": "1",
        "SASE_CORE_ARTIFACT_CACHE_DIR": str(root / "artifact-cache"),
        "UV_CACHE_DIR": str(root / "uv-cache"),
        "UV_OFFLINE": "1",
    }
    for name in ("SASE_RUST_DEV_PROFILE", "VIRTUAL_ENV", "PYTHONPATH"):
        env.pop(name, None)
    return RustInstallSandbox(root=root, core=core, venv=venv_dir, env=env)


def _write_script(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
