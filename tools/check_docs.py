#!/usr/bin/env python3
"""Fail when current docs drift from code-derived Mango facts."""
import pathlib, re, sys, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from mangoserver import VERSION as SERVER_VERSION
from mangoserver.toolgroups import FULL_SCOPE, RESTRICTED_SCOPE

def version(path):
    return re.search(r'VERSION\s*=\s*"([0-9.]+)"', (ROOT/path).read_text(encoding='utf-8')).group(1)
def count_tests(path):
    return unittest.TestLoader().discover(str(ROOT/path), pattern="test_*.py").countTestCases()
facts = {
    "server": SERVER_VERSION,
    "windows_client": version("client-2.0/client/mangoclient/__init__.py"),
    "macos_client": version("client-2.0/client-mac/mangoclient/__init__.py"),
    "linux_client": version("client-2.0/client-linux/mangoclient/__init__.py"),
    "mcp_tools": 5,
    "windows_full_tools": len(FULL_SCOPE),
    "restricted_tools": len(RESTRICTED_SCOPE),
    "root_tests": count_tests("tests"),
    "macos_tests": count_tests("client-2.0/client-mac/tests"),
    "linux_tests": count_tests("client-2.0/client-linux/tests"),
}
print(" ".join(f"{k}={v}" for k, v in facts.items()))
errors = []
current = ["README.md", "BUILD.md", "INSTALL.md", "docs/CONNECT-AGENTS.md"]
text = "\n".join((ROOT/p).read_text(encoding='utf-8', errors='ignore') for p in current)
for stale in ["166 tests", "4 `machine_*`", "4 tool `machine_*`", "101 tools in the engine", "OAuth (Gemini) and Config"]:
    if stale in text: errors.append(f"stale text: {stale}")
for required in [f"Mango Server `{facts['server']}`", "exactly 5 tools", f"all {facts['windows_full_tools']} tools", f"{facts['restricted_tools']}-tool"]:
    if required not in text: errors.append(f"missing fact: {required}")
# Public tree must not contain operator host or private variant assets.
for rel in current + ["docs/EXTERNAL-COMPONENTS.md"]:
    if "htpc" + ".info" in (ROOT/rel).read_text(encoding='utf-8', errors='ignore'):
        errors.append(f"private host in current doc {rel}")
if errors:
    print("\n".join(errors), file=sys.stderr); raise SystemExit(1)
print("docs consistency OK")
