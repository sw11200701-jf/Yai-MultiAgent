"""Build the Windows distribution from a vetted source list and installed runtimes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "source/web/apps/web"
OUT = ROOT / "deliverables/Yai-MultiAgent-native-20261130-win-x64.zip"
PART = OUT.with_suffix(".zip.partial")
PREFIX = "Yai/"
PY = "runtime/venv/Scripts"


def tree(archive, src, dest, exclude=(), skip_files=()):
    if not src.is_dir():
        raise FileNotFoundError(src)
    def fail(error):
        raise error
    for parent, dirs, files in os.walk(src, onerror=fail):
        dirs[:] = sorted(d for d in dirs if d not in {"__pycache__", ".git", *exclude})
        for name in sorted(files):
            if (Path(parent) / name).relative_to(src).as_posix() in skip_files:
                continue
            if name in {".npmrc", ".env"} or name.endswith((".pyc", ".pyo", ".tsbuildinfo")):
                continue
            path = Path(parent) / name
            archive.write(path, PREFIX + dest + "/" + path.relative_to(src).as_posix())


def vendors(archive):
    base = Path(sys.base_prefix)
    for filename in ("python.exe", "python3.dll", "python312.dll", "vcruntime140.dll",
                     "vcruntime140_1.dll", "LICENSE.txt"):
        archive.write(base / filename, f"{PREFIX}{PY}/{filename}")
    tree(archive, base / "DLLs", PY + "/DLLs")
    tree(archive, base / "Lib", PY + "/Lib", {"site-packages", "test", "tests", "idlelib"})
    packages = ROOT / "runtime/venv/Lib/site-packages"
    if not packages.is_dir():
        packages = base / "Lib/site-packages"
    tree(archive, packages, PY + "/Lib/site-packages")
    for folder in ("harness/node_modules", "source/web/apps/web/node_modules"):
        tree(archive, ROOT / folder, folder, {".cache"})
    npm = ROOT / "runtime/npm"
    if not npm.is_dir():
        npm = Path(os.environ["ProgramFiles"]) / "nodejs/node_modules/npm"
    tree(archive, npm, "runtime/npm")


def application(archive, dist):
    manifest = ROOT / "tools/portable-sources.txt"
    for name in manifest.read_text("utf-8").splitlines():
        path = (ROOT / name).resolve()
        if not path.is_relative_to(ROOT) or name.split("/")[0] in {"data", "runtime", "deliverables"}:
            raise ValueError(name)
        archive.write(path, PREFIX + name)
    if not (dist / "BUILD_ID").is_file():
        raise FileNotFoundError("Missing web build")
    web_target = "source/web/apps/web/.next-multiagent"
    tree(archive, dist, web_target, {"cache", "diagnostics", "types"},
         {"trace", "required-server-files.json"})
    manifest = json.loads((dist / "required-server-files.json").read_text("utf-8"))
    compiled_dir = manifest["config"]["distDir"]
    manifest["files"] = [name.replace(compiled_dir, ".next-multiagent", 1) for name in manifest["files"]]
    manifest["appDir"] = "."
    manifest["config"].update(distDir=".next-multiagent", outputFileTracingRoot=".")
    if "turbopack" in manifest["config"]:
        manifest["config"]["turbopack"]["root"] = "."
    archive.writestr(PREFIX + web_target + "/required-server-files.json", json.dumps(manifest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["vendors", "finish"])
    parser.add_argument("--dist", default=".next-multiagent")
    args = parser.parse_args()
    OUT.parent.mkdir(exist_ok=True)
    if args.stage == "vendors":
        with ZipFile(PART, "w", ZIP_DEFLATED, compresslevel=1) as bundle:
            vendors(bundle)
    else:
        if not PART.is_file():
            raise SystemExit("Build the vendors stage first")
        with ZipFile(PART, "a", ZIP_DEFLATED, compresslevel=1) as bundle:
            if PREFIX + "README.md" in bundle.namelist():
                raise SystemExit("Restart the vendors stage before rebuilding")
            application(bundle, WEB / args.dist)
        with ZipFile(PART) as bundle:
            if bundle.testzip() or len(set(bundle.namelist())) != len(bundle.infolist()):
                raise ValueError("ZIP integrity verification failed")
        PART.replace(OUT)
        with OUT.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        OUT.with_suffix(".zip.sha256").write_text(f"{sha}  {OUT.name}\n", "ascii")
        print(OUT.name, OUT.stat().st_size, sha)
