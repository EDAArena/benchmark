"""Check output netlist rules on the organiser's Yosys JSON representation."""
from graphlib import CycleError, TopologicalSorter


LUT_INPUTS = {f"GTP_LUT{width}": width for width in range(1, 7)}
LUT_INPUTS["GTP_LUT6D"] = 6


def single_bit(ports, name):
    """The bit a one-bit pin reads or drives, or None when nothing is connected to it."""
    bits = ports.get(name, [])
    return bits[0] if bits else None


def init_override(cell):
    parameters = cell.get("parameters", {})
    return parameters.get("INIT", parameters.get("$1", ""))


def lut_table(cell, width):
    size = 1 << width
    return init_override(cell)[-size:].rjust(size, "0")


def lut_inits_to_elaborate(cells):
    """JSON loses the signedness needed to interpret a short INIT override."""
    for name, cell in cells.items():
        width = LUT_INPUTS.get(cell["type"])
        if width is None:
            continue
        init = init_override(cell)
        if init and (len(init) < (1 << width) or not set(init) <= {"0", "1", "x", "z"}):
            yield name


def lut_connections(cells):
    """Yield each output bit, its input bits in INIT order and its table."""
    for name, cell in cells.items():
        width = LUT_INPUTS.get(cell["type"])
        if width is None:
            continue
        pins = cell["connections"]
        if positional := sorted(key for key in pins if key.startswith("$")):
            raise ValueError(f"{cell['type']} {name} gives pin {positional[0]} by position: "
                             "connect every LUT pin by name")
        dual = cell["type"] == "GTP_LUT6D"
        pin_names = ["Z", "Z5"] if dual else ["Z"]
        pin_names.extend(f"I{i}" for i in range(width))
        if extra := pins.keys() - set(pin_names):
            raise ValueError(f"{cell['type']} {name} has an unknown pin {min(extra)}")
        z = single_bit(pins, "Z")
        z5 = single_bit(pins, "Z5") if dual else None
        inputs = tuple(single_bit(pins, f"I{i}") for i in range(width))
        init = lut_table(cell, width)
        if dual and any(type(bit) is int and bit in inputs for bit in (z, z5)):
            raise ValueError(f"GTP_LUT6D {name} connects an output to its own input")
        wires = [bit for bit in inputs if type(bit) is int]
        if dual and len(wires) != len(set(wires)) and set(init) <= {"0", "1"}:
            z_support = set(supported_inputs(inputs, init))
            if z_support.isdisjoint(supported_inputs(inputs[:5], init[-32:])):
                raise ValueError(f"GTP_LUT6D {name} has no common input after tied inputs are accounted for")
        if type(z) is int:
            yield z, inputs, init
        if type(z5) is int:
            yield z5, inputs[:5], init[-32:]


def supported_inputs(inputs, init):
    """Logical dependencies of a LUT after accounting for tied pins and constants."""
    fixed, varying = 0, {}
    for index, bit in enumerate(inputs):
        if bit == "1":
            fixed |= 1 << index
        elif bit != "0":
            key = bit if type(bit) is int else ("open", index)
            varying[key] = varying.get(key, 0) | (1 << index)
    size = 1 << len(inputs)
    table = init[-size:].rjust(size, "0")[::-1]
    rows = [fixed]
    for mask in varying.values():
        rows += [row | mask for row in rows]
    for bit, mask in varying.items():
        if type(bit) is int and any({table[row], table[row ^ mask]} == {"0", "1"} for row in rows):
            yield bit


def lut_depth(cells):
    """Maximum combinational LUT level. Primary and non-LUT sources start at zero."""
    dual_outputs = {single_bit(cell["connections"], pin)
                    for cell in cells.values() if cell["type"] == "GTP_LUT6D"
                    for pin in ("Z", "Z5")}
    parents = {}
    for output, inputs, init in lut_connections(cells):
        wires = tuple(bit for bit in inputs if type(bit) is int)
        if len(inputs) == 1 and (not wires or init not in ("01", "10")):
            # A constant LUT1 has no signal path. Buffers and inverters do.
            continue
        if not wires and all(pin is None for pin in inputs):
            # The contest counts an explicit constant pin on a wider LUT,
            # but a cell with every input omitted has no incoming arc.
            continue
        if output in dual_outputs:
            # Z and Z5 have separate truth tables. Vary positions independently
            # for timing, even when multiple pins connect to the same wire.
            positions = tuple(i if type(bit) is int else bit for i, bit in enumerate(inputs))
            wires = tuple(inputs[i] for i in supported_inputs(positions, init))
        parents.setdefault(output, []).extend(wires)

    graph = TopologicalSorter(parents)
    try:
        graph.prepare()
    except CycleError:
        # An unused pin may create structural feedback. Resolve only the
        # blocked portion with the actual functions, including tied pins.
        blocked = set(parents)
        while ready := graph.get_ready():
            graph.done(*ready)
            blocked.difference_update(ready)
        for bit in blocked:
            parents[bit].clear()
        for output, inputs, init in lut_connections(cells):
            if output in blocked:
                parents[output].extend(supported_inputs(inputs, init))
        graph = TopologicalSorter(parents)
        try:
            graph.prepare()
        except CycleError:
            raise ValueError("output contains a combinational loop through LUTs") from None

    levels = {}
    while ready := graph.get_ready():
        for bit in ready:
            if bit in parents:
                levels[bit] = 1 + max((levels.get(pin, 0) for pin in parents[bit]), default=0)
        graph.done(*ready)
    return max(levels.values(), default=0)


def lut_problem(cells, metrics=None):
    try:
        level = lut_depth(cells)
    except ValueError as exc:
        return str(exc)
    if metrics is not None:
        metrics["max_level"] = level
    return None


def mapping_cost(native, level):
    """Keep the contest resource counts and charge any longer LUT1 path."""
    if level <= native["max_level"]:
        return native
    # floor((level / 20 + 1) * luts * 10 + pins), with exact integer arithmetic.
    cost = (level + 20) * native["num_of_luts"] // 2 + native["num_of_pins"]
    return dict(native, max_level=level, cost=cost)


def named_fields(fields, order):
    positional = {f"${index}": name for index, name in enumerate(order, 1)}
    return {positional.get(name, name): value for name, value in fields.items()}


def parameter_values(cell, defaults):
    params = defaults | named_fields(cell.get("parameters", {}), tuple(defaults))
    width = LUT_INPUTS.get(cell["type"])
    if width is not None:
        params.pop("$1", None)
        params["INIT"] = lut_table(cell, width)
    return {name: (value.lstrip("0") or "0") if value and set(value) <= {"0", "1"} else value
            for name, value in params.items()}


def primitive_connections(cell, order):
    pins = named_fields(cell["connections"], order)
    return {name: bits for name, bits in pins.items() if bits or name not in order}


def indexed_bits(net):
    """`{index in the vector: bit}` of a net as yosys wrote it to JSON."""
    bits, low, upto = net["bits"], net.get("offset", 0), net.get("upto", 0)
    return {(low + len(bits) - 1 - position if upto else low + position): bit for position, bit in enumerate(bits)}


def primitive_problem(source, mapped, libraries):
    """Check the original primitive's parameters and actual signal connection."""
    original_cells = {name: cell for name, cell in source.get("cells", {}).items()
                      if cell["type"].startswith("GTP_")}
    if not original_cells:
        return None
    original_bits = {bit for cell in original_cells.values()
                     for pin in cell["connections"].values() for bit in pin if type(bit) is int}
    mapped_names = mapped.get("netnames", {})
    equivalent = {bit: set() for bit in original_bits}
    for name, net in source.get("netnames", {}).items():
        if name in mapped_names:
            # A bit is paired by its index in the vector, not by its place in the list: the lists run from the least
            # significant end, and a vector the output declares wider keeps the pin's bit under its own name
            # (`wire [1:1] bus` in the input, `wire [1:0] bus` in the output: `bus[1]` is the second of the two).
            mapped_bits = indexed_bits(mapped_names[name])
            for index, old_bit in indexed_bits(net).items():
                if old_bit in equivalent and index in mapped_bits:
                    equivalent[old_bit].add(mapped_bits[index])

    for name, original in original_cells.items():
        kind = original["type"]
        current = mapped.get("cells", {}).get(name)
        if current is None or current["type"] != kind:
            if kind == "GTP_GRS":
                return f"original GTP_GRS {name} is missing or has changed type"
            continue  # native score reports name or type changes for other primitives
        library = libraries.get(kind, {})
        defaults = library.get("parameter_default_values", {})
        if parameter_values(original, defaults) != parameter_values(current, defaults):
            return f"parameters of original {kind} {name} have changed"

        order = tuple(library.get("ports", {}))
        original_pins = primitive_connections(original, order)
        mapped_pins = primitive_connections(current, order)
        if original_pins.keys() != mapped_pins.keys():
            return f"connections of original {kind} {name} have changed"
        for pin, old_bits in original_pins.items():
            new_bits = mapped_pins[pin]
            if len(old_bits) != len(new_bits) or any(
                new not in equivalent[old] if type(old) is int else old != new
                for old, new in zip(old_bits, new_bits)
            ):
                return f"connection {pin} of original {kind} {name} has changed"
    return None
