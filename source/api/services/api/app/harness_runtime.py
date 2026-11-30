"""Locate the trusted Harness installation on the desktop or in the server image."""
import os
from pathlib import Path
import shutil


def project_root():
    configured = os.environ.get("YAI_HARNESS_ROOT")
    if configured:
        return Path(configured).resolve()
    for parent in Path(__file__).resolve().parents:
        if (parent / "harness" / "run.mjs").is_file():
            return parent
    return Path("/opt/yai")


ROOT = project_root()
BRIDGE = ROOT / "harness"


def node_executable():
    if os.name == "nt":
        bundled = BRIDGE / "node_modules/node-win-x64/bin/node.exe"
        if bundled.is_file():
            return str(bundled)
    return shutil.which("node")


def runtime_ready():
    return bool(node_executable() and (BRIDGE / "run.mjs").is_file()
                and (BRIDGE / "node_modules/@deepseek-ai/dsh-sdk-client/package.json").is_file())
