"""Check that the development instructions match the SDK tested by CI."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_development_sdk_pin_and_guide():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    pin = next(line for line in workflow.splitlines() if line.strip().startswith("OCDR_SDK:"))
    requirement = pin.split(":", 1)[1].strip().strip('"')
    assert requirement.startswith("opencdr-deploy @ git+https://github.com/opencdr-io/ocdr.git@")
    assert requirement in readme.split("## Development\n", 1)[1]
    assert project["urls"]["Documentation"] in readme
    assert "ocdr mcp install --version 0.4.0" not in readme
