"""Evaluate one solver output with its frozen adapter inside a judge container."""

import importlib
import json
from pathlib import Path
import shutil
import sys
import time


def main():
    root = Path(sys.argv[1])
    packet = json.loads((root / "case.json").read_text())
    sys.path.insert(0, str(Path(packet["runtime"]) / "evidence/benchmark"))

    adapter = importlib.import_module(packet["adapter"])
    if packet["adapter"] == "adapters.iccad2023_pB":
        # The original binary opens its input with O_RDWR and dereferences a
        # failed open. Only its private case-local copy may be writable.
        original = Path(packet["case"]["input"])
        mutable = root / original.name
        shutil.copyfile(original, mutable)
        packet["case"]["input"] = str(mutable)
    if Path("/var/run/docker.sock").exists():
        raise ValueError("The judge must have no Docker socket")
    began = time.monotonic()
    result = adapter.score(packet["case"], packet["output"], packet["spec"])
    result["_judge_execution"] = {"evaluator_seconds": round(time.monotonic() - began, 6)}
    (root / "verdict.json").write_text(json.dumps(result, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
