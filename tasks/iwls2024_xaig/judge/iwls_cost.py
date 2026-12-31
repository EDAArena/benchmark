"""Count a decoded, equivalent circuit with the benchmark's pinned ABC."""
from pathlib import Path
import re
import subprocess
import tempfile


def abc_command():
    return ["/eda-judge-tools/bin/yosys-abc"]


def graph_cost(binary, *, xaig):
    # Give ABC only the verified graph. Arbitrary AIGER comment bytes are not
    # part of the circuit, and ABC can interpret them as binary extensions.
    commands = "&read circuit.aig; " + ("&st -m -L 1; &ps -m" if xaig else "&ps")
    with tempfile.TemporaryDirectory(prefix="iwls-cost-") as directory:
        (Path(directory) / "circuit.aig").write_bytes(binary)
        run = subprocess.run([*abc_command(), "-s", "-c", commands], cwd=directory,
                             capture_output=True, text=True, errors="replace")
    text = re.sub(r"\x1b\[[0-9;]*m", "", run.stdout)
    label = "nod" if xaig else "and"
    count = re.search(rf"\b{label}\s*=\s*(\d+)\s+lev\s*=\s*(\d+)", text)
    if run.returncode or not count:
        raise ValueError("ABC returned no graph size")
    area, depth = map(int, count.groups())
    gates = {"and_gates": area, "xor_gates": 0}
    if xaig and area:
        stats = re.search(r"xor\s*=\s*(\d+).*mux\s*=\s*(\d+).*and\s*=\s*(\d+).*obj\s*=\s*(\d+)", text)
        if not stats:
            raise ValueError("ABC returned no XOR/AND statistics")
        xors, muxes, ands, total = map(int, stats.groups())
        if muxes or xors + ands != area or total != area:
            raise ValueError("inconsistent ABC XOR/AND statistics")
        gates = {"and_gates": ands, "xor_gates": xors}
    return dict(area=area, depth=depth, **gates)
