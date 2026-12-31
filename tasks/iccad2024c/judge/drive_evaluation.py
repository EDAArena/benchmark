#!/usr/bin/env python3
"""Run the contest's own evaluation and write its result as JSON."""
import argparse
import io
import json
import os
from pathlib import Path, PosixPath
import re
import shutil
import sys
import tempfile
import time


class _PlatformPath(PosixPath):
    """Keep the Liberty and LEF file order of the original shared platform."""

    def glob(self, pattern, **options):
        # The ASAP7 and SRAM libraries use different units. Image layers
        # enumerate them in a different order from the original case store.
        return iter(sorted(super().glob(pattern, **options)))


class _FlowLog:
    """Capture OpenROAD's log of the flow.

    OpenROAD writes `[ERROR DPL-0038] ...` to file descriptor 1 and then raises
    `RuntimeError: DPL-0038` carrying only the code, so the message has to be
    kept at the descriptor level. The logger bypasses Python's buffers, hence
    the explicit C-level flushes. On exit the descriptors are restored; the
    caller writes the text back, so the adapter sees the log it saw before.
    """

    def __init__(self, path):
        self.path = path
        self.saved = None
        self.fd = None

    @staticmethod
    def _flush():
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            import ctypes
            ctypes.CDLL(None).fflush(None)
        except Exception:            # noqa: BLE001 - best effort only
            pass

    def __enter__(self):
        self._flush()
        self.saved = (os.dup(1), os.dup(2))
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        os.dup2(self.fd, 1)
        os.dup2(self.fd, 2)
        return self

    def __exit__(self, *exc):
        self._flush()
        os.dup2(self.saved[0], 1)
        os.dup2(self.saved[1], 2)
        for fd in (self.fd, self.saved[0], self.saved[1]):
            os.close(fd)
        return False

    def text(self):
        with open(self.path, encoding="utf-8", errors="replace") as f:
            return f.read()


class _Tee(io.TextIOBase):
    """What the official scripts `print`: kept apart, and still written out.

    Their lines and OpenROAD's logger share descriptor 1, which `_FlowLog`
    redirects; Python-level prints are intercepted here so that the report and
    the check's message can be read without the log around them.
    """

    def __init__(self, console, kept):
        self.console = console
        self.kept = kept

    def write(self, text):
        self.kept.write(text)
        return self.console.write(text)

    def flush(self):
        self.console.flush()


# A number as the official function prints it with `%f`; a sum of violations
# that overflowed prints as inf, so that is read too, and the adapter decides.
_NUMBER = r"(-?\d+(?:\.\d+)?|-?inf|[-+]?nan)"
# The report of the official `ICCAD_evaluation()`, line by line.
_REPORT = (
    ("tns", re.compile(r"^TNS: " + _NUMBER + r" ns$", re.M)),
    ("slew", re.compile(r"^Total slew violation difference: " + _NUMBER + r" ns$", re.M)),
    ("cap", re.compile(r"^Total load capacitance violation difference: " + _NUMBER + r" fF$", re.M)),
    ("leakage", re.compile(r"^Leakage power difference: " + _NUMBER + r" uW$", re.M)),
    ("score", re.compile(r"^Score: " + _NUMBER + r"$", re.M)),
)
# The official function prints these instead of a difference when there is none.
_NONE = {"slew": re.compile(r"^No slew violation$", re.M),
         "cap": re.compile(r"^No load capacitance violation$", re.M)}
_FLOW_ERROR = re.compile(r"\[(ERROR|CRITICAL) ([A-Z]+)-([0-9]+)\] (.*)")
# The tool prefixes whose stop the contest counts against the sizing.
_STAGE = {"DPL": "legalization", "GRT": "global_routing"}


def report(text):
    """The quantities of the official report, or None when it printed none."""
    if not re.search(r"^Score: ", text, re.M):
        return None
    values = {}
    for name, pattern in _REPORT:
        found = pattern.findall(text)
        if found:
            values[name] = float(found[-1])
        elif name in _NONE and _NONE[name].search(text):
            values[name] = 0.0
        else:
            raise ValueError(f"the official report has no line for {name}")
    return values


def flow_errors(text):
    """The flow's `[ERROR ...]` and `[CRITICAL ...]` lines, verbatim, and the stage."""
    lines = []
    for line in (text or "").splitlines():
        if _FLOW_ERROR.match(line.strip()):
            lines.append(line.strip())
    stage = None
    if lines:
        stage = _STAGE.get(_FLOW_ERROR.match(lines[0]).group(2), _FLOW_ERROR.match(lines[0]).group(2).lower())
    return lines, stage


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True,
                    help="the task's work/bench/iccad2024c: platform/ and design/")
    ap.add_argument("--design", required=True)
    ap.add_argument("--size", required=True)
    ap.add_argument("--result", required=True)
    a = ap.parse_args()

    # Absolute before the working directory changes.
    base = os.path.abspath(a.base)
    size = os.path.abspath(a.size)
    result = os.path.abspath(a.result)
    t0 = time.time()

    def finish(record):
        record["runtime_s"] = round(time.time() - t0, 2)
        with open(result, "w") as f:
            json.dump(record, f)
        return 0

    # The contest's layout, seen from its src/evaluation directory.
    work = tempfile.mkdtemp(prefix=".evaluation-", dir=os.path.dirname(result))
    failure = None
    try:
        for name in ("platform", "design"):
            os.symlink(os.path.join(base, name), os.path.join(work, name))
        cwd = os.path.join(work, "src", "evaluation")
        os.makedirs(cwd)

        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from openroad import Timing
        import OpenROAD_helper
        import evaluation
        from evaluation import ICCAD_evaluation

        os.chdir(cwd)
        original_path = OpenROAD_helper.Path
        OpenROAD_helper.Path = _PlatformPath
        try:
            tech, design = OpenROAD_helper.load_design(a.design, False)
        finally:
            OpenROAD_helper.Path = original_path
        timing = Timing(design)

        phase = Path(result).with_suffix(".phase")
        check_validity = evaluation.check_validity
        valid = None

        def record_official_read(*args):
            # Setup is complete. The official check owns the read, including
            # its decoding, parsing and any error. Persist the boundary in
            # case the child dies before it can write its verdict.
            nonlocal valid
            phase.write_text("reading_output", encoding="ascii")
            valid = check_validity(*args)
            phase.write_text("after_validity", encoding="ascii")
            return valid

        kept = io.StringIO()
        log = _FlowLog(os.path.join(work, ".flow.log"))
        with log:
            console = sys.stdout
            sys.stdout = _Tee(console, kept)
            evaluation.check_validity = record_official_read
            try:
                ICCAD_evaluation(size, design, timing)
            except Exception as exc:      # noqa: BLE001 - recorded, see FAILED
                failure = exc
            finally:
                evaluation.check_validity = check_validity
                sys.stdout = console
        text = log.text()
    finally:
        # Back to a directory that stays, then remove the working one.
        try:
            os.chdir(os.path.dirname(result))
        except OSError:
            pass
        shutil.rmtree(work, ignore_errors=True)
    sys.stdout.write(text)
    sys.stdout.flush()

    printed = kept.getvalue()
    if failure is not None:
        errors, stage = flow_errors(text)
        current = phase.read_text(encoding="ascii") if phase.is_file() else "setup"
        return finish(dict(verdict="FAILED", stage=stage or current,
                           error=f"{type(failure).__name__}: {failure}",
                           flow_errors=errors))
    if valid is False:
        return finish(dict(verdict="REJECTED",
                           reason=printed.strip() or "check_validity() rejected the submission"))
    values = report(printed)
    if values is None:
        return finish(dict(verdict="FAILED", stage="evaluation", flow_errors=[],
                           error="the official evaluation returned without its report"))
    block = re.search(r"^=+\n(?:.*\n)*?^=+$", printed, re.M)
    return finish(dict(verdict="ACCEPTED", **values, report=block.group(0) if block else printed.strip()))


if __name__ == "__main__":
    sys.exit(main())
