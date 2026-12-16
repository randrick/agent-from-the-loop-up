#!/usr/bin/env python3
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""Stage 4: the agent loop with tools, policy, a record and a context view.

Show the model the request, what has happened so far and the tools it may
use. If it asks for tools, check each call, look it up in the policy, run the
ones the policy allows and show it the results. Repeat until it answers in
plain text. Write down everything that happens, as it happens.

A tool is a separate program in the tools directory. The loop learns what
each tool does by asking the tool itself (`tool --schema`), so adding a tool
means adding a file. This file is not edited.

The policy is a file too, policy.json beside this one. For each call it gives
one of three answers: run it, ask the person at the terminal first, or refuse
it. The model never sees the policy. Changing a rule means editing the file.
A tenant may have a policy of its own, tenants/TENANT/policy.json, beside the
project's. The loop checks the tenant's rules first, then the project's.

The record is a file, record.jsonl, one for each run. The loop adds one line
to it for every event, and a line is on disk before the loop does the next
thing. If the record cannot be written, the loop stops. docs/DESIGN.md lists
the events and their fields.

New at this stage: the loop manages what it sends the model. A model's
context window holds a fixed number of tokens, for what it reads and what it
writes together. The loop divides the window into four parts:

  static    the person's request and the tools' descriptions, which are the
            same in every request. The loop measures it.
  history   the steps so far. Its allocation is what the other three leave.
  results   this turn's tool results, all of them together. Its allocation
            is a share of the window that the policy sets, 0.25 as shipped.
  reply     what the model writes back. Its allocation is a share of the
            window that the policy sets, 0.25 as shipped.

The first three are the input. No server sets room aside for the reply, so
the loop keeps the input inside its allocations. Two parts can be outgrown,
and the loop manages both:

  - Results. The results of one reply's calls share the results'
    allocation. Each is shown until it is spent. Every call's arguments and
    output are saved whole as files, beside the record, where tools can
    read them, and the model is told where.
  - History. When it has outgrown its allocation, the loop asks the model
    to summarize the steps so far and shows the summary in their place.

The loop keeps no conversation in memory. Before every request it reads the
record and builds what the model will see, the view. A summary that fails
ends the run, and so does a history that still does not fit after one.

  STATE_DIR/tenants/TENANT/runs/<run id>/record.jsonl
  STATE_DIR/tenants/TENANT/runs/<run id>/output/call_00001.args
  STATE_DIR/tenants/TENANT/runs/<run id>/output/call_00001.out

WARNING: a call the policy lets run has no sandbox and no time limit. In
the container it runs as a user with no special rights: it cannot change
the record, the saved output, the policy or this file, and it can do
anything to the files in the working directory. Outside the container it
runs as you. Run it only inside a throwaway container (see the README).

Usage:   TENANT=name LLM_CONTEXT_WINDOW=tokens loop.py "your request"
Needs:   Python 3 (standard library only), the tools' own needs (bash, jq,
         awk, grep, find), and an LLM with an OpenAI-style chat completions
         API that supports tool calls.
Config:  LLM_BASE_URL  API base URL (default http://localhost:11434/v1, Ollama)
         LLM_MODEL     model name   (default qwen3.6:27b)
         LLM_API_KEY   API key, if the service needs one (default none)
         LLM_REASONING_EFFORT  how much the model "thinks" before it answers
                       (default none, which turns thinking off; set it to an
                       empty string to leave the choice to the service)
         LLM_CONTEXT_WINDOW  the size of the model's context window, in
                       tokens, as the server loaded it. It must be set: there
                       is no default. With Ollama, "ollama ps" shows it.
         TOOLS_DIR     where the tools are (default: tools/ beside this file)
         POLICY_FILE   the project's policy (default: policy.json beside this
                       file). A tenant's policy is looked for beside it, as
                       tenants/TENANT/policy.json, and the instruction for a
                       summary as summary-instruction.txt.
         MAX_STEPS     the step limit for this run: how many calls to the
                       model it may make. Set it to override the policy's
                       max_steps for one run (default: the policy decides)
         TENANT        the tenant this run belongs to. It must be set: there
                       is no default. Letters, digits, - and _ only.
         TOOL_USER     the user every tool runs as (default: not set, and
                       tools run as the loop's own user. The container image
                       sets it to "tool"). When it is set the loop must be
                       root, and the working directory must belong to that
                       user.
         STATE_DIR     the directory that holds every tenant's state
                       (default: the state directory beside this file, which
                       is /opt/loop-up/state in the container). It must
                       already exist: the loop never creates it.
Exit:    0 the model gave a final answer
         1 the request to the LLM failed, or the model sent two replies in a
           row that were empty or cut off
         2 no request was given, more than one argument, MAX_STEPS is set
           and is not a whole number greater than 0, TENANT is missing or
           not an allowed name, LLM_CONTEXT_WINDOW is missing or is not a
           whole number greater than 0, LLM_API_KEY holds a control
           character, the request is too long for the window, or TOOL_USER
           cannot be used: no such user, the loop is not root, or the
           working directory does not belong to that user
         3 the tools directory is missing or empty, a tool could not be
           loaded, a policy file, the project's or the tenant's, could not
           be read or is broken, the policy's two shares leave nothing of
           the window, or the instruction for a summary could not be read,
           is empty or is too long for the window
         4 the step limit was reached
         5 the state directory does not exist or the tool user cannot pass
           through it, or the record or a saved file could not be created,
           written or read
         6 the view could not be made to fit: a summary failed twice, or
           the history was still too large
         130 stopped with Ctrl-C
         143 stopped by a request to end (SIGTERM), as "docker stop" sends
         129 stopped because its terminal went away (SIGHUP)
"""
import fnmatch
import http.client
import json
import os
import pwd
import signal
import subprocess
import sys
import tempfile
import termios
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# Reading this file
#
# The loop itself is main(), at the bottom. Start there. Everything above it
# is a helper that main() calls, in the order main() needs them: write the
# record, save a call's files, load the tools, load the policy, check a call,
# look it up in the policy, ask the person, run a tool, ask the model, read a
# reply, build the view, size a request, ask for a summary.
#
# New to Python? docs/READING-PYTHON.md explains the syntax this file uses.

# The settings. os.environ.get(NAME, value) uses NAME from the environment if
# it is set, otherwise value.
BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1")
MODEL = os.environ.get("LLM_MODEL", "qwen3.6:27b")
API_KEY = os.environ.get("LLM_API_KEY", "")
# An empty value stays empty, and then the field is left out of the request.
REASONING_EFFORT = os.environ.get("LLM_REASONING_EFFORT", "none")
# The size of the model's context window, in tokens. It has no default.
# Read as text here. main() checks that it is a whole number greater than 0.
CONTEXT_WINDOW = os.environ.get("LLM_CONTEXT_WINDOW", "")
# Path(__file__).resolve() follows a symbolic link to the real loop.py, so the
# default is the tools directory next to the real file. "a or b" gives b when
# a is empty or not set.
TOOLS_DIR = Path(os.environ.get("TOOLS_DIR") or Path(__file__).resolve().parent / "tools")
POLICY_FILE = Path(os.environ.get("POLICY_FILE") or Path(__file__).resolve().parent / "policy.json")
# Not set, or empty, means the policy decides the step limit. Read as text
# here. If it is set, main() checks that it is a whole number greater than 0.
MAX_STEPS = os.environ.get("MAX_STEPS", "")
# The step limit when neither policy file gives one.
DEFAULT_MAX_STEPS = 50
# The two shares of the window when neither policy file gives one. See
# "What a policy looks like", below, for what each means.
DEFAULT_CONTEXT = {"results_share": 0.25, "reply_share": 0.25}
# The tenant has no default. main() refuses to start without one.
TENANT = os.environ.get("TENANT", "")
# The user every tool runs as. Not set, or empty, means tools run as the
# loop's own user. main() checks it and fills in AS_TOOL_USER.
TOOL_USER = os.environ.get("TOOL_USER", "")
# What subprocess needs to start a program as the tool user. It stays empty
# when TOOL_USER is not set, and the tool then runs as the loop does.
AS_TOOL_USER = {}
# What the loop adds to every tool's environment: where this run's saved
# output is, and the results' allocation. main() fills it in.
TOOL_ENV = {}
STATE_DIR = Path(os.environ.get("STATE_DIR") or Path(__file__).resolve().parent / "state")

# What this run works with, filled in by main() once the settings and the
# policy are read:
#   window          the model's context window, in tokens
#   results_bytes   the results' allocation, in bytes: results_share x
#                   window. A token is at least one byte, so this many
#                   bytes never hold more tokens than that.
#   reply           the reply's allocation, in tokens: reply_share x window
#   summary_tokens  the most a summary may hold
#   instruction     what the loop asks of the model when it needs a summary
#   output_dir      the directory of this run's saved output
CONTEXT = {}
# What is left of the results' allocation on this turn, in bytes. The loop
# sets it to the whole allocation before it runs a reply's calls.
TURN = {"left": 0}
# Whether the loop has said that the service reports no token counts.
TOLD = {"no_count": False}

# The version of the record's layout, written in the record's first line.
RECORD_FORMAT = 2

# The signals that ask the loop to stop. The loop records the ending for
# each of them.
#   SIGINT    Ctrl-C
#   SIGTERM   a request to end, as "docker stop" and "kill" send
#   SIGHUP    the terminal the loop was started from went away
STOP_SIGNALS = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}


def die(code, message):
    """Print an error on standard error, where it stays apart from the answer,
    and stop with the given exit code. Used before the record is open. Once
    it is open, a run ends through end_run(), which records the ending."""
    print(f"loop.py: {message}", file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------- the record

# What a record looks like
#
# One file for each run, one line for each event, each line one JSON object:
#
#   {"seq": 1, "time": "2026-12-09T15:30:45.120Z", "event": "run_started", ...}
#   {"seq": 2, "time": "2026-12-09T15:30:45.131Z", "event": "model_request", "step": 1, ...}
#   {"seq": 3, "time": "2026-12-09T15:30:47.902Z", "event": "model_reply", ...}
#   {"seq": 4, "time": "2026-12-09T15:30:47.915Z", "event": "tool_started", ...}
#   {"seq": 5, "time": "2026-12-09T15:30:47.951Z", "event": "tool_result", ...}
#   ...
#   {"seq": 9, "time": "2026-12-09T15:30:52.400Z", "event": "run_ended",
#    "reason": "final answer", "exit_code": 0, "detail": null}
#
# Lines are only ever added at the end. The loop writes the record, and at
# this stage it reads it too: before every request it reads the whole record
# back and builds what the model will see from it. docs/DESIGN.md lists the
# eleven events and the fields of each.

# The open record. RECORD["fd"] is its file descriptor (a number the
# operating system uses for an open file), or None while no record is open.
# RECORD["path"] is where the file is, for reading it back. RECORD["seq"] is
# the number of the last event written. RECORD["broken"] becomes True when a
# write fails, and then nothing more is written. RECORD["ended"] becomes True
# when run_ended is written, and then nothing more is written either: a
# record has one ending.
RECORD = {"fd": None, "path": None, "seq": 0, "broken": False, "ended": False}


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


def open_record():
    """Create this run's directory, its output directory and its empty
    record, and return the run id. Stops the loop (exit 5) if the state
    directory does not exist or anything in it cannot be created: the loop
    does not run unrecorded.

    Who may do what in the state directory is set here, with modes:

      tenants/, <tenant>/, runs/, <run id>/   pass through, not list   (711)
      <run id>/record.jsonl                   root only                (600)
      <run id>/output/ and its files          read                     (755, 644)

    That is when tools run as another user (TOOL_USER). They can then read
    saved output and nothing else, and can change nothing. When tools run as
    the loop's own user, everything is made for that user only (700, 600).
    """
    # The loop never creates the state directory. In a container it exists
    # only when a volume is mounted there, so a missing directory means the
    # volume was forgotten, and the record would vanish with the container.
    if not STATE_DIR.is_dir():
        die(5, f"the state directory {STATE_DIR} does not exist. In a container, mount a "
               f"volume there: -v loop-up-state:{STATE_DIR}")
    shared = bool(AS_TOOL_USER)
    pass_mode, read_mode = (0o711, 0o755) if shared else (0o700, 0o700)
    # The loop did not create the state directory, so it does not set its
    # mode. It checks it. 0o001 is the bit that lets any other user pass
    # through a directory.
    if shared and not os.stat(STATE_DIR).st_mode & 0o001:
        die(5, f"the tool user cannot pass through the state directory {STATE_DIR}, so no tool "
               f"could read saved output. Set its mode: chmod o+x {STATE_DIR}")
    tenants = STATE_DIR / "tenants"
    tenant_dir = tenants / TENANT
    runs = tenant_dir / "runs"
    try:
        make_dir(tenants, pass_mode)
        if make_dir(tenant_dir, pass_mode):
            # Say so, because a mistyped name becomes a new tenant.
            print(f'loop.py: new tenant "{TENANT}": created {tenant_dir}', file=sys.stderr, flush=True)
        make_dir(runs, pass_mode)
        # The run id is the time now, in UTC, and a counter: 20261209T153045Z-0.
        # Try -0, and if that directory exists, -1, and so on. make_dir cannot
        # succeed twice for one name, so two runs started in the same second
        # get different directories. No counter is stored and no lock is held.
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        n = 0
        while not make_dir(runs / f"{stamp}-{n}", pass_mode):
            n += 1
        run_id = f"{stamp}-{n}"
        output = runs / run_id / "output"
        make_dir(output, read_mode)
        path = runs / run_id / "record.jsonl"
        # Open the record.
        #   O_WRONLY   for writing only: reading it back opens it again
        #   O_APPEND   every write goes to the end of the file
        #   O_CREAT    create the file
        #   O_EXCL     and fail if it is already there
        #   0o600      readable and writable by its owner only
        RECORD["fd"] = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL, 0o600)
        RECORD["path"] = path
        CONTEXT["output_dir"] = output
        # Put the new names on disk too.
        for directory in (output, runs / run_id, runs, tenant_dir, tenants, STATE_DIR):
            sync_dir(directory)
    except OSError as e:
        die(5, f"the record could not be created ({e.strerror or e}: {e.filename or STATE_DIR})")
    print(f"loop.py: record: {path}", file=sys.stderr, flush=True)
    return run_id


def record(event, **fields):
    """Add one event to the record, and return only when it is on disk.

    Every action the loop takes is recorded first, by a call to this
    function. If the line cannot be written, the loop stops (exit 5) before
    the action happens.

    **fields collects the named arguments into a dictionary, so
    record("model_request", step=1) writes {"seq": ..., "time": ...,
    "event": "model_request", "step": 1}.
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
        with open(RECORD["path"], encoding="utf-8") as f:
            return [json.loads(line) for line in f]
    except (OSError, ValueError) as e:
        RECORD["broken"] = True
        die(5, f"the record could not be read back ({e}). Stopping.")


# ---------------------------------------------------------------- saved output

# What saved output looks like
#
# Two files for every call, in the run's output directory, named by the
# call's id:
#
#   call_00007.args   the call's arguments, as the model sent them
#   call_00007.out    what the tool printed, byte for byte. For a call that
#                     did not run, the error the model was given.
#
# The model is shown only part of a long result. The whole is here, where
# the model can find it with search and read it in pieces with read_file.
# Tools can read these files and cannot change them: they belong to the
# loop's user.
#
# The files are part of what the loop records. A file is on disk before the
# line in the record that names it, and a file that cannot be written stops
# the loop (exit 5), as a record that cannot be written does.

def save_failed(error):
    """A saved file could not be written. Write nothing more, and stop."""
    RECORD["broken"] = True
    die(5, f"a saved file could not be written ({error.strerror or error}). Stopping.")


def open_saved(name):
    """Create one file in the run's output directory, for writing, and
    return its file descriptor. The file must not exist yet (O_EXCL)."""
    mode = 0o644 if AS_TOOL_USER else 0o600
    try:
        fd = os.open(CONTEXT["output_dir"] / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        # Set the mode exactly: the system may have removed bits from it.
        os.fchmod(fd, mode)
        return fd
    except OSError as e:
        save_failed(e)


def write_saved(fd, data):
    """Write all of data to a saved file. os.write may take only part of a
    large piece, so it is called until nothing is left."""
    try:
        while data:
            data = data[os.write(fd, data):]
    except OSError as e:
        save_failed(e)


def close_saved(fd):
    """Put a saved file on disk, with its name, and close it."""
    try:
        os.fsync(fd)
        os.close(fd)
        sync_dir(CONTEXT["output_dir"])
    except OSError as e:
        save_failed(e)


def save(name, data):
    """Save data as one file in the run's output directory, and return only
    when it is on disk. The stop signals are held back meanwhile, as they are
    while a line of the record is written."""
    held_before = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        fd = open_saved(name)
        write_saved(fd, data)
        close_saved(fd)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held_before)


def saved_path(name):
    """The full path of a saved file, as the model is told it."""
    return str(CONTEXT["output_dir"] / name)


def to_bytes(text):
    """Text as UTF-8 bytes. A character that cannot be written as UTF-8 (a
    rare fault in a model's reply) becomes a question mark."""
    return text.encode("utf-8", "replace")


def cut_end(data):
    """data, shortened by up to three bytes so that it does not end partway
    through a character. In UTF-8 a character takes one to four bytes: a
    first byte that says how many, then bytes that all start with the bits
    10."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte & 0xC0 != 0x80:  # not one of the following bytes: a first byte
            needs = 1 if byte < 0x80 else 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
            return data if back >= needs else data[:-back]
    return data


def cut_start(data):
    """data, without up to three leading bytes that are the rest of a
    character whose first byte was cut away."""
    skip = 0
    while skip < min(3, len(data)) and data[skip] & 0xC0 == 0x80:
        skip += 1
    return data[skip:]


def as_text(data):
    """Bytes as text for the conversation. A byte that is not valid UTF-8
    becomes a question mark, at most one for each such byte, so the text is
    never longer than the bytes it came from."""
    return bytes(data).decode("utf-8", "replace").replace("\ufffd", "?")


def shown_result(first, last, total, name, room, exit_code=None):
    """What the model is shown of one result, in room bytes or fewer.
    Returns (text, used): the text, and how many bytes of the result are in
    it.

    first is the result's first bytes and last is its last bytes, as many
    of each as were kept. total is its whole size. A result that fits in
    the room is shown whole. A longer one is shown as its start and its
    end, half the room each, with one line between them that says how much
    was left out and where the whole is. With no room left, that line is
    all there is.

    Bytes that are not valid UTF-8 are replaced, because the conversation is
    text. See as_text. Trailing new lines are dropped, as the shell's $(...)
    does.
    """
    if total <= room:
        text = as_text(first).rstrip("\n")
        if exit_code not in (None, 0) and not text.strip():
            text = "the tool failed and gave no reason"
        return text, total
    half = room // 2
    start = cut_end(bytes(first[:half]))
    # last[-half:] is the last "half" bytes. With half at 0 it would be all
    # of them, so that case is written out.
    end = cut_start(bytes(last[-half:])) if half else b""
    used = len(start) + len(end)
    if not used:
        return (f"[Not shown: this turn's results have used their allocation. "
                f"The whole output, {total} bytes: {saved_path(name)}]"), 0
    return (as_text(start).rstrip("\n")
            + f"\n[... {total - used} of {total} bytes left out. The whole output: {saved_path(name)} ...]\n"
            + as_text(end).rstrip("\n")), used


def loop_result(call_id, text):
    """The result of a call that did not run: an error the loop wrote. It is
    saved as the call's .out file, like any other result. Returns (content,
    exit code, size): there is no exit code, because no tool ran to an exit.

    The loop's own messages are short and the model needs them, so they are
    shown whatever is left of the results' allocation, and take nothing
    from it.
    """
    data = to_bytes(text)
    save(f"{call_id}.out", data)
    whole = CONTEXT["results_bytes"]
    shown, used = shown_result(data[:whole], data[-(whole // 2 or 1):], len(data), f"{call_id}.out", whole)
    return shown, None, len(data)


def stop_on_signal(signal_number, frame):
    """Called when SIGTERM or SIGHUP arrives. Record the ending and stop with
    the shell's usual exit code for a signal, 128 plus the signal's number:
    143 for SIGTERM, 129 for SIGHUP. The two arguments are what Python passes
    to every signal handler; frame is not used."""
    reason = "terminated" if signal_number == signal.SIGTERM else "hangup"
    end_run(reason, 128 + signal_number)


def end_run(reason, code, message=None):
    """End the run: record how it ended, print the message if there is one,
    and stop with the given exit code. The ending is recorded first, so a
    finished record always has run_ended as its last line."""
    # The run is ending. Ignore the stop signals from here on, so a second
    # one cannot cut the ending short.
    for stop_signal in STOP_SIGNALS:
        signal.signal(stop_signal, signal.SIG_IGN)
    # The message may quote what the LLM service said, and a service can
    # repeat the API key in an error. The key is never written or shown.
    if message and API_KEY:
        message = message.replace(API_KEY, "[the API key]")
    record("run_ended", reason=reason, exit_code=code, detail=message)
    if message:
        print(f"loop.py: {message}", file=sys.stderr)
    sys.exit(code)


# What a tool call looks like
#
# The model's only output is a reply. Because the request lists tools, the
# model may reply with requests to use them in place of plain text. Each
# request is a "tool call". It is data in a reply. Nothing has run.
#
# A reply with two tool calls:
#
#   {"role": "assistant", "content": "",
#    "tool_calls": [
#      {"id": "call_dtjpppvw", "type": "function",
#       "function": {"name": "write_file",
#                    "arguments": "{\"path\": \"fib.py\", \"content\": \"...\"}"}},
#      {"id": "call_k3m9x2ab", "type": "function",
#       "function": {"name": "run_command",
#                    "arguments": "{\"command\": \"python3 fib.py\"}"}}]}
#
# The arguments arrive as JSON written inside a string, so the loop has to
# unpack them, and they may not unpack. The ids are the service's, usually
# random letters. The loop replaces each with a number of its own, counted
# through the run: call_00001, call_00002. It answers every call with a
# message tagged with the id of the call it answers:
#
#   {"role": "tool", "tool_call_id": "call_00002",
#    "content": "exit 0\n0 1 1 2 3 5 8 13 21 34"}
#
# A reply with text and no "tool_calls" is the model's final answer.


# ---------------------------------------------------------------- loading tools

def load_tools(tools_dir):
    """Ask every executable file in tools_dir to describe itself.

    Returns {name: (path, description)}. Stops the loop (exit 3) if any tool
    fails to describe itself or gives a description the loop cannot use: a
    tool that half works is harder to debug than a loop that will not start.
    """
    if not tools_dir.is_dir():
        die(3, f"no tools directory at {tools_dir}")
    tools = {}
    for path in sorted(tools_dir.iterdir()):
        # Only executable files are tools. Hidden files are skipped.
        if path.name.startswith(".") or not path.is_file() or not os.access(path, os.X_OK):
            continue
        try:
            # The operating system starts the tool. It has 10 seconds to print
            # its description and exit 0.
            #   [str(path), "--schema"]    the program and its one argument
            #   stdin=subprocess.DEVNULL   give it no input
            #   capture_output=True        keep what it prints, on both streams
            #   timeout=10                 stop waiting after 10 seconds
            #   **AS_TOOL_USER             as the tool user, if there is one
            proc = subprocess.run([str(path), "--schema"], stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=10, **AS_TOOL_USER)
            if proc.returncode != 0:
                # Show what the tool said on standard error, such as
                # "jq: command not found", so the reason can be fixed.
                # [-500:] keeps the last 500 characters.
                said = proc.stderr.decode("utf-8", "replace").strip()[-500:]
                problem = f"--schema exited with {proc.returncode}" + (f": {said}" if said else "")
            else:
                description = json.loads(proc.stdout)
                problem = description_problem(description, path.name)
        except subprocess.TimeoutExpired:
            problem = "--schema did not finish within 10 seconds"
        except (OSError, ValueError) as e:
            problem = str(e)
        if problem:
            die(3, f"tool {path.name} could not be loaded: {problem}")
        # A tool's name must equal its file name, and two files in one
        # directory cannot share a name, so two tools never claim one name.
        tools[path.name] = (path, description)
    if not tools:
        die(3, f"no tools found in {tools_dir}")
    return tools


def description_problem(description, file_name):
    """What is wrong with a tool's description, or "" if nothing is.

    The description is the JSON the LLM API expects for one tool: a function
    with a name, a description and its parameters as a JSON Schema object.
    """
    # The outer shape first: a dictionary whose "type" is "function" and whose
    # "function" is itself a dictionary.
    fn = description.get("function") if isinstance(description, dict) else None
    if not isinstance(description, dict) or description.get("type") != "function" or not isinstance(fn, dict):
        return 'the description must be {"type": "function", "function": {...}}'
    if fn.get("name") != file_name:
        return f"its name is {fn.get('name')!r}, but its file name is {file_name!r}"
    if not isinstance(fn.get("description"), str):
        return "it has no description text"
    params = fn.get("parameters")
    if not isinstance(params, dict) or params.get("type") != "object":
        return 'its parameters must be a JSON Schema with "type": "object"'
    # The parts the loop reads when it checks a call must have the right
    # shape, or the first call to the tool would crash the loop.
    props = params.get("properties", {})
    if not isinstance(props, dict) or not all(isinstance(p, dict) for p in props.values()):
        return 'its "properties" must be an object that maps each argument to a JSON Schema'
    required = params.get("required", [])
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        return 'its "required" must be a list of argument names'
    return ""


# ---------------------------------------------------------------- checking a call

# JSON Schema type names, and the Python types json.loads produces for them.
# (int, float) means either one.
TYPES = {"object": dict, "array": list, "string": str, "integer": int,
         "number": (int, float), "boolean": bool, "null": type(None)}


def schema_problem(value, schema, where="arguments"):
    """Check a value against a JSON Schema: type, required, properties, items,
    enum. Returns "" if it passes, or a short description of the first problem.

    This is the part of JSON Schema that tool descriptions use. One rule goes
    further than JSON Schema's default: an object may hold only the properties
    the schema names, so a misspelled argument is caught, not ignored.
    """
    if not isinstance(schema, dict):
        return ""
    wanted = schema.get("type")
    if wanted:
        names = wanted if isinstance(wanted, list) else [wanted]
        # The next statement reads: the value must be of at least one of the
        # wanted types.
        # In Python, True is also an int. JSON's true is not a number, so
        # booleans are ruled out for "integer" and "number".
        if not any(isinstance(value, TYPES.get(n, object))
                   and not (n in ("integer", "number") and isinstance(value, bool)) for n in names):
            return f"{where} must be {' or '.join(names)}, not {json_type(value)}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{where} must be one of {json.dumps(schema['enum'])}"
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        for name in schema.get("required") or []:
            if name not in value:
                return f"{where}.{name} is required"
        for name, item in value.items():
            if name not in props:
                return f"{where}.{name} is not an argument of this tool"
            problem = schema_problem(item, props[name], f"{where}.{name}")
            if problem:
                return problem
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            problem = schema_problem(item, schema["items"], f"{where}[{i}]")
            if problem:
                return problem
    return ""


def json_type(value):
    """The JSON name of a value's type, for error messages the model reads."""
    for name, t in TYPES.items():
        if isinstance(value, t) and not (name == "integer" and isinstance(value, bool)):
            return name
    return type(value).__name__


def check_call(call, tools, offered):
    """Check one tool call before anything runs.

    Returns (name, arguments, error). error is "" if the call is well formed;
    otherwise it is the message that goes back to the model in place of a
    result, saying what is wrong and what to do. Whether a well-formed call
    may run is the policy's decision, made after this check.
    """
    # Take the call apart. A part that is missing or malformed becomes an
    # empty value, which fails a check below and is reported to the model.
    fn = call.get("function")
    fn = fn if isinstance(fn, dict) else {}
    name = fn.get("name") or ""
    if not isinstance(name, str):
        name = json.dumps(name)  # a name that is not text cannot match a tool
    raw = fn.get("arguments")
    if name not in tools:
        # The name is the model's own text and can be any length, so only
        # its first 100 characters are repeated back.
        return name, raw, (f"error: there is no tool named {name[:100]!r}. The tools are: "
                           f"{', '.join(sorted(offered))}. Call one of those.")
    # The API sends the arguments as a JSON string. Some services send an
    # object, which is also accepted. A call with no arguments at all is
    # treated as an empty object.
    if raw is None or raw == "":
        args = {}
    elif isinstance(raw, str):
        try:
            args = json.loads(raw)
        except json.JSONDecodeError as e:
            return name, raw, (f"error: the arguments for {name} are not valid JSON ({e}). "
                               f"Send the call again with the arguments as one JSON object.")
    else:
        args = raw
    # tools[name] is (path, description). [1] picks the description, and the
    # two keys after it reach the tool's parameters.
    schema = tools[name][1]["function"]["parameters"]
    problem = schema_problem(args, schema)
    if problem:
        return name, args, (f"error: invalid arguments for {name}: {problem}. Send the call "
                            f"again with arguments that match the tool's parameters.")
    return name, args, ""


# ---------------------------------------------------------------- the policy

# What a policy looks like
#
# A policy is a JSON file with a list of rules and, if it sets them, the
# step limit and the two shares of the window. The first rule that matches
# a call decides what happens to it. A call no rule matches is refused.
#
#   {"max_steps": 50,
#    "results_share": 0.25, "reply_share": 0.25,
#    "rules": [
#     {"tool": "read_file",   "action": "run"},
#     {"tool": "write_file",  "path": "src/*", "action": "ask"},
#     {"tool": "write_file",  "action": "run"},
#     {"tool": "run_command", "action": "ask", "note": "a person reads it"}]}
#
# "action" is run, ask or refuse. "path", if present, must match the file the
# call would touch. "note" is for the person reading the file; the loop
# ignores it. "max_steps" is how many calls to the model one run may make.
#
# The two shares are parts of the model's window:
#
#   results_share   one turn's tool results, all of them together
#   reply_share     the model's reply
#
# The rest of the window is the static part, which the loop measures, and
# the history, which has what is left.
#
# There are two levels. The project's file, policy.json, holds for every
# tenant. A tenant's file, tenants/<tenant>/policy.json beside it, holds only
# what differs for that tenant. The loop puts the tenant's rules in front of
# the project's and reads the result as one list. Each value is the tenant's
# if its file gives one, else the project's, else the default.

ACTIONS = ("run", "ask", "refuse")
RULE_FIELDS = ("tool", "action", "path", "note")
# The parts a policy file may have: the rules, the step limit and the two
# shares of the window.
POLICY_PARTS = ("rules", "max_steps", "results_share", "reply_share")


def load_policy(path, tools, tenant=False):
    """Read one policy file and check it.

    Returns (rules, values). values holds the step limit and the shares
    of the window this file gives, by name, and nothing for the ones it leaves
    out. Stops the loop (exit 3) if the file cannot be read or is broken: a
    policy that half works could let through a call it was written to stop.

    The project's file must have rules. A tenant's file need not: it holds
    only what differs, and that may be one value alone.
    """
    try:
        with open(path, encoding="utf-8") as f:
            policy = json.load(f)
    except (OSError, ValueError) as e:
        die(3, f"policy {path} could not be read: {e}")
    if not isinstance(policy, dict):
        die(3, f'policy {path}: the file must be a JSON object, such as {{"rules": [...]}}')
    extra = [k for k in policy if k not in POLICY_PARTS]
    if extra:
        die(3, f"policy {path}: {extra[0]!r} is not a part of a policy. The parts are: {', '.join(POLICY_PARTS)}")
    # The project's file must have rules. A tenant's file may leave them out.
    rules = policy.get("rules", [] if tenant else None)
    if not isinstance(rules, list):
        if tenant and "rules" in policy:
            die(3, f'policy {path}: "rules" must be a list')
        die(3, f'policy {path}: the file must be {{"rules": [...]}}')
    for n, rule in enumerate(rules, 1):
        problem = rule_problem(rule, tools)
        if problem:
            die(3, f"policy {path}: rule {n}: {problem}")
    values = {name: policy[name] for name in POLICY_PARTS[1:] if name in policy}
    for name, value in values.items():
        problem = value_problem(name, value)
        if problem:
            die(3, f"policy {path}: {name} must be {problem}, not {value!r}")
    return rules, values


def value_problem(name, value):
    """What a policy value must be, if it is not that, or "" if it is fine.

    True and False count as whole numbers in Python, so they are excluded by
    name.
    """
    whole = isinstance(value, int) and not isinstance(value, bool)
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "max_steps":
        return "" if whole and value >= 1 else "a whole number greater than 0"
    # A share of the window. "0 < value < 1" is False for NaN too.
    return "" if number and 0 < value < 1 else "a number above 0 and below 1"


def tenant_policy_file(project_file, tenant):
    """Where a tenant's policy is looked for: tenants/<tenant>/policy.json,
    in the directory that holds the project's policy file.

    A tenant's policy is kept with the loop's own files, beside policy.json.
    The state directory holds what the loop writes, and a policy is what a
    person writes. What the agent must not change has to be outside what its
    tools can write to: in the container these files belong to root, and
    tools run as another user.
    """
    return Path(project_file).parent / "tenants" / tenant / "policy.json"


def rule_problem(rule, tools):
    """What is wrong with one rule, or "" if nothing is."""
    if not isinstance(rule, dict):
        return "a rule must be an object"
    extra = [k for k in rule if k not in RULE_FIELDS]
    if extra:
        return f"{extra[0]!r} is not a field of a rule. The fields are: {', '.join(RULE_FIELDS)}"
    if rule.get("tool") not in tools:
        return f"there is no tool named {rule.get('tool')!r}"
    if rule.get("action") not in ACTIONS:
        return f"the action must be one of {', '.join(ACTIONS)}, not {rule.get('action')!r}"
    if "path" in rule:
        if not isinstance(rule["path"], str):
            return "the path must be text"
        # The tool's description says which arguments it takes.
        params = tools[rule["tool"]][1]["function"]["parameters"].get("properties", {})
        if "path" not in params:
            return f"{rule['tool']} has no path argument, so a rule for it cannot name a path"
    if "note" in rule and not isinstance(rule["note"], str):
        return "the note must be text"
    return ""


def offered_tools(tools, rules):
    """The names of the tools the model is offered: every tool for which at
    least one rule that can be reached says run or ask. A tool the policy can
    only refuse is left out, so the model never learns it exists.

    A rule with no path matches every call to its tool, so no later rule for
    that tool is ever reached. With two levels of policy this is how a tenant
    overrides the project: a tenant's rule that refuses run_command sits in
    front of the project's rule that asks, and run_command is not offered.
    """
    offered = set()
    settled = set()  # tools whose calls an earlier rule with no path decides
    for rule in rules:
        name = rule["tool"]
        if name in settled:
            continue
        if rule["action"] != "refuse":
            offered.add(name)
        if "path" not in rule:
            settled.add(name)
    # Keep the order the tools were loaded in.
    return [name for name in tools if name in offered]


def path_in_work(path):
    """The file a path argument would touch, as a path relative to the working
    directory, or None if it is not inside it.

    It is resolved the way the file tools resolve it: "." and ".." are
    removed and symbolic links are followed. A rule is about the file, not
    the text, so "./src/a.py" and "src/a.py" give the same answer.
    """
    if not isinstance(path, str):
        return None
    # The bash tools lose two things from a path before they use it: a NUL
    # character is dropped, and new lines at the end are removed (see bugs 1
    # and 2 in docs/KNOWN-BUGS.md). Remove them here too, so the rule sees the
    # file the tool will touch. Otherwise "src/a.py" with a NUL in it would
    # slip past a rule for src/*.
    path = path.replace("\0", "").rstrip("\n")
    root = os.path.realpath(os.getcwd())
    # os.path.join keeps an absolute path as it is.
    full = os.path.realpath(os.path.join(root, path))
    # commonpath gives the longest directory the two share. If that is the
    # working directory, the file is inside it.
    if full == root or os.path.commonpath([root, full]) != root:
        return None
    return os.path.relpath(full, root)


def decide(name, args, rules):
    """Look a call up in the policy. Returns (action, rule number), where the
    rule number counts from 1, or ("refuse", None) if no rule matches."""
    for n, rule in enumerate(rules, 1):
        if rule["tool"] != name:
            continue
        if "path" in rule:
            # fnmatchcase matches a pattern such as "src/*", where * matches
            # any run of characters, "/" included.
            where = path_in_work(args.get("path"))
            if where is None or not fnmatch.fnmatchcase(where, rule["path"]):
                continue
        return rule["action"], n
    return "refuse", None


# ---------------------------------------------------------------- asking the person

def open_terminal():
    """Open the terminal the loop was started from, for reading and writing,
    and return its file descriptor (a number the operating system uses for
    an open file), or None if there is no terminal. /dev/tty names that
    terminal, whatever standard input is."""
    try:
        return os.open("/dev/tty", os.O_RDWR)
    except OSError:
        return None


def ask_person(tty, shown_call):
    """Ask on the terminal whether a call may run. True means yes. Anything
    but y or yes is no, including an empty line and the end of input. There
    is no time limit: approval is a real stop."""
    # Throw away anything typed before the question appears, such as a "y"
    # pressed while the model was working. Only an answer typed after the
    # person has seen the call counts.
    termios.tcflush(tty, termios.TCIFLUSH)
    # The call is on standard error, above. If standard error is not the
    # terminal, for example because it goes to a file, show the call on the
    # terminal too, so the person knows what they are allowing.
    if not os.isatty(sys.stderr.fileno()):
        os.write(tty, (shown_call + "\n").encode("utf-8", "replace"))
    os.write(tty, b"Allow this call? [y/N] ")
    # Read one line. closefd=False leaves the terminal open when the reader
    # is closed, because the caller closes it.
    with open(tty, encoding="utf-8", errors="replace", closefd=False) as reader:
        answer = reader.readline()
    return answer.strip().lower() in ("y", "yes")


# ---------------------------------------------------------------- running a tool

def tool_start():
    """The arguments subprocess takes to start a tool: as the tool user, if
    there is one, and with the loop's two additions to its environment."""
    environment = dict(AS_TOOL_USER.get("env", os.environ))
    environment.update(TOOL_ENV)
    return {**AS_TOOL_USER, "env": environment}


def run_tool(path, args, call_id):
    """Start the tool as a process, give it the arguments on standard input,
    and return (content, exit code, size). The content is that of the result
    message: "exit N", then what the tool printed on standard output, as far
    as the results' allocation allows. size is how many bytes it printed in
    all.

    What the tool prints goes into the call's .out file as it arrives. The
    loop keeps only the start and the end in memory, so a tool that prints
    30 MB costs the loop a few kilobytes.

    The tool's standard error is not captured. It goes to the terminal, for
    the person running the loop, and the model never sees it. The tool runs
    in the loop's working directory, as the tool user if TOOL_USER is set.
    Nothing limits how long it runs. A tool killed by a signal shows a
    negative exit code, the signal's number.

    If the tool cannot be started at all, the content is an error with no
    exit line, and the exit code is None.
    """
    name = f"{call_id}.out"
    # The most that could be shown of one result is the whole allocation, so
    # that is the most the loop keeps of its start, and half that of its end.
    cap = CONTEXT["results_bytes"]
    half = max(1, cap // 2)
    try:
        # The arguments go into a temporary file with no name, and the tool
        # reads them from it as its standard input. A file, where stage 3
        # used a pipe, lets the loop read the tool's output without having
        # to feed its input at the same time.
        with tempfile.TemporaryFile() as given:
            given.write(json.dumps(args).encode())
            given.seek(0)  # back to the start, for the tool to read from
            # The operating system starts the tool.
            #   stdin=given              the arguments, as JSON text
            #   stdout=subprocess.PIPE   a pipe the loop reads, below
            #   stderr=None              leave its error stream on the terminal
            #   **tool_start()           as the tool user, if there is one. See
            #                            "who a tool runs as", below.
            proc = subprocess.Popen([str(path)], stdin=given, stdout=subprocess.PIPE,
                                    stderr=None, **tool_start())
    except OSError as e:
        return loop_result(call_id, f"error: {path.name} could not be started ({e}).")
    # The loop writes the file. The tool only ever holds the pipe, so it has
    # no way to write to the file itself, then or later.
    fd = open_saved(name)
    first = bytearray()  # the first bytes, up to the allocation
    last = bytearray()   # the last bytes, up to half the allocation
    total = 0
    while True:
        # read1 returns what has arrived, up to 64 KB, and waits only when
        # nothing has. It returns nothing when the tool has closed its end.
        chunk = proc.stdout.read1(65536)
        if not chunk:
            break
        write_saved(fd, chunk)
        total += len(chunk)
        if len(first) < cap:
            first += chunk[:cap - len(first)]
        # Keep the newest bytes. [-half:] is the last "half" of them.
        last = (last + chunk)[-half:]
    proc.stdout.close()
    exit_code = proc.wait()
    # On disk before the result is recorded.
    close_saved(fd)
    # Show what is left of the allocation on this turn, and take it away.
    shown, used = shown_result(first, last, total, name, TURN["left"], exit_code)
    TURN["left"] -= used
    return f"exit {exit_code}\n{shown}", exit_code, total


# ---------------------------------------------------------------- who a tool runs as

# The loop writes the record, and the agent must never be able to change it.
# The same holds for the policy, the tools and this file. Yet the tools run
# in the loop's own container, and one of them runs any shell command.
#
# The kernel keeps them apart, with file ownership. In the container the loop
# runs as root. It starts every tool as another user, who has no special
# rights:
#
#   the working directory          belongs to the tool user: read and write
#   the records                    belong to root, closed to everyone else
#                                  (mode 600): a tool can do nothing
#   the saved output               belongs to root, open for reading: a tool
#                                  can read it and cannot change it
#   loop.py, tools, policy files   belong to root: a tool can read them and
#                                  cannot change them
#
# This holds for every tool and every command, whatever the policy says and
# whatever a person approves. The loop does not check anything: a tool that
# tries gets "Permission denied" from the kernel.

def use_tool_user():
    """Check TOOL_USER and fill in AS_TOOL_USER. Called once, at startup.

    Stops the loop (exit 2) if the user cannot be used. The loop does not
    carry on with less protection than it was asked for.
    """
    if not TOOL_USER:
        return
    try:
        # The system's list of users: name, user id, group id.
        user = pwd.getpwnam(TOOL_USER)
    except KeyError:
        die(2, f"TOOL_USER is {TOOL_USER!r}, and there is no such user")
    # User id 0 is root, whatever the name. Tools run as root would have
    # every right the loop has.
    if user.pw_uid == 0:
        die(2, f"TOOL_USER is {TOOL_USER!r}, which is root. Tools must run as a user with no special rights")
    # Only root may start a program as another user.
    if os.geteuid() != 0:
        die(2, f"TOOL_USER is set, so tools run as {TOOL_USER!r}. Only root can start them "
               f"as another user, and the loop is not running as root")
    # Tools work in the working directory, so it must be theirs. A volume
    # left from an earlier stage holds root's files.
    if os.stat(".").st_uid != user.pw_uid:
        die(2, f"the working directory {os.getcwd()} does not belong to the user {TOOL_USER!r}, "
               f"who runs the tools. In a container, start from a new volume: ./reset.sh")
    # The arguments subprocess.run takes to start a program as that user:
    #   user, group       its user id and its group id
    #   extra_groups=[]   and no other group. Without this the tool would
    #                     keep root's groups.
    #   env               the loop's environment, with HOME set to the
    #                     working directory, so a program that writes to its
    #                     home directory writes there
    AS_TOOL_USER.update(user=user.pw_uid, group=user.pw_gid, extra_groups=[],
                        env={**os.environ, "HOME": os.getcwd(), "USER": TOOL_USER, "LOGNAME": TOOL_USER})


# ---------------------------------------------------------------- the LLM

def ask_model(body):
    """Send one request to the LLM. body is the request's body, as a
    dictionary. Returns (response, reply): the whole response as it arrived,
    and the model's reply, which is the message at .choices[0].message of
    the response. The server keeps no state between calls, so every call
    carries everything. Ends the run (exit 1) if the request fails."""
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    try:
        # Build the request, send it and read the whole response as text.
        # json.dumps turns the body into JSON text. "with" closes the
        # connection when its block ends.
        request = urllib.request.Request(f"{BASE_URL}/chat/completions", method="POST",
                                         data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(request) as response:
            text = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        # The service answered with an error status. Its body usually says why.
        end_run("request failed", 1, f"request failed: HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
    except (urllib.error.URLError, OSError) as e:
        end_run("request failed", 1, f"request failed: {getattr(e, 'reason', e)}")
    except (http.client.HTTPException, ValueError) as e:
        # A response that is not valid HTTP, one cut short, or a base URL
        # that is not a URL.
        end_run("request failed", 1, f"request failed: {type(e).__name__}: {e}")
    try:
        # Parse the response and take the model's message out of it. If any
        # step fails, the response is not what the API promises.
        response = json.loads(text)
        reply = response["choices"][0]["message"]
        if not isinstance(reply, dict):
            raise TypeError
    except (ValueError, KeyError, IndexError, TypeError):
        end_run("request failed", 1, f"request failed: no message in the response: {text}")
    return response, reply


def count(response, name):
    """One of the token counts in a response, or None if it is not there.
    name is "prompt_tokens", the service's count of the request, or
    "completion_tokens", its count of the reply."""
    usage = response.get("usage") if isinstance(response, dict) else None
    value = usage.get(name) if isinstance(usage, dict) else None
    # True and False count as whole numbers in Python, so they are excluded.
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def say_if_no_count(response):
    """Say once, on standard error, that the service reports no token
    counts. The loop then sizes everything by bytes."""
    if TOLD["no_count"]:
        return
    if count(response, "prompt_tokens") is None or count(response, "completion_tokens") is None:
        TOLD["no_count"] = True
        print("loop.py: the service reported no token count, so the loop sizes requests by their "
              "bytes alone and can use only a part of the window", file=sys.stderr, flush=True)


def cut_off(response):
    """True if the model stopped because it reached its output limit or ran
    out of window. The response says so: finish_reason is "length"."""
    try:
        return response["choices"][0].get("finish_reason") == "length"
    except (KeyError, IndexError, TypeError, AttributeError):
        return False


# ---------------------------------------------------------------- reading a reply

def reply_text(content):
    """The text of a reply. Most services send a string. Some send a list of
    parts, such as [{"type": "text", "text": "..."}]; their text is joined.
    Anything else cannot be read, and counts as no text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Join the text of every part that has text.
        return "".join(p["text"] for p in content
                       if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def tidy_calls(calls, seen):
    """The tool calls of a reply, as a list of call objects, each with an id
    the loop gives it. seen is how many calls this run has had before this
    reply.

    The loop numbers the calls of a run as they arrive: call_00001,
    call_00002 and so on. A service sends an id of its own with each call,
    usually random letters, such as call_dtjpppvw. The loop does not use it,
    for two reasons. The loop's ids cannot repeat within a run, whatever the
    service sends, and the record uses the id to tie together every line
    about one call. A number also shows the order the calls came in. The
    service's id is not lost: the record keeps the reply as it arrived.

    A model can send a malformed reply. Rather than crash, the loop makes
    every call something it can check, so that a malformed call is reported
    back to the model as an error it can correct."""
    if not calls:
        return []
    if not isinstance(calls, list):
        calls = [calls]
    tidy = []
    for n, call in enumerate(calls, seen + 1):
        # Copy the call, so the reply as it arrived is left alone. A call that
        # is not a dictionary becomes an empty call, which fails the check.
        call = dict(call) if isinstance(call, dict) else {"type": "function", "function": {}}
        # {n:05d} writes the number with five digits, zeros in front, so the
        # ids line up in a listing and sort in the order the calls came.
        call["id"] = f"call_{n:05d}"
        tidy.append(call)
    return tidy


# ---------------------------------------------------------------- the view

# What the view is
#
# The record holds everything. The view is what the model is shown of it on
# one turn: a list of messages, built from the record and from nothing else.
#
#   the person's request                         always first, always whole
#   a summary of older steps                     if one has been written
#   every message since, in order                the model's replies, each
#                                                call's result, the loop's notes
#
# One thing shortens it. When the history has outgrown its allocation, a
# summary takes the place of the steps so far. The record does not change.
#
# In this file a view is a list of items, one for each message:
#
#   {"seq": 12, "message": {...}}
#
# "seq" is the number of the event the message came from.

def calls_of(message):
    """The tool calls in a message: a list, empty for any message but a
    reply that asked for tools. Every call in it has the id the loop gave."""
    calls = message.get("tool_calls")
    return calls if isinstance(calls, list) else []


def view_of(events):
    """Build the view from the record's events. This follows "Building a
    request from the record" in docs/DESIGN.md."""
    first = events[0]
    # Start with one message: the person's request.
    items = [{"seq": first["seq"], "message": {"role": "user", "content": first["request"]}}]
    for e in events[1:]:
        kind = e["event"]
        # A summary's reply has no message: it is not part of the
        # conversation. The summary arrives with summary_added.
        if kind in ("model_reply", "message_added", "tool_result") and e["message"] is not None:
            items.append({"seq": e["seq"], "message": e["message"]})
        elif kind == "summary_added":
            # Take out every message the summary stands for, and any earlier
            # summary, and put this one right after the request.
            low, high = e["replaces"]
            items = [i for i in items
                     if i is items[0] or not (i.get("summary") or low <= i["seq"] <= high)]
            items.insert(1, {"seq": e["seq"], "message": e["message"], "summary": True})
    return items


def turn_body(items, tool_list):
    """The body of a request for the model's next turn: the view, the
    offered tools' descriptions, and how much the model should think."""
    body = {"model": MODEL, "messages": [i["message"] for i in items]}
    # Some services reject an empty tool list, so leave it out when the policy
    # offers no tool.
    if tool_list:
        body["tools"] = tool_list
    if REASONING_EFFORT:
        body["reasoning_effort"] = REASONING_EFFORT
    return body


# ---------------------------------------------------------------- sizing a request

# How the loop knows how big the history is
#
# The loop cannot count tokens: every model splits text its own way. The
# service can, and it reports two counts with every reply: how many tokens
# the request held, and how many the reply holds.
#
# The first request of a run holds the static part and nothing else, so the
# service's count of it is the size of the static part. After that:
#
#   history = the service's count of the last request
#             + its count of the reply
#             - the static part
#
# This turn's tool results are not in that figure. The service has not
# counted them yet, and they have an allocation of their own.
#
# The history's allocation is what the other parts leave:
#
#   the window - the reply's allocation - the results' allocation
#              - the static part
#
# Before the service has counted anything, and with a service that reports
# no counts, the loop goes by bytes. A token is at least one byte, so text
# never holds more tokens than it has bytes. English runs to about 4 bytes
# a token, so going by bytes overstates it about four times.

def json_bytes(value):
    """How many bytes a value takes as JSON, the way a request carries it."""
    return len(json.dumps(value).encode())


def counted(events):
    """What the service's counts say about the view these events give.
    Returns (static, history, last_request), or (None, None, None) if the
    service has not counted every turn.

    static is the size of the static part in tokens: the service's count of
    the run's first request. history is the size of the history: everything
    after the static part, up to and including the newest reply, without
    that reply's tool results. last_request is the service's count of the
    last request for a turn.
    """
    static = None
    history = None
    last_request = None
    reply_tokens = 0    # the newest reply the view keeps
    results = 0         # bytes of that reply's tool results
    notes = 0           # bytes of the loop's notes added since that reply
    summary_tokens = 0
    for e in events:
        kind = e["event"]
        if kind == "model_reply" and e.get("purpose") == "turn":
            request, reply = count(e["response"], "prompt_tokens"), count(e["response"], "completion_tokens")
            if request is None or reply is None:
                return None, None, None
            if static is None:
                static = request
            last_request = request
            # A reply the loop did not keep, such as an empty one, is not in
            # the view, so it adds nothing.
            if e["message"] is not None:
                reply_tokens, results, notes = reply, 0, 0
                history = request + reply - static
            else:
                history = request - static
        elif kind == "model_reply" and e.get("purpose") == "summary":
            summary_tokens = count(e["response"], "completion_tokens")
            if summary_tokens is None:
                return None, None, None
        elif kind == "tool_result" and e["message"] is not None:
            results += json_bytes(e["message"])
        elif kind == "message_added" and history is not None:
            # A note from the loop to the model. The service has not counted
            # it yet, so it goes in at its bytes.
            notes += json_bytes(e["message"])
            history += json_bytes(e["message"])
        elif kind == "summary_added" and static is not None:
            # The history is now the summary, the newest reply and what
            # followed it. The summary's first line is the loop's.
            own_line = len(to_bytes(str(e["message"]["content"]).split("\n", 1)[0])) + 1
            history = summary_tokens + own_line + reply_tokens + notes
            # A note after the newest results means they are no longer
            # waiting for their own allocation, so they count here, at
            # their bytes.
            if notes:
                history += results
    return static, history, last_request


def newest_results(items):
    """How many items at the end of the view are tool results: the results
    of the newest reply's calls, which have their own allocation."""
    n = 0
    while n < len(items) - 1 and items[-1 - n]["message"].get("role") == "tool":
        n += 1
    return n


def sizes_of(events, items, body, tool_list):
    """Returns (bytes, static, history, allocation) for a request for a
    turn: the size of its body in bytes, the sizes of its static part and
    of its history in tokens, and the history's allocation.

    With no counts from the service the two sizes are the bytes of those
    parts of the body, which are never fewer than their tokens.

    The history's allocation is what the reply's allocation, the results'
    and the static part leave of the window. When the view does not end
    with tool results, no results are waiting to be counted: the last ones
    are already in the history's figure. The results' allocation is then
    free, and the history has it as well.
    """
    nbytes = json_bytes(body)
    waiting = newest_results(items)
    static, history, last_request = counted(events)
    if static is None:
        static = json_bytes(turn_body(items[:1], tool_list))
        history = sum(json_bytes(i["message"]) for i in items[1:len(items) - waiting])
    allocation = CONTEXT["window"] - CONTEXT["reply"] - static - (CONTEXT["results_bytes"] if waiting else 0)
    # A static part larger than the rest of the input leaves nothing.
    return nbytes, static, history, max(0, allocation)


# ---------------------------------------------------------------- the summary

# What a summary replaces
#
# Everything between the person's request and the newest turn: the model's
# last reply that asked for tools, and the results of those calls. The
# newest turn stays as it is, because the model has not acted on it yet.
#
# The model writes the summary, in a request of its own: the person's
# request and the steps to be replaced, then the instruction, with no tools
# offered. The loop then shows the summary right after the request, in place
# of the steps it stands for.
#
# A summary is the only way the loop shortens history. If the summary fails,
# or the view still does not fit, the run ends.

def older_steps(items):
    """The items a summary would replace, or an empty list if there is
    nothing to summarize."""
    # Where the replies that asked for tools are in the view.
    replies = [index for index, item in enumerate(items) if calls_of(item["message"])]
    # The newest of them stays, with everything after it. A summary never
    # replaces part of a message, and never parts a call from its result.
    boundary = replies[-1] if replies else len(items)
    steps = items[1:boundary]
    # An earlier summary by itself is not something to summarize.
    return steps if any(not i.get("summary") for i in steps) else []


def summarize(events, items, steps, max_steps, history, allocation):
    """Ask the model to summarize the older steps, and record the summary.
    Returns the count of calls to the model, which the request adds to.
    Ends the run (exit 6) if there is nothing to summarize, or if the summary
    fails twice.
    """
    room = CONTEXT["summary_tokens"]
    older = older_steps(items)
    if not older:
        end_run("view too large", 6, f"stopped: the history holds about {history} tokens, its allocation is "
                                     f"{allocation}, and there are no older steps to summarize")
    # The request: the person's request and the older steps, as the view
    # shows them, then one more message that holds the instruction. No tools
    # are offered, so the model can only write.
    asking = {"seq": None, "message": {"role": "user", "content": CONTEXT["instruction"].strip()}}
    sent = [items[0]] + older + [asking]
    # max_tokens is the most the model may write. See summary_tokens, in
    # main().
    body = {"model": MODEL, "messages": [i["message"] for i in sent], "max_tokens": room}
    if REASONING_EFFORT:
        body["reasoning_effort"] = REASONING_EFFORT
    # The estimate of this request. The last request for a turn held these
    # same steps, so the service's count of it, plus the instruction's
    # bytes, covers this one. The body's bytes are the other figure.
    nbytes = json_bytes(body)
    estimate = nbytes
    static, history, last_request = counted(events)
    if last_request is not None:
        estimate = min(estimate, last_request + json_bytes(asking["message"]))
    # It fits in the window with room for the summary: the last request for
    # a turn fitted the input, and a summary may be no longer than the
    # reply's allocation less the instruction.
    for attempt in (1, 2):
        if steps == max_steps:
            end_run("step limit", 4, f"stopped: the step limit of {max_steps} calls to the model was reached")
        steps += 1
        record("model_request", step=steps, purpose="summary", bytes=nbytes, estimate=estimate)
        started = time.monotonic()
        response, reply = ask_model(body)
        seconds = round(time.monotonic() - started, 3)
        say_if_no_count(response)
        # The reply is not a message of the conversation, so "message" is
        # None. The summary reaches the view through summary_added, below.
        record("model_reply", step=steps, purpose="summary", seconds=seconds, response=response, message=None)
        summary = reply_text(reply.get("content")).strip()
        if summary and not reply.get("tool_calls") and not cut_off(response):
            break
    else:
        # "else" on a "for" runs when the loop was not left with "break":
        # both tries failed.
        end_run("summary failed", 6, "stopped: the model's summary was empty, cut off or carried a "
                                     "tool call, twice in a row")
    ids = [c["id"] for item in older for c in calls_of(item["message"])]
    seqs = [item["seq"] for item in older if not item.get("summary")]
    # If these steps began with an earlier summary, this one stands for the
    # calls that one stood for too.
    earlier = [e["calls"] for e in events if e["event"] == "summary_added" and e["calls"]]
    if earlier:
        ids = [earlier[-1][0]] + ids
    if ids:
        first_line = (f"[Summary of the earlier steps of this run, {ids[0]} to {ids[-1]}. Those steps are no "
                      f"longer shown. Each call's arguments and output are saved under {CONTEXT['output_dir']}]")
    else:
        first_line = "[Summary of the earlier steps of this run. Those steps are no longer shown.]"
    message = {"role": "user", "content": first_line + "\n" + summary}
    record("summary_added", message=message, replaces=[min(seqs), max(seqs)],
           calls=[ids[0], ids[-1]] if ids else None)
    print(f"loop.py: summary: the steps up to {ids[-1] if ids else 'here'} are now shown as a summary",
          file=sys.stderr, flush=True)
    return steps


# ---------------------------------------------------------------- the loop

def main():
    # Check the settings first. Nothing has been recorded yet, so a failure
    # here leaves no run behind.
    if len(sys.argv) != 2:
        print('usage: TENANT=name LLM_CONTEXT_WINDOW=tokens loop.py "your request"', file=sys.stderr)
        sys.exit(2)
    # isascii() and isdigit() together are True only for text made of the
    # digits 0 to 9.
    if MAX_STEPS and (not (MAX_STEPS.isascii() and MAX_STEPS.isdigit()) or int(MAX_STEPS) < 1):
        die(2, f"MAX_STEPS must be a whole number greater than 0, not {MAX_STEPS!r}")
    problem = tenant_problem(TENANT)
    if problem:
        die(2, problem)
    # The window has no default. It is a fact about the model as the server
    # loaded it, and this API gives the loop no way to ask for it.
    if not (CONTEXT_WINDOW.isascii() and CONTEXT_WINDOW.isdigit()) or int(CONTEXT_WINDOW) < 1:
        die(2, f"LLM_CONTEXT_WINDOW must be set to the size of the model's context window, in tokens, as "
               f"the server loaded it: a whole number greater than 0, not {CONTEXT_WINDOW!r}. With Ollama, "
               f'"ollama ps" shows it')
    # A key with a new line or another control character in it cannot be
    # sent, and the error for it would quote the key. Refuse it here, before
    # anything is recorded. ord(c) is the character's number; those below 32,
    # and 127, are the control characters.
    if any(ord(c) < 32 or ord(c) == 127 for c in API_KEY):
        die(2, "LLM_API_KEY contains a control character, such as a new line")
    # Settle who the tools run as before any tool is started. Loading the
    # tools, just below, already runs each one.
    use_tool_user()

    tools = load_tools(TOOLS_DIR)
    # Policy has two levels. The project's file holds for every tenant. A
    # tenant may have a file of its own, and most have none.
    project_rules, project_values = load_policy(POLICY_FILE, tools)
    tenant_file = tenant_policy_file(POLICY_FILE, TENANT)
    tenant_rules, tenant_values = [], {}
    # Only a file that is plainly not there means the tenant has no policy.
    # Anything else at that path is read as the tenant's policy, and stops
    # the loop if it cannot be: a link that points nowhere, a directory, a
    # file that cannot be reached. Carrying on with the project's policy
    # alone would drop the tenant's rules without a word. os.lstat looks at
    # the path itself and does not follow a link.
    try:
        os.lstat(tenant_file)
    except FileNotFoundError:
        tenant_file = None
    except OSError as e:
        die(3, f"policy {tenant_file} could not be read: {e}")
    if tenant_file:
        tenant_rules, tenant_values = load_policy(tenant_file, tools, tenant=True)
    # The tenant's rules go in front, so they are checked first. The first
    # rule that matches a call decides, whichever file it came from. Rule
    # numbers count through this one list.
    rules = tenant_rules + project_rules
    # Each value: the tenant's if its file gives one, else the project's,
    # else the default. MAX_STEPS, if set, overrides the step limit for this
    # run.
    values = {"max_steps": DEFAULT_MAX_STEPS, **DEFAULT_CONTEXT, **project_values, **tenant_values}
    max_steps = int(MAX_STEPS) if MAX_STEPS else values["max_steps"]
    # The two shares must leave something of the window for the static part
    # and the history.
    shares = {name: values[name] for name in DEFAULT_CONTEXT}
    if sum(shares.values()) >= 1:
        die(3, f"policy: results_share ({shares['results_share']}) and reply_share ({shares['reply_share']}) "
               f"must add up to less than 1, to leave some of the window for the request, the tools' "
               f"descriptions and the history")
    if tenant_file:
        said = f"{len(tenant_rules)} rule{'' if len(tenant_rules) == 1 else 's'}"
        for name, value in tenant_values.items():
            said += f", {name} {value}"
        print(f"loop.py: tenant policy: {tenant_file} ({said})", file=sys.stderr)
    # What the loop asks of the model when it needs a summary: a text file
    # beside the project's policy.
    instruction_file = Path(POLICY_FILE).parent / "summary-instruction.txt"
    try:
        instruction = instruction_file.read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        die(3, f"the instruction for a summary, {instruction_file}, could not be read: {e}")
    if not instruction.strip():
        die(3, f"the instruction for a summary, {instruction_file}, is empty")
    window = int(CONTEXT_WINDOW)
    results_bytes = max(1, int(window * values["results_share"]))
    reply = max(1, int(window * values["reply_share"]))
    # A summary is a reply, so it gets the reply's allocation, less the
    # instruction that asks for it, which the request for a summary carries
    # on top of a full input. It may also fill no more than half of what
    # the static part and the history share, so that the run has room to go
    # on after it.
    summary_tokens = min(reply - json_bytes({"role": "user", "content": instruction.strip()}),
                         (window - reply - results_bytes) // 2)
    if summary_tokens < 1:
        die(3, f"the instruction for a summary, {instruction_file}, is too long for this window: it leaves "
               f"no room for the summary itself in the reply's allocation of {reply} tokens")
    CONTEXT.update(window=window, results_bytes=results_bytes, reply=reply,
                   summary_tokens=summary_tokens, instruction=instruction)
    # A tool that limits its own output, as read_file and search do, is told
    # the whole allocation for a turn's results.
    TOOL_ENV["LOOP_RESULT_BYTES"] = str(results_bytes)
    offered = offered_tools(tools, rules)
    # The descriptions of the offered tools, as the list the API wants.
    # tools[name] is (path, description); [1] picks the description.
    tool_list = [tools[name][1] for name in offered]
    # The static part is the person's request and the tools' descriptions,
    # and it is in every request. If it does not fit in the input, nothing
    # will. Its size in tokens is not known until the service has counted
    # the first request, so this goes by bytes: a token is at least one
    # byte, so bytes never undercount.
    first_bytes = json_bytes(turn_body([{"message": {"role": "user", "content": sys.argv[1]}}], tool_list))
    if first_bytes > window - reply:
        die(2, f"the request and the tools' descriptions take {first_bytes} bytes, which could be as many "
               f"tokens, and the input may hold {window - reply} of LLM_CONTEXT_WINDOW, {window}. Shorten "
               f"the request, or use a model with a larger window")

    # Open the record last, so a run that never started leaves no record.
    # Its first line holds everything that stays the same for the whole run.
    # With it, and the messages recorded after it, every request the loop
    # sends can be worked out from the record alone. The API key is not
    # written.
    # The stop signals are held back until that first line is written, so a
    # record never starts with anything else.
    held_before = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        run_id = open_record()
        TOOL_ENV["LOOP_OUTPUT_DIR"] = str(CONTEXT["output_dir"])
        record("run_started", format=RECORD_FORMAT, tenant=TENANT, run=run_id, request=sys.argv[1],
               model=MODEL, base_url=BASE_URL, reasoning_effort=REASONING_EFFORT or None,
               max_steps=max_steps, tools=tool_list, policy_file=str(POLICY_FILE),
               tenant_policy_file=str(tenant_file) if tenant_file else None,
               tenant_rules=len(tenant_rules), policy={"rules": rules},
               context_window=window, **shares,
               allocation={"results_bytes": results_bytes, "reply": reply},
               summary_tokens=summary_tokens,
               summary_instruction=instruction, output_dir=str(CONTEXT["output_dir"]))
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held_before)

    steps = 0          # how many calls to the model this run has made
    calls_seen = 0     # how many tool calls this run has had, for numbering them
    unusable = 0       # how many replies in a row were empty or cut off

    while True:
        # STEP 1: BUILD the view from the record. The loop holds no
        # conversation of its own. What the model sees is worked out here,
        # on every turn, from what was written down.
        events = read_events()
        items = view_of(events)
        body = turn_body(items, tool_list)
        nbytes, static, history, allocation = sizes_of(events, items, body, tool_list)

        # STEP 2: FIT. If the history has outgrown its allocation, ask the
        # model to summarize the steps so far, and build the view again. If
        # that is not enough, the run ends: history is never cut without the
        # loop's knowledge.
        if history > allocation:
            steps = summarize(events, items, steps, max_steps, history, allocation)
            events = read_events()
            items = view_of(events)
            body = turn_body(items, tool_list)
            nbytes, static, history, allocation = sizes_of(events, items, body, tool_list)
            if history > allocation:
                end_run("view too large", 6, f"stopped: after a summary the history still holds about {history} "
                                             f"tokens, and its allocation is {allocation}")

        # STEP 3: SEND the view and the tool list, unless the step limit
        # has been reached.
        if steps == max_steps:
            end_run("step limit", 4, f"stopped: the step limit of {max_steps} calls to the model was reached")
        steps += 1
        # The request itself is not recorded. It can be worked out from the
        # record. This line marks that the loop is about to wait for the
        # model, and keeps the request's size, the loop's figures for its
        # static part and its history, and the history's allocation.
        record("model_request", step=steps, purpose="turn", bytes=nbytes, static=static, history=history,
               allocation=allocation)
        # time.monotonic() is a clock that only goes forward, for measuring
        # how long something took.
        started = time.monotonic()
        response, reply = ask_model(body)
        seconds = round(time.monotonic() - started, 3)

        # STEP 4: CHECK the reply. Every reply is recorded twice over:
        # "response" is the whole response as it arrived, and "message" is
        # the reply as the loop keeps it for the view, or None (null in the
        # file) if it keeps nothing.
        say_if_no_count(response)
        text = reply_text(reply.get("content"))

        if cut_off(response):
            # The model reached its output limit, or ran out of window,
            # before it finished. The reply is never used: its text is not
            # the answer, and a call cut off partway may be missing
            # arguments. Tell the model and go round again.
            record("model_reply", step=steps, purpose="turn", seconds=seconds, response=response, message=None)
            unusable += 1
            if unusable == 2:
                end_run("two cut-off replies", 1, "the model's reply was cut off at its output limit twice in a row")
            print("loop.py: the model's reply was cut off at its output limit and was not used",
                  file=sys.stderr, flush=True)
            record("message_added", message={
                "role": "user", "content": "Your reply was cut off because it reached the output limit. It "
                                           "was not used, and nothing in it was run. Reply again from the "
                                           "start, more briefly, or do the work in smaller steps."})
            continue  # back to the top of the loop
        calls = tidy_calls(reply.get("tool_calls"), calls_seen)
        calls_seen += len(calls)
        if not calls and text.strip():
            # Text and no tool call: the final answer. The ending is recorded
            # before the answer is printed. A record has one ending, so if
            # printing then fails or is interrupted, the record still says
            # "final answer". "return" ends main(), and the loop with it.
            record("model_reply", step=steps, purpose="turn", seconds=seconds, response=response, message=None)
            record("run_ended", reason="final answer", exit_code=0, detail=None)
            print(text)
            return
        if not calls:
            # No text and no tool call. Usually a slip by the model, so say so
            # and ask again. Two unusable replies in a row mean the run is
            # going nowhere.
            record("model_reply", step=steps, purpose="turn", seconds=seconds, response=response, message=None)
            unusable += 1
            if unusable == 2:
                end_run("two empty replies", 1, "the model sent two empty replies in a row")
            record("message_added", message={"role": "user", "content": "Your reply was empty. Call a tool, "
                                                                         "or give your final answer as text."})
            continue
        unusable = 0
        # Keep the reply with its calls tidied, so every call in the view
        # carries the id the loop gave it, and its result can answer that
        # id. {**reply, "tool_calls": calls} is a copy of the reply with its
        # tool calls replaced by the tidied ones.
        record("model_reply", step=steps, purpose="turn", seconds=seconds, response=response,
               message={**reply, "tool_calls": calls})

        # STEP 5: RUN each call, in order, one at a time. A later call may
        # depend on an earlier one. A call that is refused is not run, and
        # does not stop the calls after it. The results of these calls share
        # one allocation, which starts whole here.
        TURN["left"] = CONTEXT["results_bytes"]
        for call in calls:
            content, exit_code, size_of_output = handle_call(call, tools, offered, rules)
            # STEP 6: RECORD one result for every call, tagged with its id.
            # "message" is the result as the model is shown it. The whole
            # output is in the call's .out file.
            record("tool_result", call_id=call["id"], exit_code=exit_code,
                   message={"role": "tool", "tool_call_id": call["id"], "content": content},
                   file=f"{call['id']}.out", bytes=size_of_output)


def handle_call(call, tools, offered, rules):
    """Save a call's arguments, check the call, look it up in the policy,
    ask the person if the policy says so, and run it if it is allowed.
    Returns (content, exit code, size): the content of the call's result as
    the model is shown it, the tool's exit code, or None if no tool ran to
    an exit, and the size of the whole result in bytes.

    Each decision is recorded before anything follows from it. In
    particular, tool_started is on disk before the tool starts. The call's
    two files are on disk before the lines that follow from them.

    Each call is also shown on standard error, so you can watch:
      +  the call runs
      !  the call is malformed and does not run
      ?  the call waits for the person's answer
      x  the call is well formed and not allowed, so it does not run
    The arguments are shown as JSON, or as they arrived if they could not be
    read.
    """
    call_id = call["id"]
    # The arguments, as the model sent them, go into the call's .args file
    # before anything else is written about the call.
    fn = call.get("function")
    sent = fn.get("arguments") if isinstance(fn, dict) else None
    if not isinstance(sent, str):
        sent = "" if sent is None else json.dumps(sent, ensure_ascii=False)
    save(f"{call_id}.args", to_bytes(sent))

    name, args, error = check_call(call, tools, offered)
    shown = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    if error:
        record("call_refused", call_id=call_id, tool=name, by="shape", rule=None, reason=error)
        # The name is the model's own text and can be any length.
        print(f"! {name[:100]} {shown}  (refused)", file=sys.stderr, flush=True)
        return loop_result(call_id, error)

    action, rule = decide(name, args, rules)
    if action == "refuse":
        if rule:
            why = f"rule {rule}"
            error = f"error: refused by policy, rule {rule}. The call did not run."
        else:
            why = "no rule allows it"
            error = "error: refused by policy: no rule allows this call. The call did not run."
        record("call_refused", call_id=call_id, tool=name, by="policy", rule=rule, reason=error)
        print(f"x {name} {shown}  (refused by policy: {why})", file=sys.stderr, flush=True)
        return loop_result(call_id, error)

    if action == "ask":
        # Record the question before turning to the terminal. While the loop
        # waits for the answer, this is the last line of the record: the
        # pending approval can be read there.
        record("approval_asked", call_id=call_id, tool=name, arguments=args, rule=rule)
        tty = open_terminal()
        if tty is None:
            record("approval_answered", call_id=call_id, answer="no one to ask")
            print(f"x {name} {shown}  (refused: no one to ask)", file=sys.stderr, flush=True)
            return loop_result(call_id, "error: refused: this call needs a person's approval, and no "
                                        "person is available to give it. The call did not run.")
        print(f"? {name} {shown}", file=sys.stderr, flush=True)
        # Close the terminal again afterwards, whatever happens ("finally").
        try:
            allowed = ask_person(tty, f"? {name} {shown}")
        finally:
            os.close(tty)
        record("approval_answered", call_id=call_id, answer="yes" if allowed else "no")
        if not allowed:
            print(f"x {name} {shown}  (refused: you said no)", file=sys.stderr, flush=True)
            return loop_result(call_id, "error: refused: the person at the terminal said no. "
                                        "The call did not run.")

    # The decision to run is on disk before the tool starts. If the loop is
    # stopped while the tool runs, the record ends on this line.
    record("tool_started", call_id=call_id, tool=name, arguments=args, rule=rule)
    print(f"+ {name} {shown}", file=sys.stderr, flush=True)
    return run_tool(tools[name][0], args, call_id)


# Run main() when this file is run as a program.
if __name__ == "__main__":
    # Python turns Ctrl-C into KeyboardInterrupt by itself. For SIGTERM and
    # SIGHUP it has to be told what to do.
    signal.signal(signal.SIGTERM, stop_on_signal)
    signal.signal(signal.SIGHUP, stop_on_signal)
    try:
        main()
    except KeyboardInterrupt:
        # Ctrl-C: record the ending and stop quietly, with the shell's usual
        # exit code for it.
        end_run("interrupted", 130)
    except Exception:
        # A fault in the loop itself. Record the ending, with the fault's
        # last line as the detail, then let Python print its traceback and
        # exit with code 1, as it would have. sys.exit() does not come
        # through here: it is not an Exception.
        record("run_ended", reason="loop fault", exit_code=1,
               detail=traceback.format_exc().strip().splitlines()[-1])
        raise
