"""ICCAD 2018 A. Run the decoder separately, then compare its data in the trusted judge."""
import hashlib
import json
import os
from pathlib import Path
import random
import stat
import subprocess


ROOT = "/opt/eda-benchmark/evidence"
BASE = os.path.join(ROOT, "work/bench/iccad2018a")

# Only this trusted launcher, the decoder and the name arrays enter the decoder container.
# A25 permits forks and threads. A14 excludes other commands. Use the OS to enforce this
# during execution, regardless of how the generated Python program imports its modules.
DECODER = """
import ctypes as c, sys, types

class Argument(c.Structure):
    _fields_ = [("arg", c.c_uint), ("op", c.c_int), ("a", c.c_uint64), ("b", c.c_uint64)]

def install():
    lib = c.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = c.c_void_p
    policy = c.c_void_p(lib.seccomp_init(0x7fff0000))  # SCMP_ACT_ALLOW
    if not policy:
        raise RuntimeError("seccomp init failed")
    for call in [b"execve", b"execveat", b"socket", b"io_uring_setup"]:
        nr = lib.seccomp_syscall_resolve_name(call)
        # Keep AF_UNIX for local multiprocessing. Block new network sockets.
        condition = Argument(0, 1, 1, 0) if call == b"socket" else None  # SCMP_CMP_NE
        rc = lib.seccomp_rule_add_array(policy, c.c_uint32(0x80000000), nr,
                                        int(condition is not None), c.byref(condition) if condition else None)
        if nr < 0 or rc:
            raise RuntimeError("seccomp rule failed")
    if lib.seccomp_load(policy):
        raise RuntimeError("seccomp load failed")
    lib.seccomp_release(policy)

install()
if len(sys.argv) == 2:
    sys.exit(0)
sys.argv[:] = ["/decoder/map.py", "/decoder/names.json", "/tmp/map_out.json"]
source = open(sys.argv[0], "rb").read()
main = types.ModuleType("__main__")
main.__file__ = sys.argv[0]
sys.modules["__main__"] = main
exec(compile(source, sys.argv[0], "exec"), main.__dict__)
"""
WATCH = """
import os, shutil, stat, subprocess, sys
decoder = [sys.executable, "-ISB", "-c", sys.argv[1]]
if subprocess.run([*decoder, "probe"]).returncode:
    sys.exit(5)
try:
    process = subprocess.run(decoder, timeout=float(sys.argv[2]))
except subprocess.TimeoutExpired:
    sys.exit(2)
if process.returncode:
    sys.exit(3)
try:
    if not stat.S_ISREG(os.lstat("map_out.json").st_mode):
        sys.exit(4)
    with open("map_out.json", "rb") as result, open("/returned.json", "wb") as target:
        shutil.copyfileobj(result, target)
except (FileNotFoundError, PermissionError):
    sys.exit(4)
"""


def _err(status, detail):
    return dict(status=status, objective=None, legal=None, spec_constraint_valid=None, detail=detail)


def _invalid(reason):
    return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                detail={"kind": "rejected", "reason": str(reason)})


def unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate mapping key")
        result[name] = value
    return result


def mapping(case):
    value = json.loads(Path(case["input"]).read_bytes(), object_pairs_hook=unique)
    if not isinstance(value, dict) or not value or any(type(v) is not str for v in value.values()):
        raise ValueError("expected a nonempty string mapping")
    return value


def names(expected, seed):
    # Remove the source ordering before shuffling. Preserve repeated revised names.
    arrays = [sorted(expected), sorted(expected.values())]
    for label, array in zip((b"golden", b"revised"), arrays):
        random.Random(seed + label).shuffle(array)
    return arrays


def stage_mapping(case, output, work, image, name, seconds):
    script = Path(output) / "map.py"
    try:
        if not stat.S_ISREG(script.lstat().st_mode):
            return {"status": "MISSING"}
        source = script.read_bytes()
    except (FileNotFoundError, PermissionError):
        return {"status": "MISSING"}
    if not source:
        return {"status": "MISSING"}
    copied = work / "decoder.py"
    shuffled = work / "names.json"
    result = work / "returned.json"
    copied.write_bytes(source)
    seed = Path(case["shuffle_seed"]).read_bytes()
    if len(seed) != 32:
        raise ValueError("missing frozen shuffle seed")
    shuffled.write_text(json.dumps(names(mapping(case), seed), separators=(",", ":")))
    result.touch(exist_ok=False)
    command = ["docker", "run", "--init", "--name", name, "--pull=never",
               "--cap-drop=ALL", "--security-opt=no-new-privileges", "--network=none",
               "--read-only", "--tmpfs=/tmp:rw,nosuid,nodev,size=64g", "-w", "/tmp",
               "--user", f"{os.getuid()}:{os.getgid()}",
               "--mount", f"type=bind,src={copied},dst=/decoder/map.py,readonly",
               "--mount", f"type=bind,src={shuffled},dst=/decoder/names.json,readonly",
               "--mount", f"type=bind,src={result},dst=/returned.json",
               image, "python3", "-ISB", "-c", WATCH, DECODER, str(seconds)]
    try:
        proc = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=seconds + 120)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
    reasons = {2: "decoder exceeded its time limit", 3: "decoder execution failed",
               4: "decoder must produce a regular map_out.json"}
    if proc.returncode in reasons:
        return {"status": "INVALID", "reason": reasons[proc.returncode]}
    if proc.returncode:
        return {"status": "JUDGE_ERROR", "reason": f"decoder container exit {proc.returncode}"}
    return dict(status="OK", script_sha256=hashlib.sha256(source).hexdigest(), result=str(result))


def score(case, output_dir, spec):
    try:
        expected = mapping(case)
    except (OSError, ValueError) as exc:
        return _err("JUDGE_ERROR", f"cannot read original mapping: {exc}")
    script = Path(output_dir) / spec["run"]["entry_output"]
    try:
        info = script.lstat()
        if stat.S_ISDIR(info.st_mode):
            return _invalid("map.py is a directory")
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            return _invalid("map.py must be a nonempty regular file")
        digest = hashlib.sha256(script.read_bytes()).hexdigest()
    except FileNotFoundError:
        return _err("NO_OUTPUT", "missing map.py")
    except PermissionError:
        return _invalid("cannot read map.py")

    check = spec.get("_mapping_check", {})
    if check.get("status") == "INVALID":
        return _invalid(check["reason"])
    if check.get("status") != "OK" or check.get("script_sha256") != digest:
        return _err("JUDGE_ERROR", check.get("reason", "missing or inconsistent isolated decoder result"))
    try:
        got = json.loads(Path(check["result"]).read_bytes(), object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        return _invalid(f"invalid JSON: {exc}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot read isolated decoder result: {exc}")
    if not isinstance(got, dict) or got != expected:
        return _invalid("mapping differs from the original")
    return dict(status="VALID", objective=info.st_size, legal=True, spec_constraint_valid=True,
                detail=dict(script_bytes=info.st_size, n_pairs_verified=len(expected),
                            decoder_result_sha256=hashlib.sha256(Path(check["result"]).read_bytes()).hexdigest()))
