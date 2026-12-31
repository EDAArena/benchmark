#!/usr/bin/env python3
"""Judge a submitted LUT netlist against the input AIG.

    judge.py --aig <case.aig> --netlist <submission.v> --result <out.json>

Writes the verdict as a JSON object:

    ACCEPTED   equivalence proven, area/depth counted
    REJECTED   the netlist is malformed, or not equivalent, or over K inputs
    JUDGE_ERROR / JUDGE_TIMEOUT   evaluation did not complete

The judge validates the contest's flat LUT grammar and translates each
validated truth table into AIG gates. ABC proves functional equivalence
against the original combinational AIG. The structural metrics use the
submitted LUT graph.

The structural checks require:

  * the file is one flat module: the header, one `input <name>;` /
    `output <name>;` per port, optional `wire` declarations, `LUT1..LUT6`
    instances with positional plain-net ports, their `defparam <name>.INIT`,
    and `assign <output> = <net>;` or `assign <output> = 1'b0;` / `1'b1;` --
    nothing else;
  * every LUT input count matches its cell type (LUT*k* has exactly k inputs)
    and `INIT` is `2**k` bits of `N'hHEX`;
  * every LUT output net is driven by that one LUT only, every net a LUT or an
    `assign` reads is a module input or a LUT output, and every output is
    driven;
  * the LUT graph has no cycle;
  * module inputs/outputs match the AIG interface by name or by position.

The structural checks return a rejection with the reason before invoking ABC.

## Area and depth

`area`  = number of LUT cells. Matches iMAP's `Stats of FPGA: area=`.
`depth` = longest path through the LUT DAG ending at a module output,
          counted in LUTs.

Both are reported alongside the contest's reference values; neither is turned
into a contest score, because the contest's case score is a cross-team ranking
of area and depth (0.6 * depth rank + 0.4 * area rank).
"""
import argparse
from bisect import bisect_right
from graphlib import CycleError, TopologicalSorter
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

LUT_TYPES = {f"LUT{k}": k for k in range(1, 7)}
K_MAX = 6

# The lexer keeps escaped identifiers separate from grammar punctuation.
_PLAIN_IDENT = r"[A-Za-z_][A-Za-z0-9_$]*"
_ESCAPED_IDENT = r"\\[0-9]+"
_IDENT = rf"(?:{_ESCAPED_IDENT}|{_PLAIN_IDENT})"
_TERMINATED_IDENT = rf"(?:{_ESCAPED_IDENT}(?=\s)|{_PLAIN_IDENT})"
_BIT_LITERAL = r"1\s*'[bB]\s*[01]"
_CONSTANT = re.compile(_BIT_LITERAL)
_HEADER = re.compile(rf"module\s+({_TERMINATED_IDENT})\s*\(([^;]*?)\)\s*;")
_ANSI_PORT = re.compile(r"(?:input|output|inout|wire|reg|logic)\s+\S")
_PORT_DECLARATION = re.compile(rf"(input|output)\s+({_IDENT})\s*;")
_WIRE_DECLARATION = re.compile(r"wire\s+([^;]+);")
_INSTANCE = re.compile(rf"({_IDENT})\s+({_TERMINATED_IDENT})\s*\(([^;]*?)\)\s*;")
_DEFPARAM = re.compile(rf"defparam\s+({_TERMINATED_IDENT})\s*\.\s*INIT\s*=\s*([^;]+);")
_ASSIGN = re.compile(rf"assign\s+({_IDENT})\s*=\s*({_IDENT}|{_BIT_LITERAL})\s*;")
_ENDMODULE = re.compile(r"(?<=;)\s*endmodule(?=\s|;|$)\s*;?")
_STATEMENT = re.compile(r"[^;]+;|[^;]+|;")
_IDENT_RE = re.compile(_IDENT)
_INIT = re.compile(r"([0-9][0-9_]*)\s*'[hH]\s*([0-9a-fA-F_]+)")
_NON_NEWLINE = re.compile(r"[^\n]")
_COMMENT_OR_ESCAPE = re.compile(r"\\\S+|//[^\n]*|/\*.*?\*/", re.S)
# IEEE 1364-2005 keywords cannot be used as simple identifiers.
_KEYWORDS = frozenset("""
    always and assign automatic begin buf bufif0 bufif1 case casex casez cell cmos
    config deassign default defparam design disable edge else end endcase endconfig
    endfunction endgenerate endmodule endprimitive endspecify endtable endtask event
    for force forever fork function generate genvar highz0 highz1 if ifnone incdir
    include initial inout input instance integer join large liblist library
    localparam macromodule medium module nand negedge nmos nor noshowcancelled not
    notif0 notif1 or output parameter pmos posedge primitive pull0 pull1 pulldown
    pullup pulsestyle_ondetect pulsestyle_onevent rcmos real realtime reg release
    repeat rnmos rpmos rtran rtranif0 rtranif1 scalared showcancelled signed small
    specify specparam strong0 strong1 supply0 supply1 table task time tran tranif0
    tranif1 tri tri0 tri1 triand trior trireg unsigned use uwire vectored wait wand weak0
    weak1 while wire wor xnor xor
""".split())


def _lex(text):
    """Blank out comments and mask escaped identifiers before splitting statements."""
    encoded, original = {}, {}

    def replace(match):
        token = match.group()
        if not token.startswith("\\"):
            return _NON_NEWLINE.sub(" ", token)
        if token not in encoded:
            placeholder = f"\\{len(encoded)}"
            encoded[token] = placeholder
            original[placeholder] = token
        return encoded[token]

    return _COMMENT_OR_ESCAPE.sub(replace, text), original


def _port_names(raw, original):
    """Read comma-separated plain nets, or None for a malformed list."""
    if not raw.strip():
        return []
    names = [field.strip() for field in raw.split(",")]
    if not all(_IDENT_RE.fullmatch(name) and name not in _KEYWORDS for name in names):
        return None
    return [original.get(name, name).removeprefix("\\") for name in names]


def parse_lut_text(text):
    """Return (luts, ports, problems). Structural checks only; no tools.

    `problems` is empty only for a file that is nothing but a flat LUT netlist:
    one module whose ports are declared one per statement, optional `wire`
    declarations, LUT1..LUT6 instances with positional plain-net ports and an
    `N'hHEX` `INIT`, and an `assign` only where an output takes a net or a
    constant. Anything else -- a Boolean expression in an `assign`, a gate
    primitive, a bus, a second module, a stray `defparam` -- is reported with
    its line, because `lut_count` and `logic_depth` are only meaningful for a
    network of LUTs. Nets are checked as well: a LUT output is driven by one
    LUT only, a LUT or an `assign` reads module inputs and LUT outputs only,
    and every output is driven.
    """
    text, original = _lex(text)
    problems = []
    starts = [0] + [m.end() for m in re.finditer(r"\n", text)]
    first = len(text) - len(text.lstrip())
    header = _HEADER.match(text, first)
    listed = []
    if header is None or header.group(1) in _KEYWORDS:
        problems.append(f"line {bisect_right(starts, first)}: the module header "
                        "must be `module <name> ( <ports> );`")
    elif any(_ANSI_PORT.match(field.lstrip()) for field in header.group(2).split(",")):
        problems.append(f"line {bisect_right(starts, first)}: an ANSI port list is not "
                        "accepted; declare each port as `input <name>;` or `output <name>;`")
    else:
        names = _port_names(header.group(2), original)
        if names is None:
            problems.append(f"line {bisect_right(starts, first)}: the module header needs "
                            "a comma-separated list of port names")
        else:
            listed = names

    begin = header.end() if header is not None else 0
    end = _ENDMODULE.search(text, begin)
    if end is None:
        problems.append("no endmodule")
    elif (tail := text[end.end():].lstrip()):
        position = len(text) - len(tail)
        snippet = tail.split("\n", 1)[0][:90]
        problems.append(f"line {bisect_right(starts, position)}: text after `endmodule`: `{snippet}`")

    ports = {"inputs": set(), "outputs": set()}
    luts, instances, inits, assigns = [], set(), {}, []
    unrecognized = 0
    for item in _STATEMENT.finditer(text, begin, end.start() if end else len(text)):
        raw = item.group()
        statement = raw.strip()
        if not statement:
            continue
        line = bisect_right(starts, item.start() + len(raw) - len(raw.lstrip()))
        where = f"line {line}"
        keyword = statement.split(None, 1)[0]
        if keyword in ("input", "output") and (match := _PORT_DECLARATION.fullmatch(statement)):
            direction, name = match.groups()
            if name in _KEYWORDS:
                problems.append(f"{where}: escape the port name `{name}`")
                continue
            name = original.get(name, name).removeprefix("\\")
            declared = ports[direction + "s"]
            if name in declared:
                problems.append(f"{where}: duplicate declaration of port {name}")
            declared.add(name)
        elif keyword == "wire" and (match := _WIRE_DECLARATION.fullmatch(statement)):
            if not _port_names(match.group(1), original):
                problems.append(f"{where}: wire declaration needs a comma-separated list of names")
        elif keyword.startswith(("LUT", "\\")) and (match := _INSTANCE.fullmatch(statement)):
            ctype, name, raw_ports = match.groups()
            if name in _KEYWORDS:
                problems.append(f"{where}: escape the instance name `{name}`")
                continue
            ctype = original.get(ctype, ctype).removeprefix("\\")
            name = original.get(name, name).removeprefix("\\")
            k = LUT_TYPES.get(ctype)
            if k is None:
                problems.append(f"{where}: {ctype}: not a LUT1..LUT6 cell")
                continue
            nets = _port_names(raw_ports, original)
            if nets is None:
                problems.append(f"{where}: {ctype} {name}: ports must be positional plain nets")
                continue
            if len(nets) != k + 1:
                problems.append(f"{where}: {ctype} {name}: {len(nets)} ports but a {ctype} takes "
                                f"{k} inputs and 1 output")
                continue
            if name in instances:
                problems.append(f"{where}: {ctype} {name}: duplicate instance name")
            instances.add(name)
            if nets[-1] in nets[:-1]:
                problems.append(f"{where}: {ctype} {name}: its output also feeds its input")
            luts.append(dict(type=ctype, name=name, ins=nets[:-1], out=nets[-1], line=line))
        elif keyword == "defparam" and (match := _DEFPARAM.fullmatch(statement)):
            name, raw_init = match.groups()
            name = original.get(name, name).removeprefix("\\")
            if name in inits:
                problems.append(f"{where}: duplicate defparam {name}.INIT")
            inits[name] = (raw_init.strip(), line)
        elif keyword == "assign" and (match := _ASSIGN.fullmatch(statement)):
            target, source = match.groups()
            if target in _KEYWORDS or source in _KEYWORDS:
                problems.append(f"{where}: escape a keyword used as a net name")
                continue
            assigns.append((original.get(target, target).removeprefix("\\"),
                            original.get(source, source), line))
        elif unrecognized < 5:
            snippet = statement.split("\n", 1)[0][:90]
            hint = (" (`assign` connects an output to one net or to `1'b0` / `1'b1`)"
                    if keyword == "assign" else "")
            problems.append(f"{where}: not part of a LUT netlist: `{snippet}`{hint}")
            unrecognized += 1

    for name, (_raw, line) in inits.items():
        if name not in instances:
            problems.append(f"line {line}: defparam {name}.INIT: no LUT instance of that name")
    for lut in luts:
        where = f"line {lut['line']}: {lut['type']} {lut['name']}"
        if lut["name"] not in inits:
            problems.append(f"{where}: no defparam INIT")
            continue
        raw = inits[lut["name"]][0]
        literal = _INIT.fullmatch(raw)
        digits = literal.group(2).replace("_", "") if literal else ""
        if not digits:
            problems.append(f"{where}: INIT {raw[:90]!r} is not N'hHEX")
            continue
        needed = 2 ** LUT_TYPES[lut["type"]]
        if literal.group(1).replace("_", "").lstrip("0") != str(needed):
            problems.append(f"{where}: a {lut['type']} needs {needed} bits of INIT")
            continue
        # A sized Verilog literal discards bits beyond its declared width.
        table = int(digits[-((needed + 3) // 4):], 16) & ((1 << needed) - 1)
        lut.update(init=raw, width=needed, table=table)

    listed_names = set(listed)
    if len(listed_names) != len(listed) or ports["inputs"] & ports["outputs"]:
        problems.append("module ports must occur once in the header and have a single direction")
    declared = ports["inputs"] | ports["outputs"]
    for name in sorted(declared - listed_names):
        problems.append(f"port {name} is declared but not listed in the module header")
    for name in listed:
        if name not in declared:
            problems.append(f"port {name} is listed in the module header but has no input/output declaration")

    drivers = {}
    for lut in luts:
        drivers.setdefault(lut["out"], []).append(f"LUT {lut['name']}")
    for net, who in drivers.items():
        if len(who) > 1:
            problems.append(f"{who[0]}: its output net {net} is also the output of {who[1]}")
        if net in ports["inputs"]:
            problems.append(f"{who[0]} drives the input port {net}")
    assigned = {}
    for target, source, line in assigns:
        where = f"line {line}"
        if target not in ports["outputs"]:
            problems.append(f"{where}: `assign` target {target} is not an output port")
        if target in drivers:
            problems.append(f"{where}: {target} is driven by {drivers[target][0]} and by an `assign`")
        if target in assigned:
            problems.append(f"{where}: output {target} is assigned more than once")
        assigned.setdefault(target, []).append(line)
        if (not _CONSTANT.fullmatch(source) and source.removeprefix("\\") not in ports["inputs"]
                and source.removeprefix("\\") not in drivers):
            problems.append(f"{where}: `assign` reads {source}, which is not driven")
    for lut in luts:
        for net in lut["ins"]:
            if net not in ports["inputs"] and net not in drivers:
                problems.append(f"line {lut['line']}: LUT {lut['name']} reads {net}, "
                                "which is not driven")
    for name in sorted(ports["outputs"]):
        if name not in drivers and name not in assigned:
            problems.append(f"output {name} is not driven")

    return luts, {"inputs": sorted(ports["inputs"]),
                  "outputs": sorted(ports["outputs"]),
                  "header_inputs": [name for name in listed if name in ports["inputs"]],
                  "header_outputs": [name for name in listed if name in ports["outputs"]],
                  "aliases": {target: source for target, source, _ in assigns}}, problems


def parse_lut_netlist(path):
    """Return (luts, problems) for the netlist at `path`; no tools involved."""
    luts, _ports, problems = parse_lut_text(text_of(path))
    return luts, problems


def tool_free_result(path):
    """Return the structural verdict used by the CLI, or None when it passes."""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return dict(verdict="REJECTED", reason="empty netlist")
    luts, _ports, problems = parse_lut_text(text_of(path))
    return _tool_free_verdict(luts, problems)


def _tool_free_verdict(luts, problems):
    if problems:
        return dict(verdict="REJECTED",
                    reason="malformed LUT netlist: " + "; ".join(problems[:5]),
                    problems=problems[:20])
    if combinational_loop(luts):
        return dict(verdict="REJECTED", reason="combinational loop in the LUT graph")
    return None


def lut_depth(luts, ports):
    """Longest LUT chain ending at a module output."""
    driver = {lut["out"]: lut for lut in luts}
    depths = dict.fromkeys(ports["inputs"], 0)
    for net in lut_order(luts):
        if net in driver:
            depths[net] = 1 + max(depths[name] for name in driver[net]["ins"])
    output_depths = []
    for port in ports["outputs"]:
        if port in ports["aliases"]:
            source = ports["aliases"][port]
            output_depths.append(0 if _CONSTANT.fullmatch(source)
                                 else depths[source.removeprefix("\\")])
        else:
            output_depths.append(depths[port])
    return max(output_depths, default=0)


def combinational_loop(luts):
    try:
        tuple(lut_order(luts))
    except CycleError:
        return True
    return False


def text_of(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def read_aiger_interface(path):
    """Locate the symbol table without parsing the opaque comment payload."""
    raw = Path(path).read_bytes()
    header_end = raw.index(b"\n")
    magic, maximum, inputs, latches, outputs, ands, *properties = raw[:header_end].split()
    maximum, inputs, latches, outputs, ands = map(int, (maximum, inputs, latches, outputs, ands))
    if magic != b"aig" or latches or maximum != inputs + ands or any(map(int, properties)):
        raise ValueError("expected a combinational binary AIGER file")
    end = header_end + 1
    for _ in range(outputs):
        end = raw.index(b"\n", end) + 1
    for _ in range(2 * ands):
        while raw[end] & 0x80:
            end += 1
        end += 1
    symbols = ([], [])
    for line in raw[end:].split(b"\n"):
        if not line or line.startswith(b"c"):
            break
        match = re.fullmatch(rb"([io])(\d+) (.+)", line)
        if match is None:
            raise ValueError("malformed AIGER port symbol")
        direction, index, name = match.groups()
        symbols[direction == b"o"].append((int(index), name.decode("utf-8").lstrip("\\")))
    return raw[:end], (inputs, outputs), symbols


def ordered_symbols(symbols, count):
    ordered = sorted(symbols)
    if [index for index, _ in ordered] != list(range(count)):
        raise ValueError("incomplete or duplicate AIGER port indices")
    names = [name for _, name in ordered]
    if len(set(names)) != count:
        raise ValueError("duplicate AIGER port names")
    return names


def canonical_aiger(path, graph, ports):
    with path.open("wb") as stream:
        stream.write(graph)
        for letter, indices in zip(("i", "o"), ports):
            for position, index in enumerate(indices):
                stream.write(f"{letter}{position} {letter}{index}\n".encode())
        stream.write(b"c\n")


def lut_order(luts):
    return TopologicalSorter({lut["out"]: lut["ins"] for lut in luts}).static_order()


def compile_luts(luts, ports, ordered_ports):
    """Translate the validated LUT truth tables into a combinational AIG."""
    inputs, outputs = ordered_ports
    nets = {name: 2 * (index + 1) for index, name in enumerate(inputs)}
    driver = {lut["out"]: lut for lut in luts}
    gates = []
    edges = {}

    def conjunction(left, right):
        if left == right or right == 1:
            return left
        if left == 1:
            return right
        if not left or not right or left == right ^ 1:
            return 0
        pair = max(left, right), min(left, right)
        if pair not in edges:
            gates.append(pair)
            edges[pair] = 2 * (len(inputs) + len(gates))
        return edges[pair]

    def cofactor(operands, table):
        if not table:
            return 0
        if table == (1 << (1 << len(operands))) - 1:
            return 1
        half_width = 1 << (len(operands) - 1)
        low = table & ((1 << half_width) - 1)
        high = table >> half_width
        if low == high:
            return cofactor(operands[:-1], low)
        sel = operands[-1]
        zero = conjunction(sel ^ 1, cofactor(operands[:-1], low))
        one = conjunction(sel, cofactor(operands[:-1], high))
        return conjunction(zero ^ 1, one ^ 1) ^ 1

    for net in lut_order(luts):
        if net in driver:
            lut = driver[net]
            nets[net] = cofactor([nets[name] for name in lut["ins"]], lut["table"])
    for target, source in ports["aliases"].items():
        nets[target] = int(source[-1]) if _CONSTANT.fullmatch(source) else nets[source.removeprefix("\\")]

    graph = bytearray(f"aig {len(inputs) + len(gates)} {len(inputs)} 0 {len(outputs)} {len(gates)}\n".encode())
    for name in outputs:
        graph.extend(f"{nets[name]}\n".encode())
    for index, (left, right) in enumerate(gates, 1 + len(inputs)):
        for delta in (2 * index - left, left - right):
            while delta >= 128:
                graph.append((delta & 127) | 128)
                delta >>= 7
            graph.append(delta)
    return graph


def trusted_aiger(aig):
    graph, counts, symbols = read_aiger_interface(aig)
    names = [ordered_symbols(direction, count)
             for direction, count in zip(symbols, counts)] if any(symbols) else None
    return graph, counts, names


def equivalence(aig, luts, ports, timeout, interface=None):
    """Prove the LUT network against the original AIG with the pinned ABC."""
    deadline = None if timeout is None else time.monotonic() + timeout
    try:
        graph, counts, names = trusted_aiger(aig) if interface is None else interface
    except (OSError, ValueError, IndexError) as exc:
        return "JUDGE_ERROR", dict(reason=f"cannot read trusted AIG: {exc}")

    named = names is not None
    expected = names if named else [ports["header_inputs"], ports["header_outputs"]]
    mode = "by_name" if named else "by_position"
    if named and any(set(expected_names) != set(ports[direction])
                     for expected_names, direction in zip(expected, ("inputs", "outputs"))):
        return "REJECTED", dict(reason="module ports differ from the AIG", port_mode=mode)
    if tuple(map(len, expected)) != counts:
        return "REJECTED", dict(reason="module port count differs from the AIG", port_mode=mode)

    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        try:
            compiled = compile_luts(luts, ports, expected)
            canonical_aiger(work / "gold.aig", graph, map(range, counts))
            canonical_aiger(work / "candidate.aig", compiled, map(range, counts))
            if deadline is None:
                remaining, limit = None, 0
            else:
                remaining = deadline - time.monotonic()
                if remaining < 1:
                    return "JUDGE_TIMEOUT", dict(reason="equivalence_timeout", seconds=timeout)
                limit = int(remaining)
            proof = subprocess.run(
                ["yosys-abc", "-c", f"cec -T {limit} -C 0 gold.aig candidate.aig"],
                cwd=work, text=True, capture_output=True, timeout=remaining)
        except subprocess.TimeoutExpired:
            return "JUDGE_TIMEOUT", dict(reason="equivalence_timeout", seconds=timeout)
        except (OSError, ValueError, IndexError, KeyError) as exc:
            return "JUDGE_ERROR", dict(reason=f"equivalence setup failed: {exc}")

    log = proof.stdout + proof.stderr
    if not proof.returncode and re.search(r"(?m)^Networks are equivalent\b", log):
        return "ACCEPTED", dict(port_mode=mode, proved=counts[1])
    if not proof.returncode and re.search(r"(?m)^Networks are NOT EQUIVALENT\b", log):
        return "REJECTED", dict(port_mode=mode, reason="not_equivalent", log=log[-2000:])
    return "JUDGE_ERROR", dict(reason="equivalence_undecided", log=log[-2000:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aig", required=True)
    ap.add_argument("--netlist", required=True)
    ap.add_argument("--result", required=True)
    ap.add_argument("--ref", default=None, help="ref_qor.txt, for cross-check")
    ap.add_argument("--timeout", type=int, default=None,
                    help="seconds given to the proof; the proof is not limited when omitted")
    ap.add_argument("--read-marker", help=argparse.SUPPRESS)
    a = ap.parse_args()

    def emit(**kw):
        with open(a.result, "w") as f:
            json.dump(kw, f)
        return 0

    try:
        interface = trusted_aiger(a.aig)
    except (OSError, ValueError, IndexError) as exc:
        return emit(verdict="JUDGE_ERROR", reason=f"cannot read trusted AIG: {exc}")
    if shutil.which("yosys-abc") is None:
        return emit(verdict="JUDGE_ERROR", reason="cannot find required tool yosys-abc")
    ref = None
    if a.ref:
        try:
            reference = Path(a.ref).read_text()
        except (OSError, UnicodeError) as exc:
            return emit(verdict="JUDGE_ERROR", reason=f"cannot read trusted reference: {exc}")
        mm = re.search(r"level:\s*(\d+)\s*area:\s*(\d+)", reference, re.S)
        if mm:
            ref = dict(depth=int(mm.group(1)), area=int(mm.group(2)))

    try:
        with open(a.netlist, encoding="utf-8", errors="replace") as candidate:
            if a.read_marker:
                try:
                    Path(a.read_marker).touch()
                except OSError as exc:
                    return emit(verdict="JUDGE_ERROR", reason=f"cannot record start of netlist read: {exc}")
            netlist = candidate.read()
    except FileNotFoundError:
        return emit(verdict="REJECTED", reason="empty netlist")
    except PermissionError as exc:
        return emit(verdict="REJECTED", reason=f"cannot read {Path(a.netlist).name}: {exc.strerror}")
    except OSError as exc:
        return emit(verdict="JUDGE_ERROR", reason=f"cannot open the netlist: {exc}")
    if not netlist:
        return emit(verdict="REJECTED", reason="empty netlist")
    luts, ports, problems = parse_lut_text(netlist)
    early = _tool_free_verdict(luts, problems)
    if early is not None:
        return emit(**early)

    verdict, eq = equivalence(a.aig, luts, ports, a.timeout, interface)
    if verdict != "ACCEPTED":
        return emit(verdict=verdict, equivalence=eq, reason=eq["reason"])

    return emit(verdict="ACCEPTED",
                area=len(luts),
                depth=lut_depth(luts, ports),
                port_mode=eq["port_mode"],
                equivalence=eq,
                reference=ref)


if __name__ == "__main__":
    sys.exit(main())
