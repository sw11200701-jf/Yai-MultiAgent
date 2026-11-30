"""Update an existing MultiAgent Compose deployment using the offline image pair."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tarfile
import time

ROOT = Path(__file__).resolve().parent
PROJECT = "yai-multiagent"
BACKUPS = Path("/var/backups/yai-multiagent")
ROLES = ("api", "web")
SERVICES = ["yai-ma-" + role for role in ROLES]
TAGS = ["yai-multiagent-" + role + ":20261130" for role in ROLES]


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def inspect(name):
    return json.loads(subprocess.check_output(["docker", "inspect", name]))[0]


def container(service):
    return PROJECT + "-" + service + "-1"


def escaped(value):
    # Compose interpolates dollar signs even in an override's environment.
    return value.replace("$", "$$")


def save_overrides(path, rows, images):
    services = {}
    for service, row, image in zip(SERVICES, rows, images, strict=True):
        host = row["HostConfig"]
        policy = host["RestartPolicy"]
        restart = policy["Name"] or "no"
        if restart == "on-failure" and policy["MaximumRetryCount"]:
            restart += ":" + str(policy["MaximumRetryCount"])
        env = dict(entry.split("=", 1) for entry in row["Config"]["Env"])
        settings = dict(image=image, restart=restart, environment={k: escaped(v) for k, v in env.items()})
        if host["Memory"]:
            settings["mem_limit"] = host["Memory"]
        if host["MemorySwap"]:
            settings["memswap_limit"] = host["MemorySwap"]
        services[service] = settings
    path.write_text(json.dumps({"services": services}), encoding="utf-8")


def healthy():
    for svc in [*SERVICES, "yai-ma-edge"]:
        if inspect(container(svc))["State"].get("Health", {}).get("Status") != "healthy":
            raise RuntimeError(svc + " is unhealthy")


def refresh_gateway():
    edge = container("yai-ma-edge")
    run("docker", "exec", edge, "nginx", "-s", "reload")
    for _ in range(15):
        probe = subprocess.run(["docker", "exec", edge, "wget", "-q", "-O", "/dev/null",
                                "http://127.0.0.1:3000/api/v1/auth/status"])
        if probe.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError("MultiAgent gateway failed its API check")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rollback", type=Path, metavar="BACKUP_DIR")
    options = parser.parse_args()
    state = BACKUPS
    os.umask(0o077)
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (state / "update.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if options.rollback:
        backup = options.rollback.resolve(strict=True)
        if backup.parent != state:
            raise SystemExit("Unexpected backup directory")
        previous = json.loads((backup / "compose-command.json").read_text())
        run(*previous, "-f", backup / "previous.json", "up", "-d", "--no-deps", "--no-build",
            "--pull", "never", "--wait", "--wait-timeout", "240", *SERVICES)
        refresh_gateway()
        healthy()
        print("MULTIAGENT_ROLLED_BACK")
        return
    rows = [inspect(container(s)) for s in SERVICES]
    healthy()
    for service, row in zip(SERVICES, rows):
        labels = row["Config"]["Labels"]
        if (labels["com.docker.compose.project"], labels["com.docker.compose.service"]) != (PROJECT, service):
            raise SystemExit("Unexpected Compose deployment")
    volume = [m for m in rows[0]["Mounts"] if m["Destination"] == "/data"]
    if len(volume) != 1 or volume[0].get("Name") != PROJECT + "-data":
        raise SystemExit("Unexpected production data mount")
    labels = rows[0]["Config"]["Labels"]
    directory = Path(labels["com.docker.compose.project.working_dir"])
    files = labels["com.docker.compose.project.config_files"].split(",")
    if any(rows[1]["Config"]["Labels"].get(k) != labels[k] for k in (
            "com.docker.compose.project.working_dir", "com.docker.compose.project.config_files")):
        raise SystemExit("API and web use different Compose sources")
    compose = ["docker", "compose", "--project-directory", str(directory), "-p", PROJECT]
    for file in files:
        if not Path(file).is_absolute() or not Path(file).is_file():
            raise SystemExit("Current Compose file is unavailable")
        compose.extend(["-f", file])
    expected = json.loads((ROOT / "images.json").read_text("ascii"))
    if set(expected) != set(TAGS):
        raise SystemExit("Unexpected release tags")
    if all(row["Image"] == expected[tag] for row, tag in zip(rows, TAGS)):
        refresh_gateway()
        print("MULTIAGENT_ALREADY_CURRENT")
        return
    run("docker", "load", "-i", ROOT / "images.tar")
    for tag in TAGS:
        image = inspect(tag)
        if (image["Os"], image["Architecture"], image["Id"]) != ("linux", "amd64", expected[tag]):
            raise SystemExit("Candidate image verification failed")
    backup = state / time.strftime("%Y%m%d-%H%M%S")
    backup.mkdir(mode=0o700)
    print("Rollback directory:", backup, flush=True)
    old_tags = []
    for role, row in zip(ROLES, rows):
        tag = "yai-multiagent-" + role + ":before-" + backup.name
        run("docker", "tag", row["Image"], tag)
        old_tags.append(tag)
    save_overrides(backup / "previous.json", rows, old_tags)
    save_overrides(backup / "current.json", rows, TAGS)
    (backup / "compose-command.json").write_text(json.dumps(compose))
    def switch(override):
        run(*compose, "-f", backup / override, "up", "-d", "--no-build", "--pull", "never",
            "--no-deps", "--wait", "--wait-timeout", "240", *SERVICES)
        refresh_gateway()
        healthy()
    run(*compose, "-f", backup / "current.json", "config", "--quiet")
    # Shut down the only database writer for a consistent copy, including its WAL.
    run("docker", "stop", "-t", "45", container(SERVICES[0]))
    try:
        with (backup / "data.tar").open("xb") as stream:
            run("docker", "cp", container(SERVICES[0]) + ":/data/.", "-", stdout=stream)
        with tarfile.open(backup / "data.tar") as archive:
            if not any(m.isfile() and m.name.removeprefix("./") == "demo.sqlite3" and m.size
                       for m in archive):
                raise RuntimeError("Data backup is missing the database")
    except BaseException:
        run("docker", "start", container(SERVICES[0]))
        raise
    try:
        # Start serially on the small host to avoid overlapping startup peaks.
        for service in SERVICES:
            run(*compose, "-f", backup / "current.json", "up", "-d", "--no-build", "--pull", "never",
                "--no-deps", "--wait", "--wait-timeout", "240", service)
        refresh_gateway()
        healthy()
        for service, tag in zip(SERVICES, TAGS):
            if inspect(container(service))["Image"] != expected[tag]:
                raise RuntimeError("Unexpected running image")
    except BaseException:
        print("Health check failed. Restoring the previous images.", flush=True)
        switch("previous.json")
        raise
    print("MULTIAGENT_UPDATE_OK", flush=True)


if __name__ == "__main__":
    main()
