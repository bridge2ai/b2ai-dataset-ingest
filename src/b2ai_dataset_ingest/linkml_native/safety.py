"""Keep cell values and participant ids out of everything linkml-map says.

The pipeline promises that log records, warnings and error messages name a table, a class or
a slot, never a cell value and never a participant id: the real releases are protected
health information. linkml-map breaks that promise by construction. Its DEBUG records print
whole source rows, its WARNINGs quote the operands of a failed comparison and the values of
a pivot, and its exceptions (``TransformationError`` and what it wraps) quote the offending
cell and keep the source row as an attribute.

So the runner only ever calls linkml-map through this module, which does three things:

* **Log records.** A log-record factory rewrites every record made by linkml-map, LinkML or
  the expression evaluator (told apart by logger name and by the file that made the call, so
  a root-logger call from inside those packages is caught too) into a fixed text naming only
  the level, logger, function and line. A factory rather than a filter or a level cap,
  because it sees every record at creation whatever its level and whichever handler later
  receives it, and nobody downstream can lower it away.
* **Exceptions.** :func:`boundary` re-raises any exception out of linkml-map as
  :class:`SafeTransformError`, naming the spec, the class derivation and the slot (spec
  names, recovered from ``TransformationError``) and the original exception's type. It is
  raised after the ``except`` block has ended, so it carries no ``__context__`` and no
  reference to the row.
* **Warnings.** A warning raised from inside those packages keeps its category and location
  and loses its text.

Set ``B2AI_LINKML_UNSAFE_DEBUG=1`` to switch all three off, on synthetic input only, to read
the messages while writing a spec. It is read at every call.

Ported, reduced, from the November engine experiment (``experiments/linkml_map_engine``),
which also had to guard linkml-map's loaders and DuckDB spill files. This runner hands
linkml-map one record at a time and never uses either.
"""

from __future__ import annotations

import contextlib
import importlib.util
import logging
import os
import sys
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

#: Set to ``1`` to switch the guard off (synthetic input only: messages then carry values).
UNSAFE_ENV = "B2AI_LINKML_UNSAFE_DEBUG"

#: Packages whose log records, warnings and exceptions can carry a cell value.
GUARDED_PACKAGES = ("linkml_map", "linkml", "linkml_runtime", "simpleeval")

T = TypeVar("T")


def active() -> bool:
    """The guard is on unless ``B2AI_LINKML_UNSAFE_DEBUG=1``."""
    return os.environ.get(UNSAFE_ENV, "") != "1"


class SafeTransformError(RuntimeError):
    """An exception from linkml-map, restated without any value it carried."""

    def __init__(self, spec: str, derivation: str | None, slot: str | None, original: str):
        self.spec = spec
        self.derivation = derivation
        self.slot = slot
        self.original = original
        where = f"spec {spec!r}"
        if derivation:
            where += f", class derivation {derivation!r}"
        if slot:
            where += f", slot {slot!r}"
        super().__init__(
            f"linkml-map failed in {where}: {original} (message withheld because it can carry "
            f"cell values; rerun on synthetic input with {UNSAFE_ENV}=1 to read it)"
        )


def boundary(call: Callable[[], T], spec: str, derivation: str | None) -> T:
    """Run ``call``; re-raise anything it raises as a :class:`SafeTransformError`."""
    if not active():
        return call()
    failure: tuple[str, str | None, str | None] | None = None
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 - every exception type can carry a value
        failure = _describe(exc)
        del exc
    original, found_derivation, slot = failure
    raise SafeTransformError(spec, found_derivation or derivation, slot, original)


def _describe(exc: BaseException) -> tuple[str, str | None, str | None]:
    """The exception's type, and the class derivation and slot it names: spec names only."""
    from linkml_map.transformer.errors import TransformationError

    derivation = slot = None
    seen: set[int] = set()
    node: BaseException | None = exc
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        if isinstance(node, TransformationError):
            derivation = derivation or node.class_derivation_name
            slot = slot or node.slot_derivation_name
        node = getattr(node, "cause", None) or node.__cause__ or node.__context__
    name = type(exc).__qualname__
    cause = getattr(exc, "cause", None)
    if isinstance(exc, TransformationError) and isinstance(cause, BaseException):
        name = f"{name}({type(cause).__qualname__})"
    return name, derivation, slot


# -- log records ------------------------------------------------------------------------------

REDACTED = "[linkml_native.safety] %s record from %s:%s:%d withheld (it may carry cell values)"
_DIRS: tuple[str, ...] = ()


def _package_dirs() -> tuple[str, ...]:
    dirs: list[str] = []
    for name in GUARDED_PACKAGES:
        spec = None
        with contextlib.suppress(Exception):
            spec = importlib.util.find_spec(name)
        if spec is None or not spec.origin:
            continue
        origin = Path(spec.origin)
        # A package: its directory. A single module (simpleeval.py): the file itself.
        target = origin.parent if origin.name == "__init__.py" else origin
        dirs.extend([str(target.resolve()), str(target)])
    return tuple(dict.fromkeys(dirs))


def _guarded(name: str, filename: str) -> bool:
    by_name = any(name == pkg or name.startswith(pkg + ".") for pkg in GUARDED_PACKAGES)
    return by_name or (bool(filename) and filename.startswith(_DIRS))


def _install_logging() -> None:
    previous = logging.getLogRecordFactory()
    if getattr(previous, "b2ai_linkml_safety", False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        if active() and _guarded(record.name, record.pathname):
            record.msg = REDACTED
            record.args = (record.levelname, record.name, record.funcName, record.lineno)
            record.exc_info = record.exc_text = record.stack_info = None
        return record

    factory.b2ai_linkml_safety = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)
    # Only to avoid building records nobody may read; the factory is what guarantees it.
    for name in GUARDED_PACKAGES:
        logger = logging.getLogger(name)
        if logger.level == logging.NOTSET or logger.level < logging.WARNING:
            logger.setLevel(logging.WARNING)


# -- warnings ---------------------------------------------------------------------------------


def _install_warnings() -> None:
    if getattr(warnings.warn, "b2ai_linkml_safety", False):
        return
    plain_warn, plain_explicit = warnings.warn, warnings.warn_explicit

    def caller(depth: int) -> str:
        try:
            return sys._getframe(depth + 1).f_code.co_filename
        except ValueError:
            return ""

    def warn(message: Any, category: Any = None, stacklevel: int = 1, **kwargs: Any) -> None:
        if active() and _guarded("", caller(1)):
            category = type(message) if isinstance(message, Warning) else category or UserWarning
            message = f"[linkml_native.safety] {category.__name__} (text withheld)"
        plain_warn(message, category, stacklevel + 1, **kwargs)

    def warn_explicit(message: Any, category: Any, filename: str, lineno: int, *a: Any, **k: Any):
        if active() and (_guarded("", filename) or _guarded("", caller(1))):
            category = type(message) if isinstance(message, Warning) else category
            message = f"[linkml_native.safety] {category.__name__} (text withheld)"
        return plain_explicit(message, category, filename, lineno, *a, **k)

    warn.b2ai_linkml_safety = True  # type: ignore[attr-defined]
    warnings.warn = warn
    warnings.warn_explicit = warn_explicit


_INSTALLED = False


def install() -> None:
    """Install the guard (idempotent). The runner calls this before importing linkml-map."""
    global _INSTALLED, _DIRS
    if _INSTALLED:
        return
    _DIRS = _package_dirs()
    _install_logging()
    _install_warnings()
    _INSTALLED = True
