"""Rich styles for output-variable values."""

from __future__ import annotations

from sase.core.output_variable_values import VarValue

_VALUE_STYLES = {
    "string": "#5FD75F",
    "number": "#FFAF5F",
    "boolean": "italic #AFAFAF",
    "null": "italic #AFAFAF",
    "list": "dim",
    "map": "dim",
}


def var_value_style(value: VarValue) -> str:
    """Return the Rich style for an inline preview of *value*."""
    if value is None:
        return _VALUE_STYLES["null"]
    if isinstance(value, bool):
        return _VALUE_STYLES["boolean"]
    if isinstance(value, (int, float)):
        return _VALUE_STYLES["number"]
    if isinstance(value, str):
        return _VALUE_STYLES["string"]
    if isinstance(value, list):
        return _VALUE_STYLES["list"]
    return _VALUE_STYLES["map"]


__all__ = ["var_value_style"]
