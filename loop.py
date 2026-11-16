#!/usr/bin/env python3
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""Stage 2: the agent loop with tools and policy.

Show the model the conversation and the tools it may use. If it asks for
tools, check each call, look it up in the policy, run the ones the policy
allows and show it the results. Repeat until it answers in plain text.

A tool is a separate program in the tools directory. The loop learns what
each tool does by asking the tool itself (`tool --schema`), so adding a tool
means adding a file. This file is not edited.

The policy is a file too, policy.json beside this one. For each call it gives
one of three answers: run it, ask the person at the terminal first, or refuse
it. The model never sees the policy. Changing a rule means editing the file.

WARNING: a call the policy lets run runs as root in the container, with no
sandbox, time limit or record. Run it only inside a throwaway container (see
the README).

Usage:   loop.py "your request"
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
         POLICY_FILE   the policy (default: policy.json beside this file)
         MAX_STEPS     how many calls to the model one run may make
                       (default 50)
Exit:    0 the model gave a final answer
         1 the request to the LLM failed, or the model sent two empty
           replies in a row
         2 no request was given, more than one argument, or MAX_STEPS is
           not a whole number greater than 0
         3 the tools directory is missing or empty, a tool could not be
           loaded, or the policy file could not be read or has a broken rule
         4 the step limit was reached
         130 stopped with Ctrl-C
"""
import fnmatch
import http.client
import json
import os
import subprocess
import sys
import termios
import urllib.error
import urllib.request
from pathlib import Path

# Reading this file
#
# The loop itself is main(), at the bottom. Start there. Everything above it
# is a helper that main() calls, in the order main() needs them: load the
# tools, load the policy, check a call, look it up in the policy, ask the
# person, run a tool, ask the model, read a reply.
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
# Read as text here. main() checks that it is a whole number greater than 0.
MAX_STEPS = os.environ.get("MAX_STEPS", "50")


def die(code, message):
    """Print an error on standard error, where it stays apart from the answer,
    and stop with the given exit code."""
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
#      {"id": "call_1", "type": "function",
#       "function": {"name": "write_file",
#                    "arguments": "{\"path\": \"fib.py\", \"content\": \"...\"}"}},
#      {"id": "call_2", "type": "function",
#       "function": {"name": "run_command",
#                    "arguments": "{\"command\": \"python3 fib.py\"}"}}]}
#
# The arguments arrive as JSON written inside a string, so the loop has to
# unpack them, and they may not unpack. The loop answers every call with a
# message tagged with the id of the call it answers:
#
#   {"role": "tool", "tool_call_id": "call_2",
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
            proc = subprocess.run([str(path), "--schema"], stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=10)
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
# The policy is a JSON file with one list of rules. The first rule that
# matches a call decides what happens to it. A call no rule matches is
# refused.
#
#   {"rules": [
#     {"tool": "read_file",   "action": "run"},
#     {"tool": "write_file",  "path": "src/*", "action": "ask"},
#     {"tool": "write_file",  "action": "run"},
#     {"tool": "run_command", "action": "ask", "note": "a person reads it"}]}
#
# "action" is run, ask or refuse. "path", if present, must match the file the
# call would touch. "note" is for the person reading the file; the loop
# ignores it.

ACTIONS = ("run", "ask", "refuse")
RULE_FIELDS = ("tool", "action", "path", "note")


def load_policy(path, tools):
    """Read the policy file and check every rule.

    Returns the list of rules. Stops the loop (exit 3) if the file cannot be
    read or a rule is broken: a policy that half works could let through a
    call it was written to stop.
    """
    try:
        with open(path, encoding="utf-8") as f:
            policy = json.load(f)
    except (OSError, ValueError) as e:
        die(3, f"policy {path} could not be read: {e}")
    if not isinstance(policy, dict) or set(policy) != {"rules"} or not isinstance(policy["rules"], list):
        die(3, f'policy {path}: the file must be {{"rules": [...]}}')
    for n, rule in enumerate(policy["rules"], 1):
        problem = rule_problem(rule, tools)
        if problem:
            die(3, f"policy {path}: rule {n}: {problem}")
    return policy["rules"]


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
    least one rule says run or ask. A tool the policy can only refuse is left
    out, so the model never learns it exists."""
    return [name for name in tools
            if any(rule["tool"] == name and rule["action"] != "refuse" for rule in rules)]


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
    and return the content of the result message: "exit N", then what the tool
    printed on standard output.

    The tool's standard error is not captured. It goes to the terminal, for
    the person running the loop, and the model never sees it. The tool runs
    in the loop's working directory. Nothing limits how long it runs. A tool
    killed by a signal shows a negative exit code, the signal's number.

    If the tool cannot be started at all, the content is an error with no
    exit line.
    """
    try:
        # The operating system starts the tool.
        #   input=...                the arguments, as JSON text, on its
        #                            standard input
        #   stdout=subprocess.PIPE   collect what it prints
        #   stderr=None              leave its error stream on the terminal
        proc = subprocess.run([str(path)], input=json.dumps(args).encode(),
                              stdout=subprocess.PIPE, stderr=None)
    except OSError as e:
        return f"error: {path.name} could not be started ({e})."
    # Bytes that are not valid UTF-8 are replaced, because the conversation
    # is text. Trailing new lines are dropped, as the shell's $(...) does.
    out = proc.stdout.decode("utf-8", "replace").rstrip("\n")
    if proc.returncode != 0 and not out.strip():
        out = "the tool failed and gave no reason"
    return f"exit {proc.returncode}\n{out}"


# ---------------------------------------------------------------- the LLM

def ask_model(messages, tool_list):
    """Send the whole conversation and the tool list to the LLM and return
    its reply, the message at .choices[0].message of the response. The server
    keeps no state between calls, so every call carries everything.
    Stops the loop (exit 1) if the request fails."""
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
        die(1, f"request failed: HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
    except (urllib.error.URLError, OSError) as e:
        die(1, f"request failed: {getattr(e, 'reason', e)}")
    except (http.client.HTTPException, ValueError) as e:
        # A response that is not valid HTTP, one cut short, or a base URL
        # that is not a URL.
        die(1, f"request failed: {type(e).__name__}: {e}")
    try:
        # Parse the response and take the model's message out of it. If any
        # step fails, the response is not what the API promises.
        reply = json.loads(text)["choices"][0]["message"]
        if not isinstance(reply, dict):
            raise TypeError
    except (ValueError, KeyError, IndexError, TypeError):
        die(1, f"request failed: no message in the response: {text}")
    return reply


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


def tidy_calls(calls):
    """The tool calls of a reply, as a list of call objects that each have
    an id. A model can send a malformed reply. Rather than crash, the loop
    makes every call something it can check, so that a malformed call is
    reported back to the model as an error it can correct."""
    if not calls:
        return []
    if not isinstance(calls, list):
        calls = [calls]
    tidy = []
    for n, call in enumerate(calls, 1):
        # Copy the call, so the reply as it arrived is left alone. A call that
        # is not a dictionary becomes an empty call, which fails the check.
        call = dict(call) if isinstance(call, dict) else {"type": "function", "function": {}}
        if not isinstance(call.get("id"), str) or not call["id"]:
            call["id"] = f"call_{n}"  # the result must name the call it answers
        tidy.append(call)
    return tidy


# ---------------------------------------------------------------- the loop

def main():
    if len(sys.argv) != 2:
        print('usage: loop.py "your request"', file=sys.stderr)
        sys.exit(2)
    # isascii() and isdigit() together are True only for text made of the
    # digits 0 to 9.
    if not (MAX_STEPS.isascii() and MAX_STEPS.isdigit()) or int(MAX_STEPS) < 1:
        die(2, f"MAX_STEPS must be a whole number greater than 0, not {MAX_STEPS!r}")
    max_steps = int(MAX_STEPS)

    tools = load_tools(TOOLS_DIR)
    rules = load_policy(POLICY_FILE, tools)
    offered = offered_tools(tools, rules)
    # The descriptions of the offered tools, as the list the API wants.
    # tools[name] is (path, description); [1] picks the description.
    tool_list = [tools[name][1] for name in offered]
    # The conversation starts with one message: your request.
    messages = [{"role": "user", "content": sys.argv[1]}]
    empty_replies = 0
    steps = 0

    while True:
        # STEP 1: SEND the conversation and the tool list, unless the step
        # limit has been reached.
        if steps == max_steps:
            die(4, f"stopped: the step limit of {max_steps} calls to the model was reached")
        steps += 1
        reply = ask_model(messages, tool_list)
        calls = tidy_calls(reply.get("tool_calls"))
        text = reply_text(reply.get("content"))

        # STEP 2: CHECK what kind of reply it is.
        if not calls and text.strip():
            # Text and no tool call: the final answer. "return" ends main(),
            # and the loop with it.
            print(text)
            return
        if not calls:
            # No text and no tool call. Usually a slip by the model, so say so
            # and ask again. Two in a row means the run is going nowhere.
            # "continue" goes back to the top of the loop.
            empty_replies += 1
            if empty_replies == 2:
                die(1, "the model sent two empty replies in a row")
            messages.append({"role": "user", "content": "Your reply was empty. Call a tool, "
                                                        "or give your final answer as text."})
            continue
        empty_replies = 0
        # Keep the reply with its calls tidied, so every call in the
        # conversation has an id that its result can answer.
        # {**reply, "tool_calls": calls} is a copy of the reply with its
        # tool calls replaced by the tidied ones.
        messages.append({**reply, "tool_calls": calls})

        # STEP 3: RUN each call, in order, one at a time. A later call may
        # depend on an earlier one. A call that is refused is not run, and
        # does not stop the calls after it.
        for call in calls:
            content = handle_call(call, tools, offered, rules)
            # STEP 4: APPEND one result for every call, tagged with its id.
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})


def handle_call(call, tools, offered, rules):
    """Check one call, look it up in the policy, ask the person if the policy
    says so, and run it if it is allowed. Returns the content of the call's
    result.

    Each call is shown on standard error, so you can watch:
      +  the call runs
      !  the call is malformed and does not run
      ?  the call waits for the person's answer
      x  the call is well formed and not allowed, so it does not run
    The arguments are shown as JSON, or as they arrived if they could not be
    read.
    """
    name, args, error = check_call(call, tools, offered)
    shown = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    if error:
        print(f"! {name} {shown}  (refused)", file=sys.stderr, flush=True)
        return error

    action, rule = decide(name, args, rules)
    if action == "refuse":
        why = f"rule {rule}" if rule else "no rule allows it"
        print(f"x {name} {shown}  (refused by policy: {why})", file=sys.stderr, flush=True)
        if rule:
            return f"error: refused by policy, rule {rule}. The call did not run."
        return "error: refused by policy: no rule allows this call. The call did not run."

    if action == "ask":
        tty = open_terminal()
        if tty is None:
            print(f"x {name} {shown}  (refused: no one to ask)", file=sys.stderr, flush=True)
            return ("error: refused: this call needs a person's approval, and no person is "
                    "available to give it. The call did not run.")
        print(f"? {name} {shown}", file=sys.stderr, flush=True)
        # Close the terminal again afterwards, whatever happens ("finally").
        try:
            allowed = ask_person(tty, f"? {name} {shown}")
        finally:
            os.close(tty)
        if not allowed:
            print(f"x {name} {shown}  (refused: you said no)", file=sys.stderr, flush=True)
            return "error: refused: the person at the terminal said no. The call did not run."

    print(f"+ {name} {shown}", file=sys.stderr, flush=True)
    return run_tool(tools[name][0], args)


# Run main() when this file is run as a program.
if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        # Ctrl-C: stop quietly, with the shell's usual exit code for it.
        sys.exit(130)
