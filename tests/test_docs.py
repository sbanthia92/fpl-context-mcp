"""The docs must name every tool, prompt and setting, so a new one can't ship undocumented."""

import re
from pathlib import Path

import pytest

import server
from tools.prompts import list_prompts
from tools.resources import GLOSSARY

ROOT = Path(__file__).resolve().parent.parent


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", list(server._TOOLS))
def test_every_tool_is_documented(name):
    readme = _read("README.md")
    assert f"| `{name}` |" in readme, "missing from the README's tool table"
    assert f"### `{name}`" in readme, "missing its README reference section"
    assert f"| `{name}` |" in _read("CLAUDE.md")
    assert name in GLOSSARY


def test_every_tool_parameter_is_in_its_readme_section():
    sections = re.split(r"^### ", _read("README.md"), flags=re.M)
    for name, (tool, _) in server._TOOLS.items():
        section = next(s for s in sections if s.startswith(f"`{name}`"))
        for param in tool.inputSchema.get("properties", {}):
            assert f"`{param}`" in section, f"{name}: {param}"


def test_tool_count_in_architecture_doc():
    assert f"**{len(server._TOOLS)} tools**" in _read("docs/architecture.md")


def test_prompts_and_settings_are_documented():
    readme = _read("README.md")
    for prompt in list_prompts():
        assert f"| `{prompt.name}` |" in readme
    settings = set(re.findall(r"\"(MCP_[A-Z_]+)\"", _read("config.py") + _read("server.py")))
    assert settings
    for setting in settings:
        assert setting in readme and setting in _read(".env.example"), setting
