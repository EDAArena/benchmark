#!/usr/bin/env python3
"""Independent implementation of the published benchmark statement's p03 rules."""
import argparse, json, os, sys
from collections import defaultdict


def read_info(p):
    rows = []
    for ln in open(p):
        w = ln.split()
        if len(w) >= 2:
            rows.append((w[0], int(w[1]), [int(x) for x in w[2:10]]))
    return rows


def read_are(p):
    res = {}
    for ln in open(p):
        w = ln.split()
        if len(w) >= 2:
            res[w[0]] = [int(x) for x in w[1:9]]
    return res


def read_net(p):
    nets = []
    for ln in open(p):
        w = ln.split()
        if len(w) >= 2:
            nets.append((w[0], int(w[1]), w[2:]))
    return nets


def read_topo(p):
    lines = [ln.split() for ln in open(p) if ln.strip()]
    return int(lines[0][0]), [tuple(x[:2]) for x in lines[1:] if len(x) >= 2]


def read_solution(p):
    out = defaultdict(list)
    for ln in open(p):
        ln = ln.strip()
        if not ln or ":" not in ln:
            continue
        fid, rest = ln.split(":", 1)
        for tok in rest.split():
            out[fid.strip()].append(tok)
    return out


def bfs(adj, s):
    if s not in adj:
        return {s: 0}
    dist, q = {s: 0}, [s]
    while q:
        nxt = []
        for u in q:
            for v in adj[u]:
                if v not in dist:
                    dist[v] = dist[u] + 1
                    nxt.append(v)
        q = nxt
    return dist


def audit(case_dir, sol_path):
    info = read_info(os.path.join(case_dir, "design.info"))
    are = read_are(os.path.join(case_dir, "design.are"))
    nets = read_net(os.path.join(case_dir, "design.net"))
    maxhop, edges = read_topo(os.path.join(case_dir, "design.topo"))
    sol = read_solution(sol_path)

    fpgas = [f for f, _, _ in info]
    cap = {f: rm for f, _, rm in info}
    max_io = {f: io for f, io, _ in info}

    adj = defaultdict(set)
    for a, b in edges:
        adj[a].add(b)
        adj[b].add(a)
    fdist = {f: bfs(adj, f) for f in fpgas}

    problems = defaultdict(list)
    hosts = defaultdict(set)
    replicas = defaultdict(set)
    originals = defaultdict(list)
    for fid, toks in sol.items():
        if fid not in cap:
            problems["unknown_fpga"].append(fid)
            continue
        for tok in toks:
            node = tok.removesuffix("*")
            hosts[node].add(fid)
            if tok.endswith("*"):
                # The contest binary keeps each node's replica FPGAs in a set:
                # a name repeated on one FPGA line is one copy there.
                replicas[node].add(fid)
            else:
                # Every unmarked listing counts; the binary exits on the second.
                originals[node].append(fid)
    for node in hosts:
        if len(originals[node]) != 1:
            problems["original_count"].append((node, len(originals[node])))

    # (2) presence
    missing = [n for n in are if n not in hosts]
    if missing:
        problems["missing_nodes"] = missing[:20]
    unknown = [n for n in hosts if n not in are]
    if unknown:
        problems["unknown_nodes"] = unknown[:20]

    # (1) resources: the unmarked copy on its FPGA and each distinct replica
    # FPGA, added separately as the contest binary does
    for f in fpgas:
        use = [0] * 8
        placed = [n for n, home in originals.items() if f in home]
        placed += [n for n, where in replicas.items() if f in where]
        for node in placed:
            r = are.get(node)
            if r:
                for i in range(8):
                    use[i] += r[i]
        over = [i for i in range(8) if use[i] > cap[f][i]]
        if over:
            problems["resource"].append(dict(fpga=f, types=over,
                                             use=use, cap=cap[f]))

    ext = dict.fromkeys(fpgas, 0)
    thd = worst = 0
    over_nets = []
    for src, weight, sinks in nets:
        if len(originals.get(src, ())) != 1:
            continue  # missing or ambiguous originals already invalidate the output
        home = originals[src][0]
        external_receivers = {f for node in sinks for f in hosts.get(node, ())} - hosts[src]
        if external_receivers:
            ext[home] += weight
        for receiver in external_receivers:
            ext[receiver] += weight
            distance = fdist[home].get(receiver)
            if distance is None:
                problems["unreachable_receiver"].append((src, receiver))
                continue
            thd += weight * distance
            worst = max(worst, distance)
            if distance > maxhop:
                over_nets.append(dict(src=src, receiver=receiver, weight=weight, hop=distance))

    for f in fpgas:
        if ext[f] > max_io[f]:
            problems["max_io"].append(dict(fpga=f, external=ext[f], limit=max_io[f]))

    if over_nets:
        problems["max_hop"] = over_nets[:20]

    return dict(
        nodes=len(are), nets=len(nets), fpgas=len(fpgas), max_hop=maxhop,
        max_hop_used=worst, thd=thd if not problems else None, external_by_fpga=ext,
        replicated_nodes=sum(1 for v in hosts.values() if len(v) > 1),
        max_external=max(ext.values()) if ext else 0,
        spec_constraint_valid=not problems,
        violations={k: (len(v) if isinstance(v, list) else v)
                    for k, v in problems.items()},
        detail={k: v for k, v in problems.items()},
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("case_dir")
    ap.add_argument("solution")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = audit(a.case_dir, a.solution)
    if a.json:
        json.dump(r, sys.stdout, indent=1, ensure_ascii=False)
        print()
        return 0 if r["spec_constraint_valid"] else 1
    print(f"nodes {r['nodes']}  nets {r['nets']}  FPGAs {r['fpgas']}  "
          f"max_hop limit {r['max_hop']}  used {r['max_hop_used']}")
    print(f"replicated nodes {r['replicated_nodes']}  "
          f"max external {r['max_external']}")
    print(f"spec_constraint_valid: {r['spec_constraint_valid']}")
    for k, v in r["detail"].items():
        print(f"  {k}: {v if not isinstance(v, list) else v[:3]}")
    return 0 if r["spec_constraint_valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
