"""Deliver a case's ICCAD 2024 A estimator as a local cost query."""

import base64
import ctypes
import hashlib
import json
import math
import mmap
import os
from pathlib import Path
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import time


PUBLIC_TOP = b"circuit"
CLIENT_PATH = "/opt/eda-solver-files/cost_estimator"
PRIVATE = Path("/tmp/.eda-iccad24a-estimator")
SOCKET = "/tmp/eda-iccad24a-estimator.sock"
SERVICE_UID = 65534
HEADER = struct.Struct("!32sQ")
CHUNK = 1024 * 1024
# Use the sealed runner's output protection limit for a single query too.
MAX_NETLIST = 32 * 1024**3
STARTUP_S = 60
_SPACE = re.compile(rb"[ \t\r\n]+|//[^\r\n]*|/\*.*?\*/", re.S)
_COMMENT = re.compile(rb"//[^\r\n]*|/\*.*?\*/", re.S)
_MODULE = re.compile(rb"module\b")
_IDENTIFIER = re.compile(rb"[A-Za-z_][A-Za-z_0-9$]*")
_DIRECTIVE_OR_COMMENT = re.compile(rb"//[^\r\n]*|/\*.*?\*/|(`)", re.S)
_COST = re.compile(rb"\s*cost\s*=\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*")


def skip_space(text, offset):
    while (match := _SPACE.match(text, offset)) is not None:
        offset = match.end()
    return offset


def module_name(text):
    keyword = _MODULE.match(text, skip_space(text, 0))
    name = _IDENTIFIER.match(text, skip_space(text, keyword.end())) if keyword else None
    following = skip_space(text, name.end()) if name else 0
    if name is None or text[following:following + 1] != b"(":
        raise ValueError("Expected a flattened module with a non-ANSI port list")
    return name[0], name.span()


def public_netlist(source):
    # The released netlists also carry alternative top names in comments.
    text = _COMMENT.sub(lambda match: b" " + b"\n" * match[0].count(b"\n"), source.read_bytes())
    _, (start, stop) = module_name(text)
    return text[:start] + PUBLIC_TOP + text[stop:]


def copy_exact(source, target, size):
    while size:
        data = source.read(min(CHUNK, size))
        if not data:
            raise ValueError("Incomplete netlist")
        target.write(data)
        size -= len(data)


def restore_netlist(source, destination, top):
    with open(source, "rb") as incoming:
        size = os.fstat(incoming.fileno()).st_size
        if not size or size > MAX_NETLIST:
            raise ValueError("Empty netlist or netlist exceeds the output protection limit")
        with mmap.mmap(incoming.fileno(), 0, access=mmap.ACCESS_READ) as text:
            name, (start, stop) = module_name(text)
            if name != PUBLIC_TOP:
                raise ValueError(f"The top module must be named {PUBLIC_TOP.decode()}")
            if text.find(b"\0") != -1 or (text.find(b"`") != -1 and
                                           any(token[1] for token in _DIRECTIVE_OR_COMMENT.finditer(text))):
                raise ValueError("The netlist must use flattened Verilog without compiler directives")
        with open(destination, "wb") as outgoing:
            copy_exact(incoming, outgoing, start)
            outgoing.write(top)
            incoming.seek(stop)
            copy_exact(incoming, outgoing, size - stop)


def seed():
    os.umask(0o077)
    PRIVATE.mkdir(mode=0o700)
    data = json.load(sys.stdin)
    for name in ("estimator", "library", "top", "service.py"):
        (PRIVATE / name).write_bytes(base64.b64decode(data[name], validate=True))
    (PRIVATE / "estimator").chmod(0o500)


def price(connection, path, target):
    argv = [str(PRIVATE / "estimator"), "-library", str(PRIVATE / "library"),
            "-netlist", str(path), "-output", str(target)]
    with subprocess.Popen(argv, cwd=path.parent, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as program:
        try:
            while program.poll() is None:
                try:
                    program.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    if select.select((connection,), (), (), 0)[0]:
                        raise ValueError("The caller closed the query") from None
        finally:
            if program.poll() is None:
                program.kill()
    if program.returncode or not target.is_file():
        raise ValueError("Estimator rejected the netlist")
    with target.open("rb") as file:
        record = _COST.fullmatch(file.read(256))
    if not record or not math.isfinite(float(record[1])):
        raise ValueError("Estimator returned no finite cost")
    return record[0].strip() + b"\n"


def query(connection, top, library_digest):
    connection.settimeout(20)
    with connection.makefile("rb") as request:
        header = request.read(HEADER.size)
        if len(header) != HEADER.size:
            raise ValueError("Incomplete request")
        digest, size = HEADER.unpack(header)
        if size == 0 and digest == bytes(32):
            return b"ready\n"
        if size == 0 or size > MAX_NETLIST or digest != library_digest:
            raise ValueError("A netlist and the provided library are required")
        with tempfile.TemporaryDirectory(dir=PRIVATE, prefix="query-") as scratch:
            work = Path(scratch)
            with (work / "request.v").open("wb") as target:
                copy_exact(request, target, size)
            restore_netlist(work / "request.v", work / "design.v", top)
            return price(connection, work / "design.v", work / "cost.txt")


def serve():
    if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
        raise OSError(ctypes.get_errno(), "Cannot protect estimator process descriptors")
    os.umask(0o077)
    top = (PRIVATE / "top").read_bytes()
    library_digest = hashlib.sha256((PRIVATE / "library").read_bytes()).digest()
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(SOCKET)
        os.chmod(SOCKET, 0o666)
        listener.listen(8)
        while True:
            connection, _ = listener.accept()
            with connection:
                try:
                    reply = b"\x00" + query(connection, top, library_digest)
                except ValueError as failure:
                    reply = b"\x01" + str(failure).encode() + b"\n"
                except OSError:
                    reply = b"\x01Estimator query unavailable\n"
                try:
                    connection.sendall(reply)
                except OSError:
                    pass


def wait_ready():
    deadline = time.monotonic() + STARTUP_S
    while time.monotonic() < deadline:
        try:
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(1)
                client.connect(SOCKET)
                client.sendall(bytes(HEADER.size))
                with client.makefile("rb") as reply:
                    if reply.read(7) == b"\x00ready\n":
                        return
        except OSError:
            pass
        time.sleep(0.1)
    raise RuntimeError("The case's cost query service did not become ready")


def wait_running(container, process):
    deadline = time.monotonic() + STARTUP_S
    while process.poll() is None and time.monotonic() < deadline:
        running = subprocess.run(["docker", "inspect", "--format", "{{.State.Running}}", container],
                                 capture_output=True, timeout=10, check=False)
        if running.returncode == 0 and running.stdout.strip() == b"true":
            return
        time.sleep(0.2)
    raise RuntimeError("The estimator's solver container did not start")


def start(container, case, *, process=None):
    if os.getuid() == SERVICE_UID:
        raise ValueError("The estimator and solver require distinct user IDs")
    if process is not None:
        wait_running(container, process)
    source = Path(__file__).read_bytes()
    top, _ = module_name(Path(case["input"]).read_bytes())
    files = {"estimator": Path(case["input_estimator"]).read_bytes(),
             "library": Path(case["input_lib"]).read_bytes(), "top": top, "service.py": source}
    payload = json.dumps({key: base64.b64encode(value).decode() for key, value in files.items()}).encode()
    exec_command = ["docker", "exec", "--user", f"{SERVICE_UID}:{SERVICE_UID}"]
    python = ["/usr/local/bin/python3", "-IB"]
    subprocess.run([*exec_command, "-i", container, *python, "-c", source.decode(), "seed"],
                   input=payload, capture_output=True, check=True, timeout=30)
    subprocess.run([*exec_command, "-d", container, *python, str(PRIVATE / "service.py"), "serve"],
                   capture_output=True, check=True, timeout=30)
    if process is None:
        subprocess.run(["docker", "exec", container, *python, "-c", source.decode(), "ready"],
                       capture_output=True, check=True, timeout=STARTUP_S + 10)


if __name__ == "__main__":
    {"seed": seed, "serve": serve, "ready": wait_ready}[sys.argv[1]]()
