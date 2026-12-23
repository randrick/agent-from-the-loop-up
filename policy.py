# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""The policy.

Read a policy file and check it, work out which tools the model is offered,
look a call up in the rules, and ask the person at the terminal.

loop.py is the program. Start there.
"""
import json
import os
import sys
import termios
from pathlib import Path

from config import DEFAULT_LIMITS
from shutdown import die


# ---------------------------------------------------------------- the policy

# What a policy looks like
#
# A policy is a JSON file with a list of rules and, if it sets them, the
# iteration limit, the two shares of the window and the limits on a tool's
# call. The first rule that matches a call decides what happens to it. A
# call no rule matches is refused.
#
#   {"max_iterations": 50,
#    "results_share": 0.25, "reply_share": 0.25,
#    "tool_seconds": 120,
#    "rules": [
#     {"tool": "read_file",   "action": "run"},
#     {"tool": "write_file",  "action": "run"},
#     {"tool": "run_command", "action": "ask", "note": "a person reads it"}]}
#
# "action" is run, ask or refuse. "note" is for the person reading the file;
# the loop ignores it. A rule is about a tool, whatever the call's arguments. "max_iterations" is how many passes through the loop one start
# of a run may make.
#
# The two shares are parts of the model's window:
#
#   results_share   one iteration's tool results, all of them together
#   reply_share     the model's reply
#
# The rest of the window is the static part, which the loop measures, and
# the history, which has what is left.
#
# The limits on one call of a tool are tool_seconds, output_bytes,
# tool_memory_mb, tool_cpus and tool_processes. DEFAULT_LIMITS, in
# config.py, says what each is. The last three may be null, which means no
# limit.
#
# There are two levels. The project's file, policy.json, holds for every
# tenant. A tenant's file, tenants/<tenant>/policy.json beside it, holds only
# what differs for that tenant. The loop puts the tenant's rules in front of
# the project's and reads the result as one list. Each value is the tenant's
# if its file gives one, else the project's, else the default.

ACTIONS = ("run", "ask", "refuse")
RULE_FIELDS = ("tool", "action", "note")

# The parts a policy file may have: the rules, the iteration limit, the two
# shares of the window and the five limits on a call.
POLICY_PARTS = ("rules", "max_iterations", "results_share", "reply_share", *DEFAULT_LIMITS)


def load_policy(path, tools, tenant=False):
    """Read one policy file and check it.

    Returns (rules, values). values holds the iteration limit, the shares of
    the window and the limits on a call this file gives, by name, and nothing
    for the ones it leaves out. Stops the loop (exit 3) if the file cannot be read or is broken: a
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
    if extra == ["max_steps"]:
        # A policy file written for an earlier stage.
        die(3, f'policy {path}: "max_steps" is now "max_iterations". It counts iterations of the loop, '
               f"and a request for a summary is no longer counted. Rename it")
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
    # A whole number the operating system can count with: up to 2 to the
    # power 62. A larger one could not be a time or a size.
    whole = isinstance(value, int) and not isinstance(value, bool) and value <= 2 ** 62
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if name in ("max_iterations", "output_bytes"):
        return "" if whole and value >= 1 else "a whole number greater than 0"
    if name == "tool_seconds":
        # No more than a year.
        return "" if whole and 1 <= value <= 31536000 else "a whole number greater than 0, and no more than 31536000"
    if name in ("tool_memory_mb", "tool_processes"):
        # null in the file is None here, and means no limit.
        return "" if value is None or (whole and value >= 1) else "a whole number greater than 0, or null for no limit"
    if name == "tool_cpus":
        # "0 < value < inf" is False for NaN too.
        return "" if value is None or (number and 0 < value < float("inf")) else "a number greater than 0, or null for no limit"
    # A share of the window. "0 < value < 1" is False for NaN too.
    return "" if number and 0 < value < 1 else "a number above 0 and below 1"


def tenant_policy_file(project_file, tenant):
    """Where a tenant's policy is looked for: tenants/<tenant>/policy.json,
    in the directory that holds the project's policy file.

    A tenant's policy is kept with the loop's own files, beside policy.json.
    The state directory holds what the loop writes, and a policy is what a
    person writes. What the agent must not change has to be outside what its
    tools can write to: in the image these files belong to root, and a
    tool's container has the image read-only.
    """
    return Path(project_file).parent / "tenants" / tenant / "policy.json"


def rule_problem(rule, tools):
    """What is wrong with one rule, or "" if nothing is."""
    if not isinstance(rule, dict):
        return "a rule must be an object"
    if "path" in rule:
        # Up to stage 4 a rule could name a path. Dropping the field without
        # a word would make the rule cover every call to its tool.
        return ('a rule can no longer have a "path". From this stage on a rule is about a tool, whatever '
                'file the call names. Remove the rule, or remove its "path" if the rule should hold for '
                'every call to the tool')
    extra = [k for k in rule if k not in RULE_FIELDS]
    if extra:
        return f"{extra[0]!r} is not a field of a rule. The fields are: {', '.join(RULE_FIELDS)}"
    if rule.get("tool") not in tools:
        return f"there is no tool named {rule.get('tool')!r}"
    if rule.get("action") not in ACTIONS:
        return f"the action must be one of {', '.join(ACTIONS)}, not {rule.get('action')!r}"
    if "note" in rule and not isinstance(rule["note"], str):
        return "the note must be text"
    return ""


def offered_tools(tools, rules):
    """The names of the tools the model is offered: every tool whose first
    rule says run or ask. A tool the policy can only refuse is left out, so
    the model never learns it exists.

    The first rule for a tool decides every call to it, so no later rule for
    that tool is ever reached. With two levels of policy this is how a tenant
    overrides the project: a tenant's rule that refuses run_command sits in
    front of the project's rule that asks, and run_command is not offered.
    """
    offered = set()
    settled = set()  # tools an earlier rule has decided
    for rule in rules:
        name = rule["tool"]
        if name in settled:
            continue
        settled.add(name)
        if rule["action"] != "refuse":
            offered.add(name)
    # Keep the order the tools were loaded in.
    return [name for name in tools if name in offered]


def decide(name, rules):
    """Look a call up in the policy. Returns (action, rule number), where the
    rule number counts from 1, or ("refuse", None) if no rule is about the
    tool. A rule is about a tool: the call's arguments play no part."""
    for n, rule in enumerate(rules, 1):
        if rule["tool"] == name:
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
