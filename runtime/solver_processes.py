"""Measure a solver's process and thread use on Linux."""

from contextlib import suppress
import ctypes
import json
import os
from pathlib import Path
import signal
import sys
import time


PTRACE_TRACEME = 0
PTRACE_CONT = 7
PTRACE_SETOPTIONS = 0x4200
PTRACE_GETEVENTMSG = 0x4201
PTRACE_EVENT_FORK, PTRACE_EVENT_VFORK, PTRACE_EVENT_CLONE, PTRACE_EVENT_EXEC = 1, 2, 3, 4
CREATION_EVENTS = {PTRACE_EVENT_FORK, PTRACE_EVENT_VFORK, PTRACE_EVENT_CLONE}
TRACE_OPTIONS = sum(1 << event for event in CREATION_EVENTS | {PTRACE_EVENT_EXEC}) | (1 << 20)  # EXITKILL
WAIT_TRACED = 0x40000000  # Linux __WALL, including threads of a traced process
LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.ptrace.restype = ctypes.c_long
LIBC.ptrace.argtypes = (ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def ptrace(request, pid=0, data=None):
    if LIBC.ptrace(request, pid, None, data) == -1:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def event_pid(pid):
    value = ctypes.c_ulong()
    ptrace(PTRACE_GETEVENTMSG, pid, ctypes.byref(value))
    return value.value


def cgroup_pids(name):
    try:
        return int(Path("/sys/fs/cgroup", name).read_text())
    except (OSError, ValueError):
        return None


def observe_solver(argv, limit, thread_limit, *, dedicated_container=False):
    """Time one command and observe forks and thread creation before each new task starts."""
    # docker run starts the tracer as PID 1. With docker exec the dedicated
    # solver also has one idle PID 1. A development shell can share its cgroup
    # with unrelated jobs, so its total cannot establish the solver's peak.
    tracer_is_init = os.getpid() == 1
    controller_tasks = 1 if tracer_is_init else 2
    baseline = None
    if (tracer_is_init or dedicated_container) and cgroup_pids("pids.current") == controller_tasks:
        baseline = cgroup_pids("pids.peak")
    child = os.fork()
    if child == 0:
        try:
            os.setsid()
            ptrace(PTRACE_TRACEME)
            os.kill(os.getpid(), signal.SIGSTOP)
            os.execvp(argv[0], argv)
        except OSError as exc:
            os.write(2, f"{argv[0]}: {exc}\n".encode())
            os._exit(127)

    _, status = os.waitpid(child, 0)
    if not os.WIFSTOPPED(status):
        raise RuntimeError("Could not start process and thread observation")
    active = {child}
    newborn, early = set(), set()
    timed_out = False
    processes, peak_threads = 1, 1
    complete = True

    def stop(*_):
        for pid in active | early:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)

    def expire(*_):
        nonlocal timed_out
        timed_out = True
        stop()

    old_alarm = signal.signal(signal.SIGALRM, expire)
    try:
        ptrace(PTRACE_SETOPTIONS, child, ctypes.c_void_p(TRACE_OPTIONS))
        started = time.perf_counter()
        if limit is not None:
            signal.setitimer(signal.ITIMER_REAL, limit)
        with suppress(ProcessLookupError):
            ptrace(PTRACE_CONT, child)
        while True:
            pid, status = os.waitpid(-1, WAIT_TRACED)
            if not os.WIFSTOPPED(status):
                active.discard(pid)
                early.discard(pid)
                newborn.discard(pid)
                if pid == child:
                    returncode = os.waitstatus_to_exitcode(status)
                    break
                continue

            event = status >> 16
            if event in CREATION_EVENTS or event == PTRACE_EVENT_EXEC:
                try:
                    event_id = event_pid(pid)
                except ProcessLookupError:
                    complete = False
                    continue
            if event == PTRACE_EVENT_EXEC:
                active.discard(event_id)  # exec by a worker thread takes the process leader's PID
                active.add(pid)
            if pid not in active:
                early.add(pid)  # the child's initial stop can arrive before the parent's creation event
                continue
            if event in CREATION_EVENTS:
                new = event_id
                active.add(new)
                try:
                    fields = dict(line.split(":", 1) for line in Path(f"/proc/{new}/status").read_text().splitlines())
                    processes += int(fields["Tgid"]) == new
                    peak_threads = max(peak_threads, int(fields["Threads"]))
                except (OSError, ValueError, KeyError):
                    complete = False
                if new in early:
                    early.remove(new)
                    with suppress(ProcessLookupError):
                        ptrace(PTRACE_CONT, new)
                else:
                    newborn.add(new)
                if timed_out:
                    stop()

            deliver = 0 if event or pid in newborn else os.WSTOPSIG(status)
            newborn.discard(pid)
            with suppress(ProcessLookupError):
                ptrace(PTRACE_CONT, pid, ctypes.c_void_p(deliver))
        elapsed = time.perf_counter() - started
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_alarm)
        stop()
        for pid in active | early:
            with suppress(ChildProcessError):
                os.waitpid(pid, WAIT_TRACED)

    peak_tasks = cgroup_pids("pids.peak") if baseline is not None else None
    solver_peak = peak_tasks - controller_tasks if peak_tasks is not None and peak_tasks > baseline else None
    exceeded = processes > 1 or peak_threads > thread_limit or (solver_peak or 0) > thread_limit
    return returncode, timed_out, elapsed, {
        "processes_started": processes, "peak_threads_observed": peak_threads,
        "peak_tasks_in_solver_cgroup": solver_peak, "thread_limit": thread_limit,
        "compliant": False if exceeded else True if complete else None,
    }


def development_trace(args, *, limit=None):
    """Run a public-case solver inside the development container."""
    threads, destination, *argv = args
    code, timed_out, seconds, execution = observe_solver(argv, limit, int(threads))
    record = {"seconds": seconds, "execution": execution}
    if timed_out:
        record["timed_out"] = True
    Path(destination).write_text(json.dumps(record) + "\n")
    if timed_out:
        return 124
    return code if code >= 0 else 128 - code
