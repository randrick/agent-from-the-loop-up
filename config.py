# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""The settings.

Every setting the loop reads from the environment, read once when the loop
starts, with the defaults and the other fixed values. Nothing here changes
while the loop runs. The Config part of loop.py's description says what
each setting is for.

loop.py is the program. Start there.
"""
import os
import signal
from pathlib import Path

# The settings. os.environ.get(NAME, value) uses NAME from the environment if
# it is set, otherwise value.
BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:11434/v1")
MODEL = os.environ.get("LLM_MODEL", "qwen3.6:27b")
API_KEY = os.environ.get("LLM_API_KEY", "")

# An empty value stays empty, and then the field is left out of the request.
REASONING_EFFORT = os.environ.get("LLM_REASONING_EFFORT", "none")

# The size of the model's context window, in tokens. It has no default.
# Read as text here. check_settings() checks that it is a whole number
# greater than 0.
CONTEXT_WINDOW = os.environ.get("LLM_CONTEXT_WINDOW", "")

# HERE is the directory this file is in, which is loop.py's too.
# Path(__file__).resolve() follows a symbolic link to the real file, so the
# default is the tools directory next to the real loop.py. "a or b" gives b
# when a is empty or not set. os.path.abspath makes a path absolute: the
# loop changes directory at startup, and these paths must still mean the
# same.
HERE = Path(__file__).resolve().parent
TOOLS_DIR = Path(os.path.abspath(os.environ.get("TOOLS_DIR") or HERE / "tools"))
POLICY_FILE = Path(os.path.abspath(os.environ.get("POLICY_FILE") or HERE / "policy.json"))

# Not set, or empty, means the policy decides the iteration limit. Read as
# text here. If it is set, check_settings() checks that it is a whole number
# greater than 0.
MAX_ITERATIONS = os.environ.get("MAX_ITERATIONS", "")

# The iteration limit when neither policy file gives one.
DEFAULT_MAX_ITERATIONS = 50

# The two shares of the window when neither policy file gives one. See
# "What a policy looks like", in policy.py, for what each means.
DEFAULT_CONTEXT = {"results_share": 0.25, "reply_share": 0.25}

# The limits on one call of a tool when neither policy file gives them:
#   tool_seconds     how long the call may run
#   output_bytes     how much it may print to its saved file: 16 MB
#   tool_memory_mb   the memory its container may use, in megabytes
#   tool_cpus        the CPUs its container may use
#   tool_processes   the processes its container may hold
DEFAULT_LIMITS = {"tool_seconds": 120, "output_bytes": 16 * 1024 * 1024,
                  "tool_memory_mb": 512, "tool_cpus": 1, "tool_processes": 256}

# The id of a stopped run to carry on with. Not set, or empty, means a new
# run.
RESUME = os.environ.get("RESUME", "")

# The tenant has no default. check_settings() refuses to start without one.
TENANT = os.environ.get("TENANT", "")

# How a tool is run. "docker" gives every call a container of its own,
# except a call of a tool that says it runs beside the loop, as ask_human
# does. Not set, or empty, means tools run beside the loop, as they did at
# stage 4.
TOOL_RUNNER = os.environ.get("TOOL_RUNNER", "")

# The image a tool's container is started from: the loop's own image, which
# already holds the tools.
TOOL_IMAGE = os.environ.get("TOOL_IMAGE") or "loop-up"

# The names of the two Docker volumes on the loop's own "docker run" command.
# Docker mounts a volume by its name, and a container cannot dependably learn
# the names of its own, so they are settings. The defaults are the names the
# README uses. try_sandbox() proves at startup that they name the loop's
# volumes.
WORK_VOLUME = os.environ.get("WORK_VOLUME") or "stage5"
STATE_VOLUME = os.environ.get("STATE_VOLUME") or "loop-up-state"

# The user every tool runs as. Not set, or empty, means tools run as the
# loop's own user. use_tool_user() checks it and fills in AS_TOOL_USER.
TOOL_USER = os.environ.get("TOOL_USER", "")

# The directory that holds every tenant's state. It must already exist: the
# loop never creates it.
STATE_DIR = Path(os.path.abspath(os.environ.get("STATE_DIR") or HERE / "state"))

# Where a tool's container sees its tenant's working directory.
CONTAINER_WORK = "/work"

# The PATH every tool starts with, where the loop chooses its environment.
TOOL_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# The version of the record's layout, written in the record's first line.
RECORD_FORMAT = 3

# The signals that ask the loop to stop. The loop records the ending for
# each of them.
#   SIGINT    Ctrl-C
#   SIGTERM   a request to end, as "docker stop" and "kill" send
#   SIGHUP    the terminal the loop was started from went away
STOP_SIGNALS = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
