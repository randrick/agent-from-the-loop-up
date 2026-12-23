# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""A tool's schema.

Run with --schema, a tool describes itself: its name, what it does, the
arguments it takes and where it runs. This file loads every tool in the
tools directory by asking it for that, and checks a call from the model
against the schema of the tool it names. Running a tool is in sandbox.py.

loop.py is the program. Start there.
"""
import json
import os
import subprocess

from shutdown import die
from sandbox import beside_the_loop


# ---------------------------------------------------------------- loading tools

def load_tools(tools_dir):
    """Ask every executable file in tools_dir to describe itself.

    Returns {name: {"path": ..., "description": ..., "runs": ...}}: where
    the tool's file is, its description as the model is sent it, and where
    the tool says it runs.
    Stops the loop (exit 3) if any tool fails to describe itself or gives a
    description the loop cannot use: a tool that half works is harder to
    debug than a loop that will not start.

    Describing itself takes nothing from the model, so a tool does this
    beside the loop, with no container.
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
            #   **beside_the_loop()        as the tool user, if there is one
            proc = subprocess.run([str(path), "--schema"], stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=10, **beside_the_loop())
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
        # "runs" is for the loop. pop takes it out of the description, so
        # the model is sent the rest.
        runs = description.pop("runs")
        tools[path.name] = {"path": path, "description": description, "runs": runs}
    if not tools:
        die(3, f"no tools found in {tools_dir}")
    return tools


# Where a tool runs and what it is given. A tool says so in its description,
# under "runs", with one value for each of these three:
#
#   "in"       container   in a container of its own
#              loop        beside the loop, for a tool that needs the terminal
#   "work"     read        the tenant's working directory, to read
#              write       the same, to read and write
#              none        not given
#   "output"   read        this run's saved output, to read
#              none        not given
#
#   "runs": {"in": "container", "work": "read", "output": "read"}
RUNS = {"in": ("container", "loop"), "work": ("read", "write", "none"), "output": ("read", "none")}


def description_problem(description, file_name):
    """What is wrong with a tool's description, or "" if nothing is.

    The description is the JSON the LLM API expects for one tool: a function
    with a name, a description and its parameters as a JSON Schema object.
    Beside the function it says where the tool runs. A tool that does not
    say is not placed by default: the loop does not start with it.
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
    # shape, or the first call to the tool would crash the loop. The top
    # level first, then every schema inside it.
    props = params.get("properties", {})
    if not isinstance(props, dict) or not all(isinstance(p, dict) for p in props.values()):
        return 'its "properties" must be an object that maps each argument to a JSON Schema'
    required = params.get("required", [])
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        return 'its "required" must be a list of argument names'
    problem = shape_problem(params)
    if problem:
        return problem
    runs = description.get("runs")
    if not isinstance(runs, dict):
        return ('it does not say where it runs. Its description needs, beside "function", '
                '"runs": {"in": ..., "work": ..., "output": ...}')
    for key, allowed in RUNS.items():
        # A value that is not text, such as a list, is not one of them.
        if not isinstance(runs.get(key), str) or runs[key] not in allowed:
            return f'"runs" must give "{key}" as one of {", ".join(allowed)}, not {runs.get(key)!r}'
    extra = [key for key in runs if key not in RUNS]
    if extra:
        return f'{extra[0]!r} is not a part of "runs". The parts are: {", ".join(RUNS)}'
    return ""


# ---------------------------------------------------------------- checking a call

# JSON Schema type names, and the Python types json.loads produces for them.
# (int, float) means either one.
TYPES = {"object": dict, "array": list, "string": str, "integer": int,
         "number": (int, float), "boolean": bool, "null": type(None)}


def shape_problem(schema, where="its parameters"):
    """What is wrong with the shape of a JSON Schema, or "" if nothing is.
    It looks at the parts schema_problem() reads, in this schema and in
    every schema inside it, so that checking a call cannot fail on the
    schema itself."""
    if not isinstance(schema, dict):
        return ""
    wanted = schema.get("type")
    names = wanted if isinstance(wanted, list) else [wanted]
    if wanted is not None and not all(isinstance(n, str) for n in names):
        return f'{where}: "type" must be the name of a type, or a list of such names'
    if "enum" in schema and not isinstance(schema["enum"], list):
        return f'{where}: "enum" must be a list of the values allowed'
    props = schema.get("properties")
    if props is not None and not isinstance(props, dict):
        return f'{where}: "properties" must be an object that maps each name to a JSON Schema'
    required = schema.get("required")
    if required is not None and (not isinstance(required, list) or not all(isinstance(r, str) for r in required)):
        return f'{where}: "required" must be a list of names'
    for name, inner in (props or {}).items():
        problem = shape_problem(inner, f"{where}.{name}")
        if problem:
            return problem
    return shape_problem(schema.get("items"), f"{where}[]")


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
        # In Python, True is also an int, so "integer" and "number" are passed
        # over for a boolean, as in schema_problem().
        if isinstance(value, t) and not (name in ("integer", "number") and isinstance(value, bool)):
            return name
    return type(value).__name__


def check_call(call, tools, offered):
    """Check one tool call before anything runs.

    Returns (name, arguments, error). error is "" if the call is well formed;
    otherwise it is the message that goes back to the model in place of a
    result, saying what is wrong and what to do. Whether a well-formed call
    may run is the policy's decision, made after this check.
    """
    # Take the call apart. A function or a name that is missing or malformed
    # becomes an empty value, which fails a check below and is reported to
    # the model.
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
    schema = tools[name]["description"]["function"]["parameters"]
    problem = schema_problem(args, schema)
    if problem:
        return name, args, (f"error: invalid arguments for {name}: {problem}. Send the call "
                            f"again with arguments that match the tool's parameters.")
    return name, args, ""
