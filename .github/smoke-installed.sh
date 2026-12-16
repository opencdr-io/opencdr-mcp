#!/usr/bin/env bash
# Run only after publishing the compatible ocdr release to PyPI.
set -euo pipefail
shopt -s nullglob
wheels=("$1"/opencdr_mcp-*.whl)
if [[ ${#wheels[@]} != 1 ]]; then
    echo "Expected exactly one opencdr-mcp wheel" >&2
    exit 1
fi

work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/opencdr-mcp-smoke.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
python -m venv "$work/venv"
python="$work/venv/bin/python"
"$python" -I -m pip --isolated install --index-url https://pypi.org/simple \
    --only-binary=ocdr "${wheels[0]}"
"$python" -I -m pip check
cd "$work"
"$python" -I - <<'PY'
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
import sys

try:
    distribution("opencdr-deploy")
except PackageNotFoundError:
    pass
else:
    raise SystemExit("The legacy distribution must not share this environment")

cli = distribution("ocdr")
cli_files = {cli.locate_file(path).resolve() for path in cli.files}
for command in ("ocdr", "opencdr-deploy"):
    assert Path(sys.prefix) / "bin" / command in cli_files
assert {entry.name for entry in cli.entry_points if entry.group == "console_scripts"} >= {
    "ocdr", "opencdr-deploy",
}

import opencdr_deploy
from opencdr_mcp import __version__, server

assert opencdr_deploy.__version__ == cli.version
assert Path(opencdr_deploy.__file__).resolve() in cli_files
mcp = distribution("opencdr-mcp")
assert mcp.version == __version__
assert Path(server.__file__).resolve() in {mcp.locate_file(path).resolve() for path in mcp.files}
assert "opencdr_detection_packages_status" in server.allowed_tools("observer")
assert "opencdr_fleet_status" in server.allowed_tools("observer", "fleet")
assert "opencdr_notifications_list" not in server.allowed_tools("observer")
PY
"$work/venv/bin/ocdr" --version
"$work/venv/bin/opencdr-deploy" --version
