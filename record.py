# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""The record.

One file for each run, one line for each event. This file makes the state
directories, creates and locks a run's record, writes events to it, reads
them back, ends a run, and opens the record of a stopped run to carry on
with.

loop.py is the program. Start there.
"""
import fcntl
import json
import os
import signal
import sys
import time
from datetime import datetime, timezone

from config import (
    API_KEY, RECORD_FORMAT, RESUME, STATE_DIR, STOP_SIGNALS, TENANT)
from state import AS_TOOL_USER, RECORD, RUN
from shutdown import die, discard_new_run, stop_running_call


# ---------------------------------------------------------------- the record

# What a record looks like
#
# One file for each run, one line for each event, each line one JSON object:
#
#   {"seq": 1, "time": "2026-12-09T15:30:45.120Z", "event": "run_started", ...}
#   {"seq": 2, "time": "2026-12-09T15:30:45.131Z", "event": "model_request", "iteration": 1, ...}
#   {"seq": 3, "time": "2026-12-09T15:30:47.902Z", "event": "model_reply", ...}
#   {"seq": 4, "time": "2026-12-09T15:30:47.915Z", "event": "tool_started", ...}
#   {"seq": 5, "time": "2026-12-09T15:30:47.951Z", "event": "tool_result", ...}
#   ...
#   {"seq": 9, "time": "2026-12-09T15:30:52.400Z", "event": "run_ended",
#    "reason": "final answer", "exit_code": 0, "detail": null}
#
# Lines are only ever added at the end. The loop writes the record and reads
# it too: before every request it reads the whole record back and builds
# what the model will see from it. A run that is resumed adds to the same
# file, starting with a run_resumed line. docs/DESIGN.md lists the twelve
# events and the fields of each.

def tenant_problem(name):
    """What is wrong with a tenant name, or "" if nothing is.

    The name becomes a directory name, so only plain names are allowed: a
    letter or digit first, then letters, digits, - or _, 64 characters at
    most. That rules out a name such as ../other or a/b, which would put a
    record outside the tenant's own directory.
    """
    if not name:
        return ("TENANT is not set. Every run belongs to a tenant: set TENANT to a name "
                "for the user or team this run is for")
    # isascii() and isalnum() together are True only for the letters a to z
    # and A to Z and the digits 0 to 9.
    plain = name.isascii() and all(c.isalnum() or c in "-_" for c in name)
    if not plain or not name[0].isalnum() or len(name) > 64:
        return (f"TENANT must start with a letter or a digit and continue with letters, "
                f"digits, - or _, up to 64 characters in all, not {name!r}")
    return ""


def make_dir(path, mode):
    """Create one directory and set its mode. Returns True if this call
    created it and False if it was already there.

    The operating system does the creating in one step: it either makes the
    directory or reports that the name is taken. Two programs asking for the
    same name at the same moment cannot both be told they made it.

    The mode is set whether or not the directory is new. A directory left
    from stage 3 was made for root only, and this opens it the same way a
    new one is.
    """
    try:
        os.mkdir(path)
        made = True
    except FileExistsError:
        made = False
    # os.mkdir takes a mode too, but the system can remove bits from it (the
    # "umask"). os.chmod sets exactly the mode asked for.
    os.chmod(path, mode)
    return made


def sync_dir(path):
    """Ask the operating system to put a directory on disk. A new file's
    content and its name are stored apart: the name is an entry in its
    directory. Syncing the directory makes the name survive a power loss."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def state_modes():
    """The modes for the loop's directories in the state directory: (pass,
    read). Who may do what there is set with them:

      tenants/, <tenant>/, runs/, <run id>/   pass through, not list   (711)
      <run id>/record.jsonl                   root only                (600)
      <run id>/output/ and its files          read                     (755, 644)

    That is when tools run as another user (TOOL_USER). A tool beside the
    loop meets all of these modes. A tool in a container is given at most
    one directory from here, output, and the rest is not there. When tools
    run as the loop's own user, everything is made for that user only (700,
    600).
    """
    return (0o711, 0o755) if AS_TOOL_USER else (0o700, 0o700)


def check_state_dir():
    """Stop the loop (exit 5) if the state directory is missing: the loop
    does not run unrecorded."""
    # The loop never creates the state directory. In a container it exists
    # only when a volume is mounted there, so a missing directory means the
    # volume was forgotten, and the record would vanish with the container.
    if not STATE_DIR.is_dir():
        die(5, f"the state directory {STATE_DIR} does not exist. In a container, mount a "
               f"volume there: -v loop-up-state:{STATE_DIR}")
    # The loop did not create the state directory, so it does not set its
    # mode. It checks it. 0o001 is the bit that lets any other user pass
    # through a directory.
    if AS_TOOL_USER and not os.stat(STATE_DIR).st_mode & 0o001:
        die(5, f"the tool user cannot pass through the state directory {STATE_DIR}, so no tool "
               f"could read saved output. Set its mode: chmod o+x {STATE_DIR}")


def record_failed(error, what="created"):
    """Something in the state directory could not be made, opened or
    written. Stop (exit 5)."""
    die(5, f"the record could not be {what} ({error.strerror or error}: {error.filename or STATE_DIR})")


def open_tenant_state():
    """Create the tenant's directories in the state directory, if they are
    not there, and set their modes. Returns (runs, new): the directory that
    holds the tenant's runs, and whether the tenant's directory was made by
    this call."""
    pass_mode, read_mode = state_modes()
    tenants = STATE_DIR / "tenants"
    tenant_dir = tenants / TENANT
    runs = tenant_dir / "runs"
    try:
        make_dir(tenants, pass_mode)
        new = make_dir(tenant_dir, pass_mode)
        make_dir(runs, pass_mode)
    except OSError as e:
        record_failed(e)
    return runs, new


def new_run_dir(runs):
    """Create a new run's directory and its output directory, and return the
    run id."""
    pass_mode, read_mode = state_modes()
    try:
        # The run id is the time now, in UTC, and a counter: 20261209T153045Z-0.
        # Try -0, and if that directory exists, -1, and so on. make_dir cannot
        # succeed twice for one name, so two runs started in the same second
        # get different directories. No counter is stored and no lock is held.
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        n = 0
        while not make_dir(runs / f"{stamp}-{n}", pass_mode):
            n += 1
        run_id = f"{stamp}-{n}"
        make_dir(runs / run_id / "output", read_mode)
    except OSError as e:
        record_failed(e)
    return run_id


def lock_record(fd):
    """Take the lock on a run's record, and keep it until the loop exits.
    Returns False if another loop holds it.

    flock is a lock the operating system keeps on an open file. LOCK_EX asks
    for it alone, and LOCK_NB says not to wait if another program has it.
    The system drops the lock when this program ends, however it ends.
    """
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def create_record(runs, run_id):
    """Create a new run's empty record, lock it, and put its name on disk."""
    run_dir = runs / run_id
    path = run_dir / "record.jsonl"
    try:
        # Open the record.
        #   O_WRONLY   for writing only: reading it back opens it again
        #   O_APPEND   every write goes to the end of the file
        #   O_CREAT    create the file
        #   O_EXCL     and fail if it is already there
        #   0o600      readable and writable by its owner only
        RECORD["fd"] = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL, 0o600)
        RECORD["path"] = path
        lock_record(RECORD["fd"])
        # Put the new names on disk too.
        for directory in (run_dir / "output", run_dir, runs, runs.parent, runs.parent.parent, STATE_DIR):
            sync_dir(directory)
    except OSError as e:
        record_failed(e)


def record_lines(data):
    """Read a record's bytes as events. Returns (events, torn, ends_whole):
    the events in order, the number of the first line of a cut-short end
    that no run_resumed has named yet, or None if there is none, and whether
    the last line ends with a line break.

    A write that was cut short, by a kill or a full disk, leaves part of a
    line at the end. Part of a line is never a whole JSON object, so that is
    how it is known. The next start of the run closes it with a line break
    and names it in its run_resumed event, as "torn_line". Every line from
    that number up to the run_resumed itself is then skipped. Usually that
    is the one line. Any other line that is not a JSON object is an error
    (ValueError): a record is never read around damage nobody recorded.
    """
    lines = data.split(b"\n")
    # A record that ends whole ends with a line break, so the last piece of
    # the split is empty.
    ends_whole = lines[-1] == b""
    if ends_whole:
        lines.pop()
    parsed = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        parsed.append(event if isinstance(event, dict) else None)
    # Lines are numbered from 1. The lines an earlier resume named:
    skipped = set()
    for number, event in enumerate(parsed, 1):
        if event and event.get("event") == "run_resumed" and isinstance(event.get("torn_line"), int):
            skipped.update(range(event["torn_line"], number))
    # The cut-short end: the broken lines at the very end that nothing has
    # named. More than one means a start of the run was itself cut short
    # while it wrote its first line.
    end = len(parsed) + 1
    while end > 1 and parsed[end - 2] is None and end - 1 not in skipped:
        end -= 1
    events = []
    for number, event in enumerate(parsed, 1):
        if number in skipped or number >= end:
            continue
        if event is None:
            raise ValueError(f"line {number} is not a JSON object")
        events.append(event)
    return events, (end if end <= len(parsed) else None), ends_whole


def record(event, **fields):
    """Add one event to the record, and return only when it is on disk.

    The loop records what it is about to do before it does it: a request to
    the model, a question to the person, the start of a tool. If the line
    cannot be written, the loop stops (exit 5) before the action happens.

    **fields collects the named arguments into a dictionary, so
    record("model_request", iteration=1) writes {"seq": ..., "time": ...,
    "event": "model_request", "iteration": 1}.
    """
    if RECORD["fd"] is None or RECORD["broken"] or RECORD["ended"]:
        return
    if event == "run_ended":
        RECORD["ended"] = True
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    entry = {"seq": RECORD["seq"] + 1, "time": now, "event": event, **fields}
    # One event is one line. Text from the model or a tool is written as a
    # JSON string, in which a new line is the two characters \n, so no such
    # text can start a line of its own. ensure_ascii=False keeps other
    # languages readable in the file. Text that cannot be written as UTF-8
    # (a rare fault in a model's reply) is written with \u escapes instead.
    try:
        line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
    except UnicodeEncodeError:
        line = (json.dumps(entry) + "\n").encode("ascii")
    # Hold back the stop signals while the line is written, so none can
    # arrive halfway through and start a second write. pthread_sigmask asks
    # the operating system to keep those signals waiting, and returns the
    # signals that were held back before. "finally" lets them through again.
    held_before = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        # One write for the whole line. os.write returns how many bytes it
        # wrote; fewer than all of them means the write was cut short.
        if os.write(RECORD["fd"], line) != len(line):
            raise OSError("the write was cut short")
        # fsync returns when the operating system has put the file on disk.
        os.fsync(RECORD["fd"])
        RECORD["seq"] += 1
    except OSError as e:
        # Write nothing more, not even the ending. The failed write may have
        # left part of a line, and a line added after it would put a broken
        # line in the middle of the record.
        RECORD["broken"] = True
        die(5, f"the record could not be written ({e.strerror or e}). Stopping.")
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held_before)


def read_events():
    """Read the record back, and return its events as a list of dictionaries.

    This is where the loop gets what it shows the model. It holds no
    conversation of its own: the record is the only copy. A record that
    cannot be read stops the loop (exit 5), as one that cannot be written
    does.
    """
    try:
        with open(RECORD["path"], "rb") as f:
            events, torn, ends_whole = record_lines(f.read())
        if torn is not None:
            raise ValueError(f"line {torn} was cut short")
        return events
    except (OSError, ValueError) as e:
        RECORD["broken"] = True
        die(5, f"the record could not be read back ({e}). Stopping.")


# ---------------------------------------------------------------- ending a run

def stop_on_signal(signal_number, frame):
    """Called when SIGTERM or SIGHUP arrives. Record the ending and stop with
    the shell's usual exit code for a signal, 128 plus the signal's number:
    143 for SIGTERM, 129 for SIGHUP. The two arguments are what Python passes
    to every signal handler; frame is not used."""
    reason = "terminated" if signal_number == signal.SIGTERM else "hangup"
    end_run(reason, 128 + signal_number)


def end_run(reason, code, message=None):
    """End the run: stop a call that is running, record how the run ended,
    print the message if there is one, and stop with the given exit code.
    The ending is recorded before anything is printed, so a finished record
    always has run_ended as its last line."""
    # The run is ending. Ignore the stop signals from here on, so a second
    # one cannot cut the ending short.
    for stop_signal in STOP_SIGNALS:
        signal.signal(stop_signal, signal.SIG_IGN)
    # A call's container is removed before the ending is recorded, so a
    # record that says the run is over is never followed by a command still
    # at work.
    stop_running_call()
    discard_new_run()
    # The message may quote what the LLM service said, and a service can
    # repeat the API key in an error. The key is taken out before the
    # message is written or shown.
    if message and API_KEY:
        message = message.replace(API_KEY, "[the API key]")
    record("run_ended", reason=reason, exit_code=code, detail=message)
    if message:
        print(f"loop.py: {message}", file=sys.stderr)
    say_how_to_carry_on()
    sys.exit(code)


def say_how_to_carry_on():
    """Say, on standard error, how to resume this run. end_run() and the
    handler for a fault in the loop call it. It says nothing after a final
    answer, and a run whose record was never opened has nothing to carry on
    with."""
    if RUN["id"] and RECORD["fd"] is not None and not RECORD["broken"] and not RUN["answered"]:
        print(f"loop.py: to carry on: RESUME={RUN['id']}", file=sys.stderr)


# ---------------------------------------------------------------- resuming a run

# What a resume has to go on
#
# Everything. The record holds every event, each written before the loop's
# next action. The loop keeps no conversation in memory and builds the view
# from the record on every iteration, so a loop that has just started is
# where a running one would be. Summaries are events in the record. Every
# call's arguments and output are files.
#
# So a resume is mostly a matter of opening the record again. Four things
# are added:
#
#   - A lock. Every start holds a lock on the run's record until it exits,
#     so the same run cannot be carried on twice at once.
#   - A cut-short last line is closed with a line break and left where it
#     is. The run_resumed event that follows names it.
#   - The calls of the newest reply that have no result yet are finished
#     first, by what the record says of each. See unfinished_calls(),
#     in loop.py.
#   - With the sandbox, a container that a killed loop left behind is
#     removed. The run_resumed event names it.
#
# One rule matters most: a call that had started is never run again. The
# loop cannot know how far it got, and running a command twice can do harm
# that running it once did not. Its result says it was interrupted, and what
# to do next is the model's choice.

def open_stopped_run(run_dir):
    """Open and lock the record of the run to carry on with, and read it.
    Returns {"fd": ..., "events": ..., "torn": ..., "ends_whole": ...}: the
    open record, and the three things record_lines() gives. Stops the loop
    if the run cannot be resumed (exit 2), or if its record cannot be read
    (exit 5). Nothing is written, and the record is not yet the loop's to
    write: start_record() makes it so once every check has passed.
    """
    path = run_dir / "record.jsonl"
    try:
        # O_APPEND, without O_CREAT: every write goes to the end of the file
        # that is there.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND)
    except OSError as e:
        die(2, f"the record of run {RESUME} could not be opened ({e.strerror or e}: {path})")
    if not lock_record(fd):
        die(2, f"run {RESUME} is in use: another loop has its record open. A run can be carried on by one "
               f"loop at a time")
    try:
        with open(path, "rb") as file:
            events, torn, ends_whole = record_lines(file.read())
    except (OSError, ValueError) as e:
        die(5, f"the record of run {RESUME} could not be read ({e}: {path})")
    first = events[0] if events else {}
    if first.get("event") != "run_started":
        die(2, f"run {RESUME} never started: its record has no first line. There is nothing to carry on with")
    if first.get("format") != RECORD_FORMAT:
        die(2, f"run {RESUME} was recorded in format {first.get('format')}, by an earlier stage of this "
               f"loop. This stage carries on only with its own records, format {RECORD_FORMAT}")
    # A run ended once it has its final answer, however many starts it took.
    if any(e["event"] == "run_ended" and e.get("reason") == "final answer" for e in events):
        die(2, f"run {RESUME} has its final answer, so there is nothing to carry on with. A new request "
               f"starts a new run")
    return {"fd": fd, "events": events, "torn": torn, "ends_whole": ends_whole}
