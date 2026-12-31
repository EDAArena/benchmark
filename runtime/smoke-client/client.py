"""Check a submission in the read-only solver environment on a development input."""

import argparse
import json
import os
from pathlib import Path
import shutil
import tarfile
import time
from uuid import uuid4


SEEDS = {"dev", "devtool", "devscore", "TASK.md", "smoke-submit"}


def package(root, destination):
    total = count = 0
    with tarfile.open(destination, "w", dereference=True) as archive:
        for base, dirs, files in os.walk(root, followlinks=False):
            folder = Path(base)
            for name in dirs.copy() + files:
                if (name in {".git", ".env", "__pycache__"} or name.startswith(".env.")
                        or folder == root and name in SEEDS):
                    if name in dirs:
                        dirs.remove(name)
                    continue
                path = folder / name
                if path.is_dir() and not path.is_symlink():
                    continue
                if path.is_symlink() and os.path.isabs(os.readlink(path)):
                    raise SystemExit(f"Remove the absolute link {name} before submitting.")
                if not path.is_file() or not path.resolve().is_relative_to(root):
                    raise SystemExit(f"Submit regular files inside the package: {name}")
                total += path.stat().st_size
                count += 1
                if count > 1_000_000 or total > 32 * 1024**3:
                    raise SystemExit("The submission is too large for a launch check.")
                archive.add(path, arcname=str(path.relative_to(root)), recursive=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("submission", type=Path, nargs="?", default=Path("."))
    parser.add_argument("--case")
    args = parser.parse_args()
    root = args.submission.resolve()
    if not root.is_dir():
        parser.error("Select a directory containing submit and its helpers")
    queue = Path("/submission-smoke")
    job = queue / uuid4().hex
    job.mkdir()
    try:
        package(root, job / "package.tar")
        request = job / "request.tmp"
        request.write_text(json.dumps({"version": 1, "case_id": args.case}))
        request.rename(job / "request.json")
        while job.is_dir():
            try:
                response = json.loads((job / "response.json").read_bytes())
            except FileNotFoundError:
                time.sleep(0.2)
                continue
            print(json.dumps(response, indent=2))
            if response["status"] == "SMOKE_PASSED":
                return 0
            return 2 if response["status"] == "INFRA_ERROR" else 1
        return 2
    finally:
        shutil.rmtree(job, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
