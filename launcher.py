"""Run the isolated release with fixed loopback addresses and bounded logs."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / "runtime"
WEB = ROOT / "source/web/apps/web"
API = ROOT / "source/api/services/api"
HARNESS = ROOT / "harness"
NODE = HARNESS / "node_modules/node-win-x64/bin/node.exe" if os.name == "nt" else Path(shutil.which("node") or "/usr/bin/node")
PYTHON = RUNTIME / "venv/Scripts/python.exe" if os.name == "nt" else Path(sys.executable)
LOG_SIZE = 2_000_000
INSTALL_LIMIT = 5_000_000_000
RUN_LIMIT = 8_000_000_000


def installed_peer_link(path):
    """Only the package manager's exact links to already counted Harness peers can be skipped."""
    pieces = path.relative_to(ROOT).parts
    in_data = pieces[:2] == ("data", "native-plugins")
    in_rehearsal = (len(pieces) > 3 and pieces[0] == "runtime"
                    and pieces[1].startswith("verification-") and pieces[2] == "native-plugins")
    if not (in_data or in_rehearsal):
        return False
    peer = Path(path.name)
    container = path.parent
    if container.name.startswith("@"):
        peer = Path(container.name) / peer
        container = container.parent
    target = HARNESS / "node_modules" / peer
    return container.name == "node_modules" and path.resolve() == target and target.is_dir()


def size(folder=ROOT, *, install_only=False):
    total = 0
    pending = [folder]
    # Install/build budgets measure shipped code and installed dependencies.
    # User databases, protected key stores, test runs and previous ZIPs are
    # outside the installation footprint. Runtime accounting stays separate.
    root = Path(folder)
    installed_runtime = {"venv", "npm", "npm-cache"}
    while pending:
        parent = Path(pending.pop())
        try:
            with os.scandir(parent) as entries:
                for entry in entries:
                    if install_only and (
                        (parent == root and entry.name in {"data", "deliverables", ".git"})
                        or (parent == root / "runtime" and entry.name not in installed_runtime)
                    ):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        if installed_peer_link(Path(entry.path)):
                            continue
                        raise OSError("Project contains a reparse point")
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(entry.path)
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
        except FileNotFoundError:
            # A completed task can remove its own temporary session mid-sample.
            continue
    return total


def log_stream(process, logfile):
    with logfile.open("wb") as stream:
        while chunk := process.stdout.read1(32768):
            if stream.tell() + len(chunk) > LOG_SIZE:
                stream.seek(0)
                stream.truncate()
            stream.write(chunk)
            stream.flush()


def service(args, cwd, env, logfile):
    process = subprocess.Popen(
        [str(value) for value in args], cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    Thread(target=log_stream, args=(process, logfile), daemon=True).start()
    return process


def available(ports):
    for port in ports:
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind(("127.0.0.1", port))


def configured_environment(mode, data_dir, scratch):
    keep = ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "PROGRAMFILES",
            "PROGRAMFILES(X86)", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    env.update({
        "PATH": str(NODE.parent) + os.pathsep + env.get("PATH", ""),
        "FINANCE_DATA_DIR": str(data_dir), "DATABASE_URL": "",
        "FINANCE_DEVELOPMENT_HTTP": "true", "FINANCE_ALLOWED_WEB_ORIGINS": "http://127.0.0.1:3262",
        "FINANCE_APPLICATION_API_ENABLED": "true",
        "ZHANGPU_LAUNCH_INSTANCE": "zhangpu-multiagent",
        "TOOL_ALLOWED_ORIGINS": os.environ.get("YAI_TOOL_ALLOWED_ORIGINS", "http://127.0.0.1:8262"),
        "YAI_MARKET_OPTIONAL_ORIGINS": "" if "YAI_TOOL_ALLOWED_ORIGINS" in os.environ else "https://learn.microsoft.com",
        "API_BASE_URL": "http://127.0.0.1:8262", "NEXT_DIST_DIR": ".next-multiagent",
        "NEXT_TELEMETRY_DISABLED": "1", "NODE_ENV": "production",
        "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
        "LANGSMITH_TRACING": "false", "OTEL_SDK_DISABLED": "true",
        "ZHANGPU_HARNESS_MODE": mode, "HOME": str(scratch), "USERPROFILE": str(scratch),
        "TEMP": str(scratch), "TMP": str(scratch), "TMPDIR": str(scratch), "APPDATA": str(scratch), "LOCALAPPDATA": str(scratch),
    })
    if mode == "deepseek":
        env["ZHANGPU_HARNESS_DEEPSEEK_KEY"] = os.environ["ZHANGPU_HARNESS_DEEPSEEK_KEY"]
        if "ZHANGPU_HARNESS_MODEL" in os.environ:
            env["ZHANGPU_HARNESS_MODEL"] = os.environ["ZHANGPU_HARNESS_MODEL"]
    return env


def run(mode, data_dir, verification, launch_id):
    scratch = RUNTIME / "scratch"
    port_list = [3262, 8262] + ([8263] if mode == "fixture" else [])
    paths = [NODE, PYTHON, WEB / ".next-multiagent/BUILD_ID"]
    if not all(path.is_file() for path in paths):
        raise SystemExit("Run install.ps1 and build.ps1 first.")
    rewrites = json.loads((WEB / ".next-multiagent/routes-manifest.json").read_text("utf-8"))["rewrites"]
    expected = "http://127.0.0.1:8262/api/:path*"
    if expected not in [rule["destination"] for group in rewrites.values() for rule in group]:
        raise SystemExit("Frontend rewrites do not target the isolated API.")
    peak = size()
    if peak >= RUN_LIMIT:
        raise RuntimeError("Runtime disk guard reached 8 GB")
    available(port_list)
    data_dir.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    logs = RUNTIME / "logs"
    logs.mkdir(exist_ok=True)
    env = configured_environment(mode, data_dir, scratch)
    if verification and mode == "fixture":
        env["ZHANGPU_VERIFY_FIXTURE"] = "1"
    marker = RUNTIME / "launcher.json"
    stop = RUNTIME / "stop.request"
    stop.unlink(missing_ok=True)
    opener = build_opener(ProxyHandler({}))
    processes = []
    try:
        if mode == "fixture":
            fixture = service([NODE, HARNESS / "fixture-model.mjs"], HARNESS, env, logs / "fixture.log")
            processes.append(fixture)
        api = service([PYTHON, "-B", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port",
                       "8262", "--no-access-log", "--timeout-graceful-shutdown", "12"], API, env, logs / "api.log")
        processes.append(api)
        web = service([NODE, WEB / "node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port",
                       "3262"], WEB, env, logs / "web.log")
        processes.append(web)
        for port, path in ((8262, "/healthz"), (3262, "/api/v1/auth/status")):
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if any(process.poll() is not None for process in processes):
                    raise RuntimeError("A release process exited during startup")
                try:
                    with opener.open(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(0.25)
            else:
                raise RuntimeError(f"Port {port} did not become ready")
        pending_marker = marker.with_suffix(".new")
        pending_marker.write_text(json.dumps({
            "pid": os.getpid(), "api_pid": api.pid, "web_pid": web.pid,
            "mode": mode, "verification": verification, "ports": port_list,
            "data_dir": str(data_dir), "launch_id": launch_id,
        }), "utf-8")
        pending_marker.replace(marker)
        while not stop.exists():
            peak = max(peak, size())
            (RUNTIME / "live-disk.json").write_text(json.dumps({"sampled_peak_bytes": peak}), "utf-8")
            if peak >= RUN_LIMIT:
                raise RuntimeError("Runtime disk guard reached 8 GB")
            if any(process.poll() is not None for process in processes):
                raise RuntimeError("A release process exited")
            time.sleep(2)
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
        for process in processes:
            process.wait(timeout=12)
        marker.unlink(missing_ok=True)
        stop.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--measure", action="store_true")
    parser.add_argument("--mode", choices=("catalog", "fixture", "deepseek"))
    parser.add_argument("--verification", action="store_true")
    parser.add_argument("--launch-id")
    options = parser.parse_args()
    if options.mode is None:
        options.mode = "fixture" if options.verification else "catalog"
    if options.measure:
        measured = size(install_only=True)
        print(measured)
        raise SystemExit(1 if measured >= INSTALL_LIMIT else 0)
    if RUNTIME.resolve() != RUNTIME:
        raise SystemExit("The upgrade runtime directory must be local to this project.")
    with (RUNTIME / "launcher.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("The upgrade launcher is already running.") from None
        if options.verification:
            with TemporaryDirectory(prefix="verification-", dir=RUNTIME) as data:
                run(options.mode, Path(data), True, options.launch_id)
        else:
            run(options.mode, ROOT / "data", False, options.launch_id)

