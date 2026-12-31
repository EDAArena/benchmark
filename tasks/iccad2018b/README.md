# Obstacle-Aware On-Track Bus Routing

## Development and scoring

Develop on `example_1` and `example_2`. Connect the pins of each bit and
preserve bus topology and bit ordering. Minimize the sum of
`CR + CP` over all cases. `CR` is routing cost and `CP` comprises the
spacing and failed-bus penalties. This evaluation uses four designs from
the eight-design final set.

The offline input/output reference is `/devtask/docs/FORMAT.md`.

`example_1` has one bus of three bits on two layers, 34 tracks and 17
obstacles in a 1000 by 1000 area. `example_2` has five buses of 16 to 32
bits, five layers, 7,592 tracks and about 1,500 obstacles. A fully valid
output may not exist on `example_2`.

## Submission and execution

Provide an executable `submit` and its required local files. Invocation is `./submit INPUT_PATH OUTPUT_PATH`. Read the supplied input and write the complete routing as a nonempty regular file at the supplied output path. The artifact is named `routing.out`. Resolve helper files relative to your executable, since the working directory is `/sub` (read-only). Inputs and submission files are read-only; use `/tmp` for scratch files.

The solver time limit is **3,600 seconds** per case (wall time).
At the limit, the platform stops the solver and evaluates the output
already written. `./devscore` applies the same solver limit.

The solver has **128 GiB RAM** and **4 CPU cores** per case.
The CPU count is a
quota: the container still reports the host's processors, so set your thread count
explicitly.
If `./submit` exits early, it must return status 0. A missing file fails the case.
An evaluation failure caused by
the output makes the case `INVALID`. An unrelated evaluation failure leaves
the case unscored. The input's `RUNTIME` field is metadata.

## Development feedback

Run `./devscore ./submit --case example_1`, or `--case example_2` for the second
development case. Development feedback and final scoring use `eval_1.0-a8/eval`. Exit
codes are 0 for `VALID`, 1 for submission failure, and 2 when development feedback
gives no verdict. Development feedback gives no verdict when evaluation fails for
reasons unrelated to your output. `./devscore` waits for the verdict. The JSON verdict
includes routing cost and per-bus `Cw`, `Cs` and `Cc` terms when available.

## Scoring and legality

List each declared bus and bit exactly once, using the names in the input. List each bit under its declared bus. Each `PATH` count must equal the number of wires and vias in that block. Every bit must connect all its pins, and its wires must follow the layer direction and lie on tracks that support the bus width. A bus's traced bits must have the same wire count, layer sequence and directions. A T-junction in a segment must occur for all its bits. In each segment, bit order must match or reverse the order at the pins. A valid output receives `routing_cost`: the routing cost `CR` plus `DELTA` for each spacing violation plus `EPSILON` for each bus that does not route.

**Connectivity and pin access.** A wire joins a pin or another wire of its bit when their shapes touch or overlap. A single via joins a wire only when its point lies on the wire's centre line within the wire's extent. A via joins a pin when its point is inside the pin or on its edge. A via stack joins a terminal wire when its point lies inside or on the wire rectangle. To leave a pin on a neighbouring layer, place a via in the pin and start the wire on a track of that layer. Stacked vias cross several layers and need no track on the layers they pass.

**Spacing.** A wire occupies its centre line expanded by half the bus width of its layer. That rectangle must keep at least the layer spacing from the wire rectangles and the pin rectangles of other bits (other bits of the same bus included), from obstacles on the same layer and from the design boundary. A via is a point. Keep it outside the wire rectangles of other bits: a via inside a wire rectangle of another bit is a spacing violation, each pair of a via and a wire counted once. The obstacle and pin clearance requirements apply to wires.

**Cost.** For a routed bus with `NB` bits, a segment is the group of wires, one per bit, met at the same step when the bits are traced from a pin group; its span is the distance between the centre lines of its outermost wires. `Cw` is the mean over the bits of (total length of the bit's wires) divided by (half-perimeter of the bounding box of the bit's pins). `Cs` is the bus's segment count divided by 3. `Cc` is the mean over the segments of `(span + W) / (W + (S + W)*(NB - 1))`, where `S` and `W` are the layer spacing and the bus width on the segment's layer; a one-bit bus has `Cc = 1`. For legal routing, minimize the sum over all buses of `ALPHA*Cw + BETA*Cs + GAMMA*Cc`, with the coefficients from the input header. `EPSILON` (from the input header) is charged for each bus that does not route. `DELTA` (from the input header) is charged for each spacing violation.

## Development resources and delivery checks

Keep a runnable `./submit` in `/work` while improving it. Run `./smoke-submit .` to try a relocated read-only launch and confirm output on a development input.

The final solver has no `/work` or `/devtask`. It runs on the same toolchain as this container (Python 3.11, GCC/G++ 14, Make and Perl, no third-party Python packages). Package what your solver needs relative to the executable. Write output to the provided path; use its writable parent or `/tmp` for scratch.
