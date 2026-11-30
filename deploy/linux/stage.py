"""Prepare an allowlisted Docker build context, with no account data or local dependencies."""
import argparse
from pathlib import Path
import shutil


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("destination", type=Path)
    args = cli.parse_args()
    destination = args.destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        cli.error("Build context must be empty")
    root = Path(__file__).resolve().parents[2]
    files = (root / "tools/portable-sources.txt").read_text("utf8").splitlines()
    files = [f for f in files if f.startswith(("harness/", "source/", "examples/"))]
    files.extend(p.relative_to(root).as_posix() for p in Path(__file__).resolve().parent.iterdir()
                 if p.is_file() and p.suffix in {".py", ".web", ".api", ".upgrade-api", ".edge", ".conf", ".cjs"})
    for name in sorted(set(files)):
        source = (root / name).resolve(strict=True)
        if not source.is_relative_to(root) or name.startswith("/") or ".." in Path(name).parts:
            raise ValueError(name)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


if __name__ == "__main__":
    main()
