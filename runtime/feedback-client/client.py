"""Send regular solver outputs to the development judge."""

import argparse
import json
from pathlib import Path
import shutil
import time
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--timeout", type=float)
    parser.add_argument("--max-bytes", type=int, default=64 * 1024**3)
    parser.add_argument("--move-artifacts", action="store_true")
    args = parser.parse_args()
    job = Path("/feedback") / uuid4().hex
    artifacts = job / "artifacts"
    artifacts.mkdir(parents=True)
    try:
        total = 0
        for path in args.output_dir.iterdir():
            if not path.is_file():
                continue
            total += path.stat().st_size
            if total > args.max_bytes:
                raise SystemExit(f"Output exceeds the development feedback limit of {args.max_bytes} bytes")
            if args.move_artifacts and not path.is_symlink():
                shutil.move(path, artifacts / path.name)
            else:
                shutil.copyfile(path, artifacts / path.name)

        request = job / "request.tmp"
        request.write_text(json.dumps({"version": 1, "case_id": args.case}))
        request.rename(job / "request.json")
        deadline = None if args.timeout is None else time.monotonic() + args.timeout
        while deadline is None or time.monotonic() < deadline:
            try:
                result = json.loads((job / "response.json").read_bytes())
            except FileNotFoundError:
                time.sleep(0.2)
                continue
            print(json.dumps(result))
            return 0
        print(json.dumps({"status": "JUDGE_TIMEOUT", "detail": f"Feedback timed out after {args.timeout:g} s"}))
        return 2
    finally:
        shutil.rmtree(job, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
