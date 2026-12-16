"""Helpers that bind tool citations in served text to the live registry."""

from __future__ import annotations

import ast
import asyncio
import re
from typing import Any

from jsonschema import Draft202012Validator

PLACEHOLDER = re.compile(r"<[^<>\n]+>")
NAME = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?=\()")


def tool_schemas() -> dict[str, dict[str, Any]]:
    """Input schema of every registered tool, read from the server object."""
    from practicepanther_mcp import server

    return {
        tool.name: tool.input_schema for tool in asyncio.run(server.mcp.list_tools())
    }


def call_citations(text: str) -> list[tuple[str, dict[str, Any]]]:
    """Return (name, keyword values) for every snake_case call written in text.

    A placeholder such as <matter ID> becomes Ellipsis. Positional arguments
    and unparsable calls fail, because a citation has to name its parameters.
    """
    found = []
    for match in NAME.finditer(text):
        depth, quote, end = 0, "", None
        for index in range(match.end(), len(text)):
            char = text[index]
            if quote:
                quote = "" if char == quote else quote
            elif char in "'\"":
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if not depth:
                    end = index + 1
                    break
        assert end is not None, f"unterminated call to {match[0]}"
        source = PLACEHOLDER.sub("...", text[match.start() : end])
        call = ast.parse(source, mode="eval").body
        assert isinstance(call, ast.Call) and not call.args, source
        values = {}
        for keyword in call.keywords:
            assert keyword.arg and keyword.arg not in values, source
            values[keyword.arg] = ast.literal_eval(keyword.value)
        found.append((match[0], values))
    return found


def bind_citations(
    text: str, schemas: dict[str, dict[str, Any]], where: str
) -> list[tuple[str, dict[str, Any]]]:
    """Assert every cited call names a registered tool and binds to its schema."""
    citations = call_citations(text)
    for name, values in citations:
        assert name in schemas, f"{where}: {name} is not a registered tool"
        properties = schemas[name]["properties"]
        unknown = values.keys() - properties.keys()
        assert not unknown, f"{where}: {name} has no parameter {sorted(unknown)}"
        missing = set(schemas[name].get("required", [])) - values.keys()
        assert not missing, f"{where}: {name} needs {sorted(missing)}"
        for key, value in values.items():
            if value is not ...:
                validator = Draft202012Validator(properties[key])
                assert validator.is_valid(value), (
                    f"{where}: {name} {key}={value!r} is invalid"
                )
    return citations
