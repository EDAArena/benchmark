"""Use the ATPG judge and its verdict handling for every scoring case."""

from judges.combinational_stuck_at_atpg import case_verdict

# The audit probes use these to exercise the same program and construct fixtures.
JUDGE_PY = case_verdict.JUDGE_PY
_netlist_primary_inputs = case_verdict._netlist_primary_inputs
score = case_verdict.score
