"""Scoring adapter for ICCAD 2025 Problem C (incremental physical optimisation).

The adapter reports native HPWL, total power and absolute TNS after validating
the submitted DEF. The original workbook scoring columns also use normalized
displacement and solver time. Public development cases additionally carry
improvement diagnostics relative to their input placements.

Four things drive the implementation.

1. **Case metrics stay separate.** The same structured measurements are used
   across the public and hidden cases.

2. **Seed measurements are development references.** The spec records the
   six public designs' measured seed values to report their improvements.

3. **Equivalence is compositional.** Trusted Liberty named-pin functions and
   state equations certify cell replacements. Original signal endpoints must
   retain their original drivers and polarity, allowing inserted buffers or
   inverter pairs. I/O and fixed placements are preserved against the placed
   seed; native OpenROAD checks the task-defined placement constraints.

4. **An unreadable submission is the submission's failure.** A DEF the parser
   cannot read is `INVALID` and the message names the component or statement;
   the same defect in the trusted seed stays a `JUDGE_ERROR`. A rejection
   names the pad, pin or DEF statement that differs from the seed.

When OpenROAD starts to read the submission and returns no verdict, the same
measurement on the seed distinguishes a failed submission from a failed judge.
"""
from __future__ import annotations

import json
import math
import os
from functools import lru_cache
import re
import stat
import subprocess
import tempfile

NAME = "iccad2025_pc"
OPENROAD = os.environ.get("OPENROAD", "/opt/eda-benchmark/host-tools/openroad/bazel-bin/openroad")

# Sentinel component name for I/O pads. DEF binds pads to nets through the
# `+ NET <net>` attribute rather than through the NETS section, so they need
# their own key; a real instance can never collide with this string.
_PAD = "\0PAD"

# DEF orientations. `+ PLACED ( x y ) <orient>` is incomplete without one.
_ORIENTATIONS = frozenset({"N", "S", "W", "E", "FN", "FS", "FW", "FE"})

# Where a point (px, py), given in a DEF relative to the placement point (x, y)
# of an instance or a port, lies once the orientation is applied.
_DEF_TRANSFORM = {
    "N": lambda x, y, px, py: (x + px, y + py),
    "S": lambda x, y, px, py: (x - px, y - py),
    "W": lambda x, y, px, py: (x + py, y - px),
    "E": lambda x, y, px, py: (x - py, y + px),
    "FN": lambda x, y, px, py: (x - px, y + py),
    "FS": lambda x, y, px, py: (x + px, y - py),
    "FW": lambda x, y, px, py: (x - py, y - px),
    "FE": lambda x, y, px, py: (x + py, y + px),
}

_PORT_RECT = re.compile(r"\+\s+LAYER\s+(\S+)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)")
_PORT_PLACE = re.compile(r"\+\s+(?:PLACED|FIXED|COVER)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+(N|S|W|E|FN|FS|FW|FE)")


def _edge_and_span(rect, die):
    """A port rectangle as seen from outside the die: the edge of the die it
    lies on and the interval it covers along that edge. A rectangle that meets
    no boundary line is told by its four coordinates."""
    xmin, ymin, xmax, ymax = rect
    x0, y0, x1, y1 = die
    if ymin <= y0 <= ymax:
        return ("bottom", xmin, xmax)
    if ymin <= y1 <= ymax:
        return ("top", xmin, xmax)
    if xmin <= x0 <= xmax:
        return ("left", ymin, ymax)
    if xmin <= x1 <= xmax:
        return ("right", ymin, ymax)
    return ("off the edge", xmin, ymin, xmax, ymax)


def _port_rects(statement):
    """The ports of a pin statement as the rectangles they put on the die: for
    each port `[(layer, (xmin, ymin, xmax, ymax))]`, or None when it has no
    placement. A statement holds one port, or `+ PORT` groups whose placement
    follows their layers."""
    head, *groups = re.split(r"\+\s+PORT\b", statement)
    segments = ([head] if _PORT_RECT.search(head) or _PORT_PLACE.search(head) else []) + groups
    ports = []
    for segment in segments:
        placement = _PORT_PLACE.search(segment)
        if not placement:
            ports.append(None)
            continue
        x, y = int(placement.group(1)), int(placement.group(2))
        turn = _DEF_TRANSFORM[placement.group(3)]
        port = []
        for layer, ax, ay, bx, by in _PORT_RECT.findall(segment):
            points = [turn(x, y, px, py) for px in (int(ax), int(bx)) for py in (int(ay), int(by))]
            port.append((layer, (min(p[0] for p in points), min(p[1] for p in points),
                                 max(p[0] for p in points), max(p[1] for p in points))))
        ports.append(port)
    return ports


def _port_views(statement, die):
    """What a pin statement says of its ports, each as seen from outside the
    die: `[(layer, edge, span along the edge)]` for a placed port, None for
    one without a placement. The orientation and the placement point are gone
    from the result: a port written in another way that puts the same rectangle
    on the same edge is the same port, which is what the organiser's final
    results kept of them."""
    views = []
    for port in _port_rects(statement):
        if port is None:
            views.append(None)
        else:
            views.extend((layer,) + _edge_and_span(rect, die) for layer, rect in port)
    return tuple(sorted(views, key=repr))


def _port_point(statement, die):
    """Where HPWL puts a pad: the middle of the side of the statement's first
    port that lies on the edge of the die; the centre of its rectangle when it
    lies on no edge; its placement point when it states no rectangle; None
    without a placement. The point is the same whatever orientation and
    placement point the DEF states, and whether the rectangle lies outside the
    die or inside it, so two writings of one port count alike. For the ports of
    the contest's seeds it is the placement point they state."""
    ports = _port_rects(statement)
    first = ports[0] if ports else None
    if not first:
        placement = _PORT_PLACE.search(statement)
        return (int(placement.group(1)), int(placement.group(2))) if placement else None
    xmin, ymin = min(r[0] for _, r in first), min(r[1] for _, r in first)
    xmax, ymax = max(r[2] for _, r in first), max(r[3] for _, r in first)
    along_x, along_y = (xmin + xmax) / 2, (ymin + ymax) / 2
    x0, y0, x1, y1 = die
    if ymin <= y0 <= ymax:
        return (along_x, y0)
    if ymin <= y1 <= ymax:
        return (along_x, y1)
    if xmin <= x0 <= xmax:
        return (x0, along_y)
    if xmin <= x1 <= xmax:
        return (x1, along_y)
    return (along_x, along_y)


def _port_text(views):
    """A pin's ports as `_port_views` gives them, for the message of a rejection."""
    if views is None:
        return "absent"
    parts = []
    for view in views:
        if view is None:
            parts.append("unplaced")
        elif view[1] == "off the edge":
            parts.append(f"{view[0]} off the edge of the die, {view[2:]}")
        else:
            span = f"y {view[2]} to {view[3]}" if view[1] in ("left", "right") else f"x {view[2]} to {view[3]}"
            parts.append(f"{view[0]} on the {view[1]} edge, {span}")
    return "; ".join(parts) or "no port"

# Weights are fixed at 1/1/1: the example Docker script hardcodes
# `./run.sh "${d}" 1.0 1.0 1.0`, the des3 all-team table records alpha/beta/gamma
# as 1,1,1 on every row, and the statement never publishes any other value.
WEIGHTS = {"tns": 1.0, "power": 1.0, "wl": 1.0}


# --------------------------------------------------------------------------
# DEF parsing. Deliberately small: only the two sections the equivalence check
# needs, and only the fields it compares.
# --------------------------------------------------------------------------

def _strip_bus_escapes(name: str) -> str:
    """DEF escapes brackets in instance names as `\\[` / `\\]`."""
    return name.replace("\\[", "[").replace("\\]", "]")


# DEF records end at unescaped semicolons. Quoted strings and escaped
# characters can contain delimiters. Section endings have no semicolon.
_DEF_DELIMITER = re.compile(
    r'\\.|"(?:[^"\\]|\\.)*"|(?P<comment>#[^\n]*)(?=\n|$)|(?P<semi>;)|'
    r'(?P<end>(?<!\S)END[ \t]+[A-Z][A-Z_0-9]*(?=\s|$))',
    re.IGNORECASE,
)


def _logical_lines(text: str):
    """Read DEF statements independently of physical lines and comments."""
    parts = []
    start = 0
    for delimiter in _DEF_DELIMITER.finditer(text):
        if delimiter.lastgroup is None:
            continue
        between = text[start:delimiter.start()]
        # Recognize an END at the start of a record or a new line. A new
        # line also lets us diagnose a record cut off before its semicolon.
        if delimiter.lastgroup == "end" and between.rsplit("\n", 1)[-1].strip():
            continue
        parts.append(between)
        start = delimiter.end()
        if delimiter.lastgroup == "comment":
            continue
        statement = "".join(parts).strip()
        parts.clear()
        if delimiter.lastgroup == "semi":
            yield statement + " ;"
        else:
            if statement:
                yield statement
            yield " ".join(delimiter[0].upper().split())
    tail = ("".join(parts) + text[start:]).strip()
    if tail:
        yield tail


def parse_def(path: str) -> dict:
    """Return components, pin bindings and coordinates for one DEF.

    `pins` carries the I/O pad positions. They matter for HPWL: hpwl.pl counts
    a net's bounding box over the pads as well as the cells, and omitting them
    understated `des` by 14.6% (5,401,080 vs 6,325,010) the first time this
    parser was written.
    """
    with open(path, encoding="utf-8", errors="replace") as stream:
        text = stream.read()
    comps: dict[str, str] = {}
    nets: dict[tuple[str, str], str] = {}
    coords: dict[str, tuple[int, int]] = {}
    pads: dict[str, tuple[int, int]] = {}
    pad_dirs = {}
    pad_use = {}
    fixed = {}
    orientations = {}
    pad_placements = {}
    port_views = {}
    port_points = {}
    statements = []
    for line in _logical_lines(text):
        if line == "END DESIGN":
            break
        statements.append(line)
    floorplan = tuple(sorted(
        re.sub(r"\s*([();])\s*", r"\1", " ".join(line.split()))
        for line in statements if re.match(r"^(DIEAREA|ROW|UNITS)\b", line)
    ))
    area = next((re.fullmatch(r"DIEAREA\((-?\d+) (-?\d+)\)\((-?\d+) (-?\d+)\);", line)
                 for line in floorplan if line.startswith("DIEAREA")), None)
    die = tuple(map(int, area.groups())) if area else None

    section = None
    pad_names = set()
    net_names = set()
    for line in statements:
        head = line.split(None, 1)[0]
        if head in ("COMPONENTS", "PINS", "NETS"):
            section = head
            continue
        if line in ("END COMPONENTS", "END NETS", "END PINS"):
            section = None
            continue

        if head != "-":
            continue
        if not line.endswith(";"):
            # Every DEF statement ends with `;`. One that does not was cut
            # short, and a section keyword or the end of the file flushed it.
            raise ValueError(f"DEF statement without a terminating ';': {line[:80]}")

        if section == "COMPONENTS":
            # - <inst> <cell> + SOURCE ... + PLACED ( x y ) N ;
            parts = line[2:].split()
            if len(parts) >= 2:
                name = _strip_bus_escapes(parts[0])
                if name in comps:
                    raise ValueError(f"duplicate component: {name}")
                comps[name] = parts[1]
                status = re.findall(r"\+\s+(PLACED|FIXED|UNPLACED|COVER)\b", line)
                if len(status) > 1:
                    raise ValueError(f"component {name}: more than one placement status")
                m = re.search(r"\+\s+(?:PLACED|FIXED)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)", line)
                if m:
                    # Reading past the orientation of a cut-off placement used to
                    # raise IndexError, which the sealed judge records as a
                    # judge error; an omitted one was read as the orientation `;`.
                    following = line[m.end():].split()
                    if not following or following[0].rstrip(";") not in _ORIENTATIONS:
                        raise ValueError(
                            f"component {name}: placement without a valid orientation")
                    coords[name] = (int(m.group(1)), int(m.group(2)))
                    orientations[name] = following[0].rstrip(";")
                    if status == ["FIXED"]:
                        fixed[name] = (parts[1], coords[name])

        elif section == "PINS":
            # - <pin> + NET <net> + DIRECTION ... + LAYER ... + PLACED ( x y ) O ;
            parts = line[2:].split()
            if not parts:
                continue
            name = _strip_bus_escapes(parts[0])
            if name in pad_names:
                raise ValueError(f"duplicate I/O pin: {name}")
            pad_names.add(name)
            m = re.search(r"\+\s+(?:PLACED|FIXED)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)", line)
            if m:
                pads[name] = (int(m.group(1)), int(m.group(2)))
            pad_placements[name] = tuple(re.findall(r"\+\s+(?:PLACED|FIXED)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+(\w+)", line))
            if die:
                # The pad as seen from outside the die: what the I/O rule compares (compare_netlist).
                port_views[name] = _port_views(line, die)
            # Where HPWL puts the pad: the port as geometry, not as written.
            port_points[name] = _port_point(line, die) if die else (pads.get(name))
            use = re.search(r"\+\s+USE\s+(\w+)", line)
            if use:
                pad_use[name] = use.group(1)
            direction = re.search(r"\+\s+DIRECTION\s+(\w+)", line)
            if direction:
                pad_dirs[name] = direction.group(1)
            nm = re.search(r"\+\s+NET\s+(\S+)", line)
            if nm:
                nets[(_PAD, name)] = _strip_bus_escapes(nm.group(1))

        elif section == "NETS":
            # - <net> ( PIN p ) ( inst pin ) ... ;
            m = re.match(r"-\s+(\S+)\s+(.*)", line, re.DOTALL)
            if not m:
                continue
            net = _strip_bus_escapes(m.group(1))
            if net in net_names:
                raise ValueError(f"duplicate signal net: {net}")
            net_names.add(net)
            # The connection list comes before the NETS attributes and routes.
            # A DEF route can contain coordinate pairs that are not endpoints.
            connections = re.split(r"\s+\+\s+(?!SYNTHESIZED\b)", m.group(2), maxsplit=1)[0]
            for inst, pin in re.findall(r"\(\s*(\S+)\s+(\S+?)(?:\s+\+\s+SYNTHESIZED)?\s*\)", connections):
                inst, pin = _strip_bus_escapes(inst), _strip_bus_escapes(pin)
                if inst == "PIN":
                    if nets.get((_PAD, pin)) != net:
                        raise ValueError(f"I/O pin {pin}: inconsistent binding in PINS and NETS ({net})")
                    continue
                endpoint = (inst, pin)
                if endpoint in nets:
                    raise ValueError(f"multiple bindings for {inst}/{pin}: {nets[endpoint]} and {net}")
                nets[endpoint] = net

    return {"floorplan": floorplan, "orientations": orientations, "pad_placements": pad_placements,
            "port_views": port_views, "port_points": port_points, "comps": comps, "nets": nets,
            "coords": coords, "pads": pads, "pad_dirs": pad_dirs, "pad_use": pad_use, "fixed": fixed}



def _group_blocks(text, kind):
    """Read balanced Liberty groups; quoted braces are not delimiters."""
    pattern = re.compile(r'(?m)^\s*' + re.escape(kind) + r'\s*\(([^)]*)\)\s*\{')
    pos = 0
    while match := pattern.search(text, pos):
        depth, quoted, escaped, end = 1, False, False, match.end()
        while depth and end < len(text):
            ch = text[end]
            if quoted:
                if escaped:
                    escaped = False
                elif ch == '\\':
                    escaped = True
                elif ch == '"':
                    quoted = False
            elif ch == '"':
                quoted = True
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
            end += 1
        if depth:
            raise RuntimeError('Unbalanced trusted Liberty group: ' + kind)
        yield match.group(1).strip().strip('"'), text[match.end():end-1]
        pos = end


def load_cell_models(lib_dir):
    """Use actual Liberty pin functions, never cell-name heuristics.

    Exact Boolean expressions and state equations are a conservative semantic
    certificate: identical named-pin equations imply equivalent cells. Different
    spellings of an equivalent function are intentionally not guessed equivalent.
    """
    import glob
    paths = sorted(glob.glob(os.path.join(lib_dir, '*.lib')))
    if not paths:
        raise RuntimeError('No trusted Liberty files in ' + lib_dir)
    identities = tuple((path, os.stat(path).st_mtime_ns, os.stat(path).st_size) for path in paths)
    return _load_cell_models_cached(identities)


@lru_cache(maxsize=4)
def _load_cell_models_cached(identities):
    models = {}
    for path, _mtime, _size in identities:
        with open(path, encoding='utf-8') as stream:
            text = re.sub(r'/\*.*?\*/', '', stream.read(), flags=re.S)
        # SRAM Liberty describes vector signal roles with bus()/bus_type,
        # not individual pin() groups. Expand trusted array bounds so that
        # addr_in[4] is checked as an input rather than treated as unknown.
        array_types = {}
        for type_name, type_body in _group_blocks(text, 'type'):
            start = re.search(r'\bbit_from\s*:\s*(-?\d+)\s*;', type_body)
            stop = re.search(r'\bbit_to\s*:\s*(-?\d+)\s*;', type_body)
            width = re.search(r'\bbit_width\s*:\s*(\d+)\s*;', type_body)
            if start and stop and width:
                first, last = int(start.group(1)), int(stop.group(1))
                if abs(first-last)+1 != int(width.group(1)):
                    raise RuntimeError('Inconsistent trusted Liberty bus bounds: ' + type_name)
                step = 1 if first <= last else -1
                array_types[type_name] = tuple(range(first, last+step, step))
        for name, body in _group_blocks(text, 'cell'):
            pins, functions = {}, {}
            for bus, bus_body in _group_blocks(body, 'bus'):
                array = re.search(r'\bbus_type\s*:\s*(\w+)\s*;', bus_body)
                direction = re.search(r'\bdirection\s*:\s*(\w+)\s*;', bus_body)
                if not array or array.group(1) not in array_types or not direction:
                    raise RuntimeError('Unsupported trusted Liberty bus: ' + name + '/' + bus)
                for bit in array_types[array.group(1)]:
                    pins[f'{bus}[{bit}]'] = direction.group(1).lower()

            for pin, pin_body in _group_blocks(body, 'pin'):
                direction = re.search(r'\bdirection\s*:\s*(\w+)\s*;', pin_body)
                if not direction:
                    raise RuntimeError('Liberty pin without direction: ' + name + '/' + pin)
                pins[pin] = direction.group(1).lower()
                function = re.search(r'\bfunction\s*:\s*"([^"]*)"\s*;', pin_body)
                if function:
                    functions[pin] = re.sub(r'\s+', '', function.group(1))
            state = tuple((kind, args, re.sub(r'\s+', '', block))
                          for kind in ['ff', 'latch', 'statetable', 'memory']
                          for args, block in _group_blocks(body, kind))
            inputs = sorted(p for p, d in pins.items() if d == 'input')
            outputs = sorted(p for p, d in pins.items() if d == 'output')
            signature = (tuple(sorted(pins.items())), tuple(sorted(functions.items())), state)
            transparent = None
            if not state and len(inputs) == len(outputs) == 1 and set(pins) == set(inputs+outputs):
                function = functions.get(outputs[0], '')
                while function.startswith('(') and function.endswith(')'):
                    function = function[1:-1]
                if function in (inputs[0], '!' + inputs[0], '~' + inputs[0], inputs[0] + "'"):
                    transparent = (inputs[0], outputs[0], int(function != inputs[0]))
            model = dict(pins=pins, signature=signature, transparent=transparent,
                         opaque=any(p not in functions for p in outputs))
            if name in models and models[name] != model:
                raise RuntimeError('Conflicting trusted Liberty functions for ' + name)
            models[name] = model
    return models


# --------------------------------------------------------------------------
# Rejection messages. Each names what differs from the seed, so the model is
# told where to look; none of them changes a verdict.
# --------------------------------------------------------------------------

def _pin_changes(verb: str, endpoints) -> str:
    """``lost u_ff/CLK, u_ff/D; `` for the endpoints a submission dropped or added."""
    items = sorted(endpoints)
    if not items:
        return ''
    shown = ', '.join('PIN ' + pin if inst == _PAD else f'{inst}/{pin}' for inst, pin in items[:3])
    return f"{verb} {shown}{'' if len(items) <= 3 else f' ({len(items)} in total)'}; "


def changed_items(before: dict, after: dict, limit: int = 3) -> str:
    """``key before -> after`` for the entries that differ (pads: ``(x, y, orient)``)."""
    def show(value):
        if isinstance(value, tuple) and len(value) == 1:
            value = value[0]
        return str(value).replace("'", "")

    changed = [f"{key} {show(before.get(key))} -> {show(after.get(key))}"
               for key in sorted(set(before) | set(after)) if before.get(key) != after.get(key)]
    if len(changed) > limit:
        changed = changed[:limit] + [f"({len(changed)} in total)"]
    return '; '.join(changed)


def first_statement_change(before: tuple, after: tuple) -> str:
    """The first DIEAREA/ROW/UNITS statement one DEF has and the other does not."""
    removed = [item for item in before if item not in after]
    added = [item for item in after if item not in before]
    if not removed:
        return f'"{added[0]}" added' if added else 'statements reordered'
    return (f'"{removed[0]}" removed or altered'
            + (f', "{added[0]}" added in its place' if added else ''))


def _compare_connectivity(ref, sub, models):
    """Compositional equivalence, allowing only transparent inserted paths.

    Original state/function equations remain identical. Each original input and
    output endpoint must receive the identical original driver and polarity,
    possibly through newly inserted buffers or pairs of inverters.
    """
    for name, cell in ref['comps'].items():
        other = sub['comps'][name]
        if cell != other:
            a, b = models.get(cell), models.get(other)
            if not a or not b or a['opaque'] or b['opaque'] or a['signature'] != b['signature']:
                return False, f'non-equivalent cell substitution: {name} {cell} -> {other}'
    old_endpoints = set(ref['nets'])
    submitted_original = {endpoint for endpoint in sub['nets']
                          if endpoint[0] in ref['comps'] or endpoint[0] == _PAD}
    if old_endpoints != submitted_original:
        return False, ('original pin connection membership changed: '
                       + _pin_changes('lost', old_endpoints - submitted_original)
                       + _pin_changes('added', submitted_original - old_endpoints))
    added = set(sub['comps']) - set(ref['comps'])
    for name in added:
        model = models.get(sub['comps'][name])
        if not model or model['transparent'] is None:
            return False, 'new instance is not a Liberty-proven buffer/inverter: ' + name
        inp, out, _parity = model['transparent']
        if (name, inp) not in sub['nets'] or (name, out) not in sub['nets']:
            return False, 'floating inserted cell pin: ' + name

    def drivers(parsed):
        by_net = {}
        for endpoint, net in parsed['nets'].items():
            inst, pin = endpoint
            if inst == _PAD:
                use = parsed.get('pad_use', {}).get(pin)
                direction = parsed.get('pad_dirs', {}).get(pin)
                if use in ('POWER', 'GROUND'):
                    endpoint = ('\0CONST', '1' if use == 'POWER' else '0')
                    output = True
                else:
                    output = direction == 'INPUT'
                    if direction not in ('INPUT', 'OUTPUT'):
                        raise ValueError('unsupported or missing I/O direction: ' + pin)
            else:
                model = models.get(parsed['comps'].get(inst))
                if not model or pin not in model['pins']:
                    raise ValueError('unknown library cell/pin: ' + inst + '/' + pin)
                direction = model['pins'][pin]
                if direction not in ('input', 'output'):
                    raise ValueError('unsupported bidirectional signal pin: ' + inst + '/' + pin)
                output = direction == 'output'
            if output:
                if net in by_net and by_net[net] != endpoint:
                    raise ValueError('multiple drivers on signal net: ' + net)
                by_net[net] = endpoint
        return by_net
    try:
        old_drivers, new_drivers = drivers(ref), drivers(sub)
        def source(net):
            parity, visited = 0, set()
            while True:
                if net in visited:
                    raise ValueError('cycle in inserted buffer/inverter path at net ' + net)
                visited.add(net)
                endpoint = new_drivers.get(net)
                if endpoint is None:
                    raise ValueError('undriven signal net: ' + net)
                inst, pin = endpoint
                if inst not in added:
                    if inst == '\0CONST':
                        return ('\0CONST', str(int(pin) ^ parity)), 0
                    return endpoint, parity
                inp, out, invert = models[sub['comps'][inst]]['transparent']
                if pin != out or (inst, inp) not in sub['nets']:
                    raise ValueError('floating or wrong-direction inserted cell: ' + inst)
                parity ^= invert
                net = sub['nets'][(inst, inp)]
        for endpoint, net in ref['nets'].items():
            if endpoint[0] == _PAD and ref.get('pad_use', {}).get(endpoint[1]) in ('POWER', 'GROUND'):
                continue
            if old_drivers.get(net) == endpoint:
                continue
            if net not in old_drivers:
                raise ValueError('reference signal net has no driver: ' + net)
            got = sub['nets'].get(endpoint)
            if got is None or source(got) != (old_drivers[net], 0):
                return False, 'connectivity/polarity changed at ' + '/'.join(endpoint)
        for inst in added:
            inp = models[sub['comps'][inst]]['transparent'][0]
            if (inst, inp) not in sub['nets']:
                return False, 'floating inserted input: ' + inst
            source(sub['nets'][(inst, inp)])
    except ValueError as exc:
        return False, str(exc)
    return True, f'Liberty-equivalent original cells and {len(added)} transparent insertions'


def compare_netlist(ref: dict, sub: dict, models=None) -> tuple[bool, str]:
    """Compare a submission against the reference netlist.

    Allowed differences: a cell may change to another ASAP7 cell (sizing), new
    instances may be added (buffering), and instances may move. Forbidden: an
    original instance disappearing, an instance's pin being bound to a
    different net, or a pin losing its connection.
    """
    # **An empty parse is a failure, not an equivalence.** A parser that
    # silently returns no components makes `set() - set()` empty and every
    # comparison pass -- the two-netlist check would agree that nothing is
    # anything. Observed once during development: a DEF section-marker bug
    # yielded `comps=0, nets=0` and `compare_netlist` returned True.
    if not ref["comps"] or not ref["nets"]:
        return False, f"reference netlist parsed empty ({len(ref['comps'])} comps, {len(ref['nets'])} pins)"
    if not sub["comps"]:
        return False, "submitted DEF parsed with zero components"

    ref_c, sub_c = ref["comps"], sub["comps"]
    missing = sorted(set(ref_c) - set(sub_c))
    if missing:
        return False, f"{len(missing)} original instance(s) missing, e.g. {missing[:3]}"

    for name in sub_c:
        if name not in sub["coords"]:
            return False, f"component {name}: missing PLACED or FIXED coordinates"

    if ref.get('floorplan', ()) != sub.get('floorplan', ()):
        return False, ('die area, rows or coordinate units changed: '
                       + first_statement_change(ref.get('floorplan', ()), sub.get('floorplan', ())))
    if ref.get('port_views') or sub.get('port_views'):
        if set(ref.get('port_views', {})) != set(sub.get('port_views', {})):
            return False, ('I/O pad membership changed: '
                           + changed_items(ref.get('port_views', {}), sub.get('port_views', {})))
        for name, before in ref.get('port_views', {}).items():
            after = sub.get('port_views', {}).get(name)
            if before != after:
                return False, f'I/O port changed: {name} {_port_text(before)} -> {_port_text(after)}'
    else:
        # No DIEAREA was read: nothing to see the ports against, so the
        # statements are compared as they were written.
        for before, after, what in ((ref.get('pad_placements', {}), sub.get('pad_placements', {}),
                                     'I/O pad placement or orientation changed'),
                                    (ref.get('pads', {}), sub.get('pads', {}),
                                     'I/O pad locations or membership changed')):
            if before != after:
                return False, what + ': ' + changed_items(before, after)
    for name, (master, position) in ref.get('fixed', {}).items():
        if (name not in sub['fixed'] or sub['comps'].get(name) != master or sub['coords'].get(name) != position
                or ref.get('orientations', {}).get(name) != sub.get('orientations', {}).get(name)):
            return False, 'fixed instance changed or moved: ' + name
    if models is None:
        # Legacy direct callers may compare an identity, but no unproved cell
        # replacement or insertion is allowed without trusted library semantics.
        if ref_c != sub_c:
            return False, 'cell changes require trusted Liberty models'
        if ref['nets'] != sub['nets']:
            return False, 'connectivity changed'
        return True, 'identical cell functions and signal connectivity'
    return _compare_connectivity(ref, sub, models)


# --------------------------------------------------------------------------
# Metric extraction (the contest's own script) and HPWL.
# --------------------------------------------------------------------------

PLACEMENT_REQUIRED = frozenset({'Placement_failures', 'In_rows_failures', 'Overlap_failures',
                               'Padding_failures', 'Site_alignment_failures',
                               'One_site_gap_failures', 'Region_placement_failures',
                               'Cell_edge_spacing_failures', 'Fixed_supply_via_failures'})
PLACEMENT_DIAGNOSTIC = frozenset({'Blocked_layers_failures'})


def placement_verdict(report, check_failed=False):
    """Interpret the pinned OpenROAD DPL machine-readable categories.

    `check_placement` of the pinned build names the cells that were not placed "Placement failures", with
    a space (its `saveFailures`), and never fills "Placement_failures". Both reject.
    """
    categories = report.get('DPL', {}).get('category', {})
    if isinstance(categories, dict) and "Placement failures" in categories:
        categories = dict(categories)
        unplaced = categories.pop("Placement failures")
        if "Placement_failures" in categories:
            raise RuntimeError("Duplicate OpenROAD placement category")
        categories["Placement_failures"] = unplaced
    if not isinstance(categories, dict):
        raise RuntimeError('Malformed OpenROAD placement categories')
    if check_failed and not categories:
        raise RuntimeError('Placement checker failed without machine-readable violations')
    unknown = set(categories) - PLACEMENT_REQUIRED - PLACEMENT_DIAGNOSTIC
    if unknown:
        raise RuntimeError('Unknown OpenROAD placement categories: ' + str(sorted(unknown)))
    counts = {}
    for name, data in categories.items():
        violations = data.get('violations') if isinstance(data, dict) else None
        if not isinstance(violations, list):
            raise RuntimeError('Malformed OpenROAD placement category: ' + name)
        counts[name] = len(violations)
    if check_failed and not any(counts.values()):
        raise RuntimeError('Placement checker failed with an empty violation report')
    return not any(counts.get(name, 0) for name in PLACEMENT_REQUIRED), counts


_READ_DEF_MARKER = "__PC_READ_DEF__"
_REAL = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
# A command of the design's SDC that the evaluation does not apply (the organiser's Q&A 67).
CLOCK_LATENCY = re.compile(r"\s*set_clock_latency\b")


def _finite_field(values):
    if len(values) != 1:
        return None
    value = float(values[0])
    return value if math.isfinite(value) else None


def _run_eval_tcl(input_dir: str, design: str, def_path: str, sdc_path: str, *, timeout=None) -> dict:
    src = os.path.join(input_dir, "..", "openRoad_eval_script", "eval_def.tcl")
    src = os.path.normpath(src)
    if not os.path.exists(src):
        raise RuntimeError(f"missing contest script: {src}")
    with open(src, encoding="utf-8") as script:
        text = script.read()
    if not os.path.isfile(sdc_path):
        raise RuntimeError(f"missing trusted constraints: {sdc_path}")
    want = "../aes_cipher_top/aes_cipher_top"
    if text.count(want) != 2:
        raise RuntimeError("eval_def.tcl no longer matches the expected pattern")

    with open(sdc_path, encoding="utf-8", errors="replace") as stream:
        lines = stream.read().splitlines(keepends=True)
    kept = [line for line in lines if not CLOCK_LATENCY.match(line)]

    # Trusted technology/library loading occurs before submitted DEF parsing;
    # distinguish a malformed submitted file from missing judge dependencies.
    patched = text.replace("read_def ../aes_cipher_top/aes_cipher_top.def",
        f'puts "{_READ_DEF_MARKER}"\nflush stdout\n'
        'if {[catch {read_def {' + def_path + '}} submitted_def_error]} {\n'
        '    puts "__PC_DEF_INVALID__"\n    exit 0\n}\n', 1)
    # The contest explicitly requires sites, non-overlap and unmoved IOs.
    # Newer OpenROAD also checks PDN blocked layers, which rejects 127 cells
    # of the published des seed. Keep that diagnostic without silently adding
    # a constraint absent from C_20250903.pdf sections III/IV.
    with tempfile.TemporaryDirectory(prefix="iccad25pc_") as tmp:
        read = sdc_path
        if len(kept) != len(lines):
            read = os.path.join(tmp, "constraints.sdc")
            with open(read, "w", encoding="utf-8") as stream:
                stream.writelines(kept)
        patched = patched.replace("../aes_cipher_top/aes_cipher_top.sdc", "{" + read + "}")
        report = os.path.join(tmp, "placement.json")
        placement_check = ("set pc_placement_error [catch {check_placement "
                           "-report_file_name {" + report + "}}]\n"
                           'puts "__PC_PLACEMENT_CHECK__ $pc_placement_error"\n')
        patched = patched.replace('read_sdc ', placement_check + '\nread_sdc ', 1)
        sp = os.path.join(tmp, "eval.tcl")
        with open(sp, "w", encoding="utf-8") as script:
            script.write(patched)
        proc = subprocess.run(
            [OPENROAD, "-exit", sp],
            cwd=os.path.dirname(src), capture_output=True, text=True, errors="replace", timeout=timeout,
        )
        log = proc.stdout + "\n" + proc.stderr
        placement_legal, placement_diagnostics, report_error = None, {}, None
        marker = re.search(r"(?m)^__PC_PLACEMENT_CHECK__ ([01])$", log)
        if os.path.isfile(report) and marker:
            try:
                with open(report, encoding="utf-8") as stream:
                    placement_legal, placement_diagnostics = placement_verdict(json.load(stream), marker[1] == "1")
            except (OSError, ValueError, AttributeError, RuntimeError) as exc:
                report_error = str(exc)
        elif not os.path.isfile(report) and marker and marker[1] == "0":
            placement_legal, placement_diagnostics = True, {}

    power = _finite_field(re.findall(rf"(?m)^Total[ \t]+(?:{_REAL}[ \t]+){{3}}({_REAL})(?=[ \t\r\n]|$)", log))
    return {
        "exit": proc.returncode,
        "submission_read": _READ_DEF_MARKER in log.splitlines(),
        "submitted_def_valid": "__PC_DEF_INVALID__" not in log.splitlines(),
        "placement_legal": placement_legal,
        "placement_diagnostics": placement_diagnostics,
        "report_error": report_error,
        "tns": _finite_field(re.findall(rf"(?m)^tns max[ \t]+({_REAL})[ \t]*$", log)),
        "power": power if power is not None and power >= 0 else None,
        "log_tail": log[-500:],
    }



def _hpwl_from_def(path: str) -> int | None:
    """HPWL of a DEF: per-net bounding box over cells and I/O pads."""
    parsed = parse_def(path)
    return _hpwl(parsed, parsed["port_points"])


def _hpwl(parsed, port_points):
    coords = dict(parsed["coords"])
    # A pad is taken where its port meets the edge of the die (`_port_point`),
    # not at the placement point the DEF happens to state: since the I/O rule
    # compares ports as seen from outside the die, one port may be written in
    # several ways, and the writings of one design are to count the same.
    for pad, xy in port_points.items():
        coords[(_PAD, pad)] = xy
    if not parsed["coords"]:
        return None

    by_net: dict[str, list[tuple[float, float]]] = {}
    for (inst, pin), net in parsed["nets"].items():
        key = (inst, pin) if inst == _PAD else inst
        xy = coords.get(key)
        if xy is not None:
            by_net.setdefault(net, []).append(xy)
    total = 0.0
    for pts in by_net.values():
        if len(pts) < 2:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        total += (max(xs) - min(xs)) + (max(ys) - min(ys))
    return round(total)


def sanity_check(case: dict) -> str | None:
    """Compare the seed's DEF HPWL to its recorded development reference."""
    d = case["input"]
    name = case["design_name"]
    got = _hpwl_from_def(os.path.join(d, f"{name}.def"))
    want = case["seed"]["hpwl"]
    if got is None:
        return f"{name}: seed DEF has no PLACED instances"
    if abs(got - want) / want > 1e-3:
        return f"{name}: seed hpwl {got} != spec {want}; re-run tools/pc_seed_baseline.py"
    return None


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def parse_submission(path: str) -> tuple[dict | None, str | None]:
    """Parse the DEF a submission wrote: `(parsed, None)` or `(None, reason)`.

    The caller has just read the trusted seed with the same parser, so an
    exception on this file comes from its content and is the submission's
    failure. It used to escape `score()` as `IndexError` for a DEF cut off
    right after a placement's coordinates, and the sealed judge records that
    as `JUDGE_ERROR`.
    """
    try:
        return parse_def(path), None
    except PermissionError as exc:
        return None, f"submitted DEF could not be read: {exc}"
    except OSError:
        raise
    except Exception as exc:                      # noqa: BLE001
        return None, f"submitted DEF could not be parsed: {exc}"


def _try_eval(directory, design, output, constraints, timeout):
    """Return the tool result, any infrastructure failure, and whether it read the DEF."""
    status = "JUDGE_ERROR"
    started = False
    result = None
    try:
        result = _run_eval_tcl(directory, design, output, constraints, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        status = "JUDGE_TIMEOUT"
        output_so_far = exc.stdout or b""
        if isinstance(output_so_far, bytes):
            output_so_far = output_so_far.decode(errors="replace")
        started = _READ_DEF_MARKER in output_so_far.splitlines()
        why = f"OpenROAD exceeded {exc.timeout:g} seconds"
    except (OSError, RuntimeError) as exc:
        why = str(exc)
    else:
        started = result.get("submission_read", False)
        if not result["submitted_def_valid"] or result["placement_legal"] is False:
            return result, None, started
        if result["placement_legal"] is not True:
            why = result.get("report_error") or f"OpenROAD did not produce a placement verdict (exit={result['exit']})"
        elif result["exit"] != 0 or result["tns"] is None or result["power"] is None:
            why = f"OpenROAD did not produce both metrics (exit={result['exit']})"
        else:
            return result, None, started
        if result["log_tail"]:
            why += ": " + result["log_tail"][-200:]
    return result, dict(status=status, objective=None, legal=None, detail=why), started


def _usable_seed_control(result):
    return (result["submitted_def_valid"] and result["exit"] == 0
            and result["tns"] is not None and result["power"] is not None)


def _control(case_input, design, timeout):
    """The same measurement on the design's own seed DEF: `(answered, what)`."""
    seed = os.path.join(case_input, f"{design}.def")
    result, failure, _ = _try_eval(case_input, design, seed, os.path.join(case_input, f"{design}.sdc"), timeout)
    if failure or not _usable_seed_control(result):
        return False, failure["detail"] if failure else "the seed gave no usable metrics"
    return True, f"tns max {result['tns']:g}, total power {result['power']:g} W"


def score(case: dict, submission: dict | str, spec: dict) -> dict:
    # Sealed judge passes an output directory; legacy gates pass a workdir dict.
    workdir = submission["workdir"] if isinstance(submission, dict) else os.fspath(submission)
    name = case["design_name"]
    d = case["input"]
    out_def = os.path.join(workdir, "sol.def")
    seed_def = os.path.join(d, f"{name}.def")
    try:
        output_stat = os.lstat(out_def)
    except FileNotFoundError:
        return dict(status="NO_OUTPUT", objective=None, legal=False,
                    detail="declared entry output not produced: sol.def")
    except PermissionError:
        return dict(status="INVALID", objective=None, legal=False,
                    detail="cannot read sol.def")
    if not stat.S_ISREG(output_stat.st_mode):
        return dict(status="INVALID", objective=None, legal=False,
                    detail="sol.def is not a regular file")

    try:
        models = load_cell_models(os.path.join(d, '..', 'ASAP7', 'LIB'))
        # Compare against the placed seed to retain I/O/fixed positions.
        ref = parse_def(seed_def)
    except Exception as exc:
        return dict(status="JUDGE_ERROR", objective=None, legal=None,
                    detail=f"trusted reference/library unavailable: {exc}")
    trusted_ok, trusted_why = compare_netlist(ref, ref, models)
    if not trusted_ok:
        return dict(status="JUDGE_ERROR", objective=None, legal=None,
                    detail="trusted seed connectivity cannot be validated: " + trusted_why)
    if output_stat.st_size == 0:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False, detail="submitted DEF is empty")
    try:
        sub, unreadable = parse_submission(out_def)
    except OSError as exc:
        return dict(status="JUDGE_ERROR", objective=None, legal=None,
                    detail=f"cannot read the submitted {os.path.basename(out_def)}: {exc}")
    if unreadable:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False, detail=unreadable)
    ok, why = compare_netlist(ref, sub, models)
    if not ok:
        return dict(status="INVALID", objective=None, legal=False,
                    detail=f"equivalence failed: {why}")

    sdc = os.path.join(d, f"{name}.sdc")
    timeout = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    m, failure, started = _try_eval(d, name, out_def, sdc, timeout)
    if failure:
        if not started:
            return failure
        answered, control = _control(d, name, timeout)
        if not answered:
            return dict(failure, detail=f"{failure['detail']} (seed control: {control})")
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail={"kind": "evaluation_failed", "submission": failure["detail"], "control": control})
    if not m["submitted_def_valid"]:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False, detail="OpenROAD could not parse submitted DEF")
    if not m["placement_legal"]:
        counts = m["placement_diagnostics"]
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail={"kind": "placement_rejected",
                            "required_violations": {name: count for name, count in counts.items()
                                                    if name in PLACEMENT_REQUIRED and count},
                            "diagnostics": {name: count for name, count in counts.items()
                                            if name in PLACEMENT_DIAGNOSTIC and count}})

    # Port geometry is already checked against the seed. Its first port group
    # supplies the point for both designs, regardless of submitted group order.
    hpwl = _hpwl(sub, ref["port_points"])
    metrics = dict(hpwl=hpwl, power=m["power"], tns_abs=abs(m["tns"]))
    detail = dict(official_metrics=metrics, placement_diagnostics=m.get("placement_diagnostics", {}),
                  equivalence=why)
    seed = case.get("seed")
    if seed is not None:
        detail["relative_improvements"] = {
            name: (seed[name] - value) / seed[name] for name, value in metrics.items()
        }
    return dict(status="VALID", objective=None, legal=True, spec_constraint_valid=True, detail=detail)
