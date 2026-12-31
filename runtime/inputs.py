"""Content digests for the original judge inputs."""
import hashlib
import os


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_dir(d):
    """Hash the sorted relative names and file digests."""
    h = hashlib.sha256()
    entries = []
    for base, dirs, files in os.walk(d):
        dirs.sort()
        for f in files:
            fp = os.path.join(base, f)
            entries.append((os.path.relpath(fp, d), fp))
    for rel, fp in sorted(entries):
        h.update(rel.encode())
        h.update(sha256_file(fp).encode())
    return h.hexdigest()


def input_digest(case):
    entries = {}
    for key, path in case.items():
        if key != "input" and not key.startswith("input_"):
            continue
        if path and os.path.isabs(path) and os.path.exists(path):
            entries[key] = sha256_dir(path) if os.path.isdir(path) else sha256_file(path)
    if list(entries) == ["input"]:
        return entries["input"]
    h = hashlib.sha256()
    for key, digest in sorted(entries.items()):
        h.update(key.encode())
        h.update(digest.encode())
    return h.hexdigest()
