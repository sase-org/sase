"""Local macro handling for multi-prompt launches."""

import json
import os
import re
import tempfile
from collections.abc import Mapping, MutableMapping
from typing import Any

from sase.legacy_xprompt_names import (
    LEGACY_LOCAL_MACROS_NESTED_KEY,
    LOCAL_MACROS_NESTED_KEY,
)
from sase.macro._directive_types import _DIRECTIVE_ALIASES, _DIRECTIVE_PATTERN
from sase.macro.models import UNSET as _UNSET
from sase.macro.models import Macro

LOCAL_MACROS_ENV = "SASE_AGENT_LOCAL_MACROS"


def read_local_macros_path(environ: Mapping[str, str]) -> str | None:
    """Return the local-macros file path."""
    return environ.get(LOCAL_MACROS_ENV)


def take_local_macros_path(environ: MutableMapping[str, str]) -> str | None:
    """Pop the local-macros file path."""
    return environ.pop(LOCAL_MACROS_ENV, None)


def set_local_macros_path(environ: MutableMapping[str, str], path: str) -> None:
    """Publish the local-macros file path."""
    environ[LOCAL_MACROS_ENV] = path


def restore_local_macros_path(
    environ: MutableMapping[str, str], path: str | None
) -> None:
    """Restore a previously saved local-macros file path, or clear the key."""
    if path is None:
        environ.pop(LOCAL_MACROS_ENV, None)
    else:
        set_local_macros_path(environ, path)


def extract_called_macro_names(text: str, available_macros: set[str]) -> set[str]:
    """Extract macro names called in *text*.

    Supports shorthand syntaxes by preprocessing before extraction.
    """
    from sase.macro._parsing import preprocess_shorthand_syntax
    from sase.macro.workflow_validator_extract import extract_macro_calls

    preprocessed = preprocess_shorthand_syntax(text, available_macros)
    return {
        call.name
        for call in extract_macro_calls(preprocessed)
        if call.name in available_macros
    } | _model_directive_macro_names(preprocessed, available_macros)


def _model_directive_macro_names(
    text: str,
    available_macros: set[str],
) -> set[str]:
    """Return local macro names referenced as ``%model:#name`` values."""
    names: set[str] = set()
    for match in re.finditer(_DIRECTIVE_PATTERN, text, re.MULTILINE):
        name = _DIRECTIVE_ALIASES.get(match.group(1), match.group(1))
        if name != "model":
            continue
        colon_arg = match.group(3)
        if colon_arg is None:
            continue
        if colon_arg.startswith("`") and colon_arg.endswith("`"):
            colon_arg = colon_arg[1:-1]
        if not colon_arg.startswith("#"):
            continue
        candidate = colon_arg[1:]
        if candidate in available_macros:
            names.add(candidate)
    return names


def local_macros_for_segment(
    segment: str, local_macros: dict[str, Macro]
) -> dict[str, Macro]:
    """Return only local macros referenced by this segment.

    Includes transitive references between local macros so a called macro
    can depend on other local macros.
    """
    if not local_macros:
        return {}

    available = set(local_macros.keys())
    needed = extract_called_macro_names(segment, available)
    queue = list(needed)

    while queue:
        name = queue.pop()
        xp = local_macros.get(name)
        if xp is None:
            continue
        for called in extract_called_macro_names(xp.content, available):
            if called not in needed:
                needed.add(called)
                queue.append(called)

    # Preserve original definition order for deterministic serialization.
    return {name: xp for name, xp in local_macros.items() if name in needed}


def local_macros_payload(macros: Mapping[str, Macro]) -> dict[str, object]:
    """Return local macros as the JSON object that a local-macros file holds."""

    def serialize_macro(xp: Macro) -> dict[str, object]:
        return {
            "name": xp.name,
            "content": xp.content,
            "inputs": [
                {
                    "name": inp.name,
                    "type": inp.type.value,
                    "default": None if inp.default is _UNSET else inp.default,
                    "is_step_input": inp.is_step_input,
                    "description": inp.description,
                    "repeatable": inp.repeatable,
                    "keyword_only": inp.keyword_only,
                    "named_type": inp.named_type,
                    "value_role": inp.value_role,
                    "choices": [
                        {
                            "value": choice.value,
                            **(
                                {"label": choice.label}
                                if choice.label is not None
                                else {}
                            ),
                            **(
                                {"description": choice.description}
                                if choice.description is not None
                                else {}
                            ),
                        }
                        for choice in inp.choices
                    ],
                }
                for inp in xp.inputs
            ],
            "source_path": xp.source_path,
            "tags": [t.value for t in xp.tags],
            LOCAL_MACROS_NESTED_KEY: {
                name: serialize_macro(local) for name, local in xp.local_macros.items()
            },
        }

    return {name: serialize_macro(xp) for name, xp in macros.items()}


def serialize_local_macros(
    macros: dict[str, Macro],
    *,
    directory: str | os.PathLike[str] | None = None,
) -> str:
    """Serialize local macros to a temp JSON file.

    Returns the path to the temp file. By default the managed handoff tmp
    directory is used; callers that need the file to outlive that directory's
    retention horizon can provide a durable directory.
    """
    return write_local_macros_payload(local_macros_payload(macros), directory=directory)


def write_local_macros_payload(
    data: Mapping[str, object],
    *,
    directory: str | os.PathLike[str] | None = None,
) -> str:
    """Write what :func:`local_macros_payload` returned to a temp JSON file."""
    target_directory: str | os.PathLike[str]
    if directory is None:
        from sase.core.paths import get_sase_managed_tmpdir

        target_directory = get_sase_managed_tmpdir("handoff")
    else:
        target_directory = directory
        os.makedirs(target_directory, exist_ok=True)

    fd, path = tempfile.mkstemp(
        suffix=".json",
        prefix="sase_local_macros_",
        dir=target_directory,
    )
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return path


def deserialize_local_macros(path: str) -> dict[str, Macro]:
    """Read a local-macros JSON file and reconstruct Macro objects."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return local_macros_from_payload(data)


def local_macros_from_payload(data: Mapping[str, Any]) -> dict[str, Macro]:
    """Reconstruct the Macro objects behind :func:`local_macros_payload`."""
    from sase.macro.models import InputArg, InputChoice, InputType
    from sase.macro.tags import parse_tags

    def deserialize_macro(entry: dict[str, Any]) -> Macro:
        inputs = []
        for inp in entry.get("inputs", []):
            if not isinstance(inp, dict):
                continue
            default = inp.get("default")
            if default is None:
                default = _UNSET
            choices_data = inp.get("choices", [])
            choices = (
                tuple(
                    InputChoice(
                        value=str(choice["value"]),
                        label=(
                            None
                            if choice.get("label") is None
                            else str(choice["label"])
                        ),
                        description=(
                            None
                            if choice.get("description") is None
                            else str(choice["description"])
                        ),
                    )
                    for choice in choices_data
                    if isinstance(choice, dict) and "value" in choice
                )
                if isinstance(choices_data, list)
                else ()
            )
            inputs.append(
                InputArg(
                    name=inp["name"],
                    type=InputType(inp.get("type", "line")),
                    default=default,
                    is_step_input=inp.get("is_step_input", False),
                    description=inp.get("description"),
                    repeatable=inp.get("repeatable", False),
                    keyword_only=inp.get("keyword_only", False) is True,
                    choices=choices,
                    named_type=inp.get("named_type"),
                    value_role=inp.get("value_role"),
                )
            )
        nested_data = entry.get(LOCAL_MACROS_NESTED_KEY)
        if not isinstance(nested_data, dict):
            nested_data = entry.get(LEGACY_LOCAL_MACROS_NESTED_KEY, {})
        nested = (
            {
                name: deserialize_macro(local)
                for name, local in nested_data.items()
                if isinstance(name, str) and isinstance(local, dict)
            }
            if isinstance(nested_data, dict)
            else {}
        )
        return Macro(
            name=entry["name"],
            content=entry["content"],
            inputs=inputs,
            source_path=entry.get("source_path"),
            tags=parse_tags(entry.get("tags")),
            local_macros=nested,
        )

    result: dict[str, Macro] = {}
    for name, entry in data.items():
        if isinstance(name, str) and isinstance(entry, dict):
            result[name] = deserialize_macro(entry)
    return result
