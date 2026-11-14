#!/usr/bin/env python3
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""Stage 1: the agent loop with tools.

Show the model the conversation and the tools it may use. If it asks for
tools, check each call, run the ones that pass and show it the results. Repeat
until it answers in plain text.

A tool is a separate program in the tools directory. The loop learns what
each tool does by asking the tool itself (`tool --schema`), so adding a tool
means adding a file. This file is not edited.

WARNING: this runs every well-formed tool call the model asks for. There is no
approval, sandbox, record or limit. Run it only inside a throwaway container
(see the README).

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
Exit:    0 the model gave a final answer
         1 the request to the LLM failed, or the model sent two empty
           replies in a row
         2 no request was given, or more than one argument
         3 the tools directory is missing or empty, or a tool could not
           be loaded
         130 stopped with Ctrl-C
"""
import http.client
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

# Reading this file
#
# The loop itself is main(), at the bottom. Start there. Everything above it
# is a helper that main() calls, in the order main() needs them: load the
# tools, check a call, run a tool, ask the model, read a reply.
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


def check_call(call, tools):
    """Check one tool call before anything runs.

    Returns (name, arguments, error). error is "" if the call may run;
    otherwise it is the message that goes back to the model in place of a
    result, saying what is wrong and what to do.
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
                           f"{', '.join(sorted(tools))}. Call one of those.")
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


# ---------------------------------------------------------------- running a tool

def run_tool(path, args):
    """Start the tool as a process, give it the arguments on standard input,
    and return the content of the result message: "exit N", then what the tool
    printed on standard output.

    The tool's standard error is not captured. It goes to the terminal, for
    the person running the loop, and the model never sees it. The tool runs
    in the loop's working directory. The loop sets no time limit on a run: a
    tool sets its own (run_command uses the timeout program). A tool killed by a
    signal shows a negative exit code, the signal's number.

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
    body = {"model": MODEL, "messages": messages, "tools": tool_list}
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

    tools = load_tools(TOOLS_DIR)
    # The descriptions alone, as the list the API wants. tools.values() gives
    # (path, description) pairs. "_" is the path, which is not needed here.
    tool_list = [description for _, description in tools.values()]
    # The conversation starts with one message: your request.
    messages = [{"role": "user", "content": sys.argv[1]}]
    empty_replies = 0

    while True:
        # STEP 1: SEND the conversation and the tool list.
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
        # depend on an earlier one. A call that fails a check is not run, and
        # does not stop the calls after it.
        for call in calls:
            name, args, error = check_call(call, tools)
            # Show the call on standard error, so you can watch: "+" for a
            # call about to run, "!" for one refused by the check. The
            # arguments are shown as JSON, or as they arrived if they could
            # not be read.
            shown = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
            if error:
                print(f"! {name} {shown}  (refused)", file=sys.stderr, flush=True)
                content = error
            else:
                print(f"+ {name} {shown}", file=sys.stderr, flush=True)
                content = run_tool(tools[name][0], args)

            # STEP 4: APPEND one result for every call, tagged with its id.
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})


# Run main() when this file is run as a program.
if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        # Ctrl-C: stop quietly, with the shell's usual exit code for it.
        sys.exit(130)
