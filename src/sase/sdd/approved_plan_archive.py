"""Read approved sponsors from one immutable upstream plans snapshot.

An archive repair can copy an unapproved proposal. Match the current sponsor
against the blob written by an approval commit at that exact path. Batch both
blob reads and the history walk, including for coverage on large projects.
"""

from __future__ import annotations

import io
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
import re
import subprocess
import time

from sase.artifact_links.derive._plan_implements import plan_sponsor
from sase.sdd.plan_tiers import parse_plan_frontmatter

_PLAN_REF = re.compile(r"plan:[0-9]{6}/[^/\0\n]+\.md")
_SPONSOR_FIELD = re.compile(rb"(?m)^[ \t]*['\"]?(?:bead|parent_bead)['\"]?[ \t]*:")
_APPROVAL = (b"Archive approved plan ", b"Link approved epic plan to its bead: ")
_BATCH_SIZE = 256


@dataclass(frozen=True)
class ApprovedPlan:
    sponsor: str
    content: str | None


def _remaining(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("plan scan budget exhausted")
    return remaining


def _git(root: Path, deadline: float | None, *args: str, data: bytes = b"") -> bytes:
    return subprocess.run(
        ["git", "--literal-pathspecs", *args],
        cwd=root,
        input=data,
        capture_output=True,
        timeout=_remaining(deadline),
        check=True,
    ).stdout


def _blobs(root: Path, ids: Iterable[str], deadline: float | None) -> dict[str, bytes]:
    unique = dict.fromkeys(ids)
    if not unique:
        return {}
    data = "".join(f"{oid}\n" for oid in unique).encode("ascii")
    stream = io.BytesIO(_git(root, deadline, "cat-file", "--batch", data=data))
    result = {}
    for oid in unique:
        name, kind, size = stream.readline().split()
        if name.decode("ascii") != oid or kind != b"blob":
            raise ValueError("unexpected plan object")
        result[oid] = stream.read(int(size))
        if stream.read(1) != b"\n":
            raise ValueError("incomplete plan object")
    return result


def _approval_blobs(
    root: Path, tip: str, refs: set[str], deadline: float | None
) -> dict[str, set[str]]:
    # One log for all plans. Check subjects as --grep also searches commit bodies.
    raw = _git(
        root,
        deadline,
        "log",
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "--diff-filter=AM",
        "--format=%x01%s",
        "-z",
        *(f"--grep=^{prefix.decode()}" for prefix in _APPROVAL),
        tip,
        "--",
    )
    fields = iter(raw.split(b"\0"))
    approved = False
    result: dict[str, set[str]] = {}
    for field in fields:
        if field.startswith(b"\x01"):
            approved = field[1:].startswith(_APPROVAL)
        elif field:
            _, mode, _, oid, _ = field.split()
            path = next(fields, None)
            if path is None:
                raise ValueError("incomplete plan history")
            ref = "plan:" + path.decode("utf-8", errors="surrogateescape")
            if approved and mode.startswith(b"100") and ref in refs:
                result.setdefault(ref, set()).add(oid.decode("ascii"))
    return result


def _sponsor(blob: bytes) -> str | None:
    if not blob.startswith(b"---") or not _SPONSOR_FIELD.search(
        blob.partition(b"\n---")[0]
    ):
        return None
    fields, error = parse_plan_frontmatter(blob.decode("utf-8").replace("\r\n", "\n"))
    return None if error else plan_sponsor(fields)


def approved_plans(
    root: Path,
    refs: Collection[str],
    *,
    deadline: float | None = None,
    checked: dict[str, tuple[str, str | None]] | None = None,
) -> dict[str, ApprovedPlan]:
    """Return verified plans. A failed Git read never means zero approvals.

    During checkpoint migration retain only blob identities and verified sponsor
    IDs. A later tick can reuse completed batches even as new plans arrive.
    """
    wanted = {ref for ref in refs if _PLAN_REF.fullmatch(ref)}
    if not wanted:
        return {}
    if _git(root, deadline, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("incomplete plan history")
    tip = _git(root, deadline, "rev-parse", "--verify", "@{upstream}").decode().strip()
    paths = {ref[5:] for ref in wanted}
    if len(paths) > _BATCH_SIZE:
        paths = {path.split("/")[0] for path in paths}
    tree = _git(root, deadline, "ls-tree", "-rz", tip, "--", *sorted(paths))
    pending: dict[str, str] = {}
    result: dict[str, ApprovedPlan] = {}
    for record in tree.split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        ref = "plan:" + path.decode("utf-8", errors="surrogateescape")
        if ref not in wanted or not meta.startswith(b"100"):
            continue
        oid = meta.split()[2].decode("ascii")
        prior = checked.get(ref) if checked is not None else None
        if prior is not None and prior[0] == oid:
            if prior[1]:
                result[ref] = ApprovedPlan(prior[1], None)
        else:
            pending[ref] = oid

    history = None
    for batch in batched(pending, _BATCH_SIZE):
        current = _blobs(root, (pending[ref] for ref in batch), deadline)
        sponsors = {}
        for ref in batch:
            _remaining(deadline)
            if sponsor := _sponsor(current[pending[ref]]):
                sponsors[ref] = sponsor
        if sponsors and history is None:
            history = _approval_blobs(root, tip, wanted, deadline)
        historical = {oid for ref in sponsors for oid in (history or {}).get(ref, ())}
        older = _blobs(root, historical - current.keys(), deadline)
        for ref, sponsor in sponsors.items():
            _remaining(deadline)
            for oid in (history or {}).get(ref, ()):
                if (
                    oid == pending[ref]
                    or _sponsor(current[oid] if oid in current else older[oid])
                    == sponsor
                ):
                    content = (
                        current[pending[ref]].decode("utf-8").replace("\r\n", "\n")
                    )
                    result[ref] = ApprovedPlan(sponsor, content)
                    break
        if checked is not None:
            checked.update(
                {
                    ref: (pending[ref], result[ref].sponsor if ref in result else None)
                    for ref in batch
                }
            )
    _remaining(deadline)
    return result
