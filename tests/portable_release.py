"""Exercise the distributed bytes away from the worktree using only shipped runtimes."""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.request import build_opener, ProxyHandler
from zipfile import ZipFile


package = Path(sys.argv[1]).resolve(strict=True)
opener = build_opener(ProxyHandler({}))
with TemporaryDirectory(prefix="yai-dist-") as tmp:
    location = Path(tmp)
    with ZipFile(package) as z:
        names = set(z.namelist())
        assert not any(n.startswith(("Yai/data/", "Yai/runtime/logs/", "Yai/.git/")) for n in names)
        assert not any(n.endswith(("/.env", "/.npmrc", "/pyvenv.cfg")) for n in names)
        expanded_size = sum(i.file_size for i in z.infolist())
        print("EXTRACT", len(names), expanded_size, flush=True)
    subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/tar.exe"), "-xf", package,
                    "-C", location], check=True)
    app = location / "Yai"
    web = app / "source/web/apps/web"
    node = app / "harness/node_modules/node-win-x64/bin/node.exe"
    py = app / "runtime/venv/Scripts/python.exe"
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"}}
    env.update(PATH=str(Path(os.environ["SystemRoot"]) / "System32"), PYTHONUTF8="1",
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", NEXT_TELEMETRY_DISABLED="1",
               API_BASE_URL="http://127.0.0.1:8262", NEXT_DIST_DIR=".next-multiagent")
    subprocess.run([py, "-I", "-c", "import sys,fastapi,cryptography,sqlite3,sqlalchemy; "
                    "from pathlib import Path; p=Path(sys.executable).parent; assert p==Path(sys.base_prefix); "
                    "assert all(Path(m.__file__).is_relative_to(p) for m in (fastapi,cryptography,sqlite3,sqlalchemy))"],
                   cwd=app, env=env, check=True)
    subprocess.run([node, app / "runtime/npm/bin/npm-cli.js", "--version"], cwd=app, env=env, check=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    output = location / "next.log"
    with output.open("wb") as log:
        frontend = subprocess.Popen([node, "node_modules/next/dist/bin/next", "start", "-H", "127.0.0.1",
                                     "-p", str(port)], cwd=web, env=env, stdout=log,
                                    stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            base = f"http://127.0.0.1:{port}"
            for _ in range(90):
                if frontend.poll() is not None:
                    raise RuntimeError(output.read_text("utf8",errors="replace")[-2000:])
                try:
                    with opener.open(base + "/?page=extensions&tab=market", timeout=4) as r:
                        html = r.read().decode()
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                raise RuntimeError("Portable web did not start")
            assets = re.findall(r'<script[^>]+src="(/_next/static/[^"]+)"',html)
            assert assets
            for asset in set(assets):
                with opener.open(base + asset, timeout=8) as response:
                    assert response.status == 200 and response.read(32)
            print("PORTABLE_WEB_OK", len(set(assets)), flush=True)
        finally:
            frontend.terminate()
            frontend.wait(timeout=15)
    subprocess.run([py, "-B", "-X", "utf8", "tests/harness_native_runtime.py"], cwd=app,
                   env=env, check=True, timeout=390)
    test_env = dict(env, FINANCE_DATA_DIR=str(location / "acceptance-db"),
                    FINANCE_DEVELOPMENT_HTTP="true", FINANCE_APPLICATION_API_ENABLED="true",
                    FINANCE_ALLOWED_WEB_ORIGINS="http://127.0.0.1:3271",
                    PYTHONPATH=str(app / "source/api/services/api"))
    subprocess.run([py, "-B", "tests/platform_api_smoke.py"], cwd=app, env=test_env, check=True, timeout=240)
    print("PORTABLE_ACCEPTANCE_OK", flush=True)
