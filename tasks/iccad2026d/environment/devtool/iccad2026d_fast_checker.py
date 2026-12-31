"""Run the pinned checker Tcl with linear membership and cached clock walks."""

import ctypes
import hashlib
import os
from pathlib import Path
import re
import sys

CHECKER_SHA256 = "d0df1c7293bcc0bb068d8466ce762e36fd466546d0aadfae5c9277b1df6c6562"
START = b"        #!/usr/bin/tclsh"
VARS = ("oriClkStruct", "newClkStruct", "bufLib", "FF_data_path_file", "SS_data_path_file")

# Build membership once and preserve the old list's order and multiplicity.
COMPARE_LIST = b"""
    set members [dict create]
    foreach elem $newList { dict set members $elem 1 }
    set res ""
    foreach elem $oriList {
        if {![dict exists $members $elem]} { lappend res $elem }
    }
    return $res
}
"""

# Renaming happens after parsing and legality checks. The trees and buffer
# library are immutable during timing. Keep the checker's rounding in place.
CACHE_LATENCY = b"""
    foreach proc_name {get_ori_clock_latency get_clock_latency} {
        rename $proc_name ${proc_name}_uncached
        proc $proc_name {sink corner} [string map [list FUNCTION $proc_name] {
            variable FUNCTION_cache
            if {![info exists FUNCTION_cache($corner,$sink)]} {
                set FUNCTION_cache($corner,$sink) [FUNCTION_uncached $sink $corner]
            }
            return $FUNCTION_cache($corner,$sink)
        }]
    }
"""


def script(checker):
    data = Path(checker).read_bytes()
    if hashlib.sha256(data).hexdigest() != CHECKER_SHA256:
        raise ValueError("unexpected checker identity")
    first = data.index(START)
    text = data[first:data.index(b"\0", first)]
    # The checker parses every queried key with a word-only grammar. Its
    # singleton glob scans can use exact array key membership.
    def membership(match):
        array, key, op = match.groups()
        return (b"!" if op == b"==" else b"") + b"[info exists " + array + b"($" + key + b")]"

    text, changed = re.subn(rb'\[array names (\w+) \$(\w+)\] (!=|==) ""', membership, text)
    if changed != 14:
        raise ValueError("unexpected checker membership tests")
    first = text.index(b"proc compare_list")
    body = text.index(b"\n", first) + 1
    tail = text.index(b"        proc get_clock_path", body)
    text = text[:body] + COMPARE_LIST + text[tail:]
    marker = b"        # ori\n        set oriSetupTNS 0"
    if text.count(marker) != 1:
        raise ValueError("unexpected timing-loop marker")
    return text.replace(marker, CACHE_LATENCY + marker, 1)


def evaluate(library, text, paths):
    tcl = ctypes.CDLL(library)
    tcl.Tcl_CreateInterp.restype = ctypes.c_void_p
    tcl.Tcl_SetVar2.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    tcl.Tcl_SetVar2.restype = ctypes.c_char_p
    tcl.Tcl_EvalEx.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ssize_t, ctypes.c_int]
    tcl.Tcl_GetObjResult.argtypes = [ctypes.c_void_p]
    tcl.Tcl_GetObjResult.restype = ctypes.c_void_p
    tcl.Tcl_GetString.argtypes = [ctypes.c_void_p]
    tcl.Tcl_GetString.restype = ctypes.c_char_p
    tcl.Tcl_DeleteInterp.argtypes = [ctypes.c_void_p]
    tcl.Tcl_FindExecutable.argtypes = [ctypes.c_char_p]
    tcl.Tcl_FindExecutable(os.fsencode(sys.executable))
    interp = tcl.Tcl_CreateInterp()
    try:
        for key, path in zip(VARS, paths, strict=True):
            if tcl.Tcl_SetVar2(interp, key.encode(), None, os.fsencode(path), 1) is None:
                raise RuntimeError(f"cannot set Tcl variable {key}")
        status = tcl.Tcl_EvalEx(interp, text, len(text), 0)
        if status:
            print(tcl.Tcl_GetString(tcl.Tcl_GetObjResult(interp)).decode(errors="replace"), file=sys.stderr)
        return int(status != 0)
    finally:
        tcl.Tcl_DeleteInterp(interp)


if __name__ == "__main__":
    checker, library, *paths = sys.argv[1:]
    raise SystemExit(evaluate(library, script(checker), paths))
