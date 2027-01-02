"""Handler and rendering for ``sase project tree``."""

from __future__ import annotations

import argparse
import json
import sys
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sase.core.project_lifecycle_wire import ProjectRecordWire
from sase.project_tree import load_project_tree

from .project_handler_lifecycle import (
    ProjectLifecycleError,
    get_project_record,
    list_projects_for_state_filter,
)
from .project_handler_render import (
    accent_for_record,
    among_for_records,
    color_enabled,
    tag_for_record,
)

if TYPE_CHECKING:
    from rich.text import Text

_COLUMN_GAP = 2
# Below this, wrapping a list of names only makes it harder to read.
_MIN_WRAP_WIDTH = 20


@dataclass(frozen=True)
class TreePlace:
    """Where one project sits in the tree, for ``sase project show``."""

    repo_type: str | None
    in_loop: bool
    parent: Mapping[str, Any] | None
    lineage: tuple[str, ...]

    def lines(self) -> tuple[str, ...]:
        parent = "-"
        if self.in_loop:
            parent = "- (its parents form a loop; run `sase project tree`)"
        elif self.parent is not None:
            parent = self.parent["name"]
            if self.parent["address"]:
                parent += f" ({self.parent['address']})"
            if not self.parent["on_machine"]:
                parent += ", not on this machine"
        return (
            f"Type: {self.repo_type or '-'}",
            f"Parent: {parent}",
            f"Lineage: {' › '.join(self.lineage) if len(self.lineage) > 1 else '-'}",
        )

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "repo_type": self.repo_type,
            "parent": dict(self.parent) if self.parent else None,
            "lineage": list(self.lineage),
        }


def tree_place(tree: Mapping[str, Any], node_id: str) -> TreePlace | None:
    """Return one node's place in *tree*, or ``None`` when it has none."""

    nodes = {node["id"]: node for node in tree["nodes"]}
    node = nodes.get(node_id)
    if node is None:
        return None
    parent = nodes.get(node["parent"])
    return TreePlace(
        repo_type=node["repo_type"],
        in_loop=node["in_loop"],
        parent=parent
        and {
            "name": parent["name"],
            "address": parent["repo"]["address"] if parent["repo"] else None,
            "on_machine": parent["on_machine"],
        },
        lineage=tuple(nodes[item]["name"] for item in node["lineage"]),
    )


def handle_tree(args: argparse.Namespace) -> int:
    """Print the whole project tree, or one project's part of it."""

    try:
        records = list_projects_for_state_filter("all")
        tree = load_project_tree(records)
    except (
        OSError,
        ValueError,
        RuntimeError,
        ProjectLifecycleError,
        ImportError,
        AttributeError,
    ) as exc:
        print(f"Could not read the project tree: {exc}", file=sys.stderr)
        return 1

    target = None
    if args.project is not None:
        target = _find_node(tree, str(args.project))
        if target is None:
            print(
                f"'{args.project}' is not in the project tree. "
                "Run `sase project tree` to see every project.",
                file=sys.stderr,
            )
            return 1
        tree = _focus(tree, target)

    among = among_for_records(records)
    styles = {
        record.project_name: _Style(
            tag_for_record(record), accent_for_record(record, among=among)
        )
        for record in records
    }
    if args.json:
        nodes = [
            {
                **node,
                "tag": styles[node["id"]].tag if node["id"] in styles else None,
                "accent": styles[node["id"]].accent if node["id"] in styles else None,
            }
            for node in tree["nodes"]
        ]
        document = {**tree, "nodes": nodes, "project": target}
        print(json.dumps(document, indent=2, sort_keys=True))
        return 0
    _TreeView(tree, target, styles).print()
    return 0


def _find_node(tree: Mapping[str, Any], name: str) -> str | None:
    """Find a project as other commands do, then a stand-in by name or address."""

    ids = {node["id"] for node in tree["nodes"]}
    try:
        record: ProjectRecordWire | None = get_project_record(name)
    except ProjectLifecycleError:
        record = None
    if record is not None and record.project_name in ids:
        return record.project_name
    wanted = name.casefold()
    for node in tree["nodes"]:
        address = node["repo"]["address"] if node["repo"] else ""
        if wanted in (node["name"].casefold(), address.casefold()):
            return str(node["id"])
    return None


def _focus(tree: Mapping[str, Any], target: str) -> dict[str, Any]:
    """Keep one project's lineage, everything below it, and their problems."""

    lineage = next(n["lineage"] for n in tree["nodes"] if n["id"] == target)
    nodes = [
        node
        for node in tree["nodes"]
        if node["id"] in lineage or target in node["lineage"]
    ]
    shown = {node["id"] for node in nodes}
    return {
        **tree,
        "nodes": [
            {**node, "children": [item for item in node["children"] if item in shown]}
            for node in nodes
        ],
        "roots": [lineage[0]],
        "problems": [p for p in tree["problems"] if shown.intersection(p["repos"])],
    }


@dataclass(frozen=True)
class _Style:
    tag: str | None = None
    accent: str | None = None


class _TreeView:
    """Draw a tree as aligned rows, then its remarks and problems."""

    def __init__(
        self, tree: Mapping[str, Any], target: str | None, styles: Mapping[str, _Style]
    ) -> None:
        self._nodes = {node["id"]: node for node in tree["nodes"]}
        self._roots = tree["roots"]
        self._problems = tree["problems"]
        self._target = target
        self._styles = styles

    def print(self) -> None:
        from rich.console import Console

        if not self._nodes:
            print("No projects. Run `sase project add REF` to add one.")
            return
        console = Console(highlight=False)
        width = console.width if sys.stdout.isatty() else None
        use_color = color_enabled()
        sections = [self._tree_lines(width), self._parentless(), self._problem_lines()]
        blank = False
        for section in sections:
            if section and blank:
                print()
            for line in section:
                if use_color:
                    console.print(line, soft_wrap=True)
                else:
                    print(line.plain)
            blank = blank or bool(section)

    def _label(self, node: Mapping[str, Any]) -> str:
        style = self._styles.get(node["id"])
        return (style.tag if style else None) or str(node["name"])

    def _drawn(self, root: str) -> bool:
        """A lone project says nothing as a tree, so it is only listed."""

        node = self._nodes[root]
        return bool(
            root == self._target
            or node["children"]
            or node["linked_children"]
            or node["in_loop"]
            or node["repo_type"] == "area"
        )

    def _tree_lines(self, width: int | None) -> list[Text]:
        from rich.text import Text

        # Each row is (prefix, prefix for what continues below it, node or names).
        rows: list[tuple[str, str, Mapping[str, Any] | str]] = []

        def walk(node_id: str, prefix: str, below: str) -> None:
            node = self._nodes[node_id]
            rows.append((prefix, below, node))
            items: list[str | None] = list(node["children"])
            if node["linked_children"] and not self._above_target(node):
                items.append(None)
            for position, item in enumerate(items, start=1):
                last = position == len(items)
                branch = below + ("└── " if last else "├── ")
                rest = below + ("    " if last else "│   ")
                if item is None:
                    rows.append((branch, rest, _linked_names(node)))
                else:
                    walk(item, branch, rest)

        for root in self._roots:
            if self._drawn(root):
                walk(root, "", "")

        column = _COLUMN_GAP + max(
            (
                len(prefix) + len(self._label(content))
                for prefix, _, content in rows
                if not isinstance(content, str)
            ),
            default=0,
        )
        lines: list[Text] = []
        for prefix, rest, content in rows:
            if isinstance(content, str):
                wrapped = [content]
                if width is not None and width - len(prefix) >= _MIN_WRAP_WIDTH:
                    wrapped = textwrap.wrap(
                        content,
                        width - len(prefix),
                        break_long_words=False,
                        break_on_hyphens=False,
                    )
                for number, names in enumerate(wrapped):
                    lines.append(Text((rest if number else prefix) + names, "dim"))
                continue
            line = self._node_line(prefix, content, column)
            if width is not None:
                line.truncate(width, overflow="ellipsis")
            lines.append(line)
        return lines

    def _above_target(self, node: Mapping[str, Any]) -> bool:
        return self._target is not None and self._target not in node["lineage"]

    def _node_line(self, prefix: str, node: Mapping[str, Any], column: int) -> Text:
        from rich.text import Text

        label = self._label(node)
        style = self._styles.get(node["id"])
        color = (style.accent if style else None) or "dim"
        if node["id"] == self._target:
            color = f"bold {color}"
        line = Text()
        line.append(prefix, "dim")
        line.append(label, color)
        marks = [
            mark
            for mark, shown in (
                ("area", node["repo_type"] == "area"),
                ("private", _is_private(node)),
                ("disabled", not node["enabled"]),
                ("in a loop", node["in_loop"]),
                ("not on this machine", not node["on_machine"]),
            )
            if shown
        ]
        if marks or node["summary"]:
            line.append(" " * (column - len(line)))
            line.append(" · ".join(marks), "dim")
            if marks and node["summary"]:
                line.append(" · ", "dim")
            line.append(node["summary"])
        return line

    def _parentless(self) -> list[Text]:
        from rich.text import Text

        ids = [p["repos"][0] for p in self._problems if p["kind"] == "no_parent"]
        if not ids:
            return []
        line = Text("No parent:")
        for node_id in ids:
            style = self._styles.get(node_id)
            line.append(" ")
            line.append(
                self._label(self._nodes[node_id]),
                (style.accent if style else None) or "",
            )
        return [line]

    def _problem_lines(self) -> list[Text]:
        from rich.text import Text

        errors = [p for p in self._problems if p["severity"] == "error"]
        if not errors:
            return []
        lines = [Text("Problems:", "bold")]
        for problem in errors:
            lines.append(Text.assemble(("  ✗ ", "red"), problem["message"]))
            lines.append(Text.assemble(("    Fix: ", "dim"), problem["fix"]))
        return lines


def _is_private(item: Mapping[str, Any]) -> bool:
    return bool(item["repo"]) and item["repo"]["visibility"] == "private"


def _linked_names(node: Mapping[str, Any]) -> str:
    return ", ".join(
        linked["name"] + (" (private)" if _is_private(linked) else "")
        for linked in node["linked_children"]
    )


__all__ = ["TreePlace", "handle_tree", "tree_place"]
