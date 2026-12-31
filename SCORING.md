# Scoring

**Zero matches the public reference. Positive scores exceed it. Negative scores fall below it.** A negative score can still describe a legal design that improves its starting point.

## Original contest results

The task statement defines the optimization objective, eligibility checks and tie rules. Some contests award points based on the other entrants. For comparisons across tasks, EDA Arena uses a fixed reference and the engineering measurements specified in each task's scoring rule.

## Relative scores

The overall leaderboard measures the size of the improvement. For each design we select the best documented result under the task’s engineering objective from contest entries, published studies and reproduced EDA workflows. These may include expert workflows using language models. We take jointly optimized quantities from one solution. Where only an aggregate result is public, the comparison uses the published task total.

The task's `scoring.json` records its comparison rule, reference, units, case weights and any timing or resource baselines. These values stay fixed as participants change. The measurement adapter extracts the corresponding engineering quantities from standard verdicts. [Measurement extraction](runtime/measurements.py)

For a positive reference cost $r$ and measured cost $x$, write $d=(x-r)/r$. The score in points is

$$
g(x,r)=
\begin{cases}
-100d & d\leq 0.5,\\
-100+25/d & d>0.5.
\end{cases}
$$

The linear region measures percentage cost reduction. For large regressions the curve approaches −100 smoothly, preserving differences between finite costs. A zero reference cost earns zero for matching it and −100 for a positive cost.

For higher-is-better measurements with fixed scale $b$, the score is $\max(-100,100(x-r)/b)$. Tasks with multiple objectives apply their declared priority, weighted changes or feasible frontier. The placement task compares wirelength, power and timing against the same starting layout. Fault testing gives detection priority before comparing vector counts. [Placement](tasks/iccad2025_pc/scoring.json) · [Fault testing](tasks/combinational_stuck_at_atpg/scoring.json)

For dual-output LUT mapping, the organizer’s costs normalize the 17 design scores. The public reference combines 13 verified Yosys netlists with four organizer mappings. Subtract its full-precision contest score (about 114.9 points) from the solver’s contest score to obtain the relative score. [Scoring rule](tasks/cpipc2025_p04/scoring.json) · [Mapper](https://github.com/Erich-cao/EDA_Project/tree/032fa340c3883618240192d8c2fc82b3ed8cf1fe)

For ISPD 2005 placement, each design uses the shortest legal HPWL among archived contest placements and a single-core rerun of RePlAce 1.0.1 with NTUplace3. On `bigblue3`, NTUplace3 legalizes and refines the mixed-size global placement directly. The one-hour limit per design covers both stages. [RePlAce release](https://github.com/The-OpenROAD-Project/RePlAce/releases/tag/1.0.1) · [Placement references](tasks/ispd2005/scoring.json)

For ISPD 2006 placement, the eight targets are RePlAce-ds density-scaled HPWL values from the ISPD column of Table V. The authors used the same density targets and contest scripts. The reference uses a neutral CPU adjustment in the contest comparison because the machines differ. Each reference sample records the scaled wirelength in `gainValue`. [RePlAce, Tables IV–V](https://vlsicad.ucsd.edu/Publications/Journals/j126.pdf#page=11)

For ISPD 2009 clock synthesis, five latency ranges come from DMSTSS and two from Contango. The authors simulated the trees. Each design keeps the same source’s CPU time and total capacitance derived from its rounded percentage of the contest limit. Only the latency range enters the relative score. [DMSTSS, Table IV](https://cseweb.ucsd.edu/~jlu/papers/dmst-aspdac10/paper.pdf#page=7) · [Contango, Table IV](https://web.eecs.umich.edu/~imarkov/pubs/conf/date10-contango.pdf#page=6)

A confirmed solver failure retains the design's weight. Its contribution follows the declared fallback or failure penalty. Tasks that require a complete design set apply their eligibility rule at that level. A missing or inconclusive judge verdict leaves the evaluation pending.

## Aggregation

Within each task the rule fixes the comparison unit and whether to aggregate costs before computing the change. The leaderboard takes the weighted arithmetic mean of unrounded task scores. Each of the five domains has equal total weight. Closely related variants share weight. A comparison on a subset renormalizes the weights of the common tasks. [Edition weights](edition.json)

Each complete run stores its measurements in `result.json`. When a task scores both development and held-out cases, its segment scores apply the same rule within each group. Local leaderboard comparisons reject duplicate model–task results and incomplete tasks. [Scoring implementation](https://github.com/EDAArena/framework/blob/main/src/edaarena/scoring.py)
