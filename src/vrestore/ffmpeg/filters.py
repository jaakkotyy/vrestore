"""Filter objects that render to correctly escaped FFmpeg filtergraph text.

FFmpeg parses a filtergraph in two levels, and each level strips one layer
of backslash escaping:

1. The graph parser splits on  [ ] , ;  -> escape \\ ' [ ] , ;
2. The option parser splits on  :       -> escape \\ ' :

So a value is escaped for level 2 first, then the whole option string for
level 1. A Windows path C:/x/a.trf ends up as  C\\\\:/x/a.trf  on the
command line, which FFmpeg reads back as C:/x/a.trf.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import Enum
from fractions import Fraction
from pathlib import PurePath
from typing import Any

_OPTION_SPECIAL = "\\':"
_GRAPH_SPECIAL = "\\'[],;"


def _escape(text: str, special: str) -> str:
    return "".join(f"\\{ch}" if ch in special else ch for ch in text)


def escape_option_value(value: str) -> str:
    return _escape(value, _OPTION_SPECIAL)


def escape_graph(text: str) -> str:
    return _escape(text, _GRAPH_SPECIAL)


def format_number(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.6f}".rstrip("0").rstrip(".")


def format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, Fraction):
        return str(value.numerator) if value.denominator == 1 else f"{value.numerator}/{value.denominator}"
    if isinstance(value, float):
        return format_number(value)
    if isinstance(value, PurePath):
        return value.as_posix()  # FFmpeg accepts forward slashes on Windows
    return str(value)


class Filter:
    """One filter, e.g. Filter("bwdif", mode="send_field") -> 'bwdif=mode=send_field'.

    Options whose value is None are left out, so callers can pass optional
    settings without branching.
    """

    __slots__ = ("name", "positional", "options")

    def __init__(self, name: str, *positional: Any, **options: Any):
        self.name = name
        self.positional = tuple(positional)
        self.options = {k: v for k, v in options.items() if v is not None}

    def args_text(self) -> str:
        parts = [escape_option_value(format_value(v)) for v in self.positional]
        parts += [f"{k}={escape_option_value(format_value(v))}" for k, v in self.options.items()]
        return ":".join(parts)

    def render(self) -> str:
        args = self.args_text()
        return f"{self.name}={escape_graph(args)}" if args else self.name

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Filter)
            and (self.name, self.positional, self.options) == (other.name, other.positional, other.options)
        )

    def __hash__(self) -> int:
        return hash((self.name, self.positional, tuple(self.options.items())))

    def __repr__(self) -> str:
        return f"Filter({self.render()!r})"


def render_chain(filters: Iterable[Filter]) -> str:
    return ",".join(f.render() for f in filters)


def render_labeled_chain(inputs: Sequence[str], filters: Sequence[Filter], outputs: Sequence[str]) -> str:
    """'[0:v:0]bwdif=...,hqdn3d=...[vout]'"""
    head = "".join(f"[{label}]" for label in inputs)
    tail = "".join(f"[{label}]" for label in outputs)
    return f"{head}{render_chain(filters)}{tail}"
