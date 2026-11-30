"""Check Windows disk accounting for real npm peer junctions without following them."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import launcher


def link(target, destination):
    subprocess.run([launcher.NODE, "-e",
                    "require('node:fs').symlinkSync(process.argv[1],process.argv[2],'junction')",
                    target, destination], check=True)


with TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    harness = root / "harness"
    host = harness / "node_modules/@deepseek-ai/cordis"
    installed = root / "data/native-plugins/space/bundle/node_modules/@deepseek-ai/cordis"
    host.mkdir(parents=True)
    installed.parent.mkdir(parents=True)
    (host / "marker").write_bytes(b"123")
    with patch.object(launcher, "ROOT", root), patch.object(launcher, "HARNESS", harness):
        link(host, installed)
        assert launcher.size(root) == 3
        installed.rmdir()
        link(host.parent, installed)
        try:
            launcher.size(root)
        except OSError as error:
            assert "reparse point" in str(error)
        else:
            raise AssertionError("A mismatched peer junction was accepted")
        finally:
            installed.rmdir()
print("PASS exact host peer counted once, mismatched junction rejected")

with TemporaryDirectory() as tmp:
    root = Path(tmp)
    private = root / "data"
    scratch = root / "runtime/scratch"
    deps = root / "runtime/venv"
    for directory in (private, scratch, deps):
        directory.mkdir(parents=True)
    (deps / "dependency").write_bytes(b"1234")
    original = launcher.os.scandir

    def protected_scandir(path):
        if Path(path) in (private, scratch):
            raise PermissionError("private fixture")
        return original(path)

    with patch.object(launcher.os, "scandir", protected_scandir):
        assert launcher.size(root, install_only=True) == 4
        try:
            launcher.size(root)
        except PermissionError:
            pass
        else:
            raise AssertionError("Runtime disk accounting silently ignored protected data")
print("PASS install measurements exclude private state and still count dependencies")
