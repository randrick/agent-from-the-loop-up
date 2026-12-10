#!/usr/bin/env python3
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""Stage 3: the agent loop with tools, policy and a record.

Show the model the conversation and the tools it may use. If it asks for
tools, check each call, look it up in the policy, run the ones the policy
allows and show it the results. Repeat until it answers in plain text.
Write down everything that happens, as it happens.

A tool is a separate program in the tools directory. The loop learns what
each tool does by asking the tool itself (`tool --schema`), so adding a tool
means adding a file. This file is not edited.

The policy is a file too, policy.json beside this one. For each call it gives
one of three answers: run it, ask the person at the terminal first, or refuse
it. The model never sees the policy. Changing a rule means editing the file.

Policy has two levels. policy.json is the project's: it holds for every
tenant. A tenant may have a policy of its own, tenants/TENANT/policy.json,
beside the project's. The loop checks the tenant's rules first, then the
project's, so a tenant's file holds only what differs. The step limit is
policy as well: max_steps in a policy file.

The record is a file, record.jsonl, one for each run. The loop adds one
line to it for every event: the request, each reply from the model, each
refusal, each approval asked and answered, each tool started, each result,
and how the run ended. A line is on disk before the loop does the next
thing, so a tool never starts before the decision to run it is recorded. If
the record cannot be written, the loop stops. docs/DESIGN.md lists the
events and their fields.

Every run belongs to a tenant: the user or team it is for. The record is
kept under that tenant's directory in the state directory:

  STATE_DIR/tenants/TENANT/runs/<run id>/record.jsonl

WARNING: a call the policy lets run has no sandbox and no time limit. In
the container it runs as a user with no special rights: it cannot touch the
record, the policy or this file, and it can do anything to the files in the
working directory. Outside the container it runs as you. Run it only inside
a throwaway container (see the README).

Usage:   TENANT=name loop.py "your request"
Needs:   Python 3 (standard library only), the tools' own needs (bash, jq),
         and an LLM with an OpenAI-style chat completions API that supports
         tool calls.
Config:  LLM_BASE_URL  API base URL (default http://localhost:11434/v1, Ollama)
         LLM_MODEL     model name   (default qwen3.6:27b)
         LLM_API_KEY   API key, if the service needs one (default none)
         LLM_REASONING_EFFORT  how much the model "thinks" before it answers
                       (default none, which turns thinking off; set it to an
                       empty string to leave the choice to the service)
         TOOLS_DIR     where the tools are (default: tools/ beside this file)
         POLICY_FILE   the project's policy (default: policy.json beside this
                       file). A tenant's policy is looked for beside it, as
                       tenants/TENANT/policy.json.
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
         1 the request to the LLM failed, or the model sent two empty
           replies in a row
         2 no request was given, more than one argument, MAX_STEPS is set
           and is not a whole number greater than 0, TENANT is missing or
           not an allowed name, LLM_API_KEY holds a control character, or
           TOOL_USER cannot be used: no such user, the loop is not root, or
           the working directory does not belong to that user
         3 the tools directory is missing or empty, a tool could not be
           loaded, or a policy file, the project's or the tenant's, could
           not be read or is broken
         4 the step limit was reached
         5 the state directory does not exist, or the record could not be
           created or written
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
# record, load the tools, load the policy, check a call, look it up in the
# policy, ask the person, run a tool, ask the model, read a reply.
#
# New to Python? docs/READING-PYTHON.md explains the syntax this file uses.

# The settings. os.environ.get(NAME, value) uses NAME from the environment if
# it is set, otherwise value.
BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1")
MODEL = os.environ.get("LLM_MODEL", "qwen3.6:27b")
API_KEY = os.environ.get("LLM_API_KEY", "")
# An empty value stays empty, and then the field is left out of the request.
REASONING_EFFORT = os.environ.get("LLM_REASONING_EFFORT", "none")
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
# The tenant has no default. main() refuses to start without one.
TENANT = os.environ.get("TENANT", "")
# The user every tool runs as. Not set, or empty, means tools run as the
# loop's own user. main() checks it and fills in AS_TOOL_USER.
TOOL_USER = os.environ.get("TOOL_USER", "")
# What subprocess.run needs to start a program as the tool user. It stays
# empty when TOOL_USER is not set, and the tool then runs as the loop does.
AS_TOOL_USER = {}
STATE_DIR = Path(os.environ.get("STATE_DIR") or Path(__file__).resolve().parent / "state")

# The version of the record's layout, written in the record's first line.
RECORD_FORMAT = 1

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
#   {"seq": 1, "time": "2026-11-20T15:30:45.120Z", "event": "run_started", ...}
#   {"seq": 2, "time": "2026-11-20T15:30:45.131Z", "event": "model_request", "step": 1}
#   {"seq": 3, "time": "2026-11-20T15:30:47.902Z", "event": "model_reply", ...}
#   {"seq": 4, "time": "2026-11-20T15:30:47.915Z", "event": "tool_started", ...}
#   {"seq": 5, "time": "2026-11-20T15:30:47.951Z", "event": "tool_result", ...}
#   ...
#   {"seq": 9, "time": "2026-11-20T15:30:52.400Z", "event": "run_ended",
#    "reason": "final answer", "exit_code": 0, "detail": null}
#
# Lines are only ever added at the end. The loop writes the record and never
# reads it. docs/DESIGN.md lists the ten events and the fields of each.

# The open record. RECORD["fd"] is its file descriptor (a number the
# operating system uses for an open file), or None while no record is open.
# RECORD["seq"] is the number of the last event written. RECORD["broken"]
# becomes True when a write fails, and then nothing more is written.
# RECORD["ended"] becomes True when run_ended is written, and then nothing
# more is written either: a record has one ending.
RECORD = {"fd": None, "seq": 0, "broken": False, "ended": False}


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


def make_dir(path):
    """Create one directory, for its owner only (mode 700). Returns True if
    this call created it and False if it was already there.

    The operating system does the creating in one step: it either makes the
    directory or reports that the name is taken. Two programs asking for the
    same name at the same moment cannot both be told they made it.
    """
    try:
        os.mkdir(path, 0o700)
        return True
    except FileExistsError:
        return False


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
    """Create this run's directory and its empty record, and return the run
    id. Stops the loop (exit 5) if the state directory does not exist or
    anything in it cannot be created: the loop does not run unrecorded.
    """
    # The loop never creates the state directory. In a container it exists
    # only when a volume is mounted there, so a missing directory means the
    # volume was forgotten, and the record would vanish with the container.
    if not STATE_DIR.is_dir():
        die(5, f"the state directory {STATE_DIR} does not exist. In a container, mount a "
               f"volume there: -v loop-up-state:{STATE_DIR}")
    tenants = STATE_DIR / "tenants"
    tenant_dir = tenants / TENANT
    runs = tenant_dir / "runs"
    try:
        make_dir(tenants)
        if make_dir(tenant_dir):
            # Say so, because a mistyped name becomes a new tenant.
            print(f'loop.py: new tenant "{TENANT}": created {tenant_dir}', file=sys.stderr, flush=True)
        make_dir(runs)
        # The run id is the time now, in UTC, and a counter: 20261120T153045Z-0.
        # Try -0, and if that directory exists, -1, and so on. make_dir cannot
        # succeed twice for one name, so two runs started in the same second
        # get different directories. No counter is stored and no lock is held.
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        n = 0
        while not make_dir(runs / f"{stamp}-{n}"):
            n += 1
        run_id = f"{stamp}-{n}"
        path = runs / run_id / "record.jsonl"
        # Open the record.
        #   O_WRONLY   for writing only: the loop never reads it
        #   O_APPEND   every write goes to the end of the file
        #   O_CREAT    create the file
        #   O_EXCL     and fail if it is already there
        #   0o600      readable and writable by its owner only
        RECORD["fd"] = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL, 0o600)
        # Put the new names on disk too.
        for directory in (runs / run_id, runs, tenant_dir, tenants, STATE_DIR):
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
        return name, raw, (f"error: there is no tool named {name!r}. The tools are: "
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
# A policy is a JSON file with a list of rules and, if it sets one, the step
# limit. The first rule that matches a call decides what happens to it. A
# call no rule matches is refused.
#
#   {"max_steps": 50,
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
# There are two levels. The project's file, policy.json, holds for every
# tenant. A tenant's file, tenants/<tenant>/policy.json beside it, holds only
# what differs for that tenant. The loop puts the tenant's rules in front of
# the project's and reads the result as one list.

ACTIONS = ("run", "ask", "refuse")
RULE_FIELDS = ("tool", "action", "path", "note")
# The parts a policy file may have: the rules, and the step limit.
POLICY_PARTS = ("rules", "max_steps")


def load_policy(path, tools, tenant=False):
    """Read one policy file and check it.

    Returns (rules, step limit). The step limit is None if the file does not
    give one. Stops the loop (exit 3) if the file cannot be read or is
    broken: a policy that half works could let through a call it was written
    to stop.

    The project's file must have rules. A tenant's file need not: it holds
    only what differs, and that may be the step limit alone.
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
    limit = policy.get("max_steps")
    # True and False count as whole numbers in Python, so they are excluded
    # by name.
    if "max_steps" in policy and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
        die(3, f"policy {path}: max_steps must be a whole number greater than 0, not {limit!r}")
    return rules, limit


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

def run_tool(path, args):
    """Start the tool as a process, give it the arguments on standard input,
    and return (content, exit code). The content is that of the result
    message: "exit N", then what the tool printed on standard output.

    The tool's standard error is not captured. It goes to the terminal, for
    the person running the loop, and the model never sees it. The tool runs
    in the loop's working directory, as the tool user if TOOL_USER is set. Nothing limits how long it runs. A tool
    killed by a signal shows a negative exit code, the signal's number.

    If the tool cannot be started at all, the content is an error with no
    exit line, and the exit code is None.
    """
    try:
        # The operating system starts the tool.
        #   input=...                the arguments, as JSON text, on its
        #                            standard input
        #   stdout=subprocess.PIPE   collect what it prints
        #   stderr=None              leave its error stream on the terminal
        #   **AS_TOOL_USER           as the tool user, if there is one. See
        #                            "who a tool runs as", above.
        proc = subprocess.run([str(path)], input=json.dumps(args).encode(),
                              stdout=subprocess.PIPE, stderr=None, **AS_TOOL_USER)
    except OSError as e:
        return f"error: {path.name} could not be started ({e}).", None
    # Bytes that are not valid UTF-8 are replaced, because the conversation
    # is text. Trailing new lines are dropped, as the shell's $(...) does.
    out = proc.stdout.decode("utf-8", "replace").rstrip("\n")
    if proc.returncode != 0 and not out.strip():
        out = "the tool failed and gave no reason"
    return f"exit {proc.returncode}\n{out}", proc.returncode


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
#   the state directory, records   belong to root, closed to everyone else
#                                  (modes 700 and 600): a tool can do nothing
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

def ask_model(messages, tool_list):
    """Send the whole conversation and the tool list to the LLM. Returns
    (response, reply): the whole response as it arrived, and the model's
    reply, which is the message at .choices[0].message of the response. The
    server keeps no state between calls, so every call carries everything.
    Ends the run (exit 1) if the request fails."""
    # The request body, as a dictionary. json.dumps turns it into JSON text
    # when the request is built.
    body = {"model": MODEL, "messages": messages}
    # Some services reject an empty tool list, so leave it out when the policy
    # offers no tool.
    if tool_list:
        body["tools"] = tool_list
    if REASONING_EFFORT:
        body["reasoning_effort"] = REASONING_EFFORT
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    try:
        # Build the request, send it and read the whole response as text.
        # "with" closes the connection when its block ends.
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


# ---------------------------------------------------------------- the loop

def main():
    # Check the settings first. Nothing has been recorded yet, so a failure
    # here leaves no run behind.
    if len(sys.argv) != 2:
        print('usage: TENANT=name loop.py "your request"', file=sys.stderr)
        sys.exit(2)
    # isascii() and isdigit() together are True only for text made of the
    # digits 0 to 9.
    if MAX_STEPS and (not (MAX_STEPS.isascii() and MAX_STEPS.isdigit()) or int(MAX_STEPS) < 1):
        die(2, f"MAX_STEPS must be a whole number greater than 0, not {MAX_STEPS!r}")
    problem = tenant_problem(TENANT)
    if problem:
        die(2, problem)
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
    project_rules, project_limit = load_policy(POLICY_FILE, tools)
    tenant_file = tenant_policy_file(POLICY_FILE, TENANT)
    tenant_rules, tenant_limit = [], None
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
        tenant_rules, tenant_limit = load_policy(tenant_file, tools, tenant=True)
    # The tenant's rules go in front, so they are checked first. The first
    # rule that matches a call decides, whichever file it came from. Rule
    # numbers count through this one list.
    rules = tenant_rules + project_rules
    # The step limit: MAX_STEPS for this run if it is set, else the tenant's,
    # else the project's, else the default.
    if MAX_STEPS:
        max_steps = int(MAX_STEPS)
    elif tenant_limit is not None:
        max_steps = tenant_limit
    elif project_limit is not None:
        max_steps = project_limit
    else:
        max_steps = DEFAULT_MAX_STEPS
    if tenant_file:
        said = f"{len(tenant_rules)} rule{'' if len(tenant_rules) == 1 else 's'}"
        if tenant_limit is not None:
            said += f", max_steps {tenant_limit}"
        print(f"loop.py: tenant policy: {tenant_file} ({said})", file=sys.stderr)
    offered = offered_tools(tools, rules)
    # The descriptions of the offered tools, as the list the API wants.
    # tools[name] is (path, description); [1] picks the description.
    tool_list = [tools[name][1] for name in offered]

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
        record("run_started", format=RECORD_FORMAT, tenant=TENANT, run=run_id, request=sys.argv[1],
               model=MODEL, base_url=BASE_URL, reasoning_effort=REASONING_EFFORT or None,
               max_steps=max_steps, tools=tool_list, policy_file=str(POLICY_FILE),
               tenant_policy_file=str(tenant_file) if tenant_file else None,
               tenant_rules=len(tenant_rules), policy={"rules": rules})
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held_before)

    # The conversation starts with one message: your request.
    messages = [{"role": "user", "content": sys.argv[1]}]
    empty_replies = 0
    steps = 0
    calls_seen = 0  # how many tool calls this run has had, for numbering them

    while True:
        # STEP 1: SEND the conversation and the tool list, unless the step
        # limit has been reached.
        if steps == max_steps:
            end_run("step limit", 4, f"stopped: the step limit of {max_steps} calls to the model was reached")
        steps += 1
        # The request itself is not recorded. It repeats the whole
        # conversation, and each message is already in the record once. This
        # line marks that the loop is about to wait for the model.
        record("model_request", step=steps)
        # time.monotonic() is a clock that only goes forward, for measuring
        # how long something took.
        started = time.monotonic()
        response, reply = ask_model(messages, tool_list)
        seconds = round(time.monotonic() - started, 3)
        calls = tidy_calls(reply.get("tool_calls"), calls_seen)
        calls_seen += len(calls)
        text = reply_text(reply.get("content"))

        # STEP 2: CHECK what kind of reply it is. Every reply is recorded
        # twice over: "response" is the whole response as it arrived, and
        # "message" is the reply as the loop adds it to the conversation, or
        # None (null in the file) if the loop adds nothing.
        if not calls and text.strip():
            # Text and no tool call: the final answer. The ending is recorded
            # before the answer is printed. A record has one ending, so if
            # printing then fails or is interrupted, the record still says
            # "final answer". "return" ends main(), and the loop with it.
            record("model_reply", step=steps, seconds=seconds, response=response, message=None)
            record("run_ended", reason="final answer", exit_code=0, detail=None)
            print(text)
            return
        if not calls:
            # No text and no tool call. Usually a slip by the model, so say so
            # and ask again. Two in a row means the run is going nowhere.
            # "continue" goes back to the top of the loop.
            record("model_reply", step=steps, seconds=seconds, response=response, message=None)
            empty_replies += 1
            if empty_replies == 2:
                end_run("two empty replies", 1, "the model sent two empty replies in a row")
            note = {"role": "user", "content": "Your reply was empty. Call a tool, "
                                               "or give your final answer as text."}
            messages.append(note)
            record("message_added", message=note)
            continue
        empty_replies = 0
        # Keep the reply with its calls tidied, so every call in the
        # conversation carries the id the loop gave it, and its result can
        # answer that id.
        # {**reply, "tool_calls": calls} is a copy of the reply with its
        # tool calls replaced by the tidied ones.
        kept = {**reply, "tool_calls": calls}
        messages.append(kept)
        record("model_reply", step=steps, seconds=seconds, response=response, message=kept)

        # STEP 3: RUN each call, in order, one at a time. A later call may
        # depend on an earlier one. A call that is refused is not run, and
        # does not stop the calls after it.
        for call in calls:
            content, exit_code = handle_call(call, tools, offered, rules)
            # STEP 4: APPEND one result for every call, tagged with its id.
            result = {"role": "tool", "tool_call_id": call["id"], "content": content}
            messages.append(result)
            record("tool_result", call_id=call["id"], exit_code=exit_code, message=result)


def handle_call(call, tools, offered, rules):
    """Check one call, look it up in the policy, ask the person if the policy
    says so, and run it if it is allowed. Returns (content, exit code): the
    content of the call's result, and the tool's exit code, or None if no
    tool ran to an exit.

    Each decision is recorded before anything follows from it. In
    particular, tool_started is on disk before the tool starts.

    Each call is also shown on standard error, so you can watch:
      +  the call runs
      !  the call is malformed and does not run
      ?  the call waits for the person's answer
      x  the call is well formed and not allowed, so it does not run
    The arguments are shown as JSON, or as they arrived if they could not be
    read.
    """
    call_id = call["id"]
    name, args, error = check_call(call, tools, offered)
    shown = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    if error:
        record("call_refused", call_id=call_id, tool=name, by="shape", rule=None, reason=error)
        print(f"! {name} {shown}  (refused)", file=sys.stderr, flush=True)
        return error, None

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
        return error, None

    if action == "ask":
        # Record the question before turning to the terminal. While the loop
        # waits for the answer, this is the last line of the record: the
        # pending approval can be read there.
        record("approval_asked", call_id=call_id, tool=name, arguments=args, rule=rule)
        tty = open_terminal()
        if tty is None:
            record("approval_answered", call_id=call_id, answer="no one to ask")
            print(f"x {name} {shown}  (refused: no one to ask)", file=sys.stderr, flush=True)
            return ("error: refused: this call needs a person's approval, and no person is "
                    "available to give it. The call did not run."), None
        print(f"? {name} {shown}", file=sys.stderr, flush=True)
        # Close the terminal again afterwards, whatever happens ("finally").
        try:
            allowed = ask_person(tty, f"? {name} {shown}")
        finally:
            os.close(tty)
        record("approval_answered", call_id=call_id, answer="yes" if allowed else "no")
        if not allowed:
            print(f"x {name} {shown}  (refused: you said no)", file=sys.stderr, flush=True)
            return "error: refused: the person at the terminal said no. The call did not run.", None

    # The decision to run is on disk before the tool starts. If the loop is
    # stopped while the tool runs, the record ends on this line.
    record("tool_started", call_id=call_id, tool=name, arguments=args, rule=rule)
    print(f"+ {name} {shown}", file=sys.stderr, flush=True)
    return run_tool(tools[name][0], args)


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
