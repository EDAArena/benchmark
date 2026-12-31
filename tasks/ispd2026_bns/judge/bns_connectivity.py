"""Compare the electrical nets independently parsed from both BNS output files."""
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import TemporaryDirectory
import time


SCRIPT = Path(__file__).with_suffix(".tcl")
# The OpenROAD of the judge's container: the contest's build, the file the adapter's other two steps start.
OPENROAD = os.environ.get("OPENROAD", "/opt/openroad/openroad")

SHOWN_RECORDS = 4          # records shown of each file, on its own and in the pairs below together
RECORD_CHARS = 240         # characters shown of a record and of a token
SHOWN_TOKENS = 8           # tokens shown of what one record of a pair has and the other does not
HEX_NAME = re.compile(r"(?:[0-9A-Fa-f][0-9A-Fa-f])+")   # a name as the tool writes it: an even number of hex digits


def regular_file(path):
    return stat.S_ISREG(os.lstat(path).st_mode)


def _name(text):
    """The name `text` carries in hex (`encode` of the script), when it is one that reads as text without whitespace;
    else `text` as it is."""
    if HEX_NAME.fullmatch(text):
        try:
            name = bytes.fromhex(text).decode("utf-8")
        except ValueError:
            return text
        if name.isprintable() and not any(character.isspace() for character in name):
            return name
    return text


def _readable(record):
    """A record with the names it carries in hex written out in [ ]: an instance's pin `i[instance]:[pin]`, a port
    `p[port]`, and the instance and master of a cell's record, the name of a port's record. A name that is not one
    that can be written out stays in [ ] as the tool wrote it."""
    words = []
    for token in record.split():
        if token[0] == "i" and ":" in token:
            instance, _, pin = token[1:].partition(":")
            words.append(f"i[{_name(instance)}]:[{_name(pin)}]")
        elif token[0] == "p" and len(token) > 1:
            words.append(f"p[{_name(token[1:])}]")
        else:
            name = _name(token)
            words.append(token if name == token else f"[{name}]")
    return " ".join(words)


def _shown(text):
    return _readable(text)[:RECORD_CHARS]


def _on_one_side(physical, logical):
    """Read the two sorted files together, as `sort` left them: for each, `{"count": how many records the other
    lacks, "records": the first `SHOWN_RECORDS` of them}`. Linear in both files; nothing is kept but the records
    shown."""
    only = {"def": {"count": 0, "records": []}, "v": {"count": 0, "records": []}}
    lines = {"def": iter(physical.readline, ""), "v": iter(logical.readline, "")}
    end = ""                                                 # what a file's iterator ends with
    current = {"def": next(lines["def"], end), "v": next(lines["v"], end)}
    while current["def"] or current["v"]:
        a, b = current["def"], current["v"]
        if a and b and a == b:
            current["def"], current["v"] = next(lines["def"], end), next(lines["v"], end)
            continue
        side = "v" if not a or (b and b < a) else "def"
        only[side]["count"] += 1
        if len(only[side]["records"]) < SHOWN_RECORDS:
            only[side]["records"].append(current[side].strip())
        current[side] = next(lines[side], end)
    return only


def _same_beginning(definition, verilog):
    """For the records shown of each file, the pairs of one of the DEF's and one of the Verilog's that begin the
    same -- their first `RECORD_CHARS` characters are the same, so that does not show the difference -- the pair
    with the most tokens in common first and each record in one pair: what one has and the other does not, as
    `_readable` shows it. Also the places of the records that are paired, on each side."""
    tokens = ([record.split() for record in definition], [record.split() for record in verilog])
    candidates = [(len(set(a) & set(b)), i, j)
                  for i, a in enumerate(tokens[0]) for j, b in enumerate(tokens[1])
                  if definition[i][:RECORD_CHARS] == verilog[j][:RECORD_CHARS]]
    pairs, paired = [], (set(), set())
    for _, i, j in sorted(candidates, key=lambda candidate: (-candidate[0], candidate[1], candidate[2])):
        if i in paired[0] or j in paired[1]:
            continue
        a, b = tokens[0][i], tokens[1][j]
        has = sorted(set(a) - set(b)), sorted(set(b) - set(a))
        paired[0].add(i)
        paired[1].add(j)
        pairs.append({
            "beginning": _shown(definition[i]), "tokens": [len(a), len(b)],
            "def_has": [_shown(token) for token in has[0][:SHOWN_TOKENS]],
            "verilog_has": [_shown(token) for token in has[1][:SHOWN_TOKENS]],
            "more": [max(len(has[0]) - SHOWN_TOKENS, 0), max(len(has[1]) - SHOWN_TOKENS, 0)]})
    return pairs, paired


def _records(count):
    return f"{count} record{'s' if count != 1 else ''}"


def _disagreement(physical, logical):
    """`("INVALID", detail)` when the two sorted files of records differ, else `(None, None)`.

    The record keeps what can be seen to differ: for each file the records the other lacks (how many, and the first
    `SHOWN_RECORDS`), and, for a record of each file that begins the same, the tokens one has and the other does
    not.
    """
    only = _on_one_side(physical, logical)
    if not only["def"]["count"] and not only["v"]["count"]:
        return None, None
    pairs, paired = _same_beginning(only["def"]["records"], only["v"]["records"])

    def alone(side, places):
        return {"count": only[side]["count"],
                "records": [_shown(record) for index, record in enumerate(only[side]["records"])
                            if index not in places]}

    return "INVALID", {
        "kind": "def_verilog_disagree",
        "reason": "Different cell, port or connected signal pin set: "
                  f"the DEF has {_records(only['def']['count'])} the Verilog lacks; "
                  f"the Verilog has {_records(only['v']['count'])} the DEF lacks",
        "note": "Records are as the tool writes them, the names in [ ]: `I` a cell (instance, master), `P` a port, "
                "`N` the signal pins a net connects. `same_beginning` holds a pair of records, one of each file, "
                "that begin the same: `def_has` and `verilog_has` are the tokens one has and the other does not, "
                "`more` how many further ones.",
        "def_only": alone("def", paired[0]),
        "verilog_only": alone("v", paired[1]),
        "same_beginning": pairs,
    }


def compare_topology(base, design, def_path, verilog_path, scratch, limits):
    """Use OpenDB to compare named cells, ports and connected signal pin sets."""
    if not regular_file(def_path) or not regular_file(verilog_path):
        return "INVALID", {"kind": "def_verilog_disagree", "reason": "Both outputs must be regular files"}
    with TemporaryDirectory(prefix="topology_", dir=scratch) as temp:
        return _compare(Path(base), design, Path(def_path), Path(verilog_path), Path(temp), limits)


def _compare(base, design, def_path, verilog_path, work, limits):
    """Read each file with the OpenROAD of this container and compare what the script writes of each."""
    timeout = limits.get("judge_time_s", 3600)
    deadline = time.monotonic() + timeout
    log = []
    for tag, source in (("def", def_path), ("v", verilog_path)):
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired([OPENROAD, "-exit", str(SCRIPT)], timeout)
        result = subprocess.run(
            [OPENROAD, "-exit", str(SCRIPT)],
            env=dict(os.environ, TOP_PROJ_DIR=str(base), DESIGN_NAME=design, FOLDER_NAME="",
                     EDA_TOPOLOGY_FORMAT=tag, EDA_TOPOLOGY_INPUT=str(source),
                     EDA_TOPOLOGY_OUTPUT=str(work / f"{tag}.txt")),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=left)
        log += (result.stdout + "\n" + result.stderr).splitlines()
        if result.returncode:
            if f"EDA_TOPOLOGY_REJECTED {tag}" in log:
                return "INVALID", {"kind": "def_unparsable" if tag == "def" else "verilog_unparsable",
                                   "reason": "OpenROAD rejected a submitted output",
                                   "log_tail": "\n".join(log[-4:])[-600:]}
            return "JUDGE_ERROR", {"kind": "topology_execution", "returncode": result.returncode,
                                   "log_tail": "\n".join(log[-4:])[-600:]}
    if log.count("EDA_TOPOLOGY_COMPLETE") != 2:
        return "JUDGE_ERROR", {"kind": "topology_execution", "reason": "Missing topology completion marker"}
    for tag in ("def", "v"):
        path = work / f"{tag}.txt"
        if not path.is_file() or path.stat().st_size == 0:
            return "JUDGE_ERROR", {"kind": "topology_execution", "reason": f"Missing {tag} topology"}
        sorted_run = subprocess.run(["sort", "-S", "512M", "-T", str(work), "-o", str(path), str(path)],
                                    env={**os.environ, "LC_ALL": "C"},
                                    capture_output=True, text=True, timeout=timeout)
        if sorted_run.returncode:
            return "JUDGE_ERROR", {"kind": "topology_sort", "reason": sorted_run.stderr[-300:]}
    with (work / "def.txt").open() as physical, (work / "v.txt").open() as logical:
        return _disagreement(physical, logical)
