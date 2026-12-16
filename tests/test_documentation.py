"""Keep the published setup and worked example aligned with MCP discovery."""

import asyncio
import json
import re
import shlex
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

from mcp import Client
from mcp_types import TextContent

from practicepanther_mcp import __version__, credentials, server
from served_text import bind_citations, tool_schemas

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def _table(section):
    region = README.split(f"## {section}\n", 1)[1].split("\n## ", 1)[0]
    rows = {}
    for line in region.splitlines():
        if line.startswith("| `"):
            name, *columns = [cell.strip() for cell in line.strip("|").split("|")]
            key = name.strip("`")
            assert key not in rows
            rows[key] = columns
    return rows


def test_readme_inventory_matches_discovery():
    tools = _table("Tools")
    prompts = _table("Prompts")
    resources = _table("Resources")
    assert tools.keys() == tool_schemas().keys()
    capabilities = json.loads(server.capabilities_resource())
    counts = capabilities["counts"]
    assert (
        f"**{len(tools)} live tools** ({counts['R']} read · {counts['W']} write · "
        f"{counts['D']} delete · {counts['U']} unavailable) · "
        f"**{len(prompts)} prompts** · **{len(resources)} resources**"
    ) in README
    for name, (group, action, paging, description) in tools.items():
        item = capabilities["tools"][name]
        assert group.lower() == item["group"] and description
        assert action == {"R": "Read", "W": "Write"}[item["class"]]
        page = item["pagination"]
        if not page:
            assert not paging
        elif page["class"] == "PG-D":
            assert paging == "single request"
        else:
            assert "`top`" in paging and "`skip`" in paging
            assert ("filter locally" in paging) == (page["class"] == "PG-B")
    assert {uri: mime.strip("`") for uri, (mime, _) in resources.items()} == {
        str(r.uri): r.mime_type for r in asyncio.run(server.mcp.list_resources())
    }
    assert prompts == {
        p.name: [
            ", ".join(
                f"`{arg.name}`" + ("" if arg.required else " (optional)")
                for arg in p.arguments or []
            ),
            p.description,
        ]
        for p in asyncio.run(server.mcp.list_prompts())
    }


def test_readme_example_replays_on_mcp(offline_vendor):
    example = re.search(r"```text\n(.+?)\n```\s+```json\n(.+?)\n```", README, re.S)
    assert example and len(README[: example.end()].split()) <= 150
    [(name, args)] = bind_citations(example[1], tool_schemas(), "README")
    assert name == "list_tasks"
    rows = json.loads(example[2])
    assert len(rows) == 2
    assert all(
        row["status"] == args["status"] and row["due_date"] <= args["due_date_to"]
        for row in rows
    )
    offline_vendor.collections["/tasks"] = rows

    async def replay():
        async with Client(server.mcp, cache=None) as client:
            return await client.call_tool(name, args)

    result = asyncio.run(replay())
    assert not result.is_error
    assert result.structured_content["result"] == rows
    returned = []
    for part in result.content:
        assert isinstance(part, TextContent)
        returned.append(json.loads(part.text))
    assert returned == rows
    assert offline_vendor.requests == [
        (
            "GET",
            "/tasks",
            {
                "$top": 50,
                "$skip": 0,
                "$orderby": "id asc",
                "status": "InProgress",
                "due_date_to": "2026-12-18T23:59:59+00:00",
            },
        )
    ]
    assert not offline_vendor.mutations


def test_client_commands_match_and_use_the_registered_entry_point():
    section = README.split("## Connect a client")[1].split("## Verify")[0]
    desktop, shell, editor, terminal = re.findall(
        r"```(?:json|bash|toml)\n(.+?)\n```", section, re.S
    )
    config = json.loads(desktop)["mcpServers"]["practicepanther"]
    assert json.loads(editor)["mcpServers"]["practicepanther"] == config
    assert tomllib.loads(terminal)["mcp_servers"]["practicepanther"] == config
    assert shlex.split(shell) == [
        "claude",
        "mcp",
        "add",
        "practicepanther",
        "--",
        config["command"],
        *config["args"],
    ]
    assert config["command"] == "uv"
    assert config["args"] == [
        "run",
        "--locked",
        "--directory",
        "/absolute/path/to/practicepanther-mcp",
        server.mcp.name,
    ]


def test_version_and_configuration_parity():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    registry = json.loads((ROOT / "server.json").read_text())
    [package] = registry["packages"]
    assert project["name"] == package["identifier"] == server.mcp.name
    assert project["scripts"][server.mcp.name] == "practicepanther_mcp.server:main"
    assert registry["name"] == f"io.github.rosenadvertising/{server.mcp.name}"
    assert package["transport"] == {"type": "stdio"}
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    [locked] = [item for item in lock["package"] if item["name"] == project["name"]]
    assert {entry["version"] for entry in (project, registry, package, locked)} == {
        __version__
    }
    assert server.mcp.version == __version__
    variables = {item["name"]: item for item in package["environmentVariables"]}
    example = (ROOT / ".env.example").read_text()
    assert variables.keys() == set(re.findall(r"(?m)^(?:# )?([A-Z_]+)=", example))
    tables = re.findall(r"(?m)^\| Variable \|.*\n(?:\|.*\n)+", README)
    assert len(tables) == 2
    assert variables.keys() == set(
        re.findall(r"(?m)^\| `([A-Z_]+)` \|", "".join(tables))
    )
    assert {name for name, item in variables.items() if item["isRequired"]} == set(
        credentials.KNOWN_KEYS
    ) - {"PP_REDIRECT_URI"}
    assert {name for name, item in variables.items() if item.get("isSecret")} == {
        "PP_CLIENT_SECRET",
        "PP_ACCESS_TOKEN",
        "PP_REFRESH_TOKEN",
    }


def test_readme_links_and_branding():
    first, *_, credit, hosting = README.splitlines()
    assert "readme-banner" in first and "utm_campaign=practicepanther-mcp" in first
    assert credit.startswith("Built and maintained by [Rosen Advertising](")
    assert hosting.startswith("Ask about hosting with [DataLink](")
    headings = {
        s.lower().replace(" ", "-") for s in re.findall(r"(?m)^#+ (.+)$", README)
    }
    for target in re.findall(r"\]\(([^)]+)\)", README):
        if target.startswith("#"):
            assert target[1:] in headings
        elif "://" not in target:
            assert (ROOT / target).is_file()
