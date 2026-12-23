# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""What the loop keeps while it runs.

The settings, in config.py, are read once and never change. What is here is
what the loop works out at startup and keeps until it exits. Each is a
dictionary, written here with every part it will hold. Most parts are set
once, during setup() in loop.py, by the function named beside them. The
ones that change while the loop runs say when.

They are in a file of their own because several files read them, the
functions that stop the loop among them.

loop.py is the program. Start there.
"""
from config import CONTAINER_WORK

# What subprocess needs to start a program as the tool user. It stays empty
# when TOOL_USER is not set, and the tool then runs as the loop does.
#   user, group, extra_groups   who the tool runs as. use_tool_user() sets
#                               them.
#   env                         the tool's environment. open_work_dir() sets
#                               it.
AS_TOOL_USER = {}

# What the loop adds to every tool's environment:
#   LOOP_RESULT_BYTES   the results' allocation. divide_window() sets it.
#   LOOP_OUTPUT_DIR     where this run's saved output is. open_run() sets it.
TOOL_ENV = {}

# The parts of the window, filled in by divide_window() once the policy is
# read:
#   window          the model's context window, in tokens
#   results_bytes   the results' allocation, in bytes: results_share x
#                   window. A token is at least one byte, so this many
#                   bytes never hold more tokens than that.
#   reply           the reply's allocation, in tokens: reply_share x window
#   summary_tokens  the most a summary may hold
#   instruction     what the loop asks of the model when it needs a summary
#   static_bytes    the size of the static part, in bytes. check_it_fits()
#                   sets it, once the request is known.
CONTEXT = {"window": None, "results_bytes": None, "reply": None, "summary_tokens": None,
           "instruction": None, "static_bytes": None}

# What is left of the results' allocation on this iteration, in bytes. The
# loop sets it to the whole allocation before it runs a reply's calls, or,
# for the calls a stop left unfinished, to what the record says was left.
RESULTS = {"left": 0}

# Whether the loop has said that the service reports no token counts.
TOLD = {"no_count": False}

# The sandbox:
#   runner       "docker", or None when tools run beside the loop.
#                check_settings() sets it.
#   limits       the limits on a call, by the names in DEFAULT_LIMITS.
#                load_policies() sets it.
#   work_dir     the tenant's working directory, as the loop sees it
#   seen_as      the same directory as a tool sees it: /work in a container
#   subpath      that directory inside the working volume: tenants/<tenant>.
#                open_work_dir() sets these three.
#   label        the label on every container of this run
#   output_sub   this run's output directory inside the state volume.
#                open_run() sets these two.
#   version      Docker's version, as it reported it
#   applied      for memory, CPU and processes, whether Docker applies it.
#                Until Docker has said what it can enforce, none counts as
#                applied.
#   swap         whether Docker can keep a call from using swap.
#                ask_docker(), which try_sandbox() calls, sets these three.
SANDBOX = {"runner": None, "limits": None, "work_dir": None, "seen_as": CONTAINER_WORK, "subpath": None,
           "label": None, "output_sub": None, "version": None, "swap": False,
           "applied": {"tool_memory_mb": False, "tool_cpus": False, "tool_processes": False}}

# The call that is running now in a container, so that every ending can
# stop it:
#   client      the docker client the loop started for it, as a process
#   container   the name of its container
RUNNING = {"client": None, "container": None}

# This run:
#   id           its id
#   dir          its directory in the state directory, which holds its
#                record
#   output_dir   the directory of its saved output
#   new_dir      the directory of a new run, which is removed again if the
#                loop stops before the run has a record. open_run() sets
#                these four.
#   markers      the files of the check at startup, while they exist.
#                prove_volumes() writes and removes them.
#   answered     True once the model has given its final answer.
#                agent_loop() sets it.
RUN = {"id": None, "dir": None, "output_dir": None, "new_dir": None, "markers": [], "answered": False}

# The open record. RECORD["fd"] is its file descriptor (a number the
# operating system uses for an open file), or None while no record is open.
# RECORD["path"] is where the file is, for reading it back. RECORD["seq"] is
# the number of the last event written. RECORD["broken"] becomes True when
# the record or a saved file cannot be written, or the record cannot be read
# back, and then nothing more is written. RECORD["ended"] becomes True
# when run_ended is written, and then nothing more is written either: one
# start of a run has one ending.
RECORD = {"fd": None, "path": None, "seq": 0, "broken": False, "ended": False}
