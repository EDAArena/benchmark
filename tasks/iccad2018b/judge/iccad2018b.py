"""Read the ICCAD 2018 B verdict and check the output's declared fields.

eval_1.0-a8 supplies the cost and routing checks. The adapter validates bus
and bit identities, PATH counts and nonnegative coordinates, which the
evaluator can accept incorrectly. It also checks the omitted spacing pairs
between a single via and a later bit's wire. An unreadable field check cannot
yield a valid result. A native format rejection keeps the evaluator's message.

The cost is the contest's: the routing cost, `DELTA` for each spacing
violation and `EPSILON` for each bus that does not route; none of them
refuses a case. eval_1.0-a8 leaves out one kind of spacing violation, a
single via of an earlier bit inside the rectangle of a later bit's wire; the
adapter counts those pairs and charges each at the weight of `Ps`, which the
organiser's notice of its final checker counts as well. If the evaluator
stops on the output without a verdict, the same evaluator runs on an unrouted
control to distinguish submission failures from judge failures. An INVALID
row has no objective. Per-bus terms, the buses that failed to route, the
pairs the adapter charges and warnings are diagnostics.
"""
import math
import os
import re
import stat
import subprocess
import tempfile
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from heapq import heappop, heappush
from pathlib import Path
from unicodedata import decimal

BASE = Path(os.environ.get('ICCAD2018B_BASE', '/opt/eda-benchmark/evidence/work/bench/iccad2018b'))
NUMBER = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
INTEGER = re.compile(r'[+-]?\d+')
ROUTE_TOKEN = re.compile(r'[()]|PATH(?=[+-](?:\s|\d))|[+-]?\d+|[^\s()]+')
NOT_RUN = 'not_run_rule_of_the_statement'
EXAMPLES = 16           # the pairs the adapter charges that a verdict names


def verdict(status, detail, objective=None):
    return dict(status=status, objective=objective,
                legal=True if status == 'VALID' else False if status == 'INVALID' else None,
                spec_constraint_valid=True if status == 'VALID' else False if status == 'INVALID' else None,
                detail=detail)


def trusted_contract(path, widths=None):
    lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    layers, buses = {}, {}
    layer_start = next(i for i, line in enumerate(lines) if re.fullmatch(r'LAYERS\s+\d+', line))
    layer_count = int(lines[layer_start].split()[1])
    for line in lines[layer_start+1:layer_start+1+layer_count]:
        name, direction, _spacing = line.split()
        if direction not in ('vertical', 'horizontal') or name in layers:
            raise ValueError('Invalid trusted layer declaration')
        layers[name] = direction
    if lines[layer_start+1+layer_count] != 'ENDLAYERS':
        raise ValueError('Trusted layer count mismatch')
    bus_count = int(next(line.split()[1] for line in lines if re.fullmatch(r'BUSES\s+\d+', line)))
    for index, line in enumerate(lines):
        match = re.fullmatch(r'BUS\s+(\S+)', line)
        if not match:
            continue
        name = match[1]
        if name in buses:
            raise ValueError('Duplicate trusted bus')
        end = next(i for i in range(index+1, len(lines)) if lines[i] == 'ENDBUS')
        bits = [row.split()[1] for row in lines[index+1:end] if re.fullmatch(r'BIT\s+\S+', row)]
        if len(bits) != int(lines[index+1]) or len(bits) != len(set(bits)):
            raise ValueError('Trusted input bit count or identity mismatch')
        buses[name] = bits
        if widths is not None:
            start = next(i for i in range(index+1, end) if lines[i].startswith('WIDTH '))
            stop = start + 1 + layer_count
            if int(lines[start].split()[1]) != layer_count or lines[stop] != 'ENDWIDTH':
                raise ValueError('Trusted bus width count mismatch')
            widths[name] = dict(zip(layers, map(int, lines[start+1:stop])))
    if not buses or len(buses) != bus_count:
        raise ValueError('Trusted bus count mismatch')
    return layers, buses


class UnreadableRouting(ValueError):
    """The declared output fields could not be read."""


def decimal_digits(spelling):
    digits = spelling.lstrip('+-')
    if not digits.isascii():
        digits = ''.join(str(decimal(digit)) for digit in digits)
    return digits.lstrip('0') or '0'


def geometry_point(coordinates):
    digits = tuple(decimal_digits(spelling) for spelling, _ in coordinates)
    # Trusted tracks have 32-bit coordinates. Larger points cannot intersect
    # a legal wire in these cases. The evaluator decides track legality.
    if any(len(value) > 10 for value in digits):
        return None
    return tuple(map(int, digits))


def rule_problem(text, layers, expected, paths=None):
    """Validate the declared fields across line breaks and other whitespace."""
    tokens = ROUTE_TOKEN.finditer(text)

    def take(expected_token=None):
        token = next(tokens, None)
        if token is None or (expected_token is not None and token[0] != expected_token):
            raise UnreadableRouting('could not read the routing declarations')
        return token

    def integer():
        token = take()
        spelling = token[0]
        if spelling in ('+', '-'):
            digits = take()[0]
            if digits.isdecimal():
                spelling += digits
        if not INTEGER.fullmatch(spelling):
            raise UnreadableRouting('could not read an integer in the routing declarations')
        return spelling, token.start()

    def point():
        coordinates = (integer(), integer())
        take(')')
        return coordinates

    buses, bits = Counter(), {}
    for token in tokens:
        if token[0] != 'BUS':
            raise UnreadableRouting('could not read the bus declaration')
        bus = take()[0]
        buses[bus] += 1
        have = bits.setdefault(bus, Counter())
        while (marker := take()[0]) != 'ENDBUS':
            if marker != 'BIT':
                raise UnreadableRouting('could not read the bit declaration')
            bit = take()[0]
            have[bit] += 1
            path = take('PATH')
            declared, _ = integer()
            elements = 0
            element = take()
            while element[0] != 'ENDPATH':
                layer = element[0]
                if layer not in layers:
                    raise UnreadableRouting('could not read the layer in a PATH element')
                take('(')
                first = point()
                second = ()
                element = take()
                if element[0] == '(':
                    second = point()
                    element = take()
                for spelling, offset in first + second:
                    if spelling.startswith('-') and any(decimal(digit) for digit in spelling[1:]):
                        number = 1 + text.count('\n', 0, offset)
                        return f'Negative coordinate at line {number}'
                if paths is not None:
                    start = geometry_point(first)
                    end = geometry_point(second) if second else None
                    if start is not None and (not second or end is not None):
                        paths.setdefault((bus, bit), []).append((layer, start, end))
                elements += 1
            # Compare digit strings so a very long count cannot overflow the
            # host Python's integer conversion limit. Keep the sign if nonzero.
            value = decimal_digits(declared)
            if (declared.startswith('-') and value != '0') or value != str(elements):
                number = 1 + text.count('\n', 0, path.start())
                shown = declared if len(declared) <= 40 else declared[:40] + '...'
                return (f'PATH at line {number} declares {shown} element(s) and has {elements} '
                        '(FORMAT.md: PATH counts both wires and vias)')
            take('ENDBIT')

    for name in expected:
        if buses[name] > 1:
            return f'bus {name} occurs {buses[name]} times'
    for name in buses:
        if name not in expected:
            return f'bus {name} is not a bus of the case'
    for name, declared_bits in expected.items():
        if name not in buses:
            return f'bus {name} of the case is not in the output'
        have = bits[name]
        declared = set(declared_bits)
        for bit in declared_bits:
            if have[bit] > 1:
                return f'bit {bit} of bus {name} occurs {have[bit]} times'
        for bit in have:
            if bit not in declared:
                return f'bit {bit} under bus {name} is not a bit of that bus'
        for bit in declared_bits:
            if bit not in have:
                return f'bit {bit} of bus {name} is not in the output'
    return None


def vias_in_later_wires(wires, vias):
    """The vias that lie in at least one wire of a later bit on this layer, in the order of their along coordinate.

    A sweep along the layer's direction: a wire is active from its start to its end; the vias' transverse coordinates
    are the leaves of a segment tree, and every node of it holds the greatest bit of the active wires that cover the
    leaves below it. A via is found when a node on the way to its leaf holds a bit greater than its own.
    """
    transverse = sorted({position[1] for position in vias})
    size = len(transverse)
    pending = sorted(wires, reverse=True)
    active = defaultdict(list)
    found = []
    for along, across, bit, point in sorted(vias):
        while pending and pending[-1][0] <= along:
            _, end, lower, upper, wire_bit = pending.pop()
            left = size + bisect_left(transverse, lower)
            right = size + bisect_right(transverse, upper)
            while left < right:
                if left % 2:
                    heappush(active[left], (-wire_bit, end))
                    left += 1
                if right % 2:
                    right -= 1
                    heappush(active[right], (-wire_bit, end))
                left //= 2
                right //= 2
        node = size + bisect_left(transverse, across)
        while node:
            heap = active.get(node)
            while heap and heap[0][1] < along:
                heappop(heap)
            if heap and -heap[0][0] > bit:
                found.append((along, across, bit, point))
                break
            node //= 2
    return found


def via_wire_overlaps(paths, layers, expected, widths):
    order = [(bus, bit) for bus, bits in expected.items() for bit in bits]
    rank = {bit: index for index, bit in enumerate(order)}
    stack = list(layers)
    level = {layer: index for index, layer in enumerate(stack)}
    axis = {layer: int(direction == 'vertical') for layer, direction in layers.items()}
    wires, vias = defaultdict(list), defaultdict(list)
    for (bus, bit), elements in paths.items():
        index = rank[bus, bit]
        via_points = {(level[layer], point) for layer, point, end in elements if end is None}
        for layer, point, end in elements:
            if end is None:
                i = level[layer]
                # Adjacent via elements at a point belong to a stack.
                if (i-1, point) in via_points or (i+1, point) in via_points:
                    continue
                for incident in stack[i:i+2]:
                    along = axis[incident]
                    vias[incident].append((point[along], 2*point[1-along], index, point))
            else:
                along = axis[layer]
                start, stop = sorted((point[along], end[along]))
                across = 2*point[1-along]
                width = widths[bus][layer]
                wires[layer].append((start, stop, across-width, across+width, index))
    count, examples = 0, []
    for layer in layers:
        if layer not in vias or layer not in wires:
            continue
        for along, across, bit, point in vias_in_later_wires(wires[layer], vias[layer]):
            for start, stop, lower, upper, wire_bit in wires[layer]:
                if wire_bit > bit and start <= along <= stop and lower <= across <= upper:
                    count += 1
                    if len(examples) < EXAMPLES:
                        via_bus, via_name = order[bit]
                        wire_bus, wire_name = order[wire_bit]
                        examples.append(f'Via of bit {via_name} in bus {via_bus} at ({point[0]} {point[1]}) overlaps '
                                        f'a wire of bit {wire_name} in bus {wire_bus} on layer {layer}')
    return count, examples


def bus_cost_terms(chunk):
    """The Cw/Cs/Cc triple the official evaluator prints for one routed bus.

    A failed bus prints no cost line and maps to an empty dict; a partial
    triple is not reported. The values are diagnostics for development
    feedback and never enter the verdict or the objective.
    """
    terms = {name: float(value) for name, value in re.findall(
        r'Cost (Cw|Cs|Cc) = '+NUMBER+r' \* ('+NUMBER+r') = '+NUMBER+r'\s*(?:\n|$)', chunk)}
    return terms if set(terms) == {'Cw', 'Cs', 'Cc'} else {}


def official_diagnostics(text, expected):
    cost = re.search(r'Total cost C = CR \+ Ps \+ Pf = ('+NUMBER+r')\s*(?:\n|$)', text)
    cr = re.search(r'Cost CR = ('+NUMBER+r')\s*(?:\n|$)', text)
    penalties = {name: re.search(r'Penalty '+name+r' = ('+NUMBER+r')\s*\*\s*('+NUMBER+r')\s*=\s*('+NUMBER+r')\s*(?:\n|$)', text)
                 for name in ('Ps', 'Pf')}
    checked = re.findall(r'Checking bus (\S+)', text)
    if not cost or not cr or not all(penalties.values()) or sorted(checked) != sorted(expected):
        raise ValueError('Incomplete official evaluation')
    values = {'cost': float(cost[1]), 'CR': float(cr[1])}
    for name, match in penalties.items():
        values.update({name: float(match[3]), name+'_weight': float(match[1]), name+'_unweighted': float(match[2])})
    if not all(math.isfinite(value) for value in values.values()):
        raise ValueError('Nonfinite official metric')
    chunks = re.split(r'Checking bus (\S+)', text)
    checks, costs = {}, {}
    for index in range(1, len(chunks), 2):
        checks[chunks[index]] = {stage: bool(re.search(r'Checking '+stage+r'\.\.\.\s*done\b', chunks[index+1]))
                                for stage in ('connectivity', 'tracks', 'topology')}
        terms = bus_cost_terms(chunks[index+1])
        if terms and all(math.isfinite(value) for value in terms.values()):
            costs[chunks[index]] = terms
    warnings = []
    warnings_omitted = 0
    for line in text.splitlines():
        if '[WARN' in line.upper():
            if len(warnings) < 64:
                warnings.append(line if len(line) <= 512 else line[:509] + '...')
            else:
                warnings_omitted += 1
    failed = sorted(set(re.findall(r'Bus (\S+) route fail', text)))
    unfinished = sorted(bus for bus, stages in checks.items() if not all(stages.values()))
    if (failed != unfinished or values['Pf_unweighted'] != len(failed)
            or abs(values['Pf'] - values['Pf_weight'] * len(failed)) > 1e-6):
        raise ValueError('Incomplete official evaluation')
    if values['Ps_unweighted'] == 0 and re.search(r'spacing\s+violation', text, re.I):
        raise ValueError('Incomplete official evaluation')
    detail = {'official_metrics': values, 'official_bus_checks': checks,
              'official_bus_costs': costs, 'failed_buses': failed, 'warnings': warnings}
    if warnings_omitted:
        detail['warnings_omitted'] = warnings_omitted
    return detail


def control_output(expected):
    lines = []
    for bus, bits in expected.items():
        lines.append('BUS ' + bus)
        for bit in bits:
            lines.extend(('BIT ' + bit, 'PATH 0', 'ENDPATH', 'ENDBIT'))
        lines.append('ENDBUS')
    return '\n'.join(lines) + '\n'


CONTROL_VERDICT = 'the same evaluator gave its verdict on this case with every bit unrouted'


def _control(inp, expected, budget):
    with tempfile.TemporaryDirectory(prefix='iccad2018b-control-') as folder:
        path = Path(folder) / 'routing.out'
        path.write_text(control_output(expected), encoding='utf-8')
        try:
            proc = subprocess.run([str(BASE/'eval_1.0-a8/eval'), str(inp), str(path)],
                                  capture_output=True, text=True, errors='replace', timeout=budget)
        except subprocess.TimeoutExpired:
            return f'did not finish within its {budget:g} s'
        except OSError as exc:
            return f'could not be started: {exc}'
        text = proc.stdout + proc.stderr
        try:
            official_diagnostics(text, expected)
        except ValueError:
            return f'ended without a verdict (exit status {proc.returncode}): {text.strip()[-400:]}'
        if proc.returncode:
            return f'ended with exit status {proc.returncode}: {text.strip()[-400:]}'
        return None


def _charged_or_infrastructure(inp, expected, budget, infrastructure, detail):
    """The evaluator stopped on the submission's output: the control says whose that is.

    `infrastructure` is the verdict this adapter returned before the rule, and
    `detail` the INVALID row's detail when the control gives its verdict. Without
    a verdict on the control, the infrastructure verdict stands -- `JUDGE_TIMEOUT`
    when the control did not finish, `JUDGE_ERROR` otherwise -- with both
    failures in the detail.
    """
    control = _control(inp, expected, budget)
    if control is None:
        return verdict('INVALID', dict(detail, control=CONTROL_VERDICT))
    status = 'JUDGE_TIMEOUT' if control.startswith('did not finish') else 'JUDGE_ERROR'
    before = infrastructure['detail']
    note = f'the same evaluator on this case with every bit unrouted {control}'
    return verdict(status, f'{before}; {note}' if isinstance(before, str) else dict(before, control=note))


def _last_words(exc):
    """What the evaluator had printed when its deadline killed it (`subprocess.run` carries it, as bytes)."""
    printed = (exc.stdout or b'') + (exc.stderr or b'')
    if isinstance(printed, bytes):
        printed = printed.decode(errors='replace')
    return printed.strip()[-2000:]


def score(case, output_dir, spec):
    inp = BASE / (case.get('basename') or case['id']+'.input')
    out = Path(output_dir) / spec['run']['entry_output']
    evaluator = BASE / 'eval_1.0-a8/eval'
    try:
        if not evaluator.is_file():
            return verdict('JUDGE_ERROR', 'Missing official evaluator')
        if not inp.is_file():
            return verdict('JUDGE_ERROR', 'Missing trusted input')
        widths = {}
        layers, expected = trusted_contract(inp, widths)
    except (ValueError, IndexError, StopIteration, OSError, MemoryError) as exc:
        return verdict('JUDGE_ERROR', 'Invalid trusted input contract: '+str(exc))
    try:
        entry = out.lstat()
    except FileNotFoundError:
        return verdict('NO_OUTPUT', 'Missing routing output')
    except PermissionError as exc:
        return verdict('INVALID', 'Could not access the routing output: '+str(exc))
    except OSError as exc:
        return verdict('JUDGE_ERROR', str(exc))
    if stat.S_ISLNK(entry.st_mode):
        return verdict('INVALID', 'Routing output must not be a symbolic link')
    if not stat.S_ISREG(entry.st_mode):
        return verdict('INVALID', 'Routing output must be a regular file')
    if not entry.st_size:
        return verdict('INVALID', 'Empty routing output')
    unreadable = None
    paths = {}
    try:
        problem = rule_problem(out.read_bytes().decode('utf-8-sig'), layers, expected, paths)
    except (UnicodeDecodeError, UnreadableRouting) as exc:
        # Keep the evaluator's own format rejection if one is available.
        unreadable = str(exc)
    except (MemoryError, PermissionError, FileNotFoundError, IsADirectoryError) as exc:
        return verdict('INVALID', {'reason': 'could not read the routing output: '+str(exc),
                                   'official_evaluation': NOT_RUN})
    except OSError as exc:
        return verdict('JUDGE_ERROR', str(exc))
    else:
        if problem:
            return verdict('INVALID', {'reason': problem, 'official_evaluation': NOT_RUN})
    budget = spec.get('limits', {}).get('judge_time_s')
    try:
        proc = subprocess.run([str(evaluator), str(inp), str(out)],
                              capture_output=True, text=True, errors='replace', timeout=budget)
    except subprocess.TimeoutExpired as exc:
        return _charged_or_infrastructure(
            inp, expected, budget, verdict('JUDGE_TIMEOUT', 'Official evaluator timeout'),
            {'reason': 'Official evaluator timeout', 'stage': 'official evaluator', 'log': _last_words(exc)})
    except OSError as exc:
        return verdict('JUDGE_ERROR', str(exc))
    text = proc.stdout + proc.stderr
    if re.search(r'syntax\s*error|SyntaxError', text, re.I):
        if not re.search(r'^\[INFO +\] Parsing output file\.\.\.', text, re.M):
            return verdict('JUDGE_ERROR', {'reason': 'Official parser rejected trusted input',
                                           'log': text[-2000:]})
        return verdict('INVALID', {'reason': 'Official parser rejection', 'log': text[-2000:]})
    try:
        detail = official_diagnostics(text, expected)
    except ValueError as exc:
        detail = {'reason': str(exc), 'log': text[-2000:]}
        return _charged_or_infrastructure(
            inp, expected, budget, verdict('JUDGE_ERROR', detail),
            dict(detail, stage='official evaluator', exit_status=proc.returncode))
    if proc.returncode:
        rejected = dict(detail, reason='Official evaluator nonzero exit')
        return _charged_or_infrastructure(
            inp, expected, budget, verdict('JUDGE_ERROR', rejected), dict(rejected, stage='official evaluator'))
    if unreadable:
        return verdict('INVALID', dict(detail, reason='could not read the routing rules: '+unreadable))
    try:
        overlaps, examples = via_wire_overlaps(paths, layers, expected, widths)
    except MemoryError:
        return verdict('INVALID', dict(detail, reason='could not check the routing output in memory'))
    if overlaps:
        detail['via_wire_overlaps'] = overlaps
        detail['via_wire_overlap_examples'] = examples
    metrics = detail['official_metrics']
    # The case's cost: the evaluator's, with the contest's charge for each pair it leaves out. Rounded to what the
    # evaluator prints and the charge adds: a sum of hundredths.
    return verdict('VALID', detail, objective=round(metrics['cost'] + metrics['Ps_weight'] * overlaps, 6))
