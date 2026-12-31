"""Scoring adapter for CPIPC 2024 task 3."""
import io, os, re, shutil, stat, subprocess, tempfile

EVAL = ("/opt/eda-benchmark/evidence/cpipc/2024_ftp/"
        "赛题03：考虑逻辑复制的超图分割算法设计/evaluator/evaluator")
# The control's budget. Measured on the real binary:
# 2 s on the largest of the ten cases.
CONTROL_S = 120

# The binary's `sscanf` formats (`FPGA%d:`, `g%d`, `g%d*`) restricted to the
# shapes the statement shows: `FPGA12:`, `g345` and `g345*`. A CRLF ending
# leaves one carriage return on the last field of a line; `sscanf` ignores it.
_FPGA_FIELD = re.compile(r"^FPGA(0|[1-9][0-9]*):\r?$")
_NODE_FIELD = re.compile(r"^g(0|[1-9][0-9]*)\*?\r?$")
_FPGA_PREFIX = re.compile(r"^FPGA(0|[1-9][0-9]*)")
_FPGA_COLON = re.compile(r"^FPGA(0|[1-9][0-9]*):")
_NODE_PREFIX = re.compile(r"^g(0|[1-9][0-9]*)")


def output_format_problem(text, node_names=None, fpga_names=None):
    """How the official evaluator would misread `design.fpga.out`, or None.

    Mirrors the binary's reader field by field. It splits a line on the single
    space character, reads the first field as `FPGA<number>:`, and reads every
    further field as `g<number>` or `g<number>*`, except an empty field that
    ends the line. A field it cannot parse leaves the previous id in place: the
    run then exits with status 1 and no verdict, crashes on the stale id, or
    (a stale FPGA id) attaches the names to the previous FPGA. Empty lines are
    skipped by the binary, and a line that carries neither an `FPGA<number>:`
    token nor any name does nothing there; both stay accepted. With `node_names`
    and `fpga_names` (the names in `design.are` and `design.info`) a name the
    case does not have is reported as well: the binary exits or crashes on it.

    Returns `{"line": 1-based line, "field": text, "problem": sentence}` for
    the first field the binary would not read as written, else None. It is a
    hint for the reader of a verdict and has no part in the verdict: the
    evaluator is run on the file whatever this says, and decides.
    """
    return _output_format_problem(io.StringIO(text), node_names, fpga_names)


def _output_format_problem(lines, node_names, fpga_names):
    for number, line in enumerate(lines, start=1):
        line = line.removesuffix("\n")
        if not line.strip("\r\t"):
            continue
        fields = line.split(" ")
        named = fields[1:]
        if named and named[-1] == "":
            named.pop()  # the empty field after the line's last space is never read
        problem = _fpga_field_problem(fields, fpga_names)
        if problem:
            if named or _FPGA_COLON.match(fields[0]):
                return dict(line=number, field=fields[0], problem=problem)
            continue  # neither an FPGA nor a name on the line: the binary does nothing with it
        for field in named:
            problem = _node_field_problem(field, node_names)
            if problem:
                return dict(line=number, field=field, problem=problem)
    return None


def _fpga_field_problem(fields, fpga_names):
    field = fields[0]
    if field == "":
        return "the line starts with a space; start it with `FPGA<name>:`"
    if "\t" in field:
        return "a tab where a single space belongs; separate the fields with spaces"
    if "\r" in field.rstrip("\r"):
        return "a carriage return inside the line"
    if not _FPGA_FIELD.match(field):
        if _FPGA_PREFIX.match(field) and len(fields) > 1 and fields[1].startswith(":"):
            return "a space before the colon; write `FPGA<name>:`"
        if _FPGA_COLON.match(field):
            return "no space after the colon; write `FPGA<name>: g1 g2`"
        shown = field.strip()
        return f"`{shown}` does not start the line with `FPGA<name>:`"
    if fpga_names is not None:
        name = field.rstrip("\r")[:-1]
        if name not in fpga_names:
            return f"`{name}` is not an FPGA of this case"
    return None


def _node_field_problem(field, node_names):
    if field == "":
        return ("an empty field from repeated or trailing spaces; separate the "
                "names with single spaces")
    if not field.strip("\r\t"):
        return ("a tab or carriage return where a node name belongs; end the "
                "line after the last name")
    if "\t" in field:
        return "a tab inside a name; separate the names with single spaces"
    if "\r" in field.rstrip("\r"):
        return "a carriage return inside the line"
    if not _NODE_FIELD.match(field):
        if re.match(r"^g(0|[1-9][0-9]*)\*", field):
            return "extra characters after the star; write a copy as `g<number>*` and nothing else"
        if re.match(r"^g0[0-9]", field):
            return "a leading zero in the node name; write `g<number>` with the number as it is"
        if _NODE_PREFIX.match(field):
            return "extra characters after the node name; write `g<number>` or `g<number>*`"
        return f"`{field.strip()}` is not a node name; write `g<number>` or `g<number>*`"
    if node_names is not None:
        name = field.rstrip("\r").rstrip("*")
        if name not in node_names:
            return f"`{name}` is not a node of this case"
    return None


def _names(path):
    """The first word of every non-empty line of an input file, or None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as source:
            return {fields[0] for fields in (line.split(None, 1) for line in source) if fields}
    except OSError:
        return None


def _format_hint(case_dir, output):
    """A line diagnostic, with bounded reads even if the output has a very long line."""
    with open(output, "rb") as source:
        return _output_format_problem(_hint_lines(source), _names(os.path.join(case_dir, "design.are")),
                                      _names(os.path.join(case_dir, "design.info")))


def _hint_lines(source):
    limit = 1024**2
    for line in iter(lambda: source.readline(limit), b""):
        if len(line) == limit and not line.endswith(b"\n"):
            return
        yield line.decode("utf-8", "replace")


def _control_output(case_dir):
    """`design.fpga.out` for the control: every FPGA of `design.info` on its own
    line, and no node. None when the FPGAs cannot be read."""
    try:
        with open(os.path.join(case_dir, "design.info"), encoding="utf-8", errors="replace") as f:
            names = [line.split()[0] for line in f if line.strip()]
    except OSError:
        return None
    return "".join(name + ":\n" for name in names) or None


def _control(case_dir, timeout=CONTROL_S):
    text = _control_output(case_dir)
    if text is None:
        return "could not run: the FPGAs of the case cannot be read"
    folder = tempfile.mkdtemp(prefix="cpipc24p3-control-")
    try:
        control = os.path.join(folder, "design.fpga.out")
        with open(control, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            p = subprocess.run([EVAL, "-t", case_dir, "-s", control],
                               capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return f"did not finish within its {timeout} s"
        out = p.stdout + p.stderr
        if p.returncode < 0:
            return f"died with signal {-p.returncode}"
        legal, illegal = "Solution is legal" in out, "Illegal Solution" in out
        if legal == illegal or (legal and re.search(r"Total Hop Length = (\d+)", out) is None):
            return f"gave no verdict (exit {p.returncode}): {out.strip()[-200:]}"
        return None
    except OSError as exc:
        return f"could not run: {exc}"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


CASE_FILES = ("design.info", "design.topo", "design.net", "design.are")

# The binary splits on ASCII spaces. Its `%d` accepts a signed decimal prefix,
# and the conversion can succeed even without the colon or star in the format.
_DECIMAL_PREFIX = rb"[\t\r\v\f]*([+-]?)(?=[0-9])0*([1-9][0-9]*)?"
_PLACED_ON_FPGA = re.compile(rb"FPGA" + _DECIMAL_PREFIX)
_PLACED_NODE = re.compile(rb"g" + _DECIMAL_PREFIX)


def _field_id(match):
    """Read `%d` as the evaluator's Linux build does (signed long, then signed int)."""
    negative = match[1] == b"-"
    first, last = match.span(2)
    ceiling = (1 << 63) if negative else (1 << 63) - 1
    if last - first > 19:
        number = ceiling
    else:
        number = min(int(match[2] or b"0"), ceiling)
    if negative:
        number = -number
    return (number + (1 << 31)) % (1 << 32) - (1 << 31)


def repeated_placement(lines):
    """Find a repeat, marking whether both fields on both placements parsed."""
    placed_on = {}
    fpga = node = None
    suspect = None
    for number, line in enumerate(lines, start=1):
        end = len(line) - line.endswith(b"\n")
        first_space = line.find(b" ", 0, end)
        header = _PLACED_ON_FPGA.match(line, 0, end if first_space == -1 else first_space)
        if header:
            fpga = _field_id(header)
        if first_space == -1:
            continue
        nodes = placed_on.setdefault(fpga, {}) if fpga is not None else None
        start = first_space + 1
        while start < end:
            stop = line.find(b" ", start, end)
            if stop == -1:
                stop = end
            field = _PLACED_NODE.match(line, start, stop)
            # A failed conversion retains the preceding identifier in the binary.
            if field:
                node = _field_id(field)
            start = stop + 1
            if nodes is None or node is None:
                continue
            explicit = header is not None and field is not None
            if node in nodes:
                if explicit and nodes[node]:
                    return number, fpga, node, True
                if suspect is None:
                    suspect = number, fpga, node, False
            nodes[node] = explicit or nodes.get(node, False)
    return suspect


def _repeated_placement(output):
    with open(output, "rb") as source:
        return repeated_placement(source)


def _placement_violation(placement):
    line, fpga, node, _ = placement
    return _invalid(f"design.fpga.out line {line}: node g{node} is placed twice on FPGA{fpga}; "
                    "place a node at most once on each FPGA")


def score(case, output_dir, spec):
    """Return the standard verdict dict for one (case, submission) pair.

    `case` is the task's case dict; `output_dir` is where the submission wrote.
    """
    case_dir = os.path.abspath(case["input"])
    output = os.path.join(output_dir, spec["run"]["entry_output"])
    if not os.path.isdir(case_dir):
        return _err("JUDGE_ERROR", f"case directory does not exist: {case_dir}")
    for name in CASE_FILES:
        path = os.path.join(case_dir, name)
        if not os.path.isfile(path):
            return _err("JUDGE_ERROR", f"case input is missing or is not a regular file: {path}")
        try:
            with open(path, "rb"):
                pass
        except OSError as exc:
            return _err("JUDGE_ERROR", f"cannot open case input {path}: {exc.strerror}")
    try:
        mode = os.lstat(output).st_mode
    except FileNotFoundError:
        return _err("NO_OUTPUT", f"submission wrote no {spec['run']['entry_output']}")
    except PermissionError as exc:
        return _invalid(f"cannot read {spec['run']['entry_output']}: {exc.strerror}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot inspect the placement: {exc.strerror}")
    # One regular file is the output. A directory there would block the reading
    # of the file until the judge window ends, so the shape is settled first,
    # as the submission's INVALID.
    if not stat.S_ISREG(mode):
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=f"{spec['run']['entry_output']} "
                           f"{'is a directory' if stat.S_ISDIR(mode) else 'is not a regular file'}; "
                           f"the judge reads one regular file named {spec['run']['entry_output']}")
    if not os.path.isfile(EVAL) or not os.access(EVAL, os.X_OK):
        return _err("JUDGE_ERROR", f"evaluator is missing or cannot be executed: {EVAL}")
    try:
        twice = _repeated_placement(output)
    except PermissionError as exc:
        return _invalid(f"cannot read {spec['run']['entry_output']}: {exc.strerror}")
    except OSError as exc:
        return _err("JUDGE_ERROR", f"cannot read the placement: {exc}")
    except MemoryError:
        return _invalid("insufficient memory to read the placement (stage placement check)")
    if twice and twice[3]:
        # Executable permissions alone do not prove the tool can start.
        control = _control(case_dir)
        if control is not None:
            status = "JUDGE_TIMEOUT" if control.startswith("did not finish") else "JUDGE_ERROR"
            return _err(status, f"the evaluator failed on the judge's control: {control}")
        return _placement_violation(twice)

    # The first line the binary would not read as written, for the detail and
    # nothing else: the evaluator is run on the file whatever this says.
    try:
        hint = _format_hint(case_dir, output)
    except (OSError, ValueError, MemoryError):
        hint = None
    named = f"design.fpga.out line {hint['line']}: {hint['problem']}" if hint else None
    hint_field = {"output_format_hint": hint} if hint else None

    def failed(what, stage, evidence=None, legal=False, spec_valid=None):
        control = _control(case_dir)
        if control is None:
            return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                        detail=dict(evidence or {}, reason=what, stage=stage, **(hint_field or {})))
        both = f"{what}; the same evaluator on a design.fpga.out of this case's FPGAs with no node {control}"
        status = "JUDGE_TIMEOUT" if control.startswith("did not finish") else "JUDGE_ERROR"
        if evidence is None:
            return _err(status, f"{both} (stage {stage}){'; ' + named if named else ''}")
        return dict(status=status, objective=None, legal=legal, spec_constraint_valid=spec_valid,
                    detail=dict(evidence, reason=both, stage=stage))

    # The binary is the one standard. It reads past a failed lookup and dies
    # with SIGSEGV on some files, and exits 1 without a verdict on others;
    # from here that is the output's doing, or nobody's: the control tells.
    budget = case.get("judge_time_s", spec.get("limits", {}).get("judge_time_s"))
    try:
        p = subprocess.run([EVAL, "-t", case_dir, "-s", output],
                           capture_output=True, text=True, timeout=budget)
    except subprocess.TimeoutExpired:
        return failed(f"the evaluator did not finish on the output within {budget:g} s", "evaluator")   # a limit of the organiser's only
    except OSError as exc:
        return _err("JUDGE_ERROR", f"could not start the evaluator: {exc}")
    if p.returncode < 0:
        return failed(f"the evaluator died with signal {-p.returncode} on the output", "evaluator")
    out = p.stdout + p.stderr
    m = re.search(r"Total Hop Length = (\d+)", out)
    objective = int(m.group(1)) if m else None
    legal = "Solution is legal" in out
    illegal = "Illegal Solution" in out

    evidence = {"official_legal": legal, "official_illegal": illegal, "official_objective": objective}
    if hint:
        evidence["output_format_hint"] = hint
    if legal and illegal:
        return failed("the evaluator printed both verdicts on the output", "evaluator", evidence)
    if illegal:
        rm = re.search(r"(Extern cut is overload|Resource is overload|Hop \w+ .*overload)", out)
        return dict(status="INVALID", objective=objective, legal=False, spec_constraint_valid=False,
                    detail=dict(evidence, reason=rm.group(1) if rm else "illegal solution"))
    if not legal:
        # No verdict line: the binary stopped on this file (status 1 after a node
        # it did not place, or an error of its own).
        evidence["evaluator_returncode"] = p.returncode
        evidence["evaluator_stdout_tail"] = p.stdout[-500:]
        evidence["evaluator_stderr_tail"] = p.stderr[-500:]
        return failed("the evaluator gave no verdict on the output", "evaluator", evidence)
    if objective is None:
        return failed("the evaluator declared the output legal but printed no Total Hop Length", "evaluator",
                      evidence, legal=True, spec_valid=True)
    if twice:
        return _placement_violation(twice)
    return dict(status="VALID", objective=objective, legal=True, spec_constraint_valid=True, detail=evidence)


def _invalid(detail):
    return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False, detail=detail)


def _err(status, detail, objective=None):
    return dict(status=status, objective=objective, legal=False,
                spec_constraint_valid=None, detail=detail)
