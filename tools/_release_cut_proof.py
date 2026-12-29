#!/usr/bin/env python3
"""Evidence that one sase version is really on PyPI, for ``tools/release_cut``.

A tag, a draft release or a rehearsal is not proof. Every claim below is read
back from PyPI or GitHub, and one failed claim means no evidence file.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from typing import Any

from _release_cut_facts import RELEASE_WORKFLOW, Services, flatten, run_jobs
from _release_cut_git import CutError, CutRefused


CONFIRM_JOBS = (
    "publish",
    "confirm-install (ubuntu-latest)",
    "confirm-install (macos-latest)",
    "confirm",
)


@dataclass(frozen=True)
class Claim:
    """One proven statement with the command that shows it and its output."""

    title: str
    command: str
    output: str
    language: str = "json"


def _candidate_tool() -> Any:
    """Load the extensionless ``tools/release_candidate`` as a module."""
    path = Path(__file__).with_name("release_candidate")
    loader = SourceFileLoader("release_cut_candidate_tool", str(path))
    spec = spec_from_loader(loader.name, loader)
    if spec is None:
        raise CutError(f"cannot load {path}")
    module = module_from_spec(spec)
    sys.modules[loader.name] = module  # its dataclasses look themselves up here
    loader.exec_module(module)
    return module


def _fetch_json(services: Services, url: str) -> Any:
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    try:
        with services.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise CutError(f"cannot read {url}: {exc}") from exc


def collect_claims(services: Services, version: str) -> tuple[list[Claim], list[str]]:
    """Read everything except the install. Returns the claims and the facts used."""
    repo_name, tag = services.repo_name, f"v{version}"
    release = services.find(f"releases/tags/{tag}")
    if release is None or release.get("draft"):
        raise CutRefused(f"GitHub has no published release for {tag}")
    assets = {item["name"]: item["id"] for item in release.get("assets", [])}
    if "candidate-manifest.json" not in assets:
        raise CutRefused(f"the {tag} release has no candidate-manifest.json")
    manifest = services.github.asset_json(
        assets["candidate-manifest.json"], source="candidate-manifest.json"
    )
    tag_sha = services.get(f"commits/{tag}").get("sha")
    if manifest.get("sha") != tag_sha or manifest.get("version") != version:
        raise CutRefused(f"candidate-manifest.json does not describe {tag}")

    pypi_url = f"https://pypi.org/pypi/sase/{version}/json"
    files = _pypi_files(_fetch_json(services, pypi_url), version)
    candidate = _candidate_tool()
    try:
        candidate.confirm_pypi_files(manifest, files)
    except candidate.Refusal as exc:
        raise CutRefused(str(exc)) from exc
    provenance = _provenance(services, version, [item["filename"] for item in files])
    run, jobs = _confirmed_run(services, tag, str(tag_sha))

    claims = [
        Claim(
            "PyPI lists one wheel and one source archive, neither yanked",
            f"curl -fsSL {pypi_url} | jq '[.urls[] | "
            "{filename, packagetype, yanked, size, sha256: .digests.sha256}]'",
            _dump([_file_facts(item) for item in files]),
        ),
        Claim(
            "Both SHA-256 values match candidate-manifest.json on the GitHub release",
            f"gh release download {tag} --repo {repo_name} "
            "--pattern candidate-manifest.json --output - | jq "
            "'{candidate_id, version, tag, sha, core_version, core_source_pin, dists}'",
            _dump(
                {
                    key: manifest.get(key)
                    for key in (
                        "candidate_id",
                        "version",
                        "tag",
                        "sha",
                        "core_version",
                        "core_source_pin",
                        "dists",
                    )
                }
            ),
        ),
        Claim(
            f"PyPI's provenance for both files names {RELEASE_WORKFLOW}",
            "\n".join(
                f"curl -fsSL {_provenance_url(version, name)} "
                "| jq '[.attestation_bundles[].publisher]'"
                for name in provenance
            ),
            _dump(provenance),
        ),
        Claim(
            f"Release run {run['id']} is green through confirm, on Linux and macOS",
            f"gh api 'repos/{repo_name}/actions/runs/{run['id']}/jobs?per_page=100' "
            "--jq '.jobs[] | [.conclusion, .name, .html_url] | @tsv'",
            "\n".join(
                f"{job.get('conclusion')}\t{job.get('name')}\t{job.get('html_url')}"
                for job in jobs
            ),
            "text",
        ),
    ]
    links = [
        f"PyPI: https://pypi.org/project/sase/{version}/",
        f"GitHub release: {release.get('html_url')}",
        f"Release run: {run.get('html_url')}",
        f"Tag: {tag} at {tag_sha}",
    ]
    return claims, links


def _pypi_files(payload: Any, version: str) -> list[dict[str, Any]]:
    files = payload.get("urls") if isinstance(payload, Mapping) else None
    if not isinstance(files, list):
        raise CutError(f"PyPI has no file list for sase {version}")
    kinds = sorted(str(item.get("packagetype")) for item in files)
    if kinds != ["bdist_wheel", "sdist"]:
        raise CutRefused(f"PyPI has {kinds}, expected one wheel and one sdist")
    yanked = [item["filename"] for item in files if item.get("yanked")]
    if yanked:
        raise CutRefused(f"yanked from PyPI: {', '.join(yanked)}")
    return files


def _file_facts(item: Mapping[str, Any]) -> dict[str, Any]:
    facts = {key: item.get(key) for key in ("filename", "packagetype", "yanked")}
    return {**facts, "size": item.get("size"), "sha256": item["digests"]["sha256"]}


def _provenance_url(version: str, filename: str) -> str:
    return f"https://pypi.org/integrity/sase/{version}/{filename}/provenance"


def _provenance(
    services: Services, version: str, filenames: Sequence[str]
) -> dict[str, list[Any]]:
    found: dict[str, list[Any]] = {}
    for name in sorted(filenames):
        payload = _fetch_json(services, _provenance_url(version, name))
        publishers = [b["publisher"] for b in payload.get("attestation_bundles", [])]
        for publisher in publishers or [{}]:
            source = (publisher.get("repository"), publisher.get("workflow"))
            if source != (services.repo_name, RELEASE_WORKFLOW):
                raise CutRefused(f"{name} was not published by {RELEASE_WORKFLOW}")
        found[name] = publishers
    return found


def _confirmed_run(
    services: Services, tag: str, sha: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The newest run at the tag that published and confirmed.

    It can be a later ``mode=resume`` run, so the manifest's build run is not
    enough.
    """
    pages = services.pages(
        f"actions/workflows/{RELEASE_WORKFLOW}/runs?head_sha={sha}"
        "&event=workflow_dispatch"
    )
    for run in flatten(pages, "workflow_runs"):
        if run.get("head_branch") != tag:
            continue
        jobs = run_jobs(services, run["id"])
        green = {job["name"] for job in jobs if job.get("conclusion") == "success"}
        if green.issuperset(CONFIRM_JOBS):
            return run, jobs
    raise CutRefused(f"no {RELEASE_WORKFLOW} run at {tag} is green through confirm")


def install_command(version: str) -> list[str]:
    spec = f"sase=={version}"
    return ["uv", "tool", "run", "--refresh", "--from", spec, "sase", "version", "-j"]


def install_claim(version: str, output: str) -> Claim:
    """Check what a fresh public install reports about itself."""
    try:
        packages = json.loads(output)["packages"]
        found = {p["name"]: p["distribution_version"] for p in packages}
    except (ValueError, KeyError, TypeError) as exc:
        raise CutError(f"cannot read the installed version: {exc}") from exc
    if found.get("sase") != version:
        raise CutRefused(f"the public install reports sase {found.get('sase')}")
    return Claim(
        f"Outside any checkout, a fresh install reports {version}",
        'cd "$(mktemp -d)" && ' + " ".join(install_command(version)),
        output.strip(),
    )


def render_proof(version: str, claims: Sequence[Claim], links: Sequence[str]) -> str:
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ")
    lines = [f"# PyPI proof: sase {version}", "", f"- Collected: {now}"]
    lines += [f"- {link}" for link in links]
    for number, claim in enumerate(claims, start=1):
        lines += ["", f"## {number}. {claim.title}", ""]
        lines += ["```bash", claim.command, "```", ""]
        lines += [f"```{claim.language}", claim.output, "```"]
    return "\n".join(lines) + "\n"


def _dump(payload: Any) -> str:
    return json.dumps(payload, indent=2)
