#!/usr/bin/env python3
"""Self-contained LEF/DEF 5.8 legality verifier and scorer for ICCAD 2017 Problem C
(Multi-Deck Standard Cell Legalization).
"""
from bisect import bisect_left, bisect_right
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys

VALID_ORIENTS = ("N", "W", "S", "E", "FN", "FW", "FS", "FE")
STDCELL_ORIENTS = ("N", "S", "FN", "FS")


def oriented_size(w: int, h: int, ori: str) -> tuple[int, int]:
    if ori in ("N", "S", "FN", "FS"):
        return w, h
    if ori in ("W", "E", "FW", "FE"):
        return h, w
    raise ValueError(f"Unknown orientation: {ori}")


def transform_rect(
    xl: int, yl: int, xh: int, yh: int, w: int, h: int, px: int, py: int, ori: str
) -> tuple[int, int, int, int]:
    """Transform rectangle [xl, xh] x [yl, yh] inside [0, w] x [0, h] macro to placed DBU coords."""
    if ori == "N":
        return px + xl, py + yl, px + xh, py + yh
    if ori == "S":
        return px + (w - xh), py + (h - yh), px + (w - xl), py + (h - yl)
    if ori == "FN":
        return px + (w - xh), py + yl, px + (w - xl), py + yh
    if ori == "FS":
        return px + xl, py + (h - yh), px + xh, py + (h - yl)
    if ori == "W":
        return px + (h - yh), py + xl, px + (h - yl), py + xh
    if ori == "E":
        return px + yl, py + (w - xh), px + yh, py + (w - xl)
    if ori == "FW":
        return px + yl, py + xl, px + yh, py + xh
    if ori == "FE":
        return px + (h - yh), py + (w - xh), px + (h - yl), py + (w - xl)
    raise ValueError(f"Unknown orientation: {ori}")


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    s = sorted(intervals)
    merged = [s[0]]
    for xl, xh in s[1:]:
        if xl <= merged[-1][1]:
            if xh > merged[-1][1]:
                merged[-1] = (merged[-1][0], xh)
        else:
            merged.append((xl, xh))
    return merged


def interval_contained(merged: list[tuple[int, int]], xl: int, xh: int) -> bool:
    if not merged:
        return False
    idx = bisect_right(merged, (xl, 10**18)) - 1
    if idx < 0:
        return False
    return merged[idx][0] <= xl and xh <= merged[idx][1]


def fence_row_slices(rectangles, bottom, top):
    """All horizontal slices must cover the cell, including partial-height strips."""
    edges = {bottom, top}
    for _, low, _, high in rectangles:
        edges.add(max(bottom, low))
        edges.add(min(top, high))
    levels = sorted(edges)
    return [merge_intervals([(x0, x1) for x0, y0, x1, y1 in rectangles if y0 <= low and high <= y1])
            for low, high in zip(levels, levels[1:])]


def interval_overlaps_interior(merged: list[tuple[int, int]], xl: int, xh: int) -> bool:
    if not merged or xl >= xh:
        return False
    idx = bisect_right(merged, (xl, 10**18)) - 1
    if idx >= 0 and merged[idx][1] > xl:
        return True
    idx2 = idx + 1
    if idx2 < len(merged) and merged[idx2][0] < xh:
        return True
    return False


def parse_constraints(path: Path) -> tuple[float, float | None]:
    max_util = 1.0
    max_move = None
    text = path.read_text(encoding="utf-8", errors="replace")
    for tok in text.split():
        if tok.startswith("maximum_utilization="):
            val = tok.split("=", 1)[1].rstrip("%")
            max_util = float(val) / 100.0
        elif tok.startswith("maximum_movement="):
            val = tok.split("=", 1)[1]
            if val.endswith("rows"):
                val = val[:-4]
            max_move = float(val)
    return max_util, max_move


def parse_tech_lef(path: Path) -> tuple[int, dict[str, tuple[float, float]], dict[tuple[int, int], float]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    m_u = re.search(r"DATABASE\s+MICRONS\s+(\d+)", text)
    lef_units = int(m_u.group(1)) if m_u else 1000
    sites: dict[str, tuple[float, float]] = {}
    for m in re.finditer(r"SITE\s+(\S+)(.*?)END\s+\1", text, re.S):
        sname = m.group(1)
        msz = re.search(r"SIZE\s+([\d.]+)\s+BY\s+([\d.]+)", m.group(2))
        if msz:
            sites[sname] = (float(msz.group(1)), float(msz.group(2)))
    edge_spacing_um: dict[tuple[int, int], float] = {}
    for m in re.finditer(r"EDGETYPE\s+(\d+)\s+(\d+)\s+([\d.]+)", text):
        t1, t2, d = int(m.group(1)), int(m.group(2)), float(m.group(3))
        edge_spacing_um[(t1, t2)] = d
        edge_spacing_um[(t2, t1)] = d
    return lef_units, sites, edge_spacing_um


def parse_cell_lef(path: Path, dbu_per_micron: int) -> dict[str, dict]:
    text = path.read_text(encoding="utf-8", errors="replace")
    macros: dict[str, dict] = {}
    parts = re.split(r"(?m)^\s*MACRO\s+(\S+)\s*$", text)
    # parts: [prefix, name1, body1, name2, body2, ...]
    for idx in range(1, len(parts), 2):
        mname = parts[idx]
        body = parts[idx + 1]
        end_m = re.search(rf"(?m)^\s*END\s+{re.escape(mname)}\b", body)
        if end_m:
            body = body[: end_m.start()]
        m_cls = re.search(r"CLASS\s+(\S+)", body)
        cls_type = m_cls.group(1) if m_cls else "CORE"
        m_sz = re.search(r"SIZE\s+([\d.]+)\s+BY\s+([\d.]+)", body)
        if not m_sz:
            continue
        w = int(round(float(m_sz.group(1)) * dbu_per_micron))
        h = int(round(float(m_sz.group(2)) * dbu_per_micron))

        edge_l, edge_r = 0, 0
        m_el = re.search(r"EDGETYPE\s+LEFT\s+(\d+)", body)
        m_er = re.search(r"EDGETYPE\s+RIGHT\s+(\d+)", body)
        if m_el:
            edge_l = int(m_el.group(1))
        if m_er:
            edge_r = int(m_er.group(1))

        pins: dict[str, list[tuple[str, int, int, int, int]]] = {}
        pin_parts = re.split(r"(?m)^\s*PIN\s+(\S+)\s*$", body)
        for pidx in range(1, len(pin_parts), 2):
            pname = pin_parts[pidx]
            pbody = pin_parts[pidx + 1]
            pend = re.search(rf"(?m)^\s*END\s+{re.escape(pname)}\b", pbody)
            if pend:
                pbody = pbody[: pend.start()]
            cur_layer = ""
            prects: list[tuple[str, int, int, int, int]] = []
            for line in pbody.splitlines():
                ls = line.strip()
                if ls.startswith("LAYER "):
                    cur_layer = ls.split()[1].rstrip(";")
                elif ls.startswith("RECT "):
                    toks = ls.replace(";", " ").split()
                    # RECT xl yl xh yh
                    xl = int(round(float(toks[1]) * dbu_per_micron))
                    yl = int(round(float(toks[2]) * dbu_per_micron))
                    xh = int(round(float(toks[3]) * dbu_per_micron))
                    yh = int(round(float(toks[4]) * dbu_per_micron))
                    prects.append((cur_layer, min(xl, xh), min(yl, yh), max(xl, xh), max(yl, yh)))
            pins[pname] = prects

        obs_m1: list[tuple[int, int, int, int]] = []
        m_obs = re.search(r"(?m)^\s*OBS\b(.*?)^\s*END\s*$", body, re.S)
        if m_obs:
            cur_layer = ""
            for line in m_obs.group(1).splitlines():
                ls = line.strip()
                if ls.startswith("LAYER "):
                    cur_layer = ls.split()[1].rstrip(";")
                elif ls.startswith("RECT ") and cur_layer in ("metal1", "METAL1", "LAYER1"):
                    toks = ls.replace(";", " ").split()
                    xl = int(round(float(toks[1]) * dbu_per_micron))
                    yl = int(round(float(toks[2]) * dbu_per_micron))
                    xh = int(round(float(toks[3]) * dbu_per_micron))
                    yh = int(round(float(toks[4]) * dbu_per_micron))
                    obs_m1.append((min(xl, xh), min(yl, yh), max(xl, xh), max(yl, yh)))

        macros[mname] = {
            "class": cls_type,
            "w": w,
            "h": h,
            "edge_l": edge_l,
            "edge_r": edge_r,
            "pins": pins,
            "obs_m1": obs_m1,
        }
    return macros


def _parse_def_components_from_file(path: Path) -> tuple[dict, list[tuple[str, str, bool, int, int, str]]]:
    """Fast line-streaming DEF header & COMPONENTS parser."""
    meta = {
        "design": None,
        "units": None,
        "diearea": None,
        "rows_count": 0,
        "comp_decl": None,
        "pins_decl": None,
        "snet_decl": None,
        "nets_decl": None,
        "regions_decl": 0,
        "groups_decl": 0,
        "blockages_decl": 0,
        "has_end_design": False,
        "has_end_components": False,
        "has_end_nets": False,
    }
    comps: list[tuple[str, str, bool, int, int, str]] = []
    comp_re = re.compile(
        r"^-\s+(\S+)\s+(\S+).*?\+\s+(FIXED|PLACED|COVER|UNPLACED)"
        r"(?:\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+(\S+))?\s*;$"
    )
    in_comp = False
    stmt_buf: list[str] = []
    immutable = hashlib.sha256()
    attributes = {}

    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            if "#" in raw:
                raw = raw.split("#", 1)[0]
            s = raw.strip()
            if not s:
                continue
            if in_comp:
                if s == "END COMPONENTS":
                    if stmt_buf:
                        raise ValueError("Unclosed component statement before END COMPONENTS")
                    in_comp = False
                    meta["has_end_components"] = True
                    continue
                stmt_buf.append(s)
                if s.endswith(";"):
                    full = " ".join(stmt_buf)
                    stmt_buf.clear()
                    m = comp_re.match(full)
                    if not m:
                        raise ValueError(f"Malformed COMPONENT entry: {full[:160]}")
                    cid, mname, status, xs, ys, ori = m.groups()
                    attributes[cid] = tuple(full[:m.end(3)].split())
                    if status == "UNPLACED" or xs is None or ys is None or ori is None:
                        raise ValueError(f"Unplaced component {cid} in DEF")
                    if ori not in VALID_ORIENTS:
                        raise ValueError(f"Invalid orientation {ori!r} on component {cid}")
                    is_fixed = status in ("FIXED", "COVER")
                    comps.append((cid, mname, is_fixed, int(xs), int(ys), ori))
                continue

            immutable.update((" ".join(s.split()) + " ").encode())
            if s.startswith("COMPONENTS "):
                m = re.match(r"^COMPONENTS\s+(\d+)\s*;", s)
                if not m:
                    raise ValueError(f"Malformed COMPONENTS header: {s}")
                meta["comp_decl"] = int(m.group(1))
                in_comp = True
            elif s.startswith("DESIGN "):
                m = re.match(r"^DESIGN\s+(\S+)\s*;", s)
                if m:
                    meta["design"] = m.group(1)
            elif s.startswith("UNITS DISTANCE MICRONS"):
                m = re.search(r"UNITS\s+DISTANCE\s+MICRONS\s+(\d+)", s)
                if m:
                    meta["units"] = int(m.group(1))
            elif s.startswith("DIEAREA"):
                m = re.search(r"DIEAREA\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)\s*\(\s*(-?\d+)\s+(-?\d+)\s*\)", s)
                if m:
                    meta["diearea"] = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
            elif s.startswith("ROW "):
                meta["rows_count"] += 1
            elif s.startswith("PINS "):
                m = re.match(r"^PINS\s+(\d+)\s*;", s)
                if m:
                    meta["pins_decl"] = int(m.group(1))
            elif s.startswith("SPECIALNETS "):
                m = re.match(r"^SPECIALNETS\s+(\d+)\s*;", s)
                if m:
                    meta["snet_decl"] = int(m.group(1))
            elif s.startswith("NETS "):
                m = re.match(r"^NETS\s+(\d+)\s*;", s)
                if m:
                    meta["nets_decl"] = int(m.group(1))
            elif s.startswith("END NETS"):
                meta["has_end_nets"] = True
            elif s.startswith("REGIONS "):
                m = re.match(r"^REGIONS\s+(\d+)\s*;", s)
                if m:
                    meta["regions_decl"] = int(m.group(1))
            elif s.startswith("GROUPS "):
                m = re.match(r"^GROUPS\s+(\d+)\s*;", s)
                if m:
                    meta["groups_decl"] = int(m.group(1))
            elif s.startswith("BLOCKAGES "):
                m = re.match(r"^BLOCKAGES\s+(\d+)\s*;", s)
                if m:
                    meta["blockages_decl"] = int(m.group(1))
            elif s.startswith("END DESIGN"):
                meta["has_end_design"] = True

    meta["immutable"] = immutable.digest()
    meta["attributes"] = attributes
    return meta, comps


def parse_trusted_floorplan(placed_def: Path, site_heights_dbu: dict[str, int]) -> dict:
    """Parse floorplan sections (ROW, PINS, BLOCKAGES, REGIONS, GROUPS, SPECIALNETS) from placed.def."""
    rows = []
    io_pins: dict[str, tuple[str, int, int, int, int, float, float]] = {}
    placement_blockages: list[tuple[int, int, int, int]] = []
    regions: dict[str, list[tuple[int, int, int, int]]] = {}
    groups: list[tuple[str, list[str], str]] = []
    m1_pg_rails: list[tuple[str, int, int, int, int]] = []
    all_snet_stripes: list[tuple[str, int, int, int, int]] = []

    row_re = re.compile(
        r"^ROW\s+(\S+)\s+(\S+)\s+(-?\d+)\s+(-?\d+)\s+(\S+)\s+DO\s+(\d+)\s+BY\s+(\d+)\s+STEP\s+(\d+)\s+(\d+)"
    )
    stripe_re = re.compile(
        r"(?:ROUTED|NEW)\s+(\S+)\s+(\d+)\s+\+\s+SHAPE\s+STRIPE\s+"
        r"\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+\(\s*(\*|-?\d+)\s+(\*|-?\d+)\s*\)\s*$"
    )

    section = None
    buf: list[str] = []
    cur_snet = ""

    with open(placed_def, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            if "#" in raw:
                raw = raw.split("#", 1)[0]
            s = raw.strip()
            if not s:
                continue

            if section is None:
                if s.startswith("ROW "):
                    m = row_re.match(s)
                    if m:
                        rname, sname, ox, oy, rori, nx, ny, sx, sy = m.groups()
                        rows.append({
                            "name": rname,
                            "site": sname,
                            "x0": int(ox),
                            "y0": int(oy),
                            "ori": rori,
                            "nx": int(nx),
                            "ny": int(ny),
                            "sx": int(sx),
                            "sy": int(sy),
                            "h": site_heights_dbu[sname],
                        })
                elif s.startswith("PINS "):
                    section = "PINS"
                    buf.clear()
                elif s.startswith("BLOCKAGES "):
                    section = "BLOCKAGES"
                    buf.clear()
                elif s.startswith("REGIONS "):
                    section = "REGIONS"
                    buf.clear()
                elif s.startswith("GROUPS "):
                    section = "GROUPS"
                    buf.clear()
                elif s.startswith("SPECIALNETS "):
                    section = "SPECIALNETS"
                    cur_snet = ""
                elif s.startswith("NETS "):
                    section = "NETS"
                continue

            if s.startswith(f"END {section}"):
                section = None
                buf.clear()
                continue

            if section == "NETS":
                continue

            if section == "SPECIALNETS":
                if s.startswith("- "):
                    cur_snet = s.split()[1]
                m = stripe_re.search(s.rstrip(";").strip())
                if m and cur_snet:
                    layer, w_s, x1_s, y1_s, x2_s, y2_s = m.groups()
                    w = int(w_s)
                    if w > 0:
                        x1, y1 = int(x1_s), int(y1_s)
                        x2 = x1 if x2_s == "*" else int(x2_s)
                        y2 = y1 if y2_s == "*" else int(y2_s)
                        hw1 = w // 2
                        hw2 = w - hw1
                        if y1 == y2:
                            rect = (min(x1, x2), y1 - hw1, max(x1, x2), y1 + hw2)
                        else:
                            rect = (x1 - hw1, min(y1, y2), x1 + hw2, max(y1, y2))
                        all_snet_stripes.append((layer, rect[0], rect[1], rect[2], rect[3]))
                        if layer in ("metal1", "METAL1"):
                            m1_pg_rails.append((cur_snet.lower(), rect[0], rect[1], rect[2], rect[3]))
                continue

            buf.append(s)
            if not s.endswith(";"):
                continue
            stmt = " ".join(buf)
            buf.clear()

            if section == "PINS":
                # - pname + NET ... + PLACED|FIXED ( px py ) ori + LAYER layer ( xl yl ) ( xh yh ) ;
                mp = re.match(r"^-\s+(\S+)", stmt)
                mpl = re.search(r"\+\s+(?:PLACED|FIXED|COVER)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+(\S+)", stmt)
                ml = re.search(
                    r"\+\s+LAYER\s+(\S+)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)",
                    stmt,
                )
                if mp and mpl and ml:
                    pname = mp.group(1)
                    px, py, pori = int(mpl.group(1)), int(mpl.group(2)), mpl.group(3)
                    player = ml.group(1)
                    xl, yl, xh, yh = int(ml.group(2)), int(ml.group(3)), int(ml.group(4)), int(ml.group(5))
                    # Follow DEF / Cad_Contest_C convention: port box [px+xl, px+xh] x [py+yl, py+yh]
                    bx1, by1 = px + min(xl, xh), py + min(yl, yh)
                    bx2, by2 = px + max(xl, xh), py + max(yl, yh)
                    io_pins[pname] = (player, bx1, by1, bx2, by2, 0.5 * (bx1 + bx2), 0.5 * (by1 + by2))
            elif section == "BLOCKAGES":
                if re.match(r"^-\s+PLACEMENT\b", stmt):
                    for mr in re.finditer(r"RECT\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)", stmt):
                        xl, yl, xh, yh = (int(x) for x in mr.groups())
                        placement_blockages.append((min(xl, xh), min(yl, yh), max(xl, xh), max(yl, yh)))
            elif section == "REGIONS":
                mr_name = re.match(r"^-\s+(\S+)", stmt)
                if mr_name:
                    rname = mr_name.group(1)
                    # Only enforce TYPE FENCE (or default if TYPE FENCE)
                    m_type = re.search(r"\+\s+TYPE\s+(\S+)", stmt)
                    if m_type is None or m_type.group(1) == "FENCE":
                        rects = []
                        for mr in re.finditer(
                            r"\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)", stmt
                        ):
                            xl, yl, xh, yh = (int(x) for x in mr.groups())
                            rects.append((min(xl, xh), min(yl, yh), max(xl, xh), max(yl, yh)))
                        regions[rname] = rects
            elif section == "GROUPS":
                # - gname pat1 pat2 ... + REGION rname ;
                mg = re.match(r"^-\s+(\S+)\s+(.*?)\+\s+REGION\s+(\S+)\s*;$", stmt)
                if mg:
                    gname, pats_str, rname = mg.groups()
                    groups.append((gname, pats_str.split(), rname))

    rows.sort(key=lambda r: r["y0"])
    return {
        "rows": rows,
        "io_pins": io_pins,
        "placement_blockages": placement_blockages,
        "regions": regions,
        "groups": groups,
        "m1_pg_rails": m1_pg_rails,
        "all_snet_stripes": all_snet_stripes,
    }


def evaluate_case(case_dir: str | Path, out_def: str | Path) -> dict:
    case_dir = Path(case_dir)
    out_def = Path(out_def)

    tech_lef = case_dir / "tech.lef"
    cell_lef = case_dir / "cells_modified.lef"
    placed_def = case_dir / "placed.def"
    constraints_file = case_dir / "placement.constraints"

    max_util, max_move_rows = parse_constraints(constraints_file)
    _, sites_um, edge_spacing_um = parse_tech_lef(tech_lef)

    gp_meta, gp_comps = _parse_def_components_from_file(placed_def)
    units = gp_meta["units"]
    if not units or not gp_meta["diearea"]:
        raise RuntimeError(f"Trusted placed.def missing UNITS or DIEAREA in {placed_def}")
    die_lx, die_ly, die_ux, die_uy = gp_meta["diearea"]

    site_heights_dbu = {s: int(round(sh * units)) for s, (_, sh) in sites_um.items()}
    macros = parse_cell_lef(cell_lef, units)
    fp = parse_trusted_floorplan(placed_def, site_heights_dbu)
    rows = fp["rows"]
    if not rows:
        raise RuntimeError(f"Trusted placed.def has no ROW definitions in {placed_def}")
    row_h = rows[0]["h"]
    num_rows = len(rows)
    row_y_to_idx = {r["y0"]: i for i, r in enumerate(rows)}

    edge_spacing_dbu = {k: int(round(v * units)) for k, v in edge_spacing_um.items()}

    # Parse contestant output DEF
    try:
        lg_meta, lg_comps = _parse_def_components_from_file(out_def)
    except Exception as exc:
        return {"ok": False, "error": f"DEF parse error: {exc}"}

    if not lg_meta["has_end_components"] or not lg_meta["has_end_design"]:
        return {"ok": False, "error": "Output DEF is truncated (missing END COMPONENTS or END DESIGN)"}
    if lg_meta["immutable"] != gp_meta["immutable"] or lg_meta["attributes"] != gp_meta["attributes"]:
        return {"ok": False, "error": "Only movable cell positions and orientations may change"}
    if lg_meta["design"] != gp_meta["design"]:
        return {"ok": False, "error": f"DESIGN mismatch: got {lg_meta['design']!r}, expected {gp_meta['design']!r}"}
    if lg_meta["units"] != units:
        return {"ok": False, "error": f"UNITS mismatch: got {lg_meta['units']}, expected {units}"}
    if lg_meta["diearea"] != gp_meta["diearea"]:
        return {"ok": False, "error": f"DIEAREA mismatch: got {lg_meta['diearea']}, expected {gp_meta['diearea']}"}
    if lg_meta["rows_count"] != gp_meta["rows_count"]:
        return {"ok": False, "error": f"ROW count mismatch: got {lg_meta['rows_count']}, expected {gp_meta['rows_count']}"}
    if lg_meta["comp_decl"] != gp_meta["comp_decl"] or len(lg_comps) != len(gp_comps):
        return {
            "ok": False,
            "error": f"Component count mismatch: got {len(lg_comps)} (decl {lg_meta['comp_decl']}), expected {len(gp_comps)}",
        }
    if lg_meta["pins_decl"] != gp_meta["pins_decl"]:
        return {"ok": False, "error": f"PINS header mismatch: got {lg_meta['pins_decl']}, expected {gp_meta['pins_decl']}"}
    if lg_meta["snet_decl"] != gp_meta["snet_decl"]:
        return {"ok": False, "error": "SPECIALNETS header mismatch"}
    if lg_meta["nets_decl"] != gp_meta["nets_decl"] or not lg_meta["has_end_nets"]:
        return {"ok": False, "error": "NETS section missing or count mismatch"}
    if lg_meta["regions_decl"] != gp_meta["regions_decl"] or lg_meta["groups_decl"] != gp_meta["groups_decl"]:
        return {"ok": False, "error": "REGIONS/GROUPS header mismatch"}

    lg_map: dict[str, tuple[str, bool, int, int, str]] = {}
    for cid, mname, is_fixed, lx, ly, lori in lg_comps:
        if cid in lg_map:
            return {"ok": False, "error": f"Duplicate component {cid} in output DEF"}
        lg_map[cid] = (mname, is_fixed, lx, ly, lori)

    def _metal_num(lname: str) -> int:
        m = re.search(r"(\d+)$", lname)
        return int(m.group(1)) if m else 0

    # Precompute macro orientation pin centers, P/G port rects, signal port rects, and edge types
    pin_center_offset: dict[tuple[str, str, str], tuple[float, float]] = {}
    macro_pg_ports: dict[tuple[str, str], list[tuple[str, int, int, int, int]]] = {}
    macro_sig_ports: dict[tuple[str, str], list[tuple[int, int, int, int, int]]] = {}
    macro_edges: dict[tuple[str, str], tuple[int, int]] = {}

    for mname, mdata in macros.items():
        mw, mh = mdata["w"], mdata["h"]
        el, er = mdata["edge_l"], mdata["edge_r"]
        for ori in VALID_ORIENTS:
            if ori in ("N", "FS"):
                macro_edges[(mname, ori)] = (el, er)
            elif ori in ("S", "FN"):
                macro_edges[(mname, ori)] = (er, el)
            else:
                macro_edges[(mname, ori)] = (0, 0)
            pg_list = []
            sig_list = []
            for pname, prects in mdata["pins"].items():
                if not prects:
                    continue
                plower = pname.lower()
                # Overall bbox of pin ports in oriented macro
                txs, tys = [], []
                p_lnum = _metal_num(prects[0][0])
                for layer, xl, yl, xh, yh in prects:
                    rx1, ry1, rx2, ry2 = transform_rect(xl, yl, xh, yh, mw, mh, 0, 0, ori)
                    txs.extend((rx1, rx2))
                    tys.extend((ry1, ry2))
                    if plower in ("vdd", "vss") and layer in ("metal1", "METAL1"):
                        pg_list.append((plower, rx1, ry1, rx2, ry2))
                bx1, bx2 = min(txs), max(txs)
                by1, by2 = min(tys), max(tys)
                pin_center_offset[(mname, ori, pname)] = (0.5 * (bx1 + bx2), 0.5 * (by1 + by2))
                if plower not in ("vdd", "vss") and p_lnum > 0:
                    sig_list.append((p_lnum, bx1, by1, bx2, by2))
            macro_pg_ports[(mname, ori)] = pg_list
            macro_sig_ports[(mname, ori)] = sig_list

    # Precompute fence region intervals per row (intersected with DIEAREA per FAQ #22)
    regions = fp["regions"]
    region_row_intervals = {}
    all_fence_raw: list[list[tuple[int, int]]] = [[] for _ in range(num_rows)]
    for rname, rrects in regions.items():
        per_row: list[list[tuple[int, int]]] = [[] for _ in range(num_rows)]
        for xl, yl, xh, yh in rrects:
            cxl, cxh = max(xl, die_lx), min(xh, die_ux)
            cyl, cyh = max(yl, die_ly), min(yh, die_uy)
            if cxl >= cxh or cyl >= cyh:
                continue
            for ridx, r in enumerate(rows):
                ry0 = r["y0"]
                ry1 = ry0 + r["h"]
                if cyh > ry0 and cyl < ry1:
                    per_row[ridx].append((cxl, cyl, cxh, cyh))
                    all_fence_raw[ridx].append((cxl, cxh))
        region_row_intervals[rname] = [
            fence_row_slices(rects, row["y0"], row["y0"] + row["h"])
            for row, rects in zip(rows, per_row)
        ]
    all_fence_row_intervals = [merge_intervals(iv) for iv in all_fence_raw]

    # Compile group patterns (prefix match fast-path + fnmatch fallback)
    prefix_rules: list[tuple[str, str]] = []
    glob_rules: list[tuple[str, str]] = []
    for _, pats, rname in fp["groups"]:
        if rname not in region_row_intervals:
            continue
        for pat in pats:
            if pat.endswith("*") and "*" not in pat[:-1] and "?" not in pat and "[" not in pat:
                prefix_rules.append((pat[:-1], rname))
            else:
                glob_rules.append((pat, rname))

    def find_cell_region(cid: str) -> str | None:
        for pref, rname in prefix_rules:
            if cid.startswith(pref):
                return rname
        for pat, rname in glob_rules:
            if fnmatch.fnmatchcase(cid, pat):
                return rname
        return None

    # Precompute metal1 P/G rails indexed by row boundary index (plus general list if off-grid)
    boundary_rails: dict[int, list[tuple[str, int, int, int, int]]] = {}
    for net_name, xl, yl, xh, yh in fp["m1_pg_rails"]:
        yc = (yl + yh) // 2
        bidx = int(round((yc - die_ly) / row_h))
        boundary_rails.setdefault(bidx, []).append((net_name, xl, yl, xh, yh))

    # Row occupation lists: (xl, xh, is_fixed_obs, comp_idx, edge_l, edge_r, cid)
    row_occ: list[list[tuple[int, int, bool, int, int, int, str]]] = [[] for _ in range(num_rows)]

    # Fixed obstacles for bin utilization: list of (xl, yl, xh, yh)
    fixed_obs_rects: list[tuple[int, int, int, int]] = []
    for xl, yl, xh, yh in fp["placement_blockages"]:
        cxl, cxh = max(xl, die_lx), min(xh, die_ux)
        cyl, cyh = max(yl, die_ly), min(yh, die_uy)
        if cxl < cxh and cyl < cyh:
            fixed_obs_rects.append((cxl, cyl, cxh, cyh))
        for ridx, r in enumerate(rows):
            if yh > r["y0"] and yl < r["y0"] + r["h"]:
                row_occ[ridx].append((xl, xh, True, -1, 0, 0, "__BLOCKAGE__"))

    # Arrays for fast HPWL & movement calculation
    n_total = len(gp_comps)
    comp_id_to_idx: dict[str, int] = {}
    comp_mname: list[str] = [""] * n_total
    comp_gp_x = [0] * n_total
    comp_gp_y = [0] * n_total
    comp_gp_ori = [""] * n_total
    comp_lg_x = [0] * n_total
    comp_lg_y = [0] * n_total
    comp_lg_ori = [""] * n_total

    sum_disp_by_deck = {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0}
    cnt_by_deck = {1: 0, 2: 0, 3: 0, 4: 0}
    n_movable = 0
    max_disp_rows = 0.0
    mx = max_move_rows if (max_move_rows is not None and max_move_rows > 0) else float(num_rows)
    sum_exceed_mx_rows = 0.0
    n_exceed_mx = 0

    movable_placed_rects: list[tuple[int, int, int, int]] = []

    # Validate each component
    for idx, (cid, mname, gp_fixed, gx, gy, gori) in enumerate(gp_comps):
        comp_id_to_idx[cid] = idx
        if cid not in lg_map:
            return {"ok": False, "error": f"Missing component {cid} in output DEF"}
        lg_mname, lg_fixed, lx, ly, lori = lg_map[cid]
        if lg_mname != mname:
            return {
                "ok": False,
                "error": f"Component {cid} master changed from {mname} to {lg_mname} (resizing/remapping forbidden)",
            }
        if mname not in macros:
            return {"ok": False, "error": f"Component {cid} references unknown LEF macro {mname}"}
        mdata = macros[mname]

        comp_mname[idx] = mname
        comp_gp_x[idx] = gx
        comp_gp_y[idx] = gy
        comp_gp_ori[idx] = gori
        comp_lg_x[idx] = lx
        comp_lg_y[idx] = ly
        comp_lg_ori[idx] = lori

        if gp_fixed:
            if not lg_fixed or (lx, ly, lori) != (gx, gy, gori):
                return {
                    "ok": False,
                    "error": f"FIXED component {cid} modified: got ({lx}, {ly}) {lori} fixed={lg_fixed}, expected ({gx}, {gy}) {gori}",
                }
            # Add fixed macro metal1 OBS (or full bbox if none) to row_occ and fixed_obs_rects
            obs_list = mdata["obs_m1"] if mdata["obs_m1"] else [(0, 0, mdata["w"], mdata["h"])]
            el, er = macro_edges[(mname, lori)]
            for oxl, oyl, oxh, oyh in obs_list:
                rx1, ry1, rx2, ry2 = transform_rect(oxl, oyl, oxh, oyh, mdata["w"], mdata["h"], lx, ly, lori)
                cxl, cxh = max(rx1, die_lx), min(rx2, die_ux)
                cyl, cyh = max(ry1, die_ly), min(ry2, die_uy)
                if cxl < cxh and cyl < cyh:
                    fixed_obs_rects.append((cxl, cyl, cxh, cyh))
                r_start = max(0, (ry1 - die_ly) // row_h - 1)
                r_end = min(num_rows - 1, (ry2 - die_ly) // row_h + 1)
                for ridx in range(r_start, r_end + 1):
                    ry0 = rows[ridx]["y0"]
                    if ry2 > ry0 and ry1 < ry0 + rows[ridx]["h"]:
                        row_occ[ridx].append((rx1, rx2, True, idx, el, er, cid))
            continue

        # Movable standard cell
        if lg_fixed:
            return {"ok": False, "error": f"Movable component {cid} marked FIXED in output DEF"}
        if lori not in STDCELL_ORIENTS:
            return {
                "ok": False,
                "error": f"Movable standard cell {cid} has illegal rotated orientation {lori} (must be N, S, FN, or FS)",
            }

        cw, ch = oriented_size(mdata["w"], mdata["h"], lori)
        # 1. Die boundary check
        if lx < die_lx or lx + cw > die_ux or ly < die_ly or ly + ch > die_uy:
            return {
                "ok": False,
                "error": f"Component {cid} at ({lx}, {ly}) size ({cw}, {ch}) lies outside DIEAREA ({die_lx}, {die_ly})..({die_ux}, {die_uy})",
            }

        # 2. Row & site alignment check
        r0 = row_y_to_idx.get(ly)
        if r0 is None:
            return {"ok": False, "error": f"Component {cid} y={ly} is not aligned to any placement row"}
        if ch % row_h != 0:
            return {"ok": False, "error": f"Component {cid} height {ch} is not a multiple of row height {row_h}"}
        k_decks = ch // row_h
        if r0 + k_decks > num_rows:
            return {"ok": False, "error": f"Component {cid} at row {r0} with {k_decks} decks exceeds top row"}

        for ridx in range(r0, r0 + k_decks):
            r = rows[ridx]
            if r["y0"] != ly + (ridx - r0) * row_h:
                return {"ok": False, "error": f"Component {cid} spans non-contiguous row {ridx}"}
            row_max_x = r["x0"] + r["nx"] * r["sx"]
            if lx < r["x0"] or lx + cw > row_max_x:
                return {
                    "ok": False,
                    "error": f"Component {cid} [{lx}, {lx+cw}] lies outside row {r['name']} span [{r['x0']}, {row_max_x}]",
                }
            if (lx - r["x0"]) % r["sx"] != 0:
                return {
                    "ok": False,
                    "error": f"Component {cid} x={lx} is not site-aligned on row {r['name']} (origin {r['x0']}, step {r['sx']})",
                }

        # 3. P/G alignment check (SPECIALNETS metal1 rails + FAQ #7, #12, #15, #18)
        pg_ports = macro_pg_ports[(mname, lori)]
        rails_touched = 0
        for b_off in range(k_decks + 1):
            bidx = r0 + b_off
            for rnet, rxl, ryl, rxh, ryh in boundary_rails.get(bidx, ()):
                if min(lx + cw, rxh) <= max(lx, rxl):
                    continue
                rails_touched += 1
                # Check if any opposite-net pin overlaps this rail, and ensure matching-net pin covers [lx, lx+cw]
                matched_cover = False
                for pnet, pxl, pyl, pxh, pyh in pg_ports:
                    ax1, ay1, ax2, ay2 = lx + pxl, ly + pyl, lx + pxh, ly + pyh
                    if min(ax2, rxh) > max(ax1, rxl) and min(ay2, ryh) > max(ay1, ryl):
                        if pnet != rnet:
                            return {
                                "ok": False,
                                "error": f"P/G alignment violation on {cid}: pin {pnet} overlaps {rnet} rail at y={(ryl+ryh)//2}",
                            }
                        if ax1 <= lx and ax2 >= lx + cw:
                            matched_cover = True
                if not matched_cover:
                    return {
                        "ok": False,
                        "error": f"P/G alignment violation on {cid}: missing {rnet} pin alignment at row boundary {bidx}",
                    }
        if k_decks == 1 and rails_touched == 0:
            # FAQ #18: 1-deck cell on a rail-less row must match row vertical orientation
            row_upright = rows[r0]["ori"] in ("N", "FN")
            cell_upright = lori in ("N", "FN")
            if row_upright != cell_upright:
                return {
                    "ok": False,
                    "error": f"Single-deck orientation violation on rail-less row {rows[r0]['name']} for {cid}: cell={lori}, row={rows[r0]['ori']}",
                }

        # 4. Fence region containment / exclusion check (FAQ #13 & #22)
        assigned_reg = find_cell_region(cid)
        if assigned_reg is not None:
            reg_ivs = region_row_intervals[assigned_reg]
            for ridx in range(r0, r0 + k_decks):
                if not all(interval_contained(strip, lx, lx + cw) for strip in reg_ivs[ridx]):
                    return {
                        "ok": False,
                        "error": f"Fence region violation: component {cid} (group region {assigned_reg}) outside fence on row {ridx}",
                    }
        elif regions:
            for ridx in range(r0, r0 + k_decks):
                if interval_overlaps_interior(all_fence_row_intervals[ridx], lx, lx + cw):
                    return {
                        "ok": False,
                        "error": f"Fence region violation: unassigned component {cid} overlaps fence region on row {ridx}",
                    }

        # Record row intervals for overlap & edge-spacing checks
        el, er = macro_edges[(mname, lori)]
        for ridx in range(r0, r0 + k_decks):
            row_occ[ridx].append((lx, lx + cw, False, idx, el, er, cid))

        # Movement statistics
        n_movable += 1
        movable_placed_rects.append((lx, ly, lx + cw, ly + ch))
        disp_rows = (abs(lx - gx) + abs(ly - gy)) / float(row_h)
        if k_decks in sum_disp_by_deck:
            sum_disp_by_deck[k_decks] += disp_rows
            cnt_by_deck[k_decks] += 1
        if disp_rows > max_disp_rows:
            max_disp_rows = disp_rows
        if disp_rows > mx:
            sum_exceed_mx_rows += disp_rows
            n_exceed_mx += 1

    # 5. Row sweep for hard overlap check AND soft EDGETYPE spacing check
    edge_viol_pairs: set[tuple[int, int]] = set()
    for ridx in range(num_rows):
        occ = row_occ[ridx]
        if len(occ) <= 1:
            continue
        occ.sort(key=lambda item: (item[0], item[1]))
        # Check hard overlaps across all intervals on this row
        # Maintain rightmost movable interval and rightmost fixed interval
        max_mov_xh = -10**18
        max_mov_cid = ""
        max_fix_xh = -10**18
        max_fix_cid = ""
        for xl, xh, is_fix, cidx, el, er, cid in occ:
            if is_fix:
                if xl < max_mov_xh:
                    return {
                        "ok": False,
                        "error": f"Overlap on row {ridx} between movable cell {max_mov_cid} and fixed obstacle {cid}",
                    }
                if xh > max_fix_xh:
                    max_fix_xh = xh
                    max_fix_cid = cid
            else:
                if xl < max_mov_xh:
                    return {
                        "ok": False,
                        "error": f"Overlap on row {ridx} between movable cells {max_mov_cid} and {cid} ({xl} < {max_mov_xh})",
                    }
                if xl < max_fix_xh:
                    return {
                        "ok": False,
                        "error": f"Overlap on row {ridx} between fixed obstacle {max_fix_cid} and movable cell {cid}",
                    }
                max_mov_xh = xh
                max_mov_cid = cid

        # Soft EDGETYPE spacing between horizontally consecutive cells on this row
        if edge_spacing_dbu:
            for j in range(len(occ) - 1):
                xl1, xh1, fix1, id1, el1, er1, _ = occ[j]
                xl2, xh2, fix2, id2, el2, er2, _ = occ[j + 1]
                if id1 < 0 or id2 < 0 or id1 == id2 or (fix1 and fix2):
                    continue
                req = edge_spacing_dbu.get((er1, el2), 0)
                if req > 0 and (xl2 - xh1) < req:
                    a, b = (id1, id2) if id1 < id2 else (id2, id1)
                    edge_viol_pairs.add((a, b))

    n_edge_viol = len(edge_viol_pairs)

    # 6. Soft target utilization check over 8*row_h x 8*row_h bins (FAQ #20 & ISPD 2015)
    bin_size = 8 * row_h
    nx_bins = max(1, math.ceil((die_ux - die_lx) / bin_size))
    ny_bins = max(1, math.ceil((die_uy - die_ly) / bin_size))
    bin_free = [[0.0] * ny_bins for _ in range(nx_bins)]
    bin_used = [[0.0] * ny_bins for _ in range(nx_bins)]

    for bx in range(nx_bins):
        bxl = die_lx + bx * bin_size
        bxh = min(die_ux, bxl + bin_size)
        bw = bxh - bxl
        for by in range(ny_bins):
            byl = die_ly + by * bin_size
            byh = min(die_uy, byl + bin_size)
            bin_free[bx][by] = float(bw * (byh - byl))

    # Merge/clip fixed_obs_rects into bins (fixed_obs_rects are disjoint across macros/blockages)
    for xl, yl, xh, yh in fixed_obs_rects:
        bx0 = max(0, (xl - die_lx) // bin_size)
        bx1 = min(nx_bins - 1, (xh - 1 - die_lx) // bin_size)
        by0 = max(0, (yl - die_ly) // bin_size)
        by1 = min(ny_bins - 1, (yh - 1 - die_ly) // bin_size)
        for bx in range(bx0, bx1 + 1):
            bxl = die_lx + bx * bin_size
            bxh = min(die_ux, bxl + bin_size)
            ox = min(xh, bxh) - max(xl, bxl)
            if ox <= 0:
                continue
            for by in range(by0, by1 + 1):
                byl = die_ly + by * bin_size
                byh = min(die_uy, byl + bin_size)
                oy = min(yh, byh) - max(yl, byl)
                if oy > 0:
                    bin_free[bx][by] = max(0.0, bin_free[bx][by] - float(ox * oy))

    for xl, yl, xh, yh in movable_placed_rects:
        bx0 = (xl - die_lx) // bin_size
        bx1 = (xh - 1 - die_lx) // bin_size
        by0 = (yl - die_ly) // bin_size
        by1 = (yh - 1 - die_ly) // bin_size
        for bx in range(bx0, bx1 + 1):
            bxl = die_lx + bx * bin_size
            bxh = min(die_ux, bxl + bin_size)
            ox = min(xh, bxh) - max(xl, bxl)
            for by in range(by0, by1 + 1):
                byl = die_ly + by * bin_size
                byh = min(die_uy, byl + bin_size)
                oy = min(yh, byh) - max(yl, byl)
                bin_used[bx][by] += float(ox * oy)

    n_util_viol = 0
    max_bin_util = 0.0
    for bx in range(nx_bins):
        for by in range(ny_bins):
            fa = bin_free[bx][by]
            if fa > 0.0:
                u = bin_used[bx][by] / fa
                if u > max_bin_util:
                    max_bin_util = u
                if u > max_util + 1e-9:
                    n_util_viol += 1

    # 7. Soft pin short (same metal layer) & pin access (adjacent upper metal layer l+1)
    # against fixed SPECIALNETS stripes & fixed I/O PINS (FAQ #8, #20 & ISPD 2015)
    h_by_l: dict[int, list[tuple[int, int]]] = {}
    v_by_l: dict[int, list[tuple[int, int]]] = {}
    gen_by_l: dict[int, list[tuple[int, int, int, int]]] = {}
    for lname, xl, yl, xh, yh in fp["all_snet_stripes"]:
        lnum = _metal_num(lname)
        if lnum <= 0:
            continue
        if xl <= die_lx and xh >= die_ux:
            h_by_l.setdefault(lnum, []).append((yl, yh))
        elif yl <= die_ly and yh >= die_uy:
            v_by_l.setdefault(lnum, []).append((xl, xh))
        else:
            gen_by_l.setdefault(lnum, []).append((xl, yl, xh, yh))
    for _, (lname, xl, yl, xh, yh, _, _) in fp["io_pins"].items():
        lnum = _metal_num(lname)
        if lnum > 0:
            gen_by_l.setdefault(lnum, []).append((xl, yl, xh, yh))

    # For each pin layer lp in 1..6, merge fixed objects on layers {lp, lp + 1}
    pin_check_index: dict[int, tuple[list[tuple[int, int]], list[tuple[int, int]], list[tuple[int, int, int, int]], list[int], int]] = {}
    for lp in range(1, 7):
        hr = h_by_l.get(lp, []) + h_by_l.get(lp + 1, [])
        vr = v_by_l.get(lp, []) + v_by_l.get(lp + 1, [])
        gr = sorted(gen_by_l.get(lp, []) + gen_by_l.get(lp + 1, []), key=lambda r: r[0])
        gxs = [r[0] for r in gr]
        gmw = max((r[2] - r[0] for r in gr), default=0)
        pin_check_index[lp] = (merge_intervals(hr), merge_intervals(vr), gr, gxs, gmw)

    n_pin_viol = 0
    for idx, (_, mname, gp_fixed, _, _, _) in enumerate(gp_comps):
        if gp_fixed:
            continue
        lx, ly, lori = comp_lg_x[idx], comp_lg_y[idx], comp_lg_ori[idx]
        for lp, sxl, syl, sxh, syh in macro_sig_ports[(mname, lori)]:
            h_iv, v_iv, gr, gxs, gmw = pin_check_index.get(lp, ([], [], [], [], 0))
            px1, py1, px2, py2 = lx + sxl, ly + syl, lx + sxh, ly + syh
            if interval_overlaps_interior(v_iv, px1, px2) or interval_overlaps_interior(h_iv, py1, py2):
                n_pin_viol += 1
                continue
            if gr:
                lo = bisect_left(gxs, px1 - gmw)
                hi = bisect_left(gxs, px2)
                for gidx in range(lo, hi):
                    gxl, gyl, gxh, gyh = gr[gidx]
                    if gxh > px1 and gxl < px2 and gyh > py1 and gyl < py2:
                        n_pin_viol += 1
                        break

    # 8. Single-pass streaming HPWL calculation over trusted placed.def NETS
    io_pins = fp["io_pins"]
    hpwl_gp = 0.0
    hpwl_lg = 0.0
    net_pin_re = re.compile(r"\(\s*(\S+)\s+(\S+)\s*\)")

    in_nets = False
    gx_min = gy_min = lx_min = ly_min = 1e30
    gx_max = gy_max = lx_max = ly_max = -1e30
    pin_cnt = 0

    with open(placed_def, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            if not in_nets:
                if raw.lstrip().startswith("NETS "):
                    in_nets = True
                continue
            s = raw.strip()
            if not s:
                continue
            if s.startswith("END NETS"):
                if pin_cnt >= 2:
                    hpwl_gp += (gx_max - gx_min) + (gy_max - gy_min)
                    hpwl_lg += (lx_max - lx_min) + (ly_max - ly_min)
                break
            if s.startswith("- "):
                if pin_cnt >= 2:
                    hpwl_gp += (gx_max - gx_min) + (gy_max - gy_min)
                    hpwl_lg += (lx_max - lx_min) + (ly_max - ly_min)
                gx_min = gy_min = lx_min = ly_min = 1e30
                gx_max = gy_max = lx_max = ly_max = -1e30
                pin_cnt = 0
            if "(" in s:
                for inst, pname in net_pin_re.findall(s):
                    if inst == "PIN":
                        iop = io_pins.get(pname)
                        if iop is None:
                            continue
                        px_g = px_l = iop[5]
                        py_g = py_l = iop[6]
                    else:
                        cidx = comp_id_to_idx.get(inst)
                        if cidx is None:
                            continue
                        mn = comp_mname[cidx]
                        off_g = pin_center_offset.get((mn, comp_gp_ori[cidx], pname))
                        off_l = pin_center_offset.get((mn, comp_lg_ori[cidx], pname))
                        if off_g is None or off_l is None:
                            continue
                        px_g = comp_gp_x[cidx] + off_g[0]
                        py_g = comp_gp_y[cidx] + off_g[1]
                        px_l = comp_lg_x[cidx] + off_l[0]
                        py_l = comp_lg_y[cidx] + off_l[1]
                    if px_g < gx_min:
                        gx_min = px_g
                    if px_g > gx_max:
                        gx_max = px_g
                    if py_g < gy_min:
                        gy_min = py_g
                    if py_g > gy_max:
                        gy_max = py_g
                    if px_l < lx_min:
                        lx_min = px_l
                    if px_l > lx_max:
                        lx_max = px_l
                    if py_l < ly_min:
                        ly_min = py_l
                    if py_l > ly_max:
                        ly_max = py_l
                    pin_cnt += 1

    # Section VII Objective Formula
    avg_by_deck = {
        k: (sum_disp_by_deck[k] / cnt_by_deck[k] if cnt_by_deck[k] > 0 else 0.0)
        for k in (1, 2, 3, 4)
    }
    s_am = 0.25 * sum(avg_by_deck.values())
    f_mm = max(sum_exceed_mx_rows / mx, 1.0)
    s_mm = 1.0 + (max_disp_rows / 100.0) * f_mm
    s_hpwl = max((hpwl_lg - hpwl_gp) / hpwl_gp, 0.0) if hpwl_gp > 0 else 0.0

    n_soft_viol = n_edge_viol + n_util_viol + n_pin_viol
    s_v = min(0.2, n_soft_viol / float(max(1, n_movable)))

    total_score = s_am * s_mm * (1.0 + s_hpwl + s_v)
    avg_disp_all = sum(sum_disp_by_deck.values()) / float(max(1, n_movable))

    return {
        "ok": True,
        "total_score": total_score,
        "s_am": s_am,
        "s_mm": s_mm,
        "s_hpwl": s_hpwl,
        "s_v": s_v,
        "avg_disp_rows": avg_disp_all,
        "avg_disp_1_rows": avg_by_deck[1],
        "avg_disp_2_rows": avg_by_deck[2],
        "avg_disp_3_rows": avg_by_deck[3],
        "avg_disp_4_rows": avg_by_deck[4],
        "max_disp_rows": max_disp_rows,
        "max_move_limit_rows": mx,
        "exceed_max_move_cells": n_exceed_mx,
        "hpwl_gp_dbu": hpwl_gp,
        "hpwl_lg_dbu": hpwl_lg,
        "edge_spacing_violations": n_edge_viol,
        "util_bin_violations": n_util_viol,
        "pin_access_violations": n_pin_viol,
        "soft_violations_total": n_soft_viol,
        "max_bin_utilization": max_bin_util,
        "movable_cells": n_movable,
    }


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("Usage: eval_iccad2017c.py <case_dir> <legalized.def>", file=sys.stderr)
        return 2
    res = evaluate_case(argv[1], argv[2])
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
