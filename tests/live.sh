#!/usr/bin/env bash
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
#
# Live check for loop.py: one trivial request through your real LLM. It
# confirms that the API can be reached, the model exists, and the model can
# call a tool by name with a call that passes the loop's check and its policy
# ("+" on standard error; a malformed call shows "!", a refused one "x"). It
# asks for write_file, which the default policy runs without asking, so the
# check needs no terminal and no answer from you. It checks only that the loop
# completed. It never judges what the model said, because a real model words
# its answer differently every run.
#
# Usage:  tests/live.sh
# Config: LLM_BASE_URL, LLM_MODEL, LLM_API_KEY and LLM_REASONING_EFFORT, the same
#         as loop.py
# Exit:   0 if every check passed, 1 otherwise
set -uo pipefail    # no -e: a failed check is counted, it does not stop the run

# New to bash? docs/READING-BASH.md explains the syntax this file uses.

# The directory this script is in.
here=$(cd "$(dirname "$0")" && pwd)
# Check the loop.py beside this directory if there is one, else the installed one.
# -x is true for a file that exists and can be run. command -v finds a program
# by name.
if [[ -x $here/../loop.py ]]; then loop=$here/../loop.py; else loop=$(command -v loop.py); fi

# A scratch directory. "trap ... EXIT" removes it when this script ends,
# however it ends.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/work"

echo "# Asking the model to write one file with the write_file tool. Without a GPU this can take minutes."
# Run the loop inside the scratch directory. The parentheses keep the cd from
# changing directory for the rest of this script. The final answer goes to
# the file "out". The "+" lines and any error go to the file "err".
(cd "$tmp/work" &&
    "$loop" "Use the write_file tool to create check.txt containing loop-ok. Then tell me you did." \
        >"$tmp/out" 2>"$tmp/err")
rc=$?

# Show the run, so a failure can be read. sed puts four spaces before each line.
sed 's/^/    /' "$tmp/err" "$tmp/out"

# check DESCRIPTION COMMAND...: run the command, and print ok or FAIL with the
# description. "shift" drops the description, which leaves the command in "$@".
fail=0
check() {
    local desc=$1
    shift
    if "$@" >/dev/null 2>&1; then
        echo "ok   - $desc"
    else
        echo "FAIL - $desc"
        fail=$((fail + 1))
    fi
}

# test -eq compares two numbers. grep -q looks for a line that starts with
# "+ run_command ". test -s is true for a file that is not empty.
check "the loop reached the LLM and exited 0" test "$rc" -eq 0
check "the model called the write_file tool by name, and it ran" grep -q '^+ write_file ' "$tmp/err"
check "the model gave a final answer" test -s "$tmp/out"

echo
if [[ $fail -eq 0 ]]; then
    echo "Live check passed."
else
    echo "Live check failed. See \"If something goes wrong\" in the README."
    exit 1
fi
