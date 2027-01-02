"""Tool registry — wraps callables (incl. aisuite toolkit tools) into a registry the
runtime owns: JSON schemas for the model, plus execution. Permission checks live in the
PermissionEngine and are applied by the turn engine, not here.

Schema generation lives in `coworker.tools.schema` (`Tools`, inlined from MIT `aisuite`)
so docstring/type-hint → JSON-schema extraction runs with zero external git dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
from contextvars import ContextVar
from copy import deepcopy
import json
import threading
from typing import Any, Callable, Optional

from coworker.tools.schema import Tools
from jsonschema.validators import validator_for


_SCHEMA_VALIDATOR_CACHE: dict[str, Any] = {}
_SCHEMA_VALIDATOR_CACHE_LOCK = threading.Lock()
_SCHEMA_VALIDATOR_CACHE_MAX = 512


def _validated_schema_validator(params: Any) -> Any:
    """Validate and compile a tool parameter schema, caching immutable validators."""
    cache_key: Optional[str] = None
    try:
        cache_key = json.dumps(params, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        cache_key = None
    if cache_key is not None:
        with _SCHEMA_VALIDATOR_CACHE_LOCK:
            cached = _SCHEMA_VALIDATOR_CACHE.get(cache_key)
        if cached is not None:
            return cached
    _local_schema(params)
    cls = validator_for(params)
    cls.check_schema(params)
    validator = cls(params)
    if cache_key is not None:
        with _SCHEMA_VALIDATOR_CACHE_LOCK:
            if len(_SCHEMA_VALIDATOR_CACHE) >= _SCHEMA_VALIDATOR_CACHE_MAX:
                _SCHEMA_VALIDATOR_CACHE.clear()
            _SCHEMA_VALIDATOR_CACHE[cache_key] = validator
    return validator


current_tool_cancellation: ContextVar[Optional[Callable[[], bool]]] = ContextVar(
    "current_tool_cancellation", default=None
)
current_tool_execution: ContextVar[Optional[tuple["ToolRegistry", "ToolSpec"]]] = ContextVar(
    "current_tool_execution", default=None
)
current_tool_output_sink: ContextVar[Optional[Callable[[str, str], None]]] = ContextVar(
    "current_tool_output_sink", default=None
)


class ToolExecutionError(Exception):
    """An explicit runtime failure retaining the tool's serializable evidence."""

    def __init__(self, payload: Any, *, status: str = "error") -> None:
        super().__init__(str(payload))
        self.payload = payload
        self.status = status if status in {"error", "interrupted"} else "error"


def _local_schema(schema: Any) -> None:
    """Validation must never retrieve schema references from the network or disk."""
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key in {"$ref", "$dynamicRef", "$recursiveRef"} and (
                not isinstance(value, str) or not value.startswith("#")
            ):
                raise ValueError("Tool schema references must be document-local")
            _local_schema(value)
    elif isinstance(schema, list):
        for value in schema:
            _local_schema(value)


@dataclass
class ToolSpec:
    name: str
    schema: dict[str, Any]  # OpenAI-format function tool schema
    func: Callable[..., Any]
    metadata: Any = None  # aisuite ToolMetadata or None
    validator: Any = None


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(
        self,
        func: Callable[..., Any],
        *,
        metadata: Any = None,
        schema: Optional[dict[str, Any]] = None,
    ) -> ToolSpec:
        name = getattr(func, "__name__", None)
        if not name:
            raise ValueError("Tool function must have a __name__.")
        if name in self._tools:
            raise ValueError(f"Tool already registered: {name}")
        meta = metadata or getattr(func, "__aisuite_tool_metadata__", None)
        # Allow an explicit schema override (param or a `__coworker_schema__` attribute)
        # for tools whose signature can't be auto-converted to a valid JSON schema.
        resolved_schema = (
            schema or getattr(func, "__coworker_schema__", None) or _schema_for(func)
        )
        resolved_schema = deepcopy(resolved_schema)
        if resolved_schema.get("function", {}).get("name") != name:
            raise ValueError("Tool schema name does not match its callable")
        # Explicit external schemas are an execution contract, not just model hints.
        # Built-in signatures retain their existing Python argument validation.
        validator = None
        if schema is not None or hasattr(func, "__coworker_schema__"):
            params = resolved_schema.get("function", {}).get("parameters", {})
            validator = _validated_schema_validator(params)
        spec = ToolSpec(name=name, schema=resolved_schema, func=func, metadata=meta,
                        validator=validator)
        self._tools[name] = spec
        return spec

    def register_all(self, funcs: list[Callable[..., Any]]) -> None:
        for func in funcs:
            self.register(func)

    def _replace_bound_tool(self, expected: ToolSpec, func: Callable[..., Any]) -> None:
        """Rebind a host-owned closure without reviving references to its old spec.

        Normal registration still rejects duplicates. Validate the replacement before
        changing this registry; callers must own the idle engine and the exact old spec.
        """
        replacement = ToolRegistry().register(func)
        if replacement.name != expected.name or self._tools.get(expected.name) is not expected:
            raise ValueError("Bound tool registration changed")
        self._tools[expected.name] = replacement

    def _replace_category_tools(self, category: str, funcs: list[Callable[..., Any]]) -> None:
        """Atomically replace one host-owned category at an idle/claimed turn boundary."""
        replacement = ToolRegistry()
        replacement.register_all(funcs)
        if any(getattr(spec.metadata, "category", None) != category
               for spec in replacement._tools.values()):
            raise ValueError("Replacement contains a different tool category")
        kept = {name: spec for name, spec in self._tools.items()
                if getattr(spec.metadata, "category", None) != category}
        if kept.keys() & replacement._tools.keys():
            raise ValueError("Replacement conflicts with a host tool")
        self._tools = {**kept, **replacement._tools}

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(name)

    def schemas(self) -> list[dict[str, Any]]:
        return [spec.schema for spec in self._tools.values()]

    def execute(self, name: str, arguments: Optional[dict[str, Any]] = None) -> Any:
        spec = self._tools.get(name)
        if spec is None:
            raise KeyError(f"Tool not registered: {name}")
        arguments = {} if arguments is None else arguments
        if not isinstance(arguments, dict):
            raise ValueError("Tool arguments must be an object")
        if spec.validator is not None:
            error = next(spec.validator.iter_errors(arguments), None)
            if error is not None:
                # Avoid echoing sensitive argument values in validation exceptions.
                path = ".".join(map(str, error.absolute_path)) or "<arguments>"
                raise ValueError(f"Tool arguments violate {error.validator} at {path}")
        token = current_tool_execution.set((self, spec))
        try:
            return spec.func(**arguments)
        finally:
            current_tool_execution.reset(token)


def _schema_for(func: Callable[..., Any]) -> dict[str, Any]:
    """Generate one OpenAI-format tool schema via aisuite's schema generator."""
    return Tools([func]).tools(format="openai")[0]
