#!/usr/bin/env python3
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""Stage 5: the agent loop with tools, policy, a record, a context view and
a sandbox.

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

The loop manages what it sends the model. A model's context window holds a
fixed number of tokens, for what it reads and what it writes together. The
loop divides the window into four parts:

  static    the person's request and the tools' descriptions, which are the
            same in every request. The loop measures it.
  history   the steps so far. Its allocation is what the other three leave.
  results   this iteration's tool results, all of them together. Its
            allocation is a share of the window that the policy sets, 0.25
            as shipped.
  reply     what the model writes back. Its allocation is a share of the
            window that the policy sets, 0.25 as shipped.

The results of one reply's calls share the results' allocation, and every
call's arguments and output are saved whole as files beside the record.
When the history has outgrown its allocation, the loop asks the model to
summarize the steps so far and shows the summary in their place. The loop
keeps no conversation in memory. Before every request it reads the record
and builds what the model will see, the view.

New at this stage: the sandbox. Policy decides whether a call runs. The
sandbox decides what a call can reach once it runs. For every call of a tool
the loop starts a container, hands it the arguments, reads its output and
removes it:

  docker create              make the container: what it is given, and its limits
  docker start -ai           run the tool in it and read what it prints
  docker container inspect   ask Docker how it ended
  docker rm                  remove it, and with it every process the call started

A tool's container is given what the tool asks for and no more: at most its
own tenant's working directory and this run's saved output. It has no
network, no terminal and none of the loop's settings. No record and no
other tenant's files are in it. Every call in a container has a time limit,
a ceiling on what it may print, and limits on memory, CPU and the number of
processes. The policy can set each limit, and config.py has the defaults.
Each tool says in its description where it runs and what it is given.
ask_human is the one tool that runs beside the loop, because it needs the
terminal.

Also new: a run that stopped before its final answer can be resumed. RESUME
names the run, and the loop carries on from its record. One pass through the
loop is now called an iteration, and the limit on how far one start of a
run may go counts iterations.

  <working directory>/tenants/TENANT/                  a tenant's own files
  STATE_DIR/tenants/TENANT/runs/<run id>/record.jsonl
  STATE_DIR/tenants/TENANT/runs/<run id>/output/call_00001.args
  STATE_DIR/tenants/TENANT/runs/<run id>/output/call_00001.out

WARNING: the sandbox is there only when TOOL_RUNNER is docker, as the
container image sets it. Run by hand with TOOL_RUNNER not set, every tool
runs beside the loop: with your network, the loop's settings and every
tenant's files in reach, and as you unless TOOL_USER is set. Run it that way
only inside a throwaway container (see the README).

Usage:   TENANT=name LLM_CONTEXT_WINDOW=tokens loop.py "your request"
         TENANT=name LLM_CONTEXT_WINDOW=tokens RESUME=<run id> loop.py
         loop.py --help
Needs:   Python 3 (standard library only), the tools' own needs (bash, jq,
         awk, grep, find), an LLM with an OpenAI-style chat completions API
         that supports tool calls, and for the sandbox the docker client
         and a Docker Engine, 26.0 or newer, on its socket.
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
         MAX_ITERATIONS  the iteration limit for this run: how many passes
                       through the loop one start may make. Set it to
                       override the policy's max_iterations for one run
                       (default: the policy decides)
         RESUME        the id of a stopped run to carry on with. No request
                       is given with it (default: not set, a new run)
         TENANT        the tenant this run belongs to. It must be set: there
                       is no default. It starts with a letter or a digit and
                       goes on with letters, digits, - or _, 64 characters
                       at most.
         TOOL_RUNNER   how a tool is run. "docker" gives every call of a
                       tool a container of its own (default: not set, and
                       tools run beside the loop. The container image sets
                       it to "docker")
         TOOL_IMAGE    the image a tool's container is started from
                       (default loop-up)
         WORK_VOLUME   the name of the Docker volume mounted as the working
                       directory (default stage5, the README's name)
         STATE_VOLUME  the name of the Docker volume mounted as the state
                       directory (default loop-up-state, the README's name)
         TOOL_USER     the user every tool runs as (default: not set, and
                       tools run as the loop's own user. The container image
                       sets it to "tool"). When it is set the loop must be
                       root.
         STATE_DIR     the directory that holds every tenant's state
                       (default: the state directory beside this file, which
                       is /opt/loop-up/state in the container). It must
                       already exist: the loop never creates it.
Exit:    0 the model gave a final answer
         1 the request to the LLM failed, the model sent two replies in a
           row that were empty or cut off, or the loop itself had a fault
         2 a setting is wrong or missing: no request, more than one
           argument, a request given with RESUME, MAX_ITERATIONS, TENANT,
           LLM_CONTEXT_WINDOW, LLM_API_KEY, TOOL_RUNNER or TOOL_USER, the
           old setting MAX_STEPS, a request too long for the window, or a
           tenant's working directory that cannot be used or does not
           belong to the tool user. With TOOL_RUNNER=docker: TOOL_USER not
           set, TOOLS_DIR naming other tools than the image's, a
           WORK_VOLUME or STATE_VOLUME that could not be a volume's name,
           or a comma or a quote in STATE_DIR. With RESUME: no run of that
           id for this tenant, a finished run, a run that never started, a
           run an earlier stage recorded, a run another loop has, or a
           record that could not be opened
         3 the tools directory is missing or empty, a tool could not be
           loaded or does not say where it runs, a policy file, the
           project's or the tenant's, could not be read or is broken, the
           policy's two shares leave nothing of the window, or the
           instruction for a summary could not be read, is empty or is too
           long for the window
         4 the iteration limit was reached
         5 the state directory does not exist or the tool user cannot pass
           through it, or the record or a saved file could not be created,
           opened, written or read
         6 the view could not be made to fit: there were no older steps to
           summarize, the request for a summary did not fit the window, a
           summary failed twice, or the history was still too large
         7 the sandbox could not be provided: Docker did not answer, is
           older than 26.0, lacks the image or a volume, was given a volume
           name that is not the loop's own volume, or failed to start a
           tool's container
         130 stopped with Ctrl-C
         143 stopped by a request to end (SIGTERM), as "docker stop" sends
         129 stopped because its terminal went away (SIGHUP)
"""
import json
import os
import re
import signal
import sys
import time
import traceback
from pathlib import Path

from config import (
    API_KEY, BASE_URL, CONTEXT_WINDOW, DEFAULT_CONTEXT, DEFAULT_LIMITS,
    DEFAULT_MAX_ITERATIONS, HERE, MAX_ITERATIONS, MODEL, POLICY_FILE,
    REASONING_EFFORT, RECORD_FORMAT, RESUME, STATE_DIR, STATE_VOLUME,
    STOP_SIGNALS, TENANT, TOOLS_DIR, TOOL_IMAGE, TOOL_RUNNER, WORK_VOLUME)
from state import (
    AS_TOOL_USER, CONTEXT, RECORD, RESULTS, RUN, SANDBOX, TOOL_ENV)
from shutdown import die, discard_new_run, stop_running_call
from record import (
    check_state_dir, create_record, end_run, make_dir, new_run_dir,
    open_stopped_run, open_tenant_state, read_events, record,
    record_failed, say_how_to_carry_on, state_modes, stop_on_signal,
    tenant_problem)
from model import ask_model, cut_off, reply_text, say_if_no_count, tidy_calls
from context import (
    calls_of, json_bytes, loop_result, main_body, save, saved_path,
    sizes_of, summarize, to_bytes, view_of)
from sandbox import (
    container_name, open_work_dir, remove_leftovers, run_tool,
    try_sandbox, use_tool_user)
from tool_schema import check_call, load_tools
from policy import (
    ask_person, decide, load_policy, offered_tools, open_terminal,
    tenant_policy_file)

# Reading this program
#
# The program is ten files. This one is the loop: agent_loop(), the first
# function of the last section. Start there. The four functions after it
# take a call from the model as far as its result. setup(), just above it,
# runs once and gets everything ready: it checks the settings, loads the
# tools and the policy, divides the window and opens the run. main(), at
# the very bottom, runs setup() and then agent_loop().
#
# The other nine hold what those call, one job to a file:
#
#   config.py        every setting, read once from the environment
#   state.py         what the loop keeps while it runs
#   shutdown.py      die(): stop cleanly, with a reason and an exit code
#   record.py        the record: write it, read it, end a run, open a
#                    stopped run's
#   model.py         send a request to the LLM and read the reply
#   context.py       what the model is sent: each call's saved output, the
#                    view, its size, the summary
#   sandbox.py       run a tool, in a container of its own or beside the
#                    loop
#   tool_schema.py   ask each tool for its schema, and check a call against
#                    the schema of the tool it names
#   policy.py        the policy: read it, look a call up, ask the person
#
# Each file names what it uses from the others at its top. A file uses only
# files above it in this list, so there is one order to read them in.
#
# New to Python? docs/READING-PYTHON.md explains the syntax these files use.

# What setup() loads for agent_loop(): the tools and the policy. They stay
# the same until the loop exits.
#   tools            every tool in the tools directory, by name. Each is
#                    {"path": ..., "description": ..., "runs": ...}: where
#                    its file is, its description as the model is sent it,
#                    and where it says it runs. See load_tools().
#   rules            the policy's rules, the tenant's in front of the
#                    project's. See load_policies().
#   max_iterations   the iteration limit for this start
#   offered          the names of the tools the model is offered
#   tool_list        the descriptions of those tools, as the list the API
#                    wants. setup() itself puts all five here.
LOADED = {"tools": {}, "rules": [], "max_iterations": None, "offered": [], "tool_list": []}


# ---------------------------------------------------------------- carrying on with a run

RUN_ID_FORM = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9]+")


def unfinished_calls(events):
    """The calls a stopped run left without a result. Returns (calls, known,
    left): the calls of the newest reply that have no tool_result, in order,
    what the record says about each of them, and how much of that reply's
    allocation for results is left.

    known maps a call's id to what happened to it before the stop:

      "refused"   the reason, if the loop had refused it
      "answer"    the person's answer, if the loop had asked
      "started"   True if the tool had been started
    """
    # The newest reply that asked for tools, and everything after it.
    at = None
    for index, e in enumerate(events):
        if e["event"] == "model_reply" and e["message"] is not None and calls_of(e["message"]):
            at = index
    if at is None:
        return [], {}, 0
    later = events[at + 1:]
    done = {e["call_id"] for e in later if e["event"] == "tool_result"}
    calls = [call for call in calls_of(events[at]["message"]) if call["id"] not in done]
    known = {call["id"]: {"refused": None, "answer": None, "started": False} for call in calls}
    left = CONTEXT["results_bytes"]
    for e in later:
        kind = e["event"]
        if kind == "tool_result":
            # What this result took of the allocation. The loop's own
            # messages take nothing. A result that fitted took its size. One
            # that did not fit took what was left, in two halves.
            ran = e["exit_code"] is not None or e.get("stopped") in ("time limit", "output limit")
            if ran:
                left -= e["bytes"] if e["bytes"] <= left else 2 * (left // 2)
        elif e.get("call_id") in known:
            if kind == "call_refused":
                known[e["call_id"]]["refused"] = e["reason"]
            elif kind == "approval_answered":
                known[e["call_id"]]["answer"] = e["answer"]
            elif kind == "tool_started":
                known[e["call_id"]]["started"] = True
    return calls, known, max(0, left)


def interrupted_result(call_id):
    """The result of a call that was running when the loop stopped. The call
    is not run again. Its .out file holds what it printed before the stop,
    and is left as it is."""
    name = f"{call_id}.out"
    try:
        size = os.stat(RUN["output_dir"] / name).st_size
    except OSError:
        # The loop stopped before the file was made. The result names a
        # file, so make it, empty.
        save(name, b"", again=True)
        size = 0
    text = (f"error: interrupted: the loop stopped while this call was running, so its outcome is unknown. "
            f"It was not run again. What it printed before the stop: {saved_path(name)}")
    print(f"loop.py: {call_id} was interrupted by the stop. It is not run again", file=sys.stderr, flush=True)
    return text, None, size, "interrupted"


# ---------------------------------------------------------------- starting up

# What happens before the first iteration
#
# setup(), at the end of this section, runs once. These are its main
# steps, in order. Some of the functions are in other files.
#
#   check_settings()    the settings from the environment
#   load_tools()        the tools, each asked to describe itself
#   load_policies()     the project's policy and the tenant's
#   divide_window()     the parts of the model's window
#   check_it_fits()     the request and the tools' descriptions fit. For a
#                       run that is carried on, open_run() does this, once
#                       it has read the request from the record.
#   open_run()          the run's directories, new or to carry on with
#   try_sandbox()       Docker can start a tool's container
#   start_record()      the first line this start writes in the record
#
# Nothing is written to a record until every check before it has passed, so
# a start that fails a check leaves no run behind.

def check_settings():
    """Check the settings. Stops the loop (exit 2) if one is wrong or
    missing. Nothing has been recorded yet, so a failure here leaves no run
    behind."""
    if RESUME and len(sys.argv) != 1:
        die(2, "RESUME carries on with a run's own request, so no request is given with it")
    if not RESUME and len(sys.argv) != 2:
        print('usage: TENANT=name LLM_CONTEXT_WINDOW=tokens loop.py "your request"\n'
              "       TENANT=name LLM_CONTEXT_WINDOW=tokens RESUME=<run id> loop.py", file=sys.stderr)
        sys.exit(2)
    # A setting from an earlier stage. Ignoring it would let a run that was
    # meant to be short go on to the policy's limit.
    if os.environ.get("MAX_STEPS"):
        die(2, "MAX_STEPS is now MAX_ITERATIONS. It counts iterations of the loop, and a request for a "
               "summary is no longer counted")
    # isascii() and isdigit() together are True only for text made of the
    # digits 0 to 9.
    if MAX_ITERATIONS and (not (MAX_ITERATIONS.isascii() and MAX_ITERATIONS.isdigit()) or int(MAX_ITERATIONS) < 1):
        die(2, f"MAX_ITERATIONS must be a whole number greater than 0, not {MAX_ITERATIONS!r}")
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
    if TOOL_RUNNER not in ("", "docker"):
        die(2, f'TOOL_RUNNER must be "docker", or not set, not {TOOL_RUNNER!r}')
    SANDBOX["runner"] = "docker" if TOOL_RUNNER == "docker" else None
    # Settle who the tools run as before any tool is started. Loading the
    # tools, next, already runs each one.
    use_tool_user()
    if SANDBOX["runner"] == "docker":
        if not AS_TOOL_USER:
            die(2, "TOOL_RUNNER is docker, and TOOL_USER is not set. A tool's container runs as a user "
                   "with no special rights: set TOOL_USER to that user's name")
        # A container runs the tools the image holds. If the loop described
        # the tools of another directory, the file it described would not be
        # the file that runs.
        if TOOLS_DIR.resolve() != (HERE / "tools").resolve():
            die(2, f"TOOL_RUNNER is docker, so a tool runs in a container from the image, and the tools "
                   f"there are the image's own, {HERE / 'tools'}. TOOLS_DIR names another directory, "
                   f"{TOOLS_DIR}. To change the tools, change them in the repo and build the image again")
        # Both names go into a mount's description, where a comma starts the
        # next part. Docker's own rule for a volume's name has no comma.
        for setting, volume in (("WORK_VOLUME", WORK_VOLUME), ("STATE_VOLUME", STATE_VOLUME)):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", volume):
                die(2, f"{setting} must be the name of a Docker volume: letters, digits, _ . and -, "
                       f"not {volume!r}")
        if "," in str(STATE_DIR) or '"' in str(STATE_DIR):
            die(2, f"STATE_DIR, {STATE_DIR}, holds a comma or a quote, and the loop cannot name such a "
                   f"path to Docker")


def load_policies(tools):
    """Read the project's policy and the tenant's, if the tenant has one,
    and put the two together. Stops the loop (exit 3) if either cannot be
    read or is broken.

    Returns a dictionary of what the two files come to:

      rules            the rules, the tenant's in front of the project's
      values           every value, by name: the tenant's if its file gives
                       one, else the project's, else the default
      max_iterations   the iteration limit for this start
      shares           the two shares of the window, by name
      limits           the limits on a call, by name
      tenant_file      the tenant's policy file, or None if it has none
      tenant_rules     how many of the rules are the tenant's
    """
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
    # else the default. MAX_ITERATIONS, if set, overrides the iteration
    # limit for this run.
    values = {"max_iterations": DEFAULT_MAX_ITERATIONS, **DEFAULT_CONTEXT, **DEFAULT_LIMITS,
              **project_values, **tenant_values}
    max_iterations = int(MAX_ITERATIONS) if MAX_ITERATIONS else values["max_iterations"]
    # The limits on a call.
    limits = {name: values[name] for name in DEFAULT_LIMITS}
    SANDBOX["limits"] = limits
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
            # json.dumps writes None the way the file has it, as null.
            said += f", {name} {json.dumps(value)}"
        print(f"loop.py: tenant policy: {tenant_file} ({said})", file=sys.stderr)
    return {"rules": rules, "values": values, "max_iterations": max_iterations, "shares": shares,
            "limits": limits, "tenant_file": tenant_file, "tenant_rules": len(tenant_rules)}


def divide_window(values):
    """Work out the parts of the model's window from the policy's values,
    and fill in CONTEXT. Stops the loop (exit 3) if the instruction for a
    summary cannot be used."""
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
    # the whole allocation for an iteration's results.
    TOOL_ENV["LOOP_RESULT_BYTES"] = str(results_bytes)


def check_it_fits(request):
    """Stop the loop (exit 2) if the static part does not fit in the input,
    and note its size."""
    # The static part is the person's request and the tools' descriptions,
    # and it is in every request. If it does not fit in the input, nothing
    # will. Its size in tokens is not known until the service has counted
    # the first request, so this goes by bytes: a token is at least one
    # byte, so bytes never undercount.
    window, reply = CONTEXT["window"], CONTEXT["reply"]
    first_bytes = json_bytes(main_body([{"message": {"role": "user", "content": request}}], LOADED["tool_list"]))
    if first_bytes > window - reply:
        die(2, f"the request and the tools' descriptions take {first_bytes} bytes, which could be as many "
               f"tokens, and the input may hold {window - reply} of LLM_CONTEXT_WINDOW, {window}. Shorten "
               f"the request, or use a model with a larger window")
    CONTEXT["static_bytes"] = first_bytes


def open_run():
    """Find the directories of the run to carry on with, or make those of a
    new run. Fills in RUN, and what of SANDBOX and TOOL_ENV depends on the
    run or the tenant's working directory. Returns what open_stopped_run()
    gives for a run that is carried on, or None for a new run. Nothing is
    written to a record here."""
    check_state_dir()
    runs = STATE_DIR / "tenants" / TENANT / "runs"
    if RESUME:
        # The id must have the form of a run id, a time and a counter, so it
        # cannot name a path. It is looked for under this tenant's runs, so
        # a run of another tenant is not found.
        if not RUN_ID_FORM.fullmatch(RESUME):
            die(2, f"RESUME must be the id of a run, such as 20261120T153045Z-0, not {RESUME!r}")
        if not (runs / RESUME / "record.jsonl").is_file():
            die(2, f'the tenant "{TENANT}" has no run {RESUME}')
    made_work = open_work_dir()
    if RESUME:
        run_id = RESUME
        stopped = open_stopped_run(runs / run_id)
        # The request is the one the run began with: the first event of its
        # record.
        check_it_fits(stopped["events"][0]["request"])
        new_tenant = False
        try:
            # Set the modes as every start does, and make the output
            # directory if a stopped start had not got that far.
            pass_mode, read_mode = state_modes()
            make_dir(runs / run_id, pass_mode)
            make_dir(runs / run_id / "output", read_mode)
        except OSError as e:
            record_failed(e, "opened")
    else:
        stopped = None
        runs, new_tenant = open_tenant_state()
        run_id = new_run_dir(runs)
        RUN["new_dir"] = runs / run_id
    # Say so when a tenant's directories are made, because a mistyped name
    # becomes a new tenant.
    if new_tenant:
        made = f"{runs.parent} and {SANDBOX['work_dir']}" if made_work else f"{runs.parent}"
        print(f'loop.py: new tenant "{TENANT}": created {made}', file=sys.stderr, flush=True)
    elif made_work:
        print(f'loop.py: tenant "{TENANT}": created its working directory {SANDBOX["work_dir"]}',
              file=sys.stderr, flush=True)
    RUN.update(id=run_id, dir=runs / run_id, output_dir=runs / run_id / "output")
    TOOL_ENV["LOOP_OUTPUT_DIR"] = str(RUN["output_dir"])
    SANDBOX.update(label=f"loop-up.run={TENANT}/{run_id}",
                   output_sub=f"tenants/{TENANT}/runs/{run_id}/output")
    return stopped


def what_a_start_records(policy):
    """What every start of a run records about itself: everything that stays
    the same until the loop exits. With it, and the messages recorded after
    it, every request the loop sends can be worked out from the record
    alone. The API key is not written."""
    tools, offered = LOADED["tools"], LOADED["offered"]
    in_docker = SANDBOX["runner"] == "docker"
    return dict(
        model=MODEL, base_url=BASE_URL, reasoning_effort=REASONING_EFFORT or None,
        max_iterations=LOADED["max_iterations"], tools=LOADED["tool_list"], policy_file=str(POLICY_FILE),
        tenant_policy_file=str(policy["tenant_file"]) if policy["tenant_file"] else None,
        tenant_rules=policy["tenant_rules"], policy={"rules": LOADED["rules"]},
        context_window=CONTEXT["window"], **policy["shares"],
        allocation={"results_bytes": CONTEXT["results_bytes"], "reply": CONTEXT["reply"]},
        summary_tokens=CONTEXT["summary_tokens"], summary_instruction=CONTEXT["instruction"],
        output_dir=str(RUN["output_dir"]),
        # Where each offered tool runs and what it is given, as it said.
        tool_runs={name: tools[name]["runs"] for name in offered},
        # The sandbox this start runs with. A limit is recorded with whether
        # it is applied, so the record never claims one that is absent.
        sandbox={"runner": SANDBOX["runner"],
                 "image": TOOL_IMAGE if in_docker else None,
                 "work_volume": WORK_VOLUME if in_docker else None,
                 "state_volume": STATE_VOLUME if in_docker else None,
                 "work_dir": SANDBOX["work_dir"], "docker_version": SANDBOX["version"],
                 **policy["limits"], "applied": SANDBOX["applied"]})


def start_record(settings, stopped):
    """Write the first line of this start: run_started in a new record, or
    run_resumed at the end of the record of the run that is carried on.
    stopped is what open_run() returned."""
    run_id = RUN["id"]
    # The stop signals are held back until this start's first line is
    # written, so what a start writes never begins with anything else.
    held_before = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        if stopped is None:
            # A new run's record is created last, so a run that never
            # started leaves no record.
            create_record(RUN["dir"].parent, run_id)
            record("run_started", format=RECORD_FORMAT, tenant=TENANT, run=run_id, request=sys.argv[1], **settings)
        else:
            events = stopped["events"]
            # A loop that was killed outright can leave a call's container
            # behind. Remove it, so an interrupted call is certain to be
            # over before the model is told about it.
            removed = remove_leftovers() if SANDBOX["runner"] == "docker" else []
            # Every check has passed. From here the record is the loop's to
            # write.
            RECORD["fd"], RECORD["path"] = stopped["fd"], RUN["dir"] / "record.jsonl"
            # Close a cut-short last line with a line break. The fragment
            # stays where it is, and the event below names it.
            if not stopped["ends_whole"]:
                try:
                    os.write(RECORD["fd"], b"\n")
                    os.fsync(RECORD["fd"])
                except OSError as e:
                    record_failed(e, "written")
            RECORD["seq"] = events[-1]["seq"]
            after = events[-1]["reason"] if events[-1]["event"] == "run_ended" else "no ending"
            record("run_resumed", **settings, after=after, torn_line=stopped["torn"], containers_removed=removed)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held_before)
    print(f"loop.py: record: {RECORD['path']}", file=sys.stderr, flush=True)
    if stopped is not None:
        print(f"loop.py: carrying on with run {run_id}, which stopped with: {after}", file=sys.stderr, flush=True)


def setup():
    """Get everything ready for the loop. Runs once. Each step stops the
    loop itself if it fails, with the exit code its own function gives."""
    check_settings()
    tools = load_tools(TOOLS_DIR)
    policy = load_policies(tools)
    divide_window(policy["values"])
    offered = offered_tools(tools, policy["rules"])
    # What agent_loop() works with. tool_list is the descriptions of the
    # offered tools, as the list the API wants.
    LOADED.update(tools=tools, rules=policy["rules"], max_iterations=policy["max_iterations"], offered=offered,
                  tool_list=[tools[name]["description"] for name in offered])
    # A new run's request is the one argument. A run that is carried on has
    # its request in its record, and open_run() checks that one.
    if not RESUME:
        check_it_fits(sys.argv[1])
    # The directories. Nothing is written to a record until every check
    # below has passed.
    stopped = open_run()
    # Try the sandbox once, before anything depends on it.
    if SANDBOX["runner"] == "docker":
        try_sandbox()
    start_record(what_a_start_records(policy), stopped)


# ---------------------------------------------------------------- the loop

def agent_loop():
    """The loop. One pass through the block under "while True" is an
    iteration. The comments mark its six steps, the sixth in finish_call().
    It returns when the model has given its final answer. Every other
    ending stops the program where it happens, through end_run() or die()."""
    tool_list, max_iterations = LOADED["tool_list"], LOADED["max_iterations"]
    made_iterations = 0   # how many iterations this start has made
    calls_seen = 0        # how many tool calls this run has had, for numbering them
    unusable = 0          # how many replies in a row were empty or cut off

    if RESUME:
        # A run that is carried on. Count the calls it has had, and finish
        # the ones the stop left without a result.
        calls_seen = finish_stopped_calls()

    while True:
        # One pass through this block is an iteration.
        iteration = made_iterations + 1

        # STEP 1: BUILD the view from the record. The loop holds no
        # conversation of its own. What the model sees is worked out here,
        # on every iteration, from what was written down.
        events = read_events()
        items = view_of(events)
        body = main_body(items, tool_list)
        nbytes, static, history, allocation = sizes_of(events, items, body, tool_list)

        # STEP 2: FIT. If the history has outgrown its allocation, ask the
        # model to summarize the steps so far, and build the view again. If
        # that is not enough, the run ends: history is never cut without the
        # loop's knowledge.
        if history > allocation:
            summarize(events, items, iteration, history, allocation)
            events = read_events()
            items = view_of(events)
            body = main_body(items, tool_list)
            nbytes, static, history, allocation = sizes_of(events, items, body, tool_list)
            if history > allocation:
                end_run("view too large", 6, f"stopped: after a summary the history still holds about {history} "
                                             f"tokens, and its allocation is {allocation}")

        # STEP 3: SEND the view and the tool list, unless this start has
        # made as many iterations as the limit allows.
        if made_iterations == max_iterations:
            end_run("iteration limit", 4, f"stopped: the iteration limit of {max_iterations} was reached")
        made_iterations += 1
        # The request itself is not recorded. It can be worked out from the
        # record. This line marks that the loop is about to wait for the
        # model, and keeps the request's size, the loop's figures for its
        # static part and its history, and the history's allocation.
        record("model_request", iteration=iteration, purpose="main", bytes=nbytes, static=static,
               history=history, allocation=allocation)
        # time.monotonic() is a clock that only goes forward, for measuring
        # how long something took.
        started = time.monotonic()
        response, reply = ask_model(body)
        seconds = round(time.monotonic() - started, 3)

        # STEP 4: CHECK the reply. Every reply is recorded in two forms:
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
            record("model_reply", iteration=iteration, purpose="main", seconds=seconds, response=response,
                   message=None)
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
            # before the answer is printed. A start has one ending, so if
            # printing then fails or is interrupted, the record still says
            # "final answer". "return" ends agent_loop().
            record("model_reply", iteration=iteration, purpose="main", seconds=seconds, response=response,
                   message=None)
            record("run_ended", reason="final answer", exit_code=0, detail=None)
            RUN["answered"] = True
            print(text)
            return
        if not calls:
            # No text and no tool call. Usually a slip by the model, so say so
            # and ask again. Two unusable replies in a row mean the run is
            # going nowhere.
            record("model_reply", iteration=iteration, purpose="main", seconds=seconds, response=response,
                   message=None)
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
        record("model_reply", iteration=iteration, purpose="main", seconds=seconds, response=response,
               message={**reply, "tool_calls": calls})

        # STEP 5: RUN each call, in order, one at a time. A later call may
        # depend on an earlier one. A call that is refused is not run, and
        # does not stop the calls after it. The results of these calls share
        # one allocation, which starts whole here.
        RESULTS["left"] = CONTEXT["results_bytes"]
        for call in calls:
            finish_call(call)


def finish_call(call, known=None):
    """Take one call as far as its result, and record the result."""
    content, exit_code, size_of_output, stopped = handle_call(call, known)
    # STEP 6: APPEND one result for every call, tagged with its id.
    # "message" is the result as the model is shown it. The whole output is
    # in the call's .out file. "stopped" says why, if the loop ended the
    # call itself.
    record("tool_result", call_id=call["id"], exit_code=exit_code,
           message={"role": "tool", "tool_call_id": call["id"], "content": content},
           file=f"{call['id']}.out", bytes=size_of_output, stopped=stopped)


def handle_call(call, known=None):
    """Save a call's arguments, check the call, look it up in the policy,
    ask the person if the policy says so, and run it if it is allowed.
    Returns (content, exit code, size, stopped): the content of the call's
    result as the model is shown it, the tool's exit code, or None if no
    tool ran to an exit, the size of the whole result in bytes, and why the
    loop ended the call itself, or None.

    Each decision is recorded before anything follows from it. In
    particular, tool_started is on disk before the tool starts. The call's
    two files are on disk before the lines that follow from them.

    known is None, except for a call that a stopped run left without a
    result. It then holds what the record says happened to the call before
    the stop, and the call goes on from there. See unfinished_calls().

    Each call is also shown on standard error, so you can watch:
      +  the call runs
      !  the call is malformed and does not run
      ?  the call waits for the person's answer
      x  the call is not allowed, or was refused before the run stopped,
         so it does not run
    The arguments are shown as JSON, or as they arrived if they could not be
    read.
    """
    tools, offered, rules = LOADED["tools"], LOADED["offered"], LOADED["rules"]
    call_id = call["id"]
    again = known is not None
    known = known or {}
    # A call that had started is never run again.
    if known.get("started"):
        return interrupted_result(call_id)
    # The arguments, as the model sent them, go into the call's .args file
    # before anything else is written about the call. A resumed run saves
    # them again, from the reply in the record: a stopped start may have left
    # the file empty.
    fn = call.get("function")
    sent = fn.get("arguments") if isinstance(fn, dict) else None
    if not isinstance(sent, str):
        sent = "" if sent is None else json.dumps(sent, ensure_ascii=False)
    save(f"{call_id}.args", to_bytes(sent), again)

    name, args, error = check_call(call, tools, offered)
    shown = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    if known.get("refused"):
        # Refused before the stop. The result is written from the refusal
        # in the record, and the call is not checked again.
        print(f"x {name[:100]} {shown}  (refused before the run stopped)", file=sys.stderr, flush=True)
        return loop_result(call_id, known["refused"], again)
    if error:
        record("call_refused", call_id=call_id, tool=name, by="shape", rule=None, reason=error)
        # The name is the model's own text and can be any length.
        print(f"! {name[:100]} {shown}  (refused)", file=sys.stderr, flush=True)
        return loop_result(call_id, error, again)
    if known.get("answer") in ("no", "no one to ask"):
        # The person's no, or the lack of a person, is in the record, and
        # it stands.
        print(f"x {name} {shown}  (refused before the run stopped)", file=sys.stderr, flush=True)
        return loop_result(call_id, NO_TEXT if known["answer"] == "no" else NOBODY_TEXT, again)

    action, rule = decide(name, rules)
    if action == "refuse":
        if rule:
            why = f"rule {rule}"
            error = f"error: refused by policy, rule {rule}. The call did not run."
        else:
            why = "no rule allows it"
            error = "error: refused by policy: no rule allows this call. The call did not run."
        record("call_refused", call_id=call_id, tool=name, by="policy", rule=rule, reason=error)
        print(f"x {name} {shown}  (refused by policy: {why})", file=sys.stderr, flush=True)
        return loop_result(call_id, error, again)

    if action == "ask" and known.get("answer") == "yes":
        # The person said yes before the stop. The recorded yes stands.
        print(f"loop.py: {call_id}: you said yes to this call before the run stopped", file=sys.stderr, flush=True)
    elif action == "ask":
        refusal = ask_first(call_id, name, args, shown, rule, again)
        if refusal is not None:
            return refusal

    # The decision to run is on disk before the tool starts. If the loop is
    # killed outright while the tool runs, the record ends on this line.
    # "container"
    # is the name of the call's container, or None for a tool that runs
    # beside the loop.
    contained = SANDBOX["runner"] == "docker" and tools[name]["runs"]["in"] == "container"
    record("tool_started", call_id=call_id, tool=name, arguments=args, rule=rule,
           container=container_name(call_id) if contained else None)
    print(f"+ {name} {shown}", file=sys.stderr, flush=True)
    return run_tool(tools[name], args, call_id)


NO_TEXT = "error: refused: the person at the terminal said no. The call did not run."
NOBODY_TEXT = ("error: refused: this call needs a person's approval, and no person is available to give "
               "it. The call did not run.")


def ask_first(call_id, name, args, shown, rule, again):
    """Ask the person at the terminal whether a call may run, and record the
    question and the answer. Returns None if the person said yes. Otherwise
    returns the call's result, as loop_result() gives it: the call does not
    run. shown is the call's arguments as the terminal shows them."""
    # Record the question before turning to the terminal. While the loop
    # waits for the answer, this is the last line of the record: the
    # pending approval can be read there.
    record("approval_asked", call_id=call_id, tool=name, arguments=args, rule=rule)
    tty = open_terminal()
    if tty is None:
        record("approval_answered", call_id=call_id, answer="no one to ask")
        print(f"x {name} {shown}  (refused: no one to ask)", file=sys.stderr, flush=True)
        return loop_result(call_id, NOBODY_TEXT, again)
    print(f"? {name} {shown}", file=sys.stderr, flush=True)
    # Close the terminal again afterwards, whatever happens ("finally").
    try:
        allowed = ask_person(tty, f"? {name} {shown}")
    finally:
        os.close(tty)
    record("approval_answered", call_id=call_id, answer="yes" if allowed else "no")
    if not allowed:
        print(f"x {name} {shown}  (refused: you said no)", file=sys.stderr, flush=True)
        return loop_result(call_id, NO_TEXT, again)
    return None


def finish_stopped_calls():
    """For a run that is carried on: finish the calls the stop left without
    a result, in order, by what the record says of each. They share what is
    left of their reply's allocation for results. Returns how many tool
    calls the run has had so far."""
    events = read_events()
    calls_seen = sum(len(calls_of(e["message"])) for e in events
                     if e["event"] == "model_reply" and e["message"] is not None)
    waiting, known, RESULTS["left"] = unfinished_calls(events)
    for call in waiting:
        finish_call(call, known[call["id"]])
    return calls_seen


def show_help():
    """Print how to start the loop, its settings and its exit codes. That
    is this file's own description, at its top, from "Usage:" on, so the
    help and the description cannot come to disagree."""
    # __doc__ is the description at the top of this file. .index("Usage:")
    # is where that word starts in it, and [n:] is the text from there on.
    print(__doc__[__doc__.index("Usage:"):].rstrip())


def main():
    """Get ready, then run the loop. Asked for help, print it and do
    nothing else."""
    # sys.argv[1:] is the list of what followed the program's name. This
    # comes before any setting is checked, so help needs nothing set.
    if sys.argv[1:] in (["--help"], ["-h"]):
        show_help()
        return
    setup()
    agent_loop()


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
        # A fault in the loop itself. Stop a call that is running, record
        # the ending, with the fault's last line as the detail, then let
        # Python print its traceback and exit with code 1, as it would have.
        # sys.exit() does not come through here: it is not an Exception.
        stop_running_call()
        discard_new_run()
        record("run_ended", reason="loop fault", exit_code=1,
               detail=traceback.format_exc().strip().splitlines()[-1])
        say_how_to_carry_on()
        raise
