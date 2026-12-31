"""Run the contest generators under a separate UID in the same CPU and memory cgroup."""

import base64
import ctypes
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time


SERVICE_UID = 65534
PRIVATE = Path("/tmp/.eda-iogen")
SOCKET = "/tmp/eda-iogen.sock"
CLIENT = "/tmp/eda-iogen-client"
CHUNK = 1024 * 1024


def write_client(path, slot):
    # The slot travels with the wrapper even when a solver moves or renames it.
    path.write_text(f'#!/bin/sh\nexec {CLIENT} {slot} "$@"\n')
    path.chmod(0o755)


def seed():
    os.umask(0o077)
    os.chmod(CLIENT, 0o555)
    PRIVATE.mkdir(mode=0o700)
    payload = json.load(sys.stdin)
    (PRIVATE / "service.py").write_bytes(base64.b64decode(payload["service"], validate=True))
    for slot, body in enumerate(payload["programs"], 1):
        generator = PRIVATE / str(slot)
        generator.write_bytes(base64.b64decode(body, validate=True))
        generator.chmod(0o500)


def query(connection):
    slot = connection.recv(1)
    if slot == b"\0":
        connection.sendall(b"ready\n")
        return
    if not slot:
        return
    generator = PRIVATE / str(slot[0])
    if not generator.is_file():
        return
    # Only pattern and relation bytes cross the socket. The generator runs
    # with fixed file names in its own private directory for each request.
    with tempfile.TemporaryDirectory(dir=PRIVATE) as folder:
        path = Path(folder)
        with connection.makefile("rb") as source, (path / "patterns").open("wb") as target:
            shutil.copyfileobj(source, target, CHUNK)
        result = subprocess.run([generator, "patterns", "relations"], cwd=folder,
                                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            return
        with (path / "relations").open("rb") as answer:
            connection.sendall(os.fstat(answer.fileno()).st_size.to_bytes(8, "big"))
            connection.sendfile(answer)


def serve():
    if ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE
        raise OSError("Could not protect query service descriptors")
    os.umask(0o077)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(SOCKET)
        os.chmod(SOCKET, 0o666)
        listener.listen()
        while True:
            connection, _ = listener.accept()
            with connection:
                try:
                    query(connection)
                except OSError:
                    # A failed call or a disconnected solver ends this query.
                    continue


def ready():
    if os.getuid() == SERVICE_UID or os.access(PRIVATE, os.X_OK) or not os.access(CLIENT, os.X_OK):
        raise RuntimeError("The client must be isolated from the generators")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(1)
                connection.connect(SOCKET)
                connection.sendall(b"\0")
                if connection.recv(6) == b"ready\n":
                    return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("The query service did not become ready")


def start(container, programs):
    source = Path(__file__).read_bytes()
    payload = {"service": base64.b64encode(source).decode(),
               "programs": [base64.b64encode(p.read_bytes()).decode() for p in programs]}
    private = ["docker", "exec", "--user", f"{SERVICE_UID}:{SERVICE_UID}"]
    python = ["/usr/local/bin/python3", "-IB"]
    # Compile once before starting the development or solver clock. Frequent
    # small batches would otherwise pay an interpreter startup on every call.
    client = Path(__file__).with_name("iogen_client.c").read_bytes()
    subprocess.run([*private, "-i", container, "gcc", "-O2", f'-DIOGEN_SOCKET="{SOCKET}"',
                    "-x", "c", "-", "-o", CLIENT], input=client, capture_output=True, check=True, timeout=60)
    subprocess.run([*private, "-i", container, *python, "-c", source.decode(), "seed"],
                   input=json.dumps(payload).encode(), capture_output=True, check=True, timeout=60)
    subprocess.run([*private, "-d", container, *python, str(PRIVATE / "service.py"), "serve"],
                   capture_output=True, check=True, timeout=30)
    subprocess.run(["docker", "exec", container, *python, "-c", source.decode(), "ready"],
                   capture_output=True, check=True, timeout=40)


if __name__ == "__main__":
    {"seed": seed, "serve": serve, "ready": ready}[sys.argv[1]]()
