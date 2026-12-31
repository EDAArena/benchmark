"""Classify the official ISPD 2024 GR evaluator cost and verdict."""

import math
import os
import re
import subprocess

EVALUATOR = "/opt/eda-benchmark/evidence/work/bench/ispd2024/ev/evaluator"

# A number the frozen class accepts, plus the spellings C's printf uses for a
# non-finite double. `nan` is deliberately in this set and handled as its own
# case: it is a broken computation, not a large cost.
_NUMBER = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")
_NONFINITE = re.compile(r"^[+-]?(inf|infinity|nan)$", re.I)

INFINITY_TOKENS = ('inf', '+inf', '-inf', 'infinity', '+infinity', '-infinity')
NAN_TOKENS = ('nan', '+nan', '-nan')


def parse_cost(out, label):
    """Read one evaluator cost line, keeping the distinction the frozen one loses.

    Returns `(kind, value, token)` where kind is one of `missing`, `finite`,
    `infinite`, `nan`, `unparsable`.
    """
    for line in out.splitlines():
        stripped = line.strip()
        if not stripped.startswith(label):
            continue
        rest = stripped[len(label):].strip()
        if rest.startswith(':'):
            rest = rest[1:].strip()
        # `overflow cost 1.2e+16` and `overflow cost: 1.2e+16` both occur.
        if not rest:
            return ('missing', None, None)
        token = rest.split()[0]
        if _NONFINITE.match(token):
            kind = 'nan' if 'nan' in token.lower() else 'infinite'
            return (kind, None, token)
        if not _NUMBER.match(token):
            return ('unparsable', None, token)
        try:
            value = float(token)
        except ValueError:
            return ('unparsable', None, token)
        if math.isnan(value):
            return ('nan', None, token)
        if math.isinf(value):
            # `1e309` parses to infinity without ever spelling `inf`.
            return ('infinite', None, token)
        return ('finite', value, token)
    return ('missing', None, None)


def classify(out):
    """Map the evaluator's stdout onto a verdict dict.

    `out` is the evaluator's combined stdout+stderr, as the frozen adapter
    receives it.
    """
    total_kind, total, total_token = parse_cost(out, 'total cost')
    overflow_kind, overflow, _ = parse_cost(out, 'overflow cost')
    wirelength_kind, wirelength, _ = parse_cost(out, 'wirelength cost')
    via_kind, via, _ = parse_cost(out, 'via cost')
    open_kind, open_nets, _ = parse_cost(out, 'Number of open nets')
    incomplete_kind, incomplete, _ = parse_cost(out, 'Number of incompleted nets')

    # Every cost component and both net counts travel with the verdict, so the
    # development feedback shows the same breakdown the evaluator prints.
    evidence = dict(total_kind=total_kind, total_token=total_token,
                    overflow_kind=overflow_kind,
                    wirelength_cost=(wirelength if wirelength_kind == 'finite' else None),
                    via_cost=(via if via_kind == 'finite' else None),
                    open_nets=(open_nets if open_kind == 'finite' else None),
                    incompleted_nets=(incomplete if incomplete_kind == 'finite' else None),
                    overflow_cost=(overflow if overflow_kind == 'finite' else None))

    if incomplete_kind == 'finite' and incomplete and incomplete > 0:
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=dict(evidence, reason=f"{int(incomplete)} incompleted nets"))

    if open_kind == 'finite' and open_nets and open_nets > 0:
        return dict(status="INVALID", objective=None, legal=False, spec_constraint_valid=False,
                    detail=dict(evidence, reason=f"{int(open_nets)} open nets"))

    if total_kind == 'infinite':
        # The routing ran and its cost is unbounded. Large is not failed; the
        # reference panel itself produces 4.79e19 on bsg_chip.
        return dict(status="INVALID", objective=None, legal=False,
                    spec_constraint_valid=False,
                    detail=dict(evidence, reason=(
                        'overflow cost saturated; the evaluator printed the '
                        f'non-finite total {total_token!r}')))

    if total_kind == 'nan':
        # A NaN cost is a broken computation in the evaluator's own arithmetic,
        # not a large routing cost. Charging it to the model would be a guess.
        return dict(status="SCORE_FAILED", objective=None, legal=None,
                    spec_constraint_valid=None,
                    detail=dict(evidence, reason=(
                        f'total cost is NaN ({total_token!r}); the cost arithmetic '
                        'is broken and no value can be read from it')))

    if total_kind != 'finite':
        # Missing or unparsable: the evaluator's output contract broke. This is
        # the one shape that is genuinely infrastructure.
        return dict(status="SCORE_FAILED", objective=None, legal=None,
                    spec_constraint_valid=None,
                    detail=dict(evidence, reason=(
                        f'no usable total cost line (kind={total_kind}, '
                        f'token={total_token!r}); the evaluator output contract '
                        'broke')))

    if open_nets != 0 or incomplete != 0:
        return dict(status="SCORE_FAILED", objective=None, legal=None, spec_constraint_valid=None,
                    detail=dict(evidence, reason="no usable net completion counts"))

    return dict(status="VALID", objective=total, legal=True,
                spec_constraint_valid=None,
                detail=dict(evidence, reason='finite total cost'))


def score(case, output_dir, spec):
    cap, net = case["input_cap"], case["input_net"]
    output = os.path.join(output_dir, spec["run"]["entry_output"])
    for p in (cap, net):
        if not os.path.exists(p):
            return dict(status="JUDGE_ERROR", objective=None, legal=False,
                        spec_constraint_valid=None, detail=f"missing input: {p}")
    if not os.path.exists(output):
        return dict(status="NO_OUTPUT", objective=None, legal=False,
                    spec_constraint_valid=None,
                    detail="submission wrote no PR_output")
    try:
        p = subprocess.run([EVALUATOR, cap, net, output],
                           capture_output=True, text=True, timeout=1800)
    except subprocess.TimeoutExpired:
        return dict(status="JUDGE_TIMEOUT", objective=None, legal=False,
                    spec_constraint_valid=None,
                    detail="evaluator exceeded 1800 s")
    return classify(p.stdout + p.stderr)
