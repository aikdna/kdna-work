"""Inlined tool metadata, decorator, and OpenAI JSON-schema extraction.

Derived from the MIT-licensed `aisuite` project (https://github.com/andrewyng/aisuite),
Copyright (c) 2024 Andrew Ng and aisuite contributors — see top-level `NOTICE`.
Inlined here so KDNA Work has zero runtime git/GitHub dependencies.
"""

from __future__ import annotations

import copy
import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Dict, Literal, Optional, Type

from docstring_parser import parse
from pydantic import BaseModel, Field, create_model

ToolRiskLevel = Literal["low", "medium", "high"]


def _ensure_json_serializable(value: Any) -> Any:
    try:
        json.dumps(value)
    except TypeError as exc:
        raise TypeError("Tool metadata contains values that are not JSON serializable.") from exc
    return value


@dataclass
class ToolMetadata:
    name: Optional[str] = None
    category: Optional[str] = None
    risk_level: ToolRiskLevel = "low"
    capabilities: list[str] = field(default_factory=list)
    requires_approval: bool = False
    description: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return _ensure_json_serializable(
            {
                "name": self.name,
                "category": self.category,
                "risk_level": self.risk_level,
                "capabilities": copy.deepcopy(self.capabilities),
                "requires_approval": self.requires_approval,
                "description": self.description,
                "metadata": copy.deepcopy(self.metadata),
            }
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ToolMetadata":
        return cls(
            name=data.get("name"),
            category=data.get("category"),
            risk_level=data.get("risk_level", "low"),
            capabilities=copy.deepcopy(data.get("capabilities", [])),
            requires_approval=bool(data.get("requires_approval", False)),
            description=data.get("description"),
            metadata=copy.deepcopy(data.get("metadata", {})),
        )


def tool(fn: Callable, *, metadata: Optional[ToolMetadata] = None) -> Callable:
    """Attach ToolMetadata to a Python callable tool."""
    if metadata is not None and metadata.name is None:
        metadata.name = fn.__name__
    setattr(fn, "__aisuite_tool_metadata__", metadata)
    return fn


class Tools:
    """Infer OpenAI-format function tool schemas from Python callables."""

    def __init__(self, tools: Optional[list[Callable]] = None) -> None:
        self._tools: dict[str, dict[str, Any]] = {}
        if tools:
            for item in tools:
                self._add_tool(item)

    def _add_tool(self, func: Callable, param_model: Optional[Type[BaseModel]] = None) -> None:
        if hasattr(func, "__mcp_input_schema__") and func.__mcp_input_schema__:
            tool_spec = {
                "name": func.__name__,
                "description": func.__doc__ or "",
                "parameters": func.__mcp_input_schema__,
            }
            inferred_model: Optional[Type[BaseModel]] = None
        elif param_model is not None:
            tool_spec = self._convert_to_tool_spec(func, param_model)
            inferred_model = param_model
        else:
            tool_spec, inferred_model = self._infer_from_signature(func)

        metadata = getattr(func, "__aisuite_tool_metadata__", None)
        if metadata is not None and metadata.name is None:
            metadata.name = func.__name__

        self._tools[func.__name__] = {
            "function": func,
            "param_model": inferred_model,
            "spec": tool_spec,
            "metadata": metadata,
        }

    def tools(self, format: str = "openai") -> list[dict[str, Any]]:
        if format == "openai":
            return [
                {"type": "function", "function": entry["spec"]}
                for entry in self._tools.values()
            ]
        return [entry["spec"] for entry in self._tools.values()]

    @classmethod
    def _normalize_json_schema(cls, schema: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize Pydantic JSON Schema for provider tool definitions."""
        definitions = schema.get("$defs", {})

        def normalize(value: Any) -> Any:
            if isinstance(value, list):
                return [normalize(item) for item in value]
            if not isinstance(value, dict):
                return value
            if "$ref" in value:
                resolved = cls._resolve_local_json_schema_ref(value["$ref"], definitions)
                if resolved is not None:
                    siblings = {k: v for k, v in value.items() if k != "$ref"}
                    return normalize({**resolved, **siblings})
            normalized = {
                k: normalize(v)
                for k, v in value.items()
                if k not in {"$defs", "title"}
            }
            return cls._flatten_nullable_json_schema(normalized)

        return normalize(schema)

    @staticmethod
    def _resolve_local_json_schema_ref(ref: str, definitions: Dict[str, Any]) -> Any:
        prefix = "#/$defs/"
        if not ref.startswith(prefix):
            return None
        return definitions.get(ref[len(prefix):])

    @staticmethod
    def _flatten_nullable_json_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
        any_of = schema.get("anyOf")
        if not isinstance(any_of, list) or len(any_of) != 2:
            return schema
        non_null = [
            item for item in any_of
            if not (isinstance(item, dict) and item.get("type") == "null")
        ]
        if len(non_null) != 1 or not isinstance(non_null[0], dict):
            return schema
        nullable_metadata = {k: v for k, v in schema.items() if k != "anyOf"}
        return {**non_null[0], **nullable_metadata}

    def _convert_to_tool_spec(self, func: Callable, param_model: Type[BaseModel]) -> Dict[str, Any]:
        parameters = self._normalize_json_schema(param_model.model_json_schema())
        parameters.setdefault("type", "object")
        properties = parameters.setdefault("properties", {})
        for field_name in param_model.model_fields:
            if field_name in properties:
                properties[field_name].setdefault("description", "")
        return {
            "name": func.__name__,
            "description": func.__doc__ or "",
            "parameters": parameters,
        }

    @staticmethod
    def _extract_param_descriptions(func: Callable) -> dict[str, str]:
        parsed = parse(inspect.getdoc(func) or "")
        return {param.arg_name: param.description or "" for param in parsed.params}

    def _infer_from_signature(self, func: Callable) -> tuple[Dict[str, Any], Type[BaseModel]]:
        signature = inspect.signature(func)
        fields: dict[str, Any] = {}
        param_descriptions = self._extract_param_descriptions(func)
        parsed = parse(inspect.getdoc(func) or "")
        function_description = parsed.short_description or ""
        if parsed.long_description:
            function_description += "\n\n" + parsed.long_description

        for param_name, param in signature.parameters.items():
            if param.annotation == inspect._empty:
                raise TypeError(
                    f"Parameter '{param_name}' in function '{func.__name__}' must have a type annotation."
                )
            description = param_descriptions.get(param_name, "")
            if param.default == inspect._empty:
                fields[param_name] = (param.annotation, Field(..., description=description))
            else:
                fields[param_name] = (
                    param.annotation,
                    Field(default=param.default, description=description),
                )

        param_model = create_model(f"{func.__name__.capitalize()}Params", **fields)
        tool_spec = self._convert_to_tool_spec(func, param_model)
        tool_spec["description"] = function_description
        return tool_spec, param_model


class _ToolkitsNamespace:
    """Lazy access to the inlined root-scoped file and git toolkits."""

    @staticmethod
    def files(*args: Any, **kwargs: Any) -> list:
        from .builtin_files import files as _files

        return _files(*args, **kwargs)

    @staticmethod
    def git(*args: Any, **kwargs: Any) -> list:
        from .builtin_git import git as _git

        return _git(*args, **kwargs)


toolkits = _ToolkitsNamespace()

__all__ = ["ToolMetadata", "ToolRiskLevel", "Tools", "tool", "toolkits"]
