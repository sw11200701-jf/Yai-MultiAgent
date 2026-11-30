"""Export the two tested Linux images and their in-place updater as one archive."""
import argparse
import hashlib
import json
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

RELEASE = "20261130"
NAME = "Yai-MultiAgent-update-" + RELEASE


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    docker = shutil.which("docker") or shutil.which("docker.cmd")
    if not docker:
        raise SystemExit("Docker CLI unavailable")
    tags = ["yai-multiagent-" + role + ":" + RELEASE for role in ("api", "web")]
    ids = {}
    for image in json.loads(subprocess.check_output([docker, "image", "inspect", *tags])):
        if (image["Os"], image["Architecture"]) != ("linux", "amd64"):
            raise ValueError("Expected linux/amd64")
        for tag in set(tags).intersection(image["RepoTags"]):
            ids[tag] = image["Id"]
    if set(ids) != set(tags):
        raise ValueError("Missing candidate image")
    archive = output / (NAME + ".tar.gz")
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        root = Path(scratch)
        images = root / "images.tar"
        with images.open("wb") as stream:
            subprocess.run([docker, "image", "save", *tags], stdout=stream, check=True)
        (root / "images.json").write_text(json.dumps(ids, sort_keys=True), "ascii")
        shutil.copyfile(Path(__file__).with_name("update.py"), root / "update.py")
        pending = root / archive.name
        files = ("images.json", "images.tar", "update.py")
        checksums = {}
        with tarfile.open(pending, "w:gz", compresslevel=1) as bundle:
            for name in files:
                with (root / name).open("rb") as stream:
                    checksums[name] = hashlib.file_digest(stream, "sha256").hexdigest()
                bundle.add(root / name, arcname=NAME + "/" + name)
        with tarfile.open(pending, "r|gz") as bundle:
            for member in bundle:
                name = Path(member.name).name
                if member.name != NAME + "/" + name or not member.isfile():
                    raise ValueError("Unexpected release contents")
                if hashlib.file_digest(bundle.extractfile(member), "sha256").hexdigest() != checksums.pop(name):
                    raise ValueError("Archive verification failed")
        if checksums:
            raise ValueError("Incomplete release")
        pending.replace(archive)
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    archive.with_suffix(".gz.sha256").write_bytes(f"{digest}  {archive.name}\n".encode())
    print(archive.name, archive.stat().st_size, digest)


if __name__ == "__main__":
    main()
