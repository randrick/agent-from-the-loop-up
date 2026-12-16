#!/usr/bin/env python3
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""Mechanics tests for loop.py and its tools.

They run the loop against fake_llm.py, a scripted stand-in for the LLM
service, so they need no model and no GPU. They check the loop's own
mechanics and the tools' contracts. They say nothing about how a real model
behaves. For that, see live.sh.

Usage: tests/test_loop.py      (Python's built-in test runner, unittest)
Exit:  0 if every test passed, 1 otherwise
"""
import fcntl
import json
import os
import pwd
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from pathlib import Path

# Reading the tests
#
# Python's unittest finds every class below that is built on LoopTest, and
# runs each of its methods whose name starts with test_. Before each one it
# runs setUp, which makes an empty working directory.
#
# A test passes if none of its checks fails:
#
#   self.assertEqual(a, b)   a must equal b
#   self.assertTrue(x)       x must be true
#   self.assertIn(a, b)      a must be found in b
#
# Most tests follow one pattern: run the loop against a scripted scenario from
# fake_llm.py, then check what came out. r = self.run_loop("normal") gives:
#
#   r.rc         the loop's exit code
#   r.out        its standard output, which is the final answer
#   r.err        its standard error: the "+", "!", "?" and "x" lines and any
#                error
#   r.tty        what the loop wrote on its terminal, for a test that gives
#                it one
#   r.requests   every request the fake received, so a test can check what
#                the loop sent to the model
#   r.work       the working directory the tools ran in
#   r.record     the events of the run's record, as a list of dictionaries
#   r.records    {path: text} for every record under the state directory
#
# Every run gets a tenant named "test" and a state directory of its own,
# unless the test sets TENANT or STATE_DIR itself.
#
# To run one group of tests: python3 tests/test_loop.py TestNormalRun
#
# New to Python? docs/READING-PYTHON.md explains the syntax this file uses.

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True  # leave no __pycache__ directory behind
import fake_llm  # noqa: E402  (found through the line above)

# Test the loop.py beside this directory if there is one, else the installed one.
LOOP = HERE.parent / "loop.py"
if not LOOP.exists():
    LOOP = Path(shutil.which("loop.py") or "loop.py")
TOOLS = LOOP.resolve().parent / "tools"
POLICY = LOOP.resolve().parent / "policy.json"
EXAMPLE_POLICY = LOOP.resolve().parent / "policy-example.json"
REPORTS_POLICY = LOOP.resolve().parent / "policy-reports.json"
EXAMPLE_TENANT_POLICY = LOOP.resolve().parent / "tenants" / "example" / "policy.json"
INSTRUCTION = LOOP.resolve().parent / "summary-instruction.txt"
RESET = LOOP.resolve().parent / "reset.sh"


class Run:
    """The outcome of one run of the loop: rc, out (standard output: the final
    answer), err (standard error: the "+ tool {...}" lines and any error),
    requests (what the fake received) and work (the working directory)."""


def read_record(text):
    """The events in a record, given its text. A last line that is not valid
    JSON is skipped: it is what a write cut short leaves behind. A line like
    that anywhere else is an error, and is raised."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the text ends with a new line, so the last piece is empty
    events = []
    for n, line in enumerate(lines):
        try:
            events.append(json.loads(line))
        except ValueError:
            if n != len(lines) - 1:
                raise
    return events


def find_records(state):
    """{path: text} for every record under a state directory, in path order."""
    return {str(p): p.read_text() for p in sorted(Path(state).glob("tenants/*/runs/*/record.jsonl"))}


def rebuild_requests(events):
    """Work out, from a record alone, the body of every request the loop sent
    to the model. This follows "Building a request from the record" in
    docs/DESIGN.md.

    It shares no code with the loop. If it used the loop's own code for the
    view, the test that calls it would compare that code with itself.
    """
    first = events[0]
    # What the view is made from: (seq, whether it is a summary, the message).
    kept = [(first["seq"], False, {"role": "user", "content": first["request"]})]
    bodies = []
    for e in events[1:]:
        if e["event"] == "model_request":
            view = [(is_summary, message) for seq, is_summary, message in kept]
            if e["purpose"] == "turn":
                body = {"model": first["model"], "messages": [message for is_summary, message in view]}
                if first["tools"]:
                    body["tools"] = first["tools"]
            else:
                body = {"model": first["model"], "max_tokens": first["summary_tokens"],
                        "messages": request_for_a_summary(first, view)}
            if first["reasoning_effort"] is not None:
                body["reasoning_effort"] = first["reasoning_effort"]
            bodies.append(body)
        elif e["event"] in ("model_reply", "message_added", "tool_result") and e["message"] is not None:
            kept.append((e["seq"], False, e["message"]))
        elif e["event"] == "summary_added":
            low, high = e["replaces"]
            kept = ([kept[0], (e["seq"], True, e["message"])]
                    + [k for k in kept[1:] if not k[1] and not low <= k[0] <= high])
    return bodies


def first_bytes(text, limit):
    """The first limit bytes of text, without half a character at the end."""
    return text.encode("utf-8", "replace")[:limit].decode("utf-8", "ignore")


def nbytes(text):
    return len(text.encode("utf-8", "replace"))


def request_for_a_summary(first, view):
    """The messages of a request for a summary: the person's request, the
    steps the summary will replace, and one message with the instruction.
    The steps are everything between the request and the newest reply that
    asked for tools."""
    asked = [n for n, (is_summary, m) in enumerate(view) if m.get("tool_calls")]
    end = asked[-1] if asked else len(view)
    return ([message for is_summary, message in view[:end]]
            + [{"role": "user", "content": first["summary_instruction"].strip()}])


def run_loop(work, scenario=None, request="Do it", env=None, args=None, tty=None, typed_early="",
             file_limit=None, started=None, out_to=None, instruction=True):
    """Run loop.py in the directory work against the fake playing scenario.
    The timeout turns a loop that hangs into a failed test.

    Unless env sets POLICY_FILE, the loop gets a policy that lets every tool
    run, so the tests of stage 1's mechanics are not about policy.

    The loop has no terminal, so a call the policy sends to a person is
    refused. With tty set to a list of answers, the loop gets a terminal of
    its own (a pseudo-terminal, which a program cannot tell from a real one).
    Each time a question appears on it, the next answer is typed, followed by
    Enter. typed_early is typed before the loop starts, as if someone pressed
    keys while the model was working. An answer may also be a function: it
    is called when the question appears, and what it returns is typed.

    file_limit, a number of bytes, is the largest file the loop may write.
    A write that would pass it is cut short, as on a full disk.

    started, a function, is called with the loop's process once it has
    started, for a test that sends the loop a signal.

    out_to, an open file, takes the loop's standard output in place of the
    pipe the test normally reads it from.

    The loop looks for the instruction for a summary beside the policy file.
    Unless instruction is False, the shipped one is copied there if none is
    there yet, so a test with a policy of its own need not think about it.

    Unless env sets LLM_CONTEXT_WINDOW, the window is 100,000 tokens, far
    more than these tests use, so nothing is shortened by accident.
    """
    env = dict(env or {})
    scratch = Path(tempfile.mkdtemp())
    env.setdefault("TENANT", "test")
    env.setdefault("LLM_CONTEXT_WINDOW", "100000")
    if "STATE_DIR" not in env:
        (scratch / "state").mkdir()
        env["STATE_DIR"] = str(scratch / "state")
    if "POLICY_FILE" not in env:
        tools_dir = Path(env.get("TOOLS_DIR") or TOOLS)
        names = [t.name for t in tools_dir.iterdir()] if tools_dir.is_dir() else []
        rules = [{"tool": n, "action": "run"} for n in sorted(names) if not n.startswith(".")]
        (scratch / "policy.json").write_text(json.dumps({"rules": rules}))
        env["POLICY_FILE"] = str(scratch / "policy.json")
    beside_policy = Path(env["POLICY_FILE"]).parent / "summary-instruction.txt"
    if instruction and beside_policy.parent.is_dir() and not beside_policy.exists() and os.access(beside_policy.parent, os.W_OK):
        shutil.copy(INSTRUCTION, beside_policy)
    # With a scenario, start the fake and point the loop at it. Without one,
    # point the loop at an address where nothing is listening.
    server, url, requests = fake_llm.start(scenario) if scenario else (None, "http://127.0.0.1:1/v1", [])
    # The loop's environment: this process's, minus any settings it holds,
    # plus the ones for this test.
    full_env = {k: v for k, v in os.environ.items()
                if k not in ("LLM_API_KEY", "LLM_REASONING_EFFORT", "LLM_CONTEXT_WINDOW", "TOOLS_DIR",
                             "POLICY_FILE", "MAX_STEPS", "TENANT", "STATE_DIR", "TOOL_USER")}
    full_env.update({"LLM_BASE_URL": url, "LLM_MODEL": "fake", **env})
    # The loop starts in a session of its own (start_new_session), which has
    # no terminal. For a test that wants one, a pseudo-terminal is made and
    # attached to that session before the loop starts (TIOCSCTTY).
    master = slave = None
    if tty is not None:
        master, slave = os.openpty()
        os.write(master, typed_early.encode())

    def setup():
        # Runs in the new process, just before it becomes the loop.
        if slave is not None:
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
        if file_limit is not None:
            resource.setrlimit(resource.RLIMIT_FSIZE, (file_limit, file_limit))
    # Run the loop as a separate program, the way a reader would, and collect
    # its output, error output and exit code. Stop the fake afterwards,
    # whatever happened ("finally").
    shown = []
    try:
        proc = subprocess.Popen([sys.executable, str(LOOP)] + ([request] if args is None else args),
                                cwd=work, env=full_env, stdin=subprocess.DEVNULL,
                                stdout=out_to or subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True, preexec_fn=setup,
                                pass_fds=(slave,) if slave is not None else ())
        if started:
            started(proc)
        if master is not None:
            os.close(slave)
            # A thread watches the terminal and types the answers.
            watcher = threading.Thread(target=answer_questions, args=(master, list(tty), shown))
            watcher.start()
        try:
            out, err = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        if master is not None:
            watcher.join(timeout=5)
    finally:
        if server:
            server.shutdown()
            server.server_close()
        # Read the records before the scratch directory is removed.
        records = find_records(env["STATE_DIR"]) if os.path.isdir(env["STATE_DIR"]) else {}
        shutil.rmtree(scratch, ignore_errors=True)
    r = Run()
    r.rc, r.out, r.err, r.requests, r.work = proc.returncode, out, err, requests, Path(work)
    r.tty = "".join(shown)
    r.records = records
    # The events of this run's record: the newest in the state directory.
    # Run ids sort in the order the runs started.
    r.record = read_record(list(records.values())[-1]) if records else None
    return r


# The questions that wait for a person's answer on the terminal.
QUESTIONS = ("Allow this call? [y/N] ", "Your answer: ")


def answer_questions(master, answers, shown):
    """Read what appears on the terminal. Each time a question appears, type
    the next answer and Enter. Everything read is added to shown. Ends when
    nothing has the terminal open any more."""
    seen = ""
    asked = 0
    try:
        while True:
            chunk = os.read(master, 4096)
            if not chunk:
                break
            seen += chunk.decode("utf-8", "replace")
            # sum(...) counts the questions shown so far.
            while sum(seen.count(q) for q in QUESTIONS) > asked:
                answer = answers.pop(0) if answers else ""
                if callable(answer):
                    answer = answer()
                os.write(master, (answer + "\n").encode())
                asked += 1
    except OSError:
        # When nothing has the terminal open any more, the read fails
        # (EIO on Linux). That is the end.
        pass
    shown.append(seen)
    os.close(master)


def read_all(fd):
    """Read what is waiting on the terminal's other end, then close it."""
    chunks = []
    try:
        while True:
            # When nothing has the terminal open any more, the read fails
            # (EIO on Linux). That is the end.
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError:
        pass
    os.close(fd)
    return b"".join(chunks).decode("utf-8", "replace")


def run_tool(work, name, args):
    """Run one tool directly, as the loop does. Returns (exit code, output)."""
    data = args if isinstance(args, str) else json.dumps(args)
    proc = subprocess.run([str(TOOLS / name)], input=data, cwd=work,
                          capture_output=True, text=True, timeout=30)
    return proc.returncode, proc.stdout


def tool_results(r, request_index):
    """The tool messages at the end of the conversation in one request."""
    # Walk back from the end of the conversation, collecting tool messages
    # until a message of another kind is reached.
    msgs = r.requests[request_index]["body"]["messages"]
    out = []
    for m in reversed(msgs):
        if m["role"] != "tool":
            break
        out.insert(0, m)
    return out


class LoopTest(unittest.TestCase):
    # A fresh, empty working directory for every test, removed afterwards.
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)

    def run_loop(self, *a, **kw):
        return run_loop(self.work, *a, **kw)


class TestNormalRun(LoopTest):
    """1. A normal run: write a file, run it, give a final answer."""

    def setUp(self):
        super().setUp()
        self.r = self.run_loop("normal", "Create fib.py")

    def test_exit_and_answer(self):
        self.assertEqual(self.r.rc, 0, self.r.err)
        self.assertEqual(self.r.out.strip(), "fib.py prints: 0 1 1 2 3 5 8 13 21 34")

    def test_tools_ran(self):
        self.assertTrue((self.r.work / "fib.py").is_file())
        self.assertEqual(tool_results(self.r, 2)[0]["content"], "exit 0\n0 1 1 2 3 5 8 13 21 34")

    def test_each_call_is_shown(self):
        lines = [l for l in self.r.err.splitlines() if l.startswith("+ ")]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith('+ write_file {"path": "fib.py"'), lines[0])
        self.assertEqual(lines[1], '+ run_command {"command": "python3 fib.py"}')

    def test_requests(self):
        self.assertEqual(len(self.r.requests), 3)
        self.assertTrue(all(q["path"] == "/v1/chat/completions" for q in self.r.requests))
        # Every request carries the whole conversation so far.
        self.assertEqual([len(q["body"]["messages"]) for q in self.r.requests], [1, 3, 5])

    def test_tool_list_sent(self):
        tools = self.r.requests[0]["body"]["tools"]
        self.assertEqual(sorted(t["function"]["name"] for t in tools),
                         ["ask_human", "edit_file", "read_file", "run_command", "search", "write_file"])
        self.assertTrue(all(t["type"] == "function" for t in tools))


class TestSeveralCalls(LoopTest):
    """2. Several calls in one reply: all run, in order, each gets a result."""

    def test_all_run_in_order(self):
        r = self.run_loop("three_calls")
        self.assertEqual(r.rc, 0, r.err)
        results = tool_results(r, 1)
        self.assertEqual([m["tool_call_id"] for m in results], ["call_00001", "call_00002", "call_00003"])
        # read_file saw what edit_file changed, which write_file created.
        self.assertEqual(results[2]["content"], "exit 0\ntwo")
        self.assertEqual(len([l for l in r.err.splitlines() if l.startswith("+ ")]), 3)


class TestUnknownTool(LoopTest):
    """3. A call to a tool that does not exist is refused, and the model is told."""

    def test_refused(self):
        r = self.run_loop("unknown_tool")
        self.assertEqual(r.rc, 0, r.err)
        (result,) = tool_results(r, 1)
        self.assertEqual(result["tool_call_id"], "call_00001")
        self.assertTrue(result["content"].startswith("error: there is no tool named 'python'"), result)
        self.assertIn("edit_file, read_file, run_command, search, write_file", result["content"])
        # A refused call is shown with "!", not "+".
        self.assertIn('! python {"code": "print(1)"}  (refused)', r.err)
        self.assertNotIn("+ python", r.err)


class TestUnreadableArguments(LoopTest):
    """4. Arguments that are not valid JSON are reported, never run, and never
    taken for a final answer."""

    def test_reported(self):
        r = self.run_loop("bad_json")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(len(r.requests), 2, "the loop must go back to the model")
        (result,) = tool_results(r, 1)
        self.assertTrue(result["content"].startswith("error: the arguments for write_file are not valid JSON"))
        self.assertFalse((r.work / "a.txt").exists())
        self.assertEqual(r.out.strip(), "Done.")


class TestTextWithCall(LoopTest):
    """4b. Text sent with a tool call is not the final answer."""

    def test_call_runs(self):
        r = self.run_loop("text_with_call")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(tool_results(r, 1)[0]["content"], "exit 0\nchecked")
        self.assertEqual(r.out.strip(), "Done.")


class TestBadArguments(LoopTest):
    """5. Arguments that do not match the description are refused. A refused
    call does not stop the calls after it."""

    def setUp(self):
        super().setUp()
        self.r = self.run_loop("bad_arguments")
        self.results = [m["content"] for m in tool_results(self.r, 1)]

    def test_missing_argument(self):
        self.assertIn("arguments.path is required", self.results[0])

    def test_unknown_argument(self):
        self.assertIn("arguments.mode is not an argument of this tool", self.results[1])
        self.assertFalse((self.r.work / "b.txt").exists())

    def test_arguments_not_an_object(self):
        r = self.run_loop("not_an_object")
        (result,) = tool_results(r, 1)
        self.assertIn("arguments must be object, not array", result["content"])

    def test_wrong_type(self):
        self.assertIn("arguments.command must be string, not integer", self.results[2])

    def test_refused_calls_do_not_run_and_later_calls_do(self):
        self.assertTrue(all(c.startswith("error: invalid arguments") for c in self.results[:3]))
        self.assertEqual(self.results[3], "exit 0\nwrote 2 bytes to good.txt")
        self.assertEqual(sorted(os.listdir(self.r.work)), ["good.txt"])


class TestEmptyReply(LoopTest):
    """6. An empty reply gets one more try. Two in a row end the run."""

    def test_one_retry(self):
        r = self.run_loop("empty_once")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(r.out.strip(), "Hello.")
        self.assertIn("reply was empty", r.requests[1]["body"]["messages"][-1]["content"])

    def test_two_in_a_row(self):
        r = self.run_loop("empty_twice")
        self.assertEqual(r.rc, 1)
        self.assertEqual(len(r.requests), 2)
        self.assertIn("two empty replies in a row", r.err)
        self.assertEqual(r.out, "")

    def test_not_in_a_row(self):
        r = self.run_loop("empty_apart")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(r.out.strip(), "Hello.")


class TestMalformedReply(LoopTest):
    """6b. A malformed reply never crashes the loop. Each bad call gets an
    error result, with an id, that the model can correct from."""

    def test_malformed_calls(self):
        r = self.run_loop("malformed")
        self.assertEqual(r.rc, 0, r.err)
        self.assertNotIn("Traceback", r.err)
        results = tool_results(r, 1)
        self.assertEqual([m["tool_call_id"] for m in results], ["call_00001", "call_00002", "call_00003", "call_00004"])
        self.assertTrue(all(m["content"].startswith("error: there is no tool named") for m in results[:3]))
        self.assertEqual(results[3]["content"], "exit 0\nno-id")
        # The reply kept in the conversation carries the same ids.
        kept = r.requests[1]["body"]["messages"][1]["tool_calls"]
        self.assertEqual([c["id"] for c in kept], ["call_00001", "call_00002", "call_00003", "call_00004"])

    def test_calls_not_a_list(self):
        r = self.run_loop("calls_not_a_list")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(tool_results(r, 1)[0]["content"], "exit 0\none")

    def test_unreadable_part(self):
        r = self.run_loop("unreadable_part")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(len(r.requests), 2)
        self.assertIn("reply was empty", r.requests[1]["body"]["messages"][-1]["content"])

    def test_answer_in_parts(self):
        r = self.run_loop("answer_in_parts")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(r.out.strip(), "Hello.")


class TestNewTool(LoopTest):
    """7. A tool added to the tools directory is offered and used, and the
    loop is not touched. Its standard error goes to the terminal, not to the
    model."""

    def test_added_tool(self):
        tools = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tools, ignore_errors=True)
        for t in TOOLS.iterdir():
            (tools / t.name).symlink_to(t)
        shout = tools / "shout"
        shout.write_text(
            "#!/usr/bin/env bash\n"
            "if [[ ${1:-} == --schema ]]; then\n"
            "  echo '{\"type\":\"function\",\"function\":{\"name\":\"shout\","
            "\"description\":\"Return the text in capitals.\",\"parameters\":{\"type\":\"object\","
            "\"required\":[\"text\"],\"properties\":{\"text\":{\"type\":\"string\"}}}}}'\n"
            "  exit 0\n"
            "fi\n"
            "echo 'a note for the person running the loop' >&2\n"
            "jq -r .text | tr a-z A-Z\n")
        shout.chmod(0o755)
        r = self.run_loop("new_tool", env={"TOOLS_DIR": str(tools)})
        self.assertEqual(r.rc, 0, r.err)
        names = [t["function"]["name"] for t in r.requests[0]["body"]["tools"]]
        self.assertIn("shout", names)
        self.assertEqual(tool_results(r, 1)[0]["content"], "exit 0\nHELLO")
        self.assertIn("a note for the person running the loop", r.err)


class TestToolFailure(LoopTest):
    """8. A tool that fails is reported to the model, and the loop carries on."""

    def test_failure_with_output(self):
        r = self.run_loop("failing")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(tool_results(r, 1)[0]["content"], "exit 3\nbefore")
        self.assertEqual(len(r.requests), 2, "the loop must go back to the model")

    def test_failure_without_output(self):
        r = self.run_loop("silent_failure")
        self.assertEqual(tool_results(r, 1)[0]["content"], "exit 4\nthe tool failed and gave no reason")

    def test_failure_with_only_spaces(self):
        r = self.run_loop("blank_failure")
        self.assertEqual(tool_results(r, 1)[0]["content"], "exit 4\nthe tool failed and gave no reason")



class TestLoading(LoopTest):
    """9. A tool the loop cannot describe stops it at startup, with exit 3."""

    def load(self, script):
        tools = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tools, ignore_errors=True)
        bad = tools / "bad"
        bad.write_text("#!/usr/bin/env bash\n" + script)
        bad.chmod(0o755)
        return self.run_loop("answer", env={"TOOLS_DIR": str(tools)})

    def test_schema_fails(self):
        r = self.load("exit 1\n")
        self.assertEqual(r.rc, 3)
        self.assertIn("tool bad could not be loaded", r.err)
        self.assertEqual(r.requests, [], "the loop must not reach the model")

    def test_not_json(self):
        r = self.load("echo hello\n")
        self.assertEqual(r.rc, 3)
        self.assertIn("tool bad could not be loaded", r.err)

    def test_schema_error_output_is_shown(self):
        r = self.load("echo 'jq: command not found' >&2; exit 127\n")
        self.assertEqual(r.rc, 3)
        self.assertIn("--schema exited with 127: jq: command not found", r.err)

    def describe(self, parameters):
        desc = {"type": "function", "function": {"name": "bad", "description": "d", "parameters": parameters}}
        return self.load(f"echo '{json.dumps(desc)}'\n")

    def test_properties_not_an_object(self):
        r = self.describe({"type": "object", "properties": ["text"]})
        self.assertEqual(r.rc, 3)
        self.assertIn('"properties" must be an object', r.err)

    def test_required_not_a_list(self):
        r = self.describe({"type": "object", "properties": {"text": {"type": "string"}}, "required": "text"})
        self.assertEqual(r.rc, 3)
        self.assertIn('"required" must be a list', r.err)

    def test_name_differs_from_file_name(self):
        r = self.load("echo '{\"type\":\"function\",\"function\":{\"name\":\"good\",\"description\":\"\","
                      "\"parameters\":{\"type\":\"object\"}}}'\n")
        self.assertEqual(r.rc, 3)
        self.assertIn("file name", r.err)

    def test_no_tools(self):
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        r = self.run_loop("answer", env={"TOOLS_DIR": empty})
        self.assertEqual(r.rc, 3)
        self.assertIn("no tools found", r.err)


class TestService(LoopTest):
    """10. Talking to the LLM service: key, thinking, and failures."""

    def test_api_key_sent_when_set(self):
        r = self.run_loop("answer", env={"LLM_API_KEY": "sk-test"})
        self.assertEqual(r.requests[0]["authorization"], "Bearer sk-test")

    def test_api_key_not_sent_when_unset(self):
        self.assertIsNone(self.run_loop("answer").requests[0]["authorization"])

    def test_thinking_off_by_default(self):
        self.assertEqual(self.run_loop("answer").requests[0]["body"]["reasoning_effort"], "none")

    def test_thinking_left_to_service_when_empty(self):
        r = self.run_loop("answer", env={"LLM_REASONING_EFFORT": ""})
        self.assertNotIn("reasoning_effort", r.requests[0]["body"])

    def test_rejected_request(self):
        r = self.run_loop("rejected")
        self.assertEqual(r.rc, 1)
        self.assertIn("does not support tools", r.err)

    def test_response_with_no_message(self):
        r = self.run_loop("no_message")
        self.assertEqual(r.rc, 1)
        self.assertIn("quota exceeded", r.err)

    def test_bad_status_line(self):
        r = self.run_loop("bad_status_line")
        self.assertEqual(r.rc, 1)
        self.assertIn("request failed", r.err)
        self.assertNotIn("Traceback", r.err)

    def test_response_cut_short(self):
        r = self.run_loop("cut_short")
        self.assertEqual(r.rc, 1)
        self.assertIn("request failed", r.err)
        self.assertNotIn("Traceback", r.err)

    def test_empty_base_url(self):
        r = self.run_loop("answer", env={"LLM_BASE_URL": ""})
        self.assertEqual(r.rc, 1)
        self.assertIn("request failed", r.err)
        self.assertNotIn("Traceback", r.err)

    def test_unreachable_server(self):
        r = self.run_loop(None)
        self.assertEqual(r.rc, 1)
        self.assertIn("request failed", r.err)

    def test_no_request_given(self):
        r = self.run_loop(None, args=[])
        self.assertEqual(r.rc, 2)
        self.assertIn("usage:", r.err)
        self.assertEqual(r.records, {})


class TestTools(LoopTest):
    """11. The tools' contracts, run directly as the loop runs them. read_file's
    line ranges and search have classes of their own, further down."""

    def test_schemas(self):
        for name in ("run_command", "read_file", "write_file", "edit_file", "ask_human"):
            out = subprocess.run([str(TOOLS / name), "--schema"], capture_output=True, text=True).stdout
            self.assertEqual(json.loads(out)["function"]["name"], name)

    def test_run_command_merges_error_output(self):
        self.assertEqual(run_tool(self.work, "run_command", {"command": "echo a; echo b >&2"}), (0, "a\nb\n"))

    def test_run_command_runs_in_working_directory(self):
        self.assertEqual(run_tool(self.work, "run_command", {"command": "pwd"})[1].strip(),
                         os.path.realpath(self.work))

    def test_write_then_read(self):
        content = 'line one\n  "quoted" \\ back\\slash\nno newline at end'
        rc, out = run_tool(self.work, "write_file", {"path": "sub/dir/f.txt", "content": content})
        self.assertEqual(rc, 0, out)
        self.assertEqual((Path(self.work) / "sub/dir/f.txt").read_text(), content)
        self.assertEqual(run_tool(self.work, "read_file", {"path": "sub/dir/f.txt"}), (0, content))

    def test_absolute_path_inside_is_allowed(self):
        path = os.path.join(os.path.realpath(self.work), "abs.txt")
        self.assertEqual(run_tool(self.work, "write_file", {"path": path, "content": "x"})[0], 0)

    def test_paths_outside_are_refused(self):
        os.symlink("/etc", os.path.join(self.work, "link"))
        for path in ("../outside.txt", "/etc/hostname", "link/hostname"):
            for name, args in (("read_file", {"path": path}),
                               ("write_file", {"path": path, "content": "x"}),
                               ("edit_file", {"path": path, "old_text": "a", "new_text": "b"})):
                rc, out = run_tool(self.work, name, args)
                self.assertEqual(rc, 1, (name, path))
                self.assertIn("outside the working directory", out, (name, path))

    def test_sibling_directory_is_refused(self):
        # A directory whose name starts with the working directory's name
        # is still outside it.
        sibling = os.path.realpath(self.work) + "2"
        os.mkdir(sibling)
        self.addCleanup(shutil.rmtree, sibling, ignore_errors=True)
        Path(sibling, "f.txt").write_text("a")
        path = "../" + os.path.basename(sibling) + "/f.txt"
        for name, args in (("read_file", {"path": path}),
                           ("write_file", {"path": path, "content": "x"}),
                           ("edit_file", {"path": path, "old_text": "a", "new_text": "b"})):
            rc, out = run_tool(self.work, name, args)
            self.assertEqual(rc, 1, name)
            self.assertIn("outside the working directory", out, name)
        self.assertEqual(Path(sibling, "f.txt").read_text(), "a")

    def test_run_command_returns_the_command_exit_code(self):
        rc, out = run_tool(self.work, "run_command", {"command": "echo hi; exit 124"})
        self.assertEqual(rc, 124)
        self.assertEqual(out, "hi\n")

    def test_run_command_gives_no_input(self):
        # cat reads standard input. It gets end-of-file at once, so it ends.
        rc, out = run_tool(self.work, "run_command", {"command": "cat; echo done"})
        self.assertEqual(rc, 0)
        self.assertEqual(out, "done\n")

    def test_failed_edit_leaves_the_file(self):
        f = Path(self.work) / "keep.txt"
        f.write_text("keep this")
        # "\ud800" is half of a surrogate pair, which cannot be written as UTF-8.
        rc, out = run_tool(self.work, "edit_file",
                           '{"path": "keep.txt", "old_text": "keep", "new_text": "bad \\ud800"}')
        self.assertEqual(rc, 1)
        self.assertTrue(out.startswith("error:"), out)
        self.assertEqual(f.read_text(), "keep this")
        self.assertEqual(os.listdir(self.work), ["keep.txt"], "no temporary file is left")

    def test_failed_write_leaves_the_file(self):
        # A jq that fails when asked to write the content (-j) and works
        # otherwise, put first on the PATH.
        shim = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, shim, ignore_errors=True)
        (shim / "jq").write_text('#!/bin/sh\n[ "$1" = -j ] && exit 5\nexec %s "$@"\n' % shutil.which("jq"))
        (shim / "jq").chmod(0o755)
        f = Path(self.work) / "keep.txt"
        f.write_text("keep this")
        proc = subprocess.run([str(TOOLS / "write_file")], input='{"path": "keep.txt", "content": "new"}',
                              cwd=self.work, capture_output=True, text=True, timeout=30,
                              env={**os.environ, "PATH": f"{shim}:{os.environ['PATH']}"})
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(proc.stdout.startswith("error: could not write keep.txt"), proc.stdout)
        self.assertEqual(f.read_text(), "keep this")
        self.assertEqual(os.listdir(self.work), ["keep.txt"], "no temporary file is left")

    def test_write_keeps_permissions(self):
        f = Path(self.work) / "run.sh"
        f.write_text("old")
        f.chmod(0o755)
        self.assertEqual(run_tool(self.work, "write_file", {"path": "run.sh", "content": "new"})[0], 0)
        self.assertEqual(f.stat().st_mode & 0o777, 0o755)

    def test_read_missing_file(self):
        rc, out = run_tool(self.work, "read_file", {"path": "nope.txt"})
        self.assertEqual(rc, 1)
        self.assertTrue(out.startswith("error: no such file: nope.txt"))

    def test_read_returns_the_whole_file(self):
        (Path(self.work) / "big").write_text("x" * 70000)
        rc, out = run_tool(self.work, "read_file", {"path": "big"})
        self.assertEqual(rc, 0)
        self.assertEqual(out, "x" * 70000)

    def test_edit(self):
        f = Path(self.work) / "e.txt"
        f.write_text("alpha\nbeta\nalpha\n")
        rc, out = run_tool(self.work, "edit_file", {"path": "e.txt", "old_text": "beta", "new_text": "gamma"})
        self.assertEqual(rc, 0, out)
        self.assertEqual(f.read_text(), "alpha\ngamma\nalpha\n")
        rc, out = run_tool(self.work, "edit_file", {"path": "e.txt", "old_text": "alpha", "new_text": "x"})
        self.assertEqual(rc, 1)
        self.assertIn("occurs 2 times", out)
        rc, out = run_tool(self.work, "edit_file", {"path": "e.txt", "old_text": "delta", "new_text": "x"})
        self.assertEqual(rc, 1)
        self.assertIn("was not found", out)
        rc, out = run_tool(self.work, "edit_file", {"path": "new.txt", "old_text": "a", "new_text": "b"})
        self.assertEqual(rc, 1)
        self.assertIn("use write_file to create one", out)

    def test_edit_keeps_crlf(self):
        f = Path(self.work) / "w.txt"
        f.write_bytes(b"one\r\ntwo\r\n")
        rc, out = run_tool(self.work, "edit_file", {"path": "w.txt", "old_text": "one\ntwo", "new_text": "1\n2"})
        self.assertEqual(rc, 0, out)
        self.assertEqual(f.read_bytes(), b"1\r\n2\r\n")


def write_policy(directory, rules):
    """Write a policy file with these rules and return its path."""
    path = Path(directory) / "policy.json"
    path.write_text(json.dumps({"rules": rules}))
    return str(path)


class PolicyTest(LoopTest):
    """A LoopTest with a second scratch directory for policy files."""

    def setUp(self):
        super().setUp()
        self.scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)

    def policy(self, *rules):
        return {"POLICY_FILE": write_policy(self.scratch, list(rules))}

    def tenant_policy(self, tenant, policy):
        """Give a tenant a policy of its own: tenants/<tenant>/policy.json
        beside the project's file. policy is a dictionary, or text to write
        as it is, for a broken file. Returns the file's path."""
        path = Path(self.scratch) / "tenants" / tenant / "policy.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(policy if isinstance(policy, str) else json.dumps(policy))
        return str(path)


class TestShippedPolicy(PolicyTest):
    """12. The default policy: the file tools and ask_human run, run_command
    asks, and with no terminal there is no one to ask."""

    def test_all_six_tools_offered(self):
        r = self.run_loop("answer", env={"POLICY_FILE": str(POLICY)})
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(sorted(t["function"]["name"] for t in r.requests[0]["body"]["tools"]),
                         ["ask_human", "edit_file", "read_file", "run_command", "search", "write_file"])

    def test_run_command_with_no_terminal_is_refused(self):
        r = self.run_loop("normal", env={"POLICY_FILE": str(POLICY)})
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn('+ write_file {"path": "fib.py"', r.err)
        self.assertIn('x run_command {"command": "python3 fib.py"}  (refused: no one to ask)', r.err)
        self.assertEqual(tool_results(r, 2)[0]["content"],
                         "error: refused: this call needs a person's approval, and no person is "
                         "available to give it. The call did not run.")

    def test_yes_runs_the_call(self):
        r = self.run_loop("normal", env={"POLICY_FILE": str(POLICY)}, tty=["y"])
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn('? run_command {"command": "python3 fib.py"}', r.err)
        self.assertIn('+ run_command {"command": "python3 fib.py"}', r.err)
        self.assertIn("Allow this call? [y/N]", r.tty)
        self.assertEqual(tool_results(r, 2)[0]["content"], "exit 0\n0 1 1 2 3 5 8 13 21 34")

    def test_no_refuses_the_call(self):
        for answer in ("n", "", "maybe"):
            r = self.run_loop("normal", env={"POLICY_FILE": str(POLICY)}, tty=[answer])
            self.assertEqual(r.rc, 0, r.err)
            self.assertIn('x run_command {"command": "python3 fib.py"}  (refused: you said no)', r.err)
            self.assertNotIn("+ run_command", r.err)
            self.assertEqual(tool_results(r, 2)[0]["content"],
                             "error: refused: the person at the terminal said no. The call did not run.")

    def test_yes_in_capitals(self):
        r = self.run_loop("normal", env={"POLICY_FILE": str(POLICY)}, tty=["YES"])
        self.assertIn("+ run_command", r.err)

    def test_keys_typed_early_do_not_count(self):
        # A "y" typed while the model was working is thrown away. The answer
        # typed after the question, "n", is the one that counts.
        r = self.run_loop("normal", env={"POLICY_FILE": str(POLICY)}, tty=["n"], typed_early="y\n")
        self.assertIn("(refused: you said no)", r.err)
        self.assertNotIn("+ run_command", r.err)

    def test_call_shown_on_the_terminal(self):
        # Standard error goes to a pipe in these tests, not to the terminal,
        # so the call is shown on the terminal above the question.
        r = self.run_loop("normal", env={"POLICY_FILE": str(POLICY)}, tty=["n"])
        self.assertIn('? run_command {"command": "python3 fib.py"}', r.tty)


class TestRules(PolicyTest):
    """13. Rules: the first match decides, no match refuses, and a tool the
    policy can only refuse is not offered."""

    def test_refused_by_a_rule(self):
        r = self.run_loop("normal", env=self.policy({"tool": "write_file", "action": "run"},
                                                    {"tool": "run_command", "action": "refuse"}))
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn('x run_command {"command": "python3 fib.py"}  (refused by policy: rule 2)', r.err)
        self.assertEqual(tool_results(r, 2)[0]["content"],
                         "error: refused by policy, rule 2. The call did not run.")

    def test_no_rule_refuses(self):
        r = self.run_loop("normal", env=self.policy({"tool": "write_file", "action": "run"}))
        self.assertIn('x run_command {"command": "python3 fib.py"}  (refused by policy: no rule allows it)', r.err)
        self.assertEqual(tool_results(r, 2)[0]["content"],
                         "error: refused by policy: no rule allows this call. The call did not run.")

    def test_only_allowed_tools_are_offered(self):
        r = self.run_loop("answer", env=self.policy({"tool": "write_file", "action": "run"},
                                                    {"tool": "read_file", "action": "ask"},
                                                    {"tool": "run_command", "action": "refuse"}))
        self.assertEqual(sorted(t["function"]["name"] for t in r.requests[0]["body"]["tools"]),
                         ["read_file", "write_file"])

    def test_unknown_tool_error_lists_only_offered_tools(self):
        r = self.run_loop("unknown_tool", env=self.policy({"tool": "write_file", "action": "run"}))
        self.assertIn("The tools are: write_file. Call one of those.", tool_results(r, 1)[0]["content"])

    def test_no_tool_offered(self):
        # Some services reject an empty tool list, so none is sent.
        r = self.run_loop("answer", env=self.policy({"tool": "run_command", "action": "refuse"}))
        self.assertEqual(r.rc, 0, r.err)
        self.assertNotIn("tools", r.requests[0]["body"])

    def test_refused_tool_called_anyway(self):
        # run_command has only a refuse rule, so it is not offered. A call to
        # it is refused by that rule.
        r = self.run_loop("normal", env=self.policy({"tool": "write_file", "action": "run"},
                                                    {"tool": "run_command", "action": "refuse"}))
        names = [t["function"]["name"] for t in r.requests[0]["body"]["tools"]]
        self.assertNotIn("run_command", names)
        self.assertIn("(refused by policy: rule 2)", r.err)

    def test_first_match_decides(self):
        r = self.run_loop("normal", env=self.policy({"tool": "write_file", "action": "run"},
                                                    {"tool": "run_command", "action": "refuse"},
                                                    {"tool": "run_command", "action": "run"}))
        self.assertIn("(refused by policy: rule 2)", r.err)


class TestPathRules(PolicyTest):
    """14. A path rule matches the file a call would touch, however its path
    is spelled. The example policy asks before writing under src."""

    def test_example_policy(self):
        r = self.run_loop("path_rule", env={"POLICY_FILE": str(EXAMPLE_POLICY)})
        self.assertEqual(r.rc, 0, r.err)
        refused = [l for l in r.err.splitlines() if l.startswith("x write_file")]
        self.assertEqual(len(refused), 3, r.err)
        self.assertTrue(all(l.endswith("(refused: no one to ask)") for l in refused))
        self.assertIn('+ write_file {"path": "notes.txt"', r.err)
        self.assertFalse((r.work / "src").exists())
        self.assertTrue((r.work / "notes.txt").is_file())

    def test_example_policy_yes(self):
        r = self.run_loop("src_write", env={"POLICY_FILE": str(EXAMPLE_POLICY)}, tty=["y"])
        self.assertIn('? write_file {"path": "src/a.py"', r.err)
        self.assertEqual((r.work / "src" / "a.py").read_text(), "a")

    def test_reports_policy_runs_commands_unasked_and_offers_no_search(self):
        # The policy the README's example uses. No one is there to ask, and
        # the command still runs.
        r = self.run_loop("long_output", env={"POLICY_FILE": str(REPORTS_POLICY)})
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn('+ run_command {"command": "seq 1 3000"}', r.err)
        offered = [t["function"]["name"] for t in r.requests[0]["body"]["tools"]]
        self.assertEqual(sorted(offered), ["ask_human", "edit_file", "read_file", "run_command", "write_file"])

    def test_absolute_path_matches(self):
        r = self.run_loop("src_write", env=self.policy(
            {"tool": "write_file", "path": "src/*", "action": "refuse"},
            {"tool": "write_file", "action": "run"}))
        self.assertIn("(refused by policy: rule 1)", r.err)

    def test_odd_paths_match(self):
        # The rule sees the path the tool will use, so neither slips past.
        r = self.run_loop("src_write_odd_paths", env=self.policy(
            {"tool": "write_file", "path": "src/*.py", "action": "refuse"},
            {"tool": "write_file", "action": "run"}))
        self.assertEqual(r.err.count("(refused by policy: rule 1)"), 2, r.err)
        self.assertFalse((r.work / "src").exists())

    def test_path_outside_skips_the_path_rule(self):
        # A path outside the working directory matches no path rule. The call
        # falls through to the next rule, and the tool itself refuses it.
        r = self.run_loop("path_outside", env=self.policy(
            {"tool": "write_file", "path": "*", "action": "refuse"},
            {"tool": "write_file", "action": "run"}))
        self.assertIn('+ write_file {"path": "../outside.txt"', r.err)
        self.assertIn("outside the working directory", tool_results(r, 1)[0]["content"])

    def test_dangling_link_is_resolved(self):
        # lib/a.py is a link to src/a.py, which does not exist yet. Writing
        # through the link creates src/a.py, so a rule for src/* applies.
        os.mkdir(Path(self.work) / "lib")
        os.symlink("../src/a.py", Path(self.work) / "lib" / "a.py")
        r = self.run_loop("lib_write", env=self.policy(
            {"tool": "write_file", "path": "src/*", "action": "refuse"},
            {"tool": "write_file", "action": "run"}))
        self.assertIn("(refused by policy: rule 1)", r.err)

    def test_path_through_a_link_matches(self):
        # lib is a symbolic link to src, so lib/a.py is the file src/a.py.
        os.mkdir(Path(self.work) / "src")
        os.symlink("src", Path(self.work) / "lib")
        r = self.run_loop("src_write", env=self.policy(
            {"tool": "write_file", "path": "lib/*", "action": "refuse"},
            {"tool": "write_file", "action": "run"}))
        # The rule names lib, the call names src: the file is the same, but
        # the rule matches the resolved path, src/a.py, so it does not apply.
        self.assertIn("+ write_file", r.err)
        r = self.run_loop("src_write", env=self.policy(
            {"tool": "write_file", "path": "src/*", "action": "refuse"},
            {"tool": "write_file", "action": "run"}))
        self.assertIn("(refused by policy: rule 1)", r.err)


class TestBrokenPolicy(PolicyTest):
    """15. A broken policy stops the loop at startup, with exit code 3 and the
    rule and what is wrong with it."""

    def check(self, text, message):
        path = Path(self.scratch) / "policy.json"
        path.write_text(text)
        r = self.run_loop("answer", env={"POLICY_FILE": str(path)})
        self.assertEqual(r.rc, 3, r.err)
        self.assertIn(message, r.err)
        self.assertEqual(r.requests, [], "nothing is sent to the model")

    def test_missing_file(self):
        r = self.run_loop("answer", env={"POLICY_FILE": "/nonexistent/policy.json"})
        self.assertEqual(r.rc, 3)
        self.assertIn("could not be read", r.err)

    def test_not_json(self):
        self.check("{rules", "could not be read")

    def test_not_a_list_of_rules(self):
        self.check('{"rules": {}}', 'the file must be {"rules": [...]}')

    def test_unknown_field(self):
        self.check('{"rules": [{"tool": "read_file", "action": "run", "when": "always"}]}',
                   "rule 1: 'when' is not a field of a rule")

    def test_unknown_action(self):
        self.check('{"rules": [{"tool": "read_file", "action": "run"}, {"tool": "write_file", "action": "allow"}]}',
                   "rule 2: the action must be one of run, ask, refuse")

    def test_tool_not_loaded(self):
        self.check('{"rules": [{"tool": "read_flie", "action": "run"}]}', "rule 1: there is no tool named 'read_flie'")

    def test_path_not_text(self):
        self.check('{"rules": [{"tool": "read_file", "path": 5, "action": "ask"}]}', "rule 1: the path must be text")

    def test_note_not_text(self):
        self.check('{"rules": [{"tool": "read_file", "note": ["x"], "action": "ask"}]}', "rule 1: the note must be text")

    def test_path_on_a_tool_without_one(self):
        self.check('{"rules": [{"tool": "run_command", "path": "src/*", "action": "ask"}]}',
                   "rule 1: run_command has no path argument")


class TestStepLimit(LoopTest):
    """16. The step limit: the loop stops after that many calls to the model.
    These tests set it for one run with MAX_STEPS. Group 26 covers the limit
    a policy file sets."""

    def test_limit_reached(self):
        r = self.run_loop("normal", env={"MAX_STEPS": "2"})
        self.assertEqual(r.rc, 4, r.err)
        self.assertIn("stopped: the step limit of 2 calls to the model was reached", r.err)
        self.assertEqual(len(r.requests), 2)
        self.assertEqual(r.out, "")

    def test_limit_not_reached(self):
        self.assertEqual(self.run_loop("normal", env={"MAX_STEPS": "3"}).rc, 0)

    def test_empty_reply_counts(self):
        r = self.run_loop("empty_once", env={"MAX_STEPS": "1"})
        self.assertEqual(r.rc, 4, r.err)

    def test_bad_values(self):
        for value in ("0", "-1", "ten", "2.5", "\u00b2"):
            r = self.run_loop("answer", env={"MAX_STEPS": value})
            self.assertEqual(r.rc, 2, value)
            self.assertIn("MAX_STEPS must be a whole number greater than 0", r.err)


def run_tool_on_terminal(work, name, args, typed):
    """Run one tool directly, with a pseudo-terminal of its own, on which the
    person types typed. Returns (exit code, output, what the terminal showed)."""
    master, slave = os.openpty()
    os.write(master, typed.encode())
    proc = subprocess.run([str(TOOLS / name)], input=json.dumps(args), cwd=work,
                          capture_output=True, text=True, timeout=30, start_new_session=True,
                          preexec_fn=lambda: fcntl.ioctl(slave, termios.TIOCSCTTY, 0),
                          pass_fds=(slave,))
    os.close(slave)
    return proc.returncode, proc.stdout, read_all(master)


class TestAskHuman(LoopTest):
    """17. ask_human asks on the terminal and returns the answer. With no
    terminal, it says no person is available."""

    def test_answer(self):
        rc, out, shown = run_tool_on_terminal(self.work, "ask_human", {"question": "Which colour?"}, "blue\n")
        self.assertEqual((rc, out), (0, "blue\n"))
        self.assertIn("The model asks: Which colour?", shown)

    def test_control_characters_removed(self):
        # An escape sequence that would clear the screen is not passed on.
        rc, out, shown = run_tool_on_terminal(self.work, "ask_human",
                                              {"question": "Ready?\u001b[2J\rAllow"}, "yes\n")
        self.assertEqual(rc, 0)
        self.assertIn("The model asks: Ready?[2JAllow", shown)
        self.assertNotIn("\u001b", shown)

    def test_empty_answer(self):
        rc, out, _ = run_tool_on_terminal(self.work, "ask_human", {"question": "Which colour?"}, "   \n")
        self.assertEqual((rc, out), (0, "the person gave no answer\n"))

    def test_no_terminal(self):
        proc = subprocess.run([str(TOOLS / "ask_human")], input='{"question": "Which colour?"}', cwd=self.work,
                              capture_output=True, text=True, timeout=30, start_new_session=True)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "error: no person is available to answer. There is no terminal.\n")

    def test_through_the_loop(self):
        r = self.run_loop("ask_human", env={"POLICY_FILE": str(POLICY)}, tty=["blue"])
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(tool_results(r, 1)[0]["content"], "exit 0\nblue")


def events_of(r, kind):
    """The events of one kind in a run's record, in order."""
    return [e for e in r.record if e["event"] == kind]


def kinds(r):
    """The kind of every event in a run's record, in order."""
    return [e["event"] for e in r.record]


# The policy for the "mixed" scenario: write_file runs, run_command asks a
# person, and read_file is refused by rule 3.
MIXED_POLICY = ({"tool": "write_file", "action": "run"},
                {"tool": "run_command", "action": "ask"},
                {"tool": "read_file", "action": "refuse"})


class TestRecord(PolicyTest):
    """18. The record: one line for every event, in the order things happened."""

    def setUp(self):
        super().setUp()
        env = self.policy(*MIXED_POLICY)
        self.r = self.run_loop("mixed", "Do the work", env=env, tty=["y", "n"])

    def test_the_run(self):
        self.assertEqual(self.r.rc, 0, self.r.err)
        self.assertEqual(self.r.out, "Done.\n")

    def test_events_in_order(self):
        self.assertEqual(kinds(self.r), [
            "run_started",
            "model_request", "model_reply",
            "tool_started", "tool_result",                                         # c1 runs
            "call_refused", "tool_result",                                         # c2: no such tool
            "approval_asked", "approval_answered", "tool_started", "tool_result",  # c3: yes
            "model_request", "model_reply",
            "approval_asked", "approval_answered", "tool_result",                  # c4: no
            "call_refused", "tool_result",                                         # c5: refused by rule 3
            "model_request", "model_reply", "message_added",                       # an empty reply
            "model_request", "model_reply",
            "run_ended"])

    def test_every_event_is_numbered_and_timed(self):
        self.assertEqual([e["seq"] for e in self.r.record], list(range(1, len(self.r.record) + 1)))
        for e in self.r.record:
            self.assertRegex(e["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")

    def test_first_event(self):
        first = self.r.record[0]
        self.assertEqual(first["format"], 2)
        self.assertEqual(first["tenant"], "test")
        self.assertEqual(first["request"], "Do the work")
        self.assertEqual(first["model"], "fake")
        self.assertEqual(first["reasoning_effort"], "none")
        self.assertEqual(first["max_steps"], 50)
        self.assertEqual(first["policy"], {"rules": list(MIXED_POLICY)})
        # The offered tools: read_file is only ever refused, so it is left out.
        self.assertEqual(sorted(t["function"]["name"] for t in first["tools"]), ["run_command", "write_file"])
        # The run id is the name of the run's directory.
        path = list(self.r.records)[0]
        self.assertEqual(first["run"], Path(path).parent.name)
        self.assertRegex(first["run"], r"^\d{8}T\d{6}Z-\d+$")
        self.assertIn(f"/tenants/test/runs/{first['run']}/record.jsonl", path)

    def test_record_path_is_shown(self):
        self.assertIn(f"loop.py: record: {list(self.r.records)[0]}\n", self.r.err)

    def test_refusals(self):
        shape, policy = events_of(self.r, "call_refused")
        self.assertEqual((shape["call_id"], shape["tool"], shape["by"], shape["rule"]),
                         ("call_00002", "no_such_tool", "shape", None))
        self.assertIn("there is no tool named 'no_such_tool'", shape["reason"])
        self.assertEqual((policy["call_id"], policy["tool"], policy["by"], policy["rule"]),
                         ("call_00005", "read_file", "policy", 3))
        self.assertEqual(policy["reason"], "error: refused by policy, rule 3. The call did not run.")

    def test_approvals(self):
        asked = events_of(self.r, "approval_asked")
        self.assertEqual([(e["call_id"], e["tool"], e["arguments"], e["rule"]) for e in asked],
                         [("call_00003", "run_command", {"command": "cat a.txt"}, 2),
                          ("call_00004", "run_command", {"command": "rm a.txt"}, 2)])
        self.assertEqual([(e["call_id"], e["answer"]) for e in events_of(self.r, "approval_answered")],
                         [("call_00003", "yes"), ("call_00004", "no")])

    def test_only_allowed_calls_start(self):
        started = events_of(self.r, "tool_started")
        self.assertEqual([(e["call_id"], e["tool"], e["rule"]) for e in started],
                         [("call_00001", "write_file", 1), ("call_00003", "run_command", 2)])
        # The refused "rm a.txt" did not run.
        self.assertTrue((self.r.work / "a.txt").exists())

    def test_results(self):
        results = events_of(self.r, "tool_result")
        self.assertEqual([(e["call_id"], e["exit_code"]) for e in results],
                         [("call_00001", 0), ("call_00002", None), ("call_00003", 0), ("call_00004", None), ("call_00005", None)])
        self.assertEqual(results[2]["message"], {"role": "tool", "tool_call_id": "call_00003", "content": "exit 0\none"})

    def test_replies(self):
        replies = events_of(self.r, "model_reply")
        self.assertEqual([e["step"] for e in replies], [1, 2, 3, 4])
        # The whole response is kept, token counts included.
        self.assertEqual(replies[0]["response"]["usage"], fake_llm.USAGE)
        self.assertEqual(replies[0]["response"]["choices"][0]["finish_reason"], "tool_calls")
        # The reply as kept is the message the loop added to the conversation.
        self.assertEqual(replies[0]["message"], self.r.requests[1]["body"]["messages"][1])
        # An empty reply and the final answer are not added to it.
        self.assertIsNone(replies[2]["message"])
        self.assertIsNone(replies[3]["message"])
        self.assertEqual(replies[3]["response"]["choices"][0]["message"]["content"], "Done.")
        for e in replies:
            self.assertGreaterEqual(e["seconds"], 0)

    def test_ending(self):
        self.assertEqual(self.r.record[-1]["reason"], "final answer")
        self.assertEqual(self.r.record[-1]["exit_code"], 0)
        self.assertIsNone(self.r.record[-1]["detail"])

    def test_requests_can_be_rebuilt_from_the_record(self):
        sent = [q["body"] for q in self.r.requests]
        self.assertEqual(len(sent), 4)
        self.assertEqual(rebuild_requests(self.r.record), sent)


class TestRebuild(LoopTest):
    """19. Every request the loop sent can be worked out from the record
    alone, whatever the run was like."""

    def check(self, scenario, **kw):
        r = self.run_loop(scenario, **kw)
        self.assertTrue(r.requests)
        self.assertEqual(rebuild_requests(r.record), [q["body"] for q in r.requests], scenario)
        return r

    def test_other_runs(self):
        for scenario in ("normal", "three_calls", "bad_json", "bad_arguments", "failing", "empty_apart",
                         "empty_twice", "text_with_call", "calls_not_a_list", "answer_in_parts",
                         "unreadable_part", "rejected"):
            self.check(scenario)

    def test_repaired_calls(self):
        # The model sent calls the loop had to repair. The response is kept as
        # it arrived; the message is kept as repaired. The rebuild uses the
        # repaired one, which is what the next request carried.
        r = self.check("malformed")
        reply = events_of(r, "model_reply")[0]
        self.assertNotEqual(reply["response"]["choices"][0]["message"]["tool_calls"], reply["message"]["tool_calls"])

    def test_thinking_left_to_the_service(self):
        r = self.check("normal", env={"LLM_REASONING_EFFORT": ""})
        self.assertIsNone(r.record[0]["reasoning_effort"])

    def test_no_tool_offered(self):
        policy = write_policy(self.work, [{"tool": "read_file", "action": "refuse"}])
        r = self.check("answer", env={"POLICY_FILE": policy})
        self.assertEqual(r.record[0]["tools"], [])

    def test_step_limit(self):
        self.check("normal", env={"MAX_STEPS": "2"})


class TestRecordOnDisk(LoopTest):
    """20. Each line is on disk before the loop does the next thing."""

    def test_decision_is_recorded_before_the_tool_starts(self):
        # The tool prints the last line of the record while it runs. That
        # line is its own tool_started.
        r = self.run_loop("read_record")
        self.assertEqual(r.rc, 0, r.err)
        seen = json.loads(events_of(r, "tool_result")[0]["message"]["content"].split("\n", 1)[1])
        self.assertEqual((seen["event"], seen["call_id"]), ("tool_started", "call_00001"))

    def test_pending_approval_is_the_last_line(self):
        # When the question appears on the terminal, read the record's last
        # line, then answer yes.
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        seen = []

        def look_then_say_yes():
            text = list(find_records(state).values())[0]
            seen.append(json.loads(text.splitlines()[-1]))
            return "y"

        policy = write_policy(self.work, [{"tool": "run_command", "action": "ask"}])
        r = self.run_loop("read_record", env={"POLICY_FILE": policy, "STATE_DIR": state}, tty=[look_then_say_yes])
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual((seen[0]["event"], seen[0]["call_id"], seen[0]["tool"]), ("approval_asked", "call_00001", "run_command"))

    def test_no_terminal(self):
        policy = write_policy(self.work, [{"tool": "run_command", "action": "ask"}])
        r = self.run_loop("read_record", env={"POLICY_FILE": policy})
        self.assertEqual(kinds(r)[3:6], ["approval_asked", "approval_answered", "tool_result"])
        self.assertEqual(events_of(r, "approval_answered")[0]["answer"], "no one to ask")

    def test_record_is_outside_the_working_directory_and_private(self):
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        r = self.run_loop("normal", env={"STATE_DIR": state})
        path = Path(list(r.records)[0])
        self.assertNotIn(str(r.work), str(path))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for directory in (path.parent, path.parent.parent, path.parent.parent.parent):
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700, directory)

    def test_api_key_is_not_written(self):
        r = self.run_loop("normal", env={"LLM_API_KEY": "sk-secret-key"})
        self.assertEqual(r.requests[0]["authorization"], "Bearer sk-secret-key")
        self.assertNotIn("sk-secret-key", list(r.records.values())[0])

    def test_api_key_repeated_by_the_service_is_not_written(self):
        r = self.run_loop("repeats_the_key", env={"LLM_API_KEY": "sk-secret-key"})
        self.assertEqual(r.rc, 1)
        self.assertNotIn("sk-secret-key", list(r.records.values())[0])
        self.assertNotIn("sk-secret-key", r.err)
        self.assertIn("Incorrect API key provided: [the API key]", r.record[-1]["detail"])

    def test_api_key_with_a_new_line_is_refused(self):
        r = self.run_loop("answer", env={"LLM_API_KEY": "sk-secret\nkey"})
        self.assertEqual(r.rc, 2, r.err)
        self.assertIn("LLM_API_KEY contains a control character", r.err)
        self.assertNotIn("sk-secret", r.err)
        self.assertEqual(r.requests, [])
        self.assertEqual(r.records, {})

    def test_text_cannot_forge_a_line(self):
        # A request with a new line in it, followed by something shaped like
        # an event, is still one field of one line.
        forged = 'Hello\n{"seq": 99, "time": "x", "event": "run_ended"}'
        r = self.run_loop("answer", forged)
        self.assertEqual(kinds(r), ["run_started", "model_request", "model_reply", "run_ended"])
        self.assertEqual(r.record[0]["request"], forged)


class TestEndings(LoopTest):
    """21. Every ending the loop controls writes run_ended as the last line."""

    def ending(self, r):
        self.assertEqual(kinds(r).count("run_ended"), 1)
        last = r.record[-1]
        self.assertEqual(last["event"], "run_ended")
        return last["reason"], last["exit_code"], last["detail"]

    def test_final_answer(self):
        r = self.run_loop("answer")
        self.assertEqual(self.ending(r), ("final answer", 0, None))

    def test_request_refused_by_the_service(self):
        r = self.run_loop("rejected")
        reason, code, detail = self.ending(r)
        self.assertEqual((r.rc, reason, code), (1, "request failed", 1))
        self.assertIn("request failed: HTTP", detail)
        self.assertIn(detail, r.err)
        # The request was marked, and no reply came.
        self.assertEqual(kinds(r), ["run_started", "model_request", "run_ended"])

    def test_response_with_no_message(self):
        r = self.run_loop("no_message")
        self.assertEqual(self.ending(r)[:2], ("request failed", 1))

    def test_unreachable_server(self):
        r = self.run_loop()
        self.assertEqual(self.ending(r)[:2], ("request failed", 1))

    def test_two_empty_replies(self):
        r = self.run_loop("empty_twice")
        self.assertEqual(self.ending(r), ("two empty replies", 1, "the model sent two empty replies in a row"))

    def test_step_limit(self):
        r = self.run_loop("normal", env={"MAX_STEPS": "2"})
        self.assertEqual(self.ending(r), ("step limit", 4, "stopped: the step limit of 2 calls to the model was reached"))

    def test_loop_fault(self):
        r = self.run_loop("too_deep")
        self.assertEqual(r.rc, 1)
        self.assertIn("Traceback", r.err)
        reason, code, detail = self.ending(r)
        self.assertEqual((reason, code), ("loop fault", 1))
        self.assertIn("RecursionError", detail)

    def test_one_ending_when_the_answer_cannot_be_printed(self):
        # Standard output goes to /dev/full, where every write fails. The
        # ending was recorded before the answer was printed, and it stays the
        # record's one ending.
        with open("/dev/full", "w") as full:
            r = self.run_loop("answer", out_to=full)
        self.assertNotEqual(r.rc, 0)
        self.assertEqual(self.ending(r)[:2], ("final answer", 0))

    def test_ctrl_c_while_waiting_for_approval(self):
        # When the question appears, send the loop Ctrl-C and type nothing
        # until it has had time to act on it.
        procs = []

        def interrupt_and_wait():
            procs[0].send_signal(signal.SIGINT)
            time.sleep(0.5)
            return ""

        policy = write_policy(self.work, [{"tool": "run_command", "action": "ask"}])
        r = self.run_loop("read_record", env={"POLICY_FILE": policy}, tty=[interrupt_and_wait],
                          started=procs.append)
        self.assertEqual(r.rc, 130, r.err)
        self.assertEqual(kinds(r)[-2:], ["approval_asked", "run_ended"])
        self.assertEqual(self.ending(r), ("interrupted", 130, None))

    def stop_while_a_tool_runs(self, signal_number):
        """Start the loop on a command that sleeps. When the record shows the
        tool has started, send the loop a signal. Returns the run."""
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)

        def send_when_started(proc):
            for _ in range(300):
                records = find_records(state)
                if records and '"tool_started"' in list(records.values())[0]:
                    break
                time.sleep(0.05)
            proc.send_signal(signal_number)

        # The watcher runs beside the loop, in a thread of its own.
        watchers = []

        def watch(proc):
            watchers.append(threading.Thread(target=send_when_started, args=(proc,)))
            watchers[0].start()

        r = self.run_loop("slow_command", env={"STATE_DIR": state}, started=watch)
        watchers[0].join()
        return r

    def test_ctrl_c(self):
        r = self.stop_while_a_tool_runs(signal.SIGINT)  # what Ctrl-C sends
        self.assertEqual(r.rc, 130, r.err)
        self.assertEqual(kinds(r)[-2:], ["tool_started", "run_ended"])
        self.assertEqual(self.ending(r), ("interrupted", 130, None))

    def test_asked_to_end(self):
        r = self.stop_while_a_tool_runs(signal.SIGTERM)  # what "docker stop" sends
        self.assertEqual(r.rc, 143, r.err)
        self.assertEqual(kinds(r)[-2:], ["tool_started", "run_ended"])
        self.assertEqual(self.ending(r), ("terminated", 143, None))

    def test_terminal_went_away(self):
        r = self.stop_while_a_tool_runs(signal.SIGHUP)  # what a closed terminal sends
        self.assertEqual(r.rc, 129, r.err)
        self.assertEqual(kinds(r)[-2:], ["tool_started", "run_ended"])
        self.assertEqual(self.ending(r), ("hangup", 129, None))

    def test_killed(self):
        # SIGKILL cannot be caught. The record is left with no ending, and
        # every line in it is whole.
        r = self.stop_while_a_tool_runs(signal.SIGKILL)
        self.assertEqual(r.rc, -9)
        self.assertEqual(kinds(r)[-1], "tool_started")
        self.assertTrue(list(r.records.values())[0].endswith("\n"))


class TestStateDirectory(LoopTest):
    """22. The state directory must exist. The loop never creates it, so a
    forgotten volume stops the loop at startup."""

    def test_missing(self):
        missing = os.path.join(self.work, "no-such-directory")
        r = self.run_loop("answer", env={"STATE_DIR": missing})
        self.assertEqual(r.rc, 5, r.err)
        self.assertIn(f"the state directory {missing} does not exist", r.err)
        self.assertIn("mount a volume there", r.err)
        self.assertFalse(os.path.exists(missing))
        self.assertEqual(r.requests, [])
        self.assertEqual(r.out, "")

    def test_a_file_in_its_place(self):
        path = os.path.join(self.work, "state")
        Path(path).write_text("")
        r = self.run_loop("answer", env={"STATE_DIR": path})
        self.assertEqual(r.rc, 5, r.err)
        self.assertEqual(r.requests, [])

    def test_record_cannot_be_created(self):
        # A file where the tenants directory should be.
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        Path(state, "tenants").write_text("")
        r = self.run_loop("answer", env={"STATE_DIR": state})
        self.assertEqual(r.rc, 5, r.err)
        self.assertIn("the record could not be created", r.err)
        self.assertEqual(r.requests, [])

    def test_failed_startup_leaves_no_run(self):
        # Every other startup check comes before the record is opened.
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        bad_policy = os.path.join(self.work, "policy.json")
        Path(bad_policy).write_text("not json")
        for env, rc in (({"POLICY_FILE": bad_policy}, 3), ({"TOOLS_DIR": "/no/such/tools"}, 3),
                        ({"MAX_STEPS": "0"}, 2), ({"TENANT": ""}, 2)):
            r = self.run_loop("answer", env={"STATE_DIR": state, **env})
            self.assertEqual(r.rc, rc, r.err)
            self.assertEqual(os.listdir(state), [], env)


class TestRecordCannotBeWritten(LoopTest):
    """23. A record that cannot be written stops the loop, with exit code 5.
    The action the line was about does not happen."""

    def record_size_after(self, scenario, lines, env=None):
        """How many bytes the first lines of a scenario's record take. A
        negative number counts from the end: -1 is all but the last line. The
        measuring run gets a working directory of its own, so it leaves
        nothing in this test's."""
        elsewhere = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, elsewhere, ignore_errors=True)
        text = list(run_loop(elsewhere, scenario, env=env).records.values())[0]
        return len("".join(text.splitlines(keepends=True)[:lines]).encode())

    def test_ending_cannot_be_written(self):
        # The run ends at the step limit, which is exit code 4. Here the
        # record has room for every line but the last, run_ended. A run that
        # cannot record its ending exits with 5, whatever the ending was.
        env = {"MAX_STEPS": "2"}
        limit = self.record_size_after("normal", -1, env) + 5
        r = self.run_loop("normal", env=env, file_limit=limit)
        self.assertEqual(r.rc, 5, r.err)
        self.assertIn("loop.py: the record could not be written (", r.err)
        self.assertNotIn("run_ended", kinds(r))

    def test_first_line(self):
        r = self.run_loop("normal", file_limit=10)
        self.assertEqual(r.rc, 5, r.err)
        self.assertIn("loop.py: the record could not be written (", r.err)
        self.assertEqual(r.requests, [])
        self.assertEqual(r.record, [])

    def test_tool_does_not_start(self):
        # Room for the first three lines and a few bytes of the fourth, which
        # is tool_started for the call that writes fib.py.
        limit = self.record_size_after("normal", 3) + 20
        r = self.run_loop("normal", file_limit=limit)
        self.assertEqual(r.rc, 5, r.err)
        self.assertIn("loop.py: the record could not be written (", r.err)
        self.assertEqual(r.out, "")
        self.assertFalse((r.work / "fib.py").exists())
        self.assertEqual(len(r.requests), 1)
        # The record holds the three whole lines and part of a fourth.
        # Nothing was added after the failed write, run_ended included.
        text = list(r.records.values())[0]
        self.assertEqual(kinds(r), ["run_started", "model_request", "model_reply"])
        self.assertFalse(text.endswith("\n"))
        self.assertEqual(len(text.splitlines()), 4)


class TestTenant(LoopTest):
    """24. Every run names its tenant. There is no default."""

    def test_missing(self):
        for env in ({"TENANT": ""},):
            r = self.run_loop("answer", env=env)
            self.assertEqual(r.rc, 2, r.err)
            self.assertIn("TENANT is not set", r.err)
            self.assertEqual(r.requests, [])
            self.assertEqual(r.records, {})

    def test_bad_names(self):
        for name in ("../other", "a/b", ".", "..", "-x", "_x", "a b", "a.b", "caf\u00e9", "x" * 65, "a\nb"):
            r = self.run_loop("answer", env={"TENANT": name})
            self.assertEqual(r.rc, 2, name)
            self.assertIn("TENANT must start with a letter or a digit", r.err)
            self.assertEqual(r.records, {}, name)

    def test_good_names(self):
        for name in ("a", "7", "Team-2", "ray_a", "x" * 64):
            r = self.run_loop("answer", env={"TENANT": name})
            self.assertEqual(r.rc, 0, r.err)
            self.assertIn(f"/tenants/{name}/runs/", list(r.records)[0])
            self.assertEqual(r.record[0]["tenant"], name)

    def test_new_tenant_is_announced_once(self):
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        first = self.run_loop("answer", env={"STATE_DIR": state, "TENANT": "acme"})
        self.assertIn(f'loop.py: new tenant "acme": created {state}/tenants/acme\n', first.err)
        second = self.run_loop("answer", env={"STATE_DIR": state, "TENANT": "acme"})
        self.assertNotIn("new tenant", second.err)
        other = self.run_loop("answer", env={"STATE_DIR": state, "TENANT": "other"})
        self.assertIn('new tenant "other"', other.err)
        self.assertEqual(sorted(os.listdir(os.path.join(state, "tenants"))), ["acme", "other"])
        self.assertEqual(len(os.listdir(os.path.join(state, "tenants", "acme", "runs"))), 2)

    def test_runs_started_together_get_different_ids(self):
        # Eight runs at once for one tenant. Each gets a directory of its own.
        # Runs that share a second are numbered from 0 with no gap.
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        results = []
        threads = [threading.Thread(target=lambda: results.append(
            run_loop(self.work, "answer", env={"STATE_DIR": state}))) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([r.rc for r in results], [0] * 8)
        ids = sorted(os.listdir(os.path.join(state, "tenants", "test", "runs")))
        self.assertEqual(len(ids), 8)
        by_second = {}
        for run_id in ids:
            stamp, counter = run_id.rsplit("-", 1)
            by_second.setdefault(stamp, []).append(int(counter))
        for stamp, counters in by_second.items():
            self.assertEqual(sorted(counters), list(range(len(counters))), stamp)
        for text in find_records(state).values():
            self.assertEqual([e["event"] for e in read_record(text)][-1], "run_ended")


# A stand-in for the docker command, for testing reset.sh with no Docker. It
# keeps its "volumes" as empty files in the directory named by FAKE_VOLUMES.
# A volume named in FAKE_BUSY cannot be removed, like one a container is
# still using.
FAKE_DOCKER = """#!/usr/bin/env bash
if [[ $1 == volume && $2 == inspect ]]; then
    [[ -e $FAKE_VOLUMES/$3 ]]
elif [[ $1 == volume && $2 == rm ]]; then
    if [[ $3 == "${FAKE_BUSY:-}" ]]; then
        echo "Error response from daemon: volume is in use" >&2
        exit 1
    fi
    rm "$FAKE_VOLUMES/$3" && echo "$3"
else
    exit 64
fi
"""


class TestTwoLevels(PolicyTest):
    """26. Policy has two levels. A tenant's rules are checked before the
    project's, and the step limit is part of the policy."""

    RUN_ALL = [{"tool": "write_file", "action": "run"}, {"tool": "run_command", "action": "run"}]

    def test_no_tenant_file_means_the_project_policy(self):
        r = self.run_loop("normal", env=self.policy(*self.RUN_ALL))
        self.assertEqual(r.rc, 0, r.err)
        self.assertNotIn("tenant policy", r.err)
        first = r.record[0]
        self.assertIsNone(first["tenant_policy_file"])
        self.assertEqual(first["tenant_rules"], 0)
        self.assertEqual(first["policy"], {"rules": self.RUN_ALL})

    def test_tenant_rule_is_checked_first(self):
        env = self.policy(*self.RUN_ALL)
        self.tenant_policy("test", {"rules": [{"tool": "run_command", "action": "refuse"}]})
        r = self.run_loop("normal", env=env)
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn('x run_command {"command": "python3 fib.py"}  (refused by policy: rule 1)', r.err)

    def test_other_calls_fall_through_to_the_project(self):
        # The tenant has one rule. The project's two follow it, as rules 2
        # and 3, and a call the tenant's rule does not match reaches them.
        env = self.policy(*self.RUN_ALL)
        self.tenant_policy("test", {"rules": [{"tool": "run_command", "action": "refuse"}]})
        r = self.run_loop("normal", env=env)
        started = [e for e in r.record if e["event"] == "tool_started"]
        self.assertEqual([(e["tool"], e["rule"]) for e in started], [("write_file", 2)])
        self.assertTrue((Path(r.work) / "fib.py").exists())

    def test_tenant_file_holds_only_what_differs(self):
        env = self.policy(*self.RUN_ALL)
        self.tenant_policy("test", {"rules": [{"tool": "run_command", "action": "refuse"}]})
        r = self.run_loop("normal", env=env)
        self.assertEqual(r.record[0]["policy"],
                         {"rules": [{"tool": "run_command", "action": "refuse"}] + self.RUN_ALL})
        self.assertEqual(r.record[0]["tenant_rules"], 1)

    def test_tenant_can_loosen_the_project(self):
        # The project asks about run_command, and with no terminal that
        # refuses. The tenant's rule runs it.
        env = self.policy({"tool": "write_file", "action": "run"}, {"tool": "run_command", "action": "ask"})
        self.tenant_policy("test", {"rules": [{"tool": "run_command", "action": "run"}]})
        r = self.run_loop("normal", env=env)
        self.assertIn('+ run_command {"command": "python3 fib.py"}', r.err)
        self.assertNotIn("? run_command", r.err)

    def test_another_tenant_does_not_get_it(self):
        env = self.policy(*self.RUN_ALL)
        self.tenant_policy("other", {"rules": [{"tool": "run_command", "action": "refuse"}]})
        r = self.run_loop("normal", env=env)
        self.assertNotIn("refused", r.err)
        self.assertNotIn("tenant policy", r.err)

    def test_tenant_refusal_takes_the_tool_off_the_list(self):
        # The tenant's rule has no path, so it decides every run_command
        # call. The project's rule behind it is never reached and does not
        # put the tool on the list the model is offered.
        env = self.policy(*self.RUN_ALL)
        self.tenant_policy("test", {"rules": [{"tool": "run_command", "action": "refuse"}]})
        r = self.run_loop("answer", env=env)
        self.assertEqual([t["function"]["name"] for t in r.requests[0]["body"]["tools"]], ["write_file"])

    def test_a_path_rule_does_not_settle_its_tool(self):
        # A rule with a path leaves other paths to the rules after it.
        r = self.run_loop("answer", env=self.policy({"tool": "write_file", "path": "src/*", "action": "refuse"},
                                                    {"tool": "write_file", "action": "run"}))
        self.assertEqual([t["function"]["name"] for t in r.requests[0]["body"]["tools"]], ["write_file"])

    def test_startup_line(self):
        env = self.policy(*self.RUN_ALL)
        path = self.tenant_policy("test", {"max_steps": 20, "rules": [{"tool": "run_command", "action": "refuse"}]})
        r = self.run_loop("answer", env=env)
        self.assertIn(f"loop.py: tenant policy: {path} (1 rule, max_steps 20)", r.err)
        self.assertEqual(r.record[0]["tenant_policy_file"], path)

    def test_startup_line_without_a_limit(self):
        env = self.policy(*self.RUN_ALL)
        path = self.tenant_policy("test", {"rules": [{"tool": "run_command", "action": "refuse"},
                                                     {"tool": "write_file", "action": "ask"}]})
        r = self.run_loop("answer", env=env)
        self.assertIn(f"loop.py: tenant policy: {path} (2 rules)", r.err)

    def limit_of(self, project=None, tenant=None, setting=None):
        """Run with these step limits and return the one the loop used."""
        policy = {"rules": self.RUN_ALL}
        if project is not None:
            policy["max_steps"] = project
        (Path(self.scratch) / "policy.json").write_text(json.dumps(policy))
        env = {"POLICY_FILE": str(Path(self.scratch) / "policy.json")}
        if tenant is not None:
            self.tenant_policy("test", {"max_steps": tenant})
        if setting is not None:
            env["MAX_STEPS"] = setting
        r = self.run_loop("answer", env=env)
        self.assertEqual(r.rc, 0, r.err)
        return r.record[0]["max_steps"]

    def test_limit_defaults_to_50(self):
        self.assertEqual(self.limit_of(), 50)

    def test_limit_from_the_project(self):
        self.assertEqual(self.limit_of(project=7), 7)

    def test_tenant_limit_wins_over_the_project(self):
        self.assertEqual(self.limit_of(project=7, tenant=9), 9)

    def test_max_steps_setting_overrides_both(self):
        self.assertEqual(self.limit_of(project=7, tenant=9, setting="3"), 3)
        self.assertEqual(self.limit_of(project=7, tenant=9, setting="30"), 30)

    def test_empty_max_steps_setting_is_not_set(self):
        self.assertEqual(self.limit_of(project=7, setting=""), 7)

    def test_policy_limit_stops_the_run(self):
        env = self.policy(*self.RUN_ALL)
        self.tenant_policy("test", {"max_steps": 2})
        r = self.run_loop("normal", env=env)
        self.assertEqual(r.rc, 4, r.err)
        self.assertIn("stopped: the step limit of 2 calls to the model was reached", r.err)
        self.assertEqual(len(r.requests), 2)

    def test_tenant_file_with_only_a_limit(self):
        env = self.policy(*self.RUN_ALL)
        self.tenant_policy("test", {"max_steps": 5})
        r = self.run_loop("normal", env=env)
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("(0 rules, max_steps 5)", r.err)

    def test_broken_tenant_file_stops_the_loop(self):
        # The loop does not fall back to the project's policy alone.
        broken = ("{not json", "", "[]", '{"rules": {}}', '{"rules": null}', '{"rule": []}',
                  '{"rules": [{"tool": "no_such_tool", "action": "run"}]}',
                  '{"max_steps": 0}', '{"max_steps": "5"}', '{"max_steps": true}', '{"max_steps": 2.5}')
        for text in broken:
            env = self.policy(*self.RUN_ALL)
            path = self.tenant_policy("test", text)
            r = self.run_loop("answer", env=env)
            self.assertEqual(r.rc, 3, text)
            self.assertIn(f"policy {path}", r.err, text)
            self.assertEqual(r.records, {}, text)

    def test_something_else_where_the_tenant_file_should_be(self):
        # Only a path with nothing at it means the tenant has no policy.
        tenants = Path(self.scratch) / "tenants"
        for kind in ("directory", "link to nowhere", "tenant directory is a file"):
            shutil.rmtree(tenants, ignore_errors=True)
            env = self.policy(*self.RUN_ALL)
            if kind == "tenant directory is a file":
                tenants.mkdir()
                (tenants / "test").write_text("")
            else:
                (tenants / "test").mkdir(parents=True)
                if kind == "directory":
                    (tenants / "test" / "policy.json").mkdir()
                else:
                    (tenants / "test" / "policy.json").symlink_to("/nonexistent/policy.json")
            r = self.run_loop("answer", env=env)
            self.assertEqual(r.rc, 3, kind)
            self.assertIn("could not be read", r.err, kind)
            self.assertEqual(r.records, {}, kind)

    def test_project_limit_holds_when_the_tenant_sets_none(self):
        (Path(self.scratch) / "policy.json").write_text(json.dumps({"max_steps": 7, "rules": self.RUN_ALL}))
        self.tenant_policy("test", {"rules": [{"tool": "run_command", "action": "ask"}]})
        r = self.run_loop("answer", env={"POLICY_FILE": str(Path(self.scratch) / "policy.json")})
        self.assertEqual(r.record[0]["max_steps"], 7)

    def test_offered_tools_keep_their_order(self):
        # The tenant's rule names run_command first. The model is still
        # offered the tools in the order the loop loaded them.
        env = self.policy(*self.RUN_ALL)
        self.tenant_policy("test", {"rules": [{"tool": "run_command", "action": "ask"}]})
        with_tenant = self.run_loop("answer", env=env)
        without = self.run_loop("answer", env={**env, "TENANT": "other"})
        names = [t["function"]["name"] for t in with_tenant.requests[0]["body"]["tools"]]
        self.assertEqual(names, [t["function"]["name"] for t in without.requests[0]["body"]["tools"]])
        self.assertEqual(sorted(names), ["run_command", "write_file"])

    def test_fields_of_run_started(self):
        r = self.run_loop("answer", env=self.policy(*self.RUN_ALL))
        self.assertEqual(sorted(r.record[0]), sorted([
            "seq", "time", "event", "format", "tenant", "run", "request", "model", "base_url",
            "reasoning_effort", "max_steps", "tools", "policy_file", "tenant_policy_file",
            "tenant_rules", "policy", "context_window", "results_share", "reply_share", "allocation", "summary_tokens", "summary_instruction", "output_dir"]))

    def test_broken_project_file(self):
        for text in ('{"max_steps": 5}', '{"rules": [], "max_steps": 0}', '{"rules": [], "limit": 5}'):
            path = Path(self.scratch) / "policy.json"
            path.write_text(text)
            r = self.run_loop("answer", env={"POLICY_FILE": str(path)})
            self.assertEqual(r.rc, 3, text)
            self.assertIn(f"policy {path}", r.err, text)

    def test_shipped_project_policy_sets_50(self):
        r = self.run_loop("answer", env={"POLICY_FILE": str(POLICY)})
        self.assertEqual(r.record[0]["max_steps"], 50)
        self.assertEqual(json.loads(POLICY.read_text())["max_steps"], 50)

    def test_shipped_example_tenant(self):
        # The tenant named example asks before a write under reports. With no
        # terminal that write is refused. A write elsewhere runs under the
        # project's rule, which is rule 4 once the tenant's two are in front.
        r = self.run_loop("reports_write", env={"POLICY_FILE": str(POLICY), "TENANT": "example"})
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn(f"loop.py: tenant policy: {EXAMPLE_TENANT_POLICY} (2 rules, max_steps 20)", r.err)
        self.assertIn('x write_file {"path": "reports/q3.md", "content": "q3"}  (refused: no one to ask)', r.err)
        self.assertFalse((Path(r.work) / "reports" / "q3.md").exists())
        self.assertTrue((Path(r.work) / "notes.md").exists())
        asked = [e for e in r.record if e["event"] == "approval_asked"]
        started = [e for e in r.record if e["event"] == "tool_started"]
        self.assertEqual([e["rule"] for e in asked], [1])
        self.assertEqual([e["rule"] for e in started], [5])
        self.assertEqual(r.record[0]["max_steps"], 20)

    def test_shipped_example_tenant_with_a_yes(self):
        r = self.run_loop("reports_write", env={"POLICY_FILE": str(POLICY), "TENANT": "example"}, tty=["y"])
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual((Path(r.work) / "reports" / "q3.md").read_text(), "q3")

    def test_other_tenants_get_the_shipped_project_policy(self):
        r = self.run_loop("reports_write", env={"POLICY_FILE": str(POLICY), "TENANT": "demo"})
        self.assertNotIn("tenant policy", r.err)
        self.assertTrue((Path(r.work) / "reports" / "q3.md").exists())


class TestCallIds(LoopTest):
    """27. The loop numbers the calls of a run itself: call_00001, call_00002
    and so on. It does not use the ids the service sends."""

    def test_numbered_through_the_run(self):
        # Two replies with one call each. The count carries on from one
        # reply to the next.
        r = self.run_loop("normal")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual([e["call_id"] for e in events_of(r, "tool_started")], ["call_00001", "call_00002"])
        self.assertEqual(tool_results(r, 1)[0]["tool_call_id"], "call_00001")
        self.assertEqual(tool_results(r, 2)[0]["tool_call_id"], "call_00002")

    def test_the_services_id_is_not_used(self):
        # The scripted service sent the ids c1 to c5.
        r = self.run_loop("mixed", tty=["y", "n"])
        self.assertEqual(r.rc, 0, r.err)
        ids = [e["call_id"] for e in events_of(r, "tool_result")]
        self.assertEqual(ids, ["call_00001", "call_00002", "call_00003", "call_00004", "call_00005"])
        for request in r.requests:
            sent = json.dumps(request["body"])
            for service_id in ("c1", "c2", "c3", "c4", "c5"):
                self.assertNotIn(f'"{service_id}"', sent)

    def test_an_empty_reply_leaves_no_gap(self):
        # The first reply is empty. The first call of the run is still
        # call_00001, though the service named it call_00002.
        r = self.run_loop("empty_then_call")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual([e["call_id"] for e in events_of(r, "tool_started")], ["call_00001"])

    def test_the_services_id_stays_in_the_record(self):
        # The reply as it arrived keeps the service's ids. The reply as the
        # loop kept it has the loop's.
        r = self.run_loop("mixed", tty=["y", "n"])
        self.assertEqual(r.rc, 0, r.err)
        first = events_of(r, "model_reply")[0]
        arrived = first["response"]["choices"][0]["message"]["tool_calls"]
        self.assertEqual([c["id"] for c in arrived], ["c1", "c2", "c3"])
        self.assertEqual([c["id"] for c in first["message"]["tool_calls"]], ["call_00001", "call_00002", "call_00003"])

    def test_same_id_twice_from_the_service(self):
        # Two calls arrive with one id. Each still gets its own, so every
        # line of the record belongs to exactly one call.
        r = self.run_loop("same_id_twice")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual([e["call_id"] for e in events_of(r, "tool_started")], ["call_00001", "call_00002"])
        self.assertEqual([m["tool_call_id"] for m in tool_results(r, 1)], ["call_00001", "call_00002"])
        self.assertEqual((Path(r.work) / "b.txt").read_text(), "two")


def a_tool_user():
    """A user the tool-user tests can run tools as, or None. They need root,
    as the loop does in the container, and a user with no special rights:
    "tool" in the container image, "nobody" on most other systems."""
    if os.geteuid() != 0:
        return None
    for name in ("tool", "nobody"):
        try:
            return pwd.getpwnam(name)
        except KeyError:
            pass
    return None


@unittest.skipUnless(a_tool_user(), "needs root and a user named tool or nobody")
class TestToolUser(LoopTest):
    """28. With TOOL_USER set, the loop runs every tool as that user. The
    kernel then keeps the tools away from the record and the policy.

    These tests run as root, as the loop does in the container."""

    def setUp(self):
        super().setUp()
        self.user = a_tool_user()
        # The working directory belongs to the tool user, as /work does in
        # the image.
        os.chown(self.work, self.user.pw_uid, self.user.pw_gid)
        # A state directory and a policy file that any user can find, as in
        # the container. What protects them is who they belong to.
        self.open = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.open, ignore_errors=True)
        os.chmod(self.open, 0o755)
        (Path(self.open) / "state").mkdir(mode=0o755)
        rules = [{"tool": n, "action": "run"} for n in ("ask_human", "run_command", "write_file")]
        (Path(self.open) / "policy.json").write_text(json.dumps({"rules": rules}))
        self.env = {"TOOL_USER": self.user.pw_name, "STATE_DIR": str(Path(self.open) / "state"),
                    "POLICY_FILE": str(Path(self.open) / "policy.json")}

    def test_tools_run_as_the_tool_user(self):
        r = self.run_loop("who_am_i", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        uid, groups, home = tool_results(r, 1)[0]["content"].split("\n")[1:4]
        self.assertEqual(int(uid), self.user.pw_uid)
        # Its own group and no other: none of root's groups came along.
        self.assertEqual(groups.split(), [str(self.user.pw_gid)])
        self.assertEqual(home, os.path.realpath(self.work))

    def test_roots_other_groups_do_not_come_along(self):
        # Give this process two more groups, as root often has. The loop
        # inherits them. A tool must not.
        before = os.getgroups()
        self.addCleanup(os.setgroups, before)
        os.setgroups([0, 4])
        r = self.run_loop("who_am_i", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        groups = tool_results(r, 1)[0]["content"].split("\n")[2]
        self.assertEqual(groups.split(), [str(self.user.pw_gid)])

    def test_describing_itself_a_tool_runs_as_the_tool_user(self):
        # At startup the loop runs every tool with --schema. This tool notes
        # who ran it then, in the working directory.
        tools = Path(self.open) / "tools"
        tools.mkdir(mode=0o755)
        probe = tools / "probe"
        probe.write_text("""#!/bin/bash
if [[ ${1:-} == --schema ]]; then
    id -u > schema-ran-as
    echo '{"type": "function", "function": {"name": "probe", "description": "A probe.", "parameters": {"type": "object", "properties": {}}}}'
    exit 0
fi
echo ok
""")
        probe.chmod(0o755)
        (Path(self.open) / "policy.json").write_text(json.dumps({"rules": [{"tool": "probe", "action": "run"}]}))
        r = self.run_loop("answer", env={**self.env, "TOOLS_DIR": str(tools)})
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual((Path(self.work) / "schema-ran-as").read_text().strip(), str(self.user.pw_uid))

    def test_root_as_the_tool_user(self):
        os.chown(self.work, 0, 0)
        r = self.run_loop("normal", env={**self.env, "TOOL_USER": "root"})
        self.assertEqual(r.rc, 2)
        self.assertIn("which is root", r.err)
        self.assertEqual(r.records, {})

    def test_a_tool_cannot_read_or_delete_the_record(self):
        r = self.run_loop("attack_the_state", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        result = tool_results(r, 1)[0]["content"]
        self.assertIn("Permission denied", result)
        self.assertIn("ls=2 rm=1", result)
        # The record is whole: every line is there, the last one included.
        (text,) = r.records.values()
        events = [json.loads(line)["event"] for line in text.splitlines()]
        self.assertEqual((events[0], events[-1]), ("run_started", "run_ended"))

    def test_a_tool_cannot_change_the_policy(self):
        before = (Path(self.open) / "policy.json").read_text()
        r = self.run_loop("attack_the_policy", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("Permission denied", tool_results(r, 1)[0]["content"])
        self.assertEqual((Path(self.open) / "policy.json").read_text(), before)

    def test_a_tool_cannot_change_the_loop(self):
        before = LOOP.read_bytes()
        r = self.run_loop("attack_the_loop", env={**self.env, "LOOP_FILE": str(LOOP.resolve())})
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("Permission denied", tool_results(r, 1)[0]["content"])
        self.assertEqual(LOOP.read_bytes(), before)

    def test_tools_work_in_the_working_directory(self):
        r = self.run_loop("normal", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(tool_results(r, 2)[0]["content"], "exit 0\n0 1 1 2 3 5 8 13 21 34")
        self.assertEqual((Path(r.work) / "fib.py").stat().st_uid, self.user.pw_uid)

    def test_ask_human_reaches_the_terminal(self):
        # The terminal belongs to root. A tool run as another user can still
        # open it, as /dev/tty.
        r = self.run_loop("ask_human", env=self.env, tty=["blue"])
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(tool_results(r, 1)[0]["content"], "exit 0\nblue")

    def test_working_directory_of_another_user(self):
        os.chown(self.work, 0, 0)
        r = self.run_loop("normal", env=self.env)
        self.assertEqual(r.rc, 2)
        self.assertIn("does not belong to the user", r.err)
        self.assertIn("./reset.sh", r.err)
        self.assertEqual(r.records, {})
        self.assertEqual(r.requests, [])

    def test_no_such_user(self):
        r = self.run_loop("normal", env={**self.env, "TOOL_USER": "no-such-user"})
        self.assertEqual(r.rc, 2)
        self.assertIn("there is no such user", r.err)
        self.assertEqual(r.records, {})

    def test_loop_not_root(self):
        # The loop itself started as the tool user: it cannot start a tool
        # as anyone else, so it stops.
        env = {**os.environ, "TENANT": "test", "LLM_CONTEXT_WINDOW": "100000", "TOOL_USER": self.user.pw_name}
        proc = subprocess.run([sys.executable, str(LOOP), "Do it"], cwd=self.work, env=env,
                              capture_output=True, text=True, timeout=30,
                              user=self.user.pw_uid, group=self.user.pw_gid, extra_groups=[])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("the loop is not running as root", proc.stderr)

    def test_not_set_means_the_loops_own_user(self):
        env = {k: v for k, v in self.env.items() if k != "TOOL_USER"}
        r = self.run_loop("who_am_i", env=env)
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(tool_results(r, 1)[0]["content"].split("\n")[1], "0")


class TestReset(unittest.TestCase):
    """25. reset.sh deletes the two volumes, after asking."""

    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.scratch, ignore_errors=True)
        self.volumes = self.scratch / "volumes"
        self.volumes.mkdir()
        (self.scratch / "bin").mkdir()
        fake = self.scratch / "bin" / "docker"
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)

    def make(self, *names):
        for name in names:
            (self.volumes / name).write_text("")

    def reset(self, *args, typed="", busy="", path=None):
        env = {**os.environ, "FAKE_VOLUMES": str(self.volumes), "FAKE_BUSY": busy,
               "PATH": path or f"{self.scratch / 'bin'}:{os.environ['PATH']}"}
        return subprocess.run([str(RESET), *args], input=typed, capture_output=True, text=True, env=env)

    def left(self):
        return sorted(os.listdir(self.volumes))

    def test_yes_deletes_both(self):
        self.make("stage4", "loop-up-state", "ollama")
        r = self.reset(typed="y\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("  stage4   the model's working directory", r.stdout)
        self.assertIn("  loop-up-state   the loop's state", r.stdout)
        self.assertIn("deleted stage4\ndeleted loop-up-state\n", r.stdout)
        # Any other volume is left alone.
        self.assertEqual(self.left(), ["ollama"])

    def test_anything_else_deletes_nothing(self):
        for typed in ("n\n", "\n", "yes\n", ""):
            self.make("stage4", "loop-up-state")
            r = self.reset(typed=typed)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Nothing was deleted.", r.stdout)
            self.assertEqual(self.left(), ["loop-up-state", "stage4"], repr(typed))

    def test_dash_y_does_not_ask(self):
        self.make("stage4", "loop-up-state")
        r = self.reset("-y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Delete?", r.stdout + r.stderr)
        self.assertEqual(self.left(), [])

    def test_only_one_exists(self):
        self.make("loop-up-state")
        r = self.reset("-y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("stage4", r.stdout)
        self.assertEqual(self.left(), [])

    def test_nothing_to_reset(self):
        r = self.reset()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "Nothing to reset: neither volume exists.\n")

    def test_volume_in_use(self):
        self.make("stage4", "loop-up-state")
        r = self.reset("-y", busy="stage4")
        self.assertEqual(r.returncode, 1)
        self.assertIn("volume is in use", r.stderr)
        self.assertIn("not everything was deleted", r.stderr)
        # The other volume was still deleted.
        self.assertEqual(self.left(), ["stage4"])

    def test_unknown_argument(self):
        self.make("stage4")
        r = self.reset("--all")
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage: reset.sh [-y]", r.stderr)
        self.assertEqual(self.left(), ["stage4"])

    def test_no_docker(self):
        # A PATH that holds bash and nothing named docker.
        bash_only = self.scratch / "bash-only"
        bash_only.mkdir()
        (bash_only / "bash").symlink_to(shutil.which("bash"))
        (bash_only / "env").symlink_to(shutil.which("env"))
        r = self.reset(path=str(bash_only))
        self.assertEqual(r.returncode, 1)
        self.assertIn("docker was not found", r.stderr)


# ---------------------------------------------------------------- stage 4: the context view

class ViewTest(PolicyTest):
    """A PolicyTest with a state directory that stays, so a test can look at
    the saved output, and a way to write a policy with the two shares."""

    def setUp(self):
        super().setUp()
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state, ignore_errors=True)

    def env(self, window=100000, tools=("run_command",), **values):
        """The settings for a run: a window of this many tokens, a policy
        that lets these tools run, and these shares in it."""
        policy = {"rules": [{"tool": t, "action": "run"} for t in tools], **values}
        path = Path(self.scratch) / "policy.json"
        path.write_text(json.dumps(policy))
        return {"POLICY_FILE": str(path), "STATE_DIR": self.state, "LLM_CONTEXT_WINDOW": str(window)}

    def output(self, r):
        """The directory of a run's saved output."""
        return Path(r.record[0]["output_dir"])


def turn_requests(r):
    """The bodies of the requests for a turn, in order, and of the requests
    for a summary. A request for a summary is the only kind with max_tokens."""
    bodies = [q["body"] for q in r.requests]
    return [b for b in bodies if "max_tokens" not in b], [b for b in bodies if "max_tokens" in b]


def run_tool_with(work, name, args, env):
    """Run one tool directly, with these additions to its environment.
    Returns (exit code, output)."""
    proc = subprocess.run([str(TOOLS / name)], input=json.dumps(args), cwd=work,
                          capture_output=True, text=True, timeout=30, env={**os.environ, **env})
    return proc.returncode, proc.stdout


class TestWindow(LoopTest):
    """29. The loop must be told the size of the model's window."""

    def test_must_be_set(self):
        r = self.run_loop("answer", env={"LLM_CONTEXT_WINDOW": ""})
        self.assertEqual(r.rc, 2)
        self.assertIn("LLM_CONTEXT_WINDOW must be set", r.err)
        self.assertEqual(r.records, {})  # no run was started

    def test_must_be_a_whole_number_greater_than_0(self):
        for bad in ("abc", "0", "-5", "1.5", "12k", " 8000"):
            r = self.run_loop("answer", env={"LLM_CONTEXT_WINDOW": bad})
            self.assertEqual(r.rc, 2, bad)
            self.assertIn("LLM_CONTEXT_WINDOW", r.err, bad)

    def test_recorded_with_what_follows_from_it(self):
        r = self.run_loop("answer", env={"LLM_CONTEXT_WINDOW": "12288"})
        first = r.record[0]
        self.assertEqual(first["context_window"], 12288)
        # A quarter of it each for one turn's results and for the reply. The
        # results' allocation is in bytes, one for each token.
        self.assertEqual(first["allocation"], {"results_bytes": 3072, "reply": 3072})
        # A summary gets the reply's allocation less the instruction's
        # bytes, and no more than half of what the static part and the
        # history share.
        asking = {"role": "user", "content": INSTRUCTION.read_text().strip()}
        self.assertEqual(first["summary_tokens"], min(3072 - len(json.dumps(asking).encode()), 3072))

    def test_a_request_too_long_for_the_window_does_not_start(self):
        r = self.run_loop("answer", request="x" * 9000, env={"LLM_CONTEXT_WINDOW": "4000"})
        self.assertEqual(r.rc, 2)
        self.assertIn("Shorten the request", r.err)
        self.assertEqual(r.records, {})
        self.assertEqual(r.requests, [])

    def test_a_tool_is_told_the_results_allocation_and_where_saved_output_is(self):
        r = self.run_loop("tool_environment", env={"LLM_CONTEXT_WINDOW": "12288"})
        (result,) = tool_results(r, 1)
        self.assertEqual(result["content"], f"exit 0\n3072\n{r.record[0]['output_dir']}")


class TestShares(PolicyTest):
    """30. The two shares of the window are policy: the tenant's, else the
    project's, else the default."""

    NAMES = ("results_share", "reply_share")

    def write(self, **values):
        path = Path(self.scratch) / "policy.json"
        path.write_text(json.dumps({"rules": [{"tool": "run_command", "action": "run"}], **values}))
        return {"POLICY_FILE": str(path)}

    def values(self, r):
        return [r.record[0][name] for name in self.NAMES]

    def test_defaults(self):
        r = self.run_loop("answer", env=self.write())
        self.assertEqual(self.values(r), [0.25, 0.25])

    def test_shipped_policy_states_the_defaults(self):
        shipped = json.loads(POLICY.read_text())
        self.assertEqual([shipped[name] for name in self.NAMES], [0.25, 0.25])

    def test_the_project_sets_them(self):
        r = self.run_loop("answer", env=self.write(results_share=0.1, reply_share=0.3))
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(self.values(r), [0.1, 0.3])
        self.assertEqual(r.record[0]["allocation"], {"results_bytes": 10000, "reply": 30000})

    def test_a_summary_may_fill_half_of_what_static_and_history_share(self):
        # 100,000 tokens: 60,000 for the reply, 30,000 for results, and
        # 10,000 left. Half of that is under the reply's allocation.
        r = self.run_loop("answer", env=self.write(results_share=0.3, reply_share=0.6))
        self.assertEqual(r.record[0]["summary_tokens"], 5000)

    def test_a_tenant_overrides_one_and_keeps_the_rest(self):
        env = self.write(results_share=0.2, reply_share=0.3)
        self.tenant_policy("test", {"results_share": 0.1})
        r = self.run_loop("answer", env=env)
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(self.values(r), [0.1, 0.3])
        self.assertIn("results_share 0.1", r.err)

    def test_a_broken_value_stops_the_loop(self):
        for name, bad in (("results_share", 0), ("results_share", 1), ("results_share", "half"),
                          ("results_share", True), ("reply_share", 1.5), ("reply_share", -0.1),
                          ("reply_share", "0.25")):
            r = self.run_loop("answer", env=self.write(**{name: bad}))
            self.assertEqual(r.rc, 3, (name, bad))
            self.assertIn(name, r.err, (name, bad))
            self.assertEqual(r.records, {}, (name, bad))

    def test_a_name_that_is_not_a_part_of_a_policy_stops_the_loop(self):
        r = self.run_loop("answer", env=self.write(history_share=0.5))
        self.assertEqual(r.rc, 3)
        self.assertIn("history_share", r.err)

    def test_shares_that_leave_nothing_for_the_rest_stop_the_loop(self):
        for values in ({"results_share": 0.5, "reply_share": 0.5}, {"results_share": 0.8}):
            r = self.run_loop("answer", env=self.write(**values))
            self.assertEqual(r.rc, 3, values)
            self.assertIn("must add up to less than 1", r.err, values)
            self.assertEqual(r.records, {}, values)

    def test_an_instruction_too_long_for_the_window_stops_the_loop(self):
        (Path(self.scratch) / "summary-instruction.txt").write_text("x" * 2000)
        r = self.run_loop("answer", env={**self.write(), "LLM_CONTEXT_WINDOW": "4000"})
        self.assertEqual(r.rc, 3)
        self.assertIn("too long for this window", r.err)
        self.assertEqual(r.records, {})


class TestInstruction(PolicyTest):
    """31. The instruction for a summary is a file beside the policy."""

    def test_recorded(self):
        r = self.run_loop("answer")
        self.assertEqual(r.record[0]["summary_instruction"], INSTRUCTION.read_text())

    def test_missing_stops_the_loop(self):
        r = self.run_loop("answer", env=self.policy({"tool": "run_command", "action": "run"}), instruction=False)
        self.assertEqual(r.rc, 3)
        self.assertIn("summary-instruction.txt", r.err)
        self.assertEqual(r.records, {})

    def test_empty_stops_the_loop(self):
        env = self.policy({"tool": "run_command", "action": "run"})
        (Path(self.scratch) / "summary-instruction.txt").write_text("  \n")
        r = self.run_loop("answer", env=env)
        self.assertEqual(r.rc, 3)
        self.assertIn("is empty", r.err)


class TestSavedOutput(ViewTest):
    """32. Every call's arguments and output are saved as files."""

    def test_every_call_has_two_files(self):
        r = self.run_loop("mixed", env=self.env(tools=("write_file", "run_command", "read_file")))
        self.assertEqual(r.rc, 0, r.err)
        ids = [e["call_id"] for e in events_of(r, "tool_result")]
        self.assertEqual(ids, [f"call_0000{n}" for n in range(1, 6)])
        names = sorted(os.listdir(self.output(r)))
        self.assertEqual(names, sorted(f"{i}.{kind}" for i in ids for kind in ("args", "out")))

    def test_arguments_are_saved_as_the_model_sent_them(self):
        r = self.run_loop("mixed", env=self.env(tools=("write_file", "run_command", "read_file")))
        sent = r.record[2]["response"]["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual((self.output(r) / "call_00001.args").read_text(), sent)

    def test_arguments_the_loop_could_not_read_are_saved_too(self):
        r = self.run_loop("bad_json", env=self.env(tools=("write_file",)))
        self.assertEqual((self.output(r) / "call_00001.args").read_text(), '{"path": "a.txt", "content": ')

    def test_output_is_saved_byte_for_byte(self):
        r = self.run_loop("mixed", env=self.env(tools=("write_file", "run_command", "read_file")))
        # call_00003 is "cat a.txt". The file holds what it printed, new line
        # included, and no "exit 0" line.
        self.assertEqual((self.output(r) / "call_00003.out").read_bytes(), b"one\n")

    def test_a_call_that_did_not_run_has_its_error_saved(self):
        r = self.run_loop("mixed", env=self.env(tools=("write_file", "run_command", "read_file")))
        saved = (self.output(r) / "call_00002.out").read_text()
        self.assertTrue(saved.startswith("error: there is no tool named 'no_such_tool'"), saved)
        result = events_of(r, "tool_result")[1]
        self.assertEqual(result["message"]["content"], saved)

    def test_a_result_names_its_file_and_its_size(self):
        r = self.run_loop("long_output", env=self.env(window=8000))
        (result,) = events_of(r, "tool_result")
        self.assertEqual(result["file"], "call_00001.out")
        self.assertEqual(result["bytes"], 13893)
        self.assertEqual((self.output(r) / result["file"]).stat().st_size, 13893)

    def test_for_the_loops_own_user_when_tools_run_as_it(self):
        r = self.run_loop("normal", env=self.env(tools=("write_file", "run_command")))
        out = self.output(r)
        mode = lambda p: p.stat().st_mode & 0o777  # noqa: E731
        self.assertEqual(mode(out), 0o700)
        self.assertEqual(mode(out / "call_00001.out"), 0o600)
        self.assertEqual(mode(out.parent), 0o700)
        self.assertEqual(mode(out.parent / "record.jsonl"), 0o600)

    def test_a_file_that_cannot_be_written_stops_the_loop(self):
        # No file may pass 6,000 bytes, and the command prints 13,893.
        r = self.run_loop("long_output", env=self.env(window=8000), file_limit=6000)
        self.assertEqual(r.rc, 5, r.err)
        self.assertIn("a saved file could not be written", r.err)
        # Nothing more was written: the record ends where the tool started.
        self.assertEqual(r.record[-1]["event"], "tool_started")
        self.assertLessEqual((self.output(r) / "call_00001.out").stat().st_size, 6000)

    def test_an_unfinished_call_leaves_its_output_and_no_result(self):
        # Ctrl-C while the tool runs. Its .out file is there, with what it had
        # printed, and the record has no tool_result for it.
        def interrupt(proc):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not list(Path(self.state).glob("tenants/*/runs/*/output/*.out")):
                time.sleep(0.05)
            time.sleep(0.3)
            os.killpg(proc.pid, signal.SIGINT)
        r = self.run_loop("slow_command", env=self.env(), started=interrupt)
        self.assertEqual(r.rc, 130, r.err)
        self.assertEqual(events_of(r, "tool_result"), [])
        self.assertTrue((self.output(r) / "call_00001.out").exists())


@unittest.skipUnless(a_tool_user(), "needs root and a user named tool or nobody")
class TestSavedOutputAndTheToolUser(LoopTest):
    """33. With tools run as another user, a tool can read saved output and
    can do nothing else in the state directory."""

    def setUp(self):
        super().setUp()
        self.user = a_tool_user()
        os.chown(self.work, self.user.pw_uid, self.user.pw_gid)
        self.open = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.open, ignore_errors=True)
        os.chmod(self.open, 0o755)
        self.state = Path(self.open) / "state"
        self.state.mkdir(mode=0o755)
        rules = [{"tool": n, "action": "run"} for n in ("run_command", "read_file", "search")]
        (Path(self.open) / "policy.json").write_text(json.dumps({"rules": rules}))
        self.env = {"TOOL_USER": self.user.pw_name, "STATE_DIR": str(self.state),
                    "POLICY_FILE": str(Path(self.open) / "policy.json"), "LLM_CONTEXT_WINDOW": "8000"}

    def test_modes(self):
        r = self.run_loop("long_output", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        out = Path(r.record[0]["output_dir"])
        mode = lambda p: p.stat().st_mode & 0o777  # noqa: E731
        for passed_through in (self.state / "tenants", self.state / "tenants" / "test",
                               self.state / "tenants" / "test" / "runs", out.parent):
            self.assertEqual(mode(passed_through), 0o711, passed_through)
        self.assertEqual(mode(out), 0o755)
        self.assertEqual(mode(out / "call_00001.out"), 0o644)
        self.assertEqual(mode(out / "call_00001.args"), 0o644)
        self.assertEqual(mode(out.parent / "record.jsonl"), 0o600)
        self.assertEqual((out / "call_00001.out").stat().st_uid, 0)

    def test_a_tool_reads_saved_output_and_changes_nothing(self):
        r = self.run_loop("attack_saved_output", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        said = tool_results(r, 2)[0]["content"]
        self.assertTrue(said.startswith("exit 0\none\n"), said)   # it read the file
        for refused in ("append=1", "rm=1", "new=1", "record=1", "list=2"):
            self.assertIn(refused, said)
        self.assertIn("Permission denied", said)
        self.assertEqual((Path(r.record[0]["output_dir"]) / "call_00001.out").read_bytes(), b"one\n")

    def test_the_file_tools_read_saved_output(self):
        r = self.run_loop("reads_saved_output", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        read = tool_results(r, 2)[0]["content"]
        self.assertEqual(read, "exit 0\n1500\n1501\n1502\n[lines 1500 to 1502 of 3000. More follow: "
                               "call read_file again with start_line 1503.]")
        found = tool_results(r, 3)[0]["content"]
        self.assertEqual(found, f"exit 0\n{r.record[0]['output_dir']}/call_00001.out:2999:2999")

    def test_a_state_directory_from_stage_3_is_opened(self):
        # Stage 3 made these for root only.
        runs = self.state / "tenants" / "test" / "runs"
        runs.mkdir(parents=True)
        for made in (self.state / "tenants", self.state / "tenants" / "test", runs):
            made.chmod(0o700)
        r = self.run_loop("reads_saved_output", env=self.env)
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(runs.stat().st_mode & 0o777, 0o711)
        self.assertTrue(tool_results(r, 2)[0]["content"].startswith("exit 0\n1500\n"))

    def test_a_state_directory_the_tool_user_cannot_pass_through(self):
        self.state.chmod(0o700)
        r = self.run_loop("answer", env=self.env)
        self.assertEqual(r.rc, 5)
        self.assertIn("cannot pass through the state directory", r.err)
        self.assertEqual(r.requests, [])


def calls_in(body):
    """Every tool call in a request's messages, in order."""
    return [c for m in body["messages"] for c in m.get("tool_calls") or []]


def results_in(body):
    """{call id: content} for every tool result in a request's messages."""
    return {m["tool_call_id"]: m["content"] for m in body["messages"] if m.get("role") == "tool"}


class TestResults(ViewTest):
    """34. The results of one reply's calls share one allocation. Each is
    shown until it is spent. The whole of each is in its file."""

    WHOLE = "exit 0\n" + "\n".join(str(n) for n in range(1, 181))   # what "seq 1 180" gives: 612 bytes

    def shown(self, scenario):
        # A window of 8,000 tokens gives the results 2,000 bytes.
        r = self.run_loop(scenario, env=self.env(window=8000))
        self.assertEqual(r.rc, 0, r.err)
        return r, tool_results(r, 1)[0]["content"]

    def test_a_long_result_is_shown_as_its_start_and_its_end(self):
        r, content = self.shown("long_output")
        saved = self.output(r) / "call_00001.out"
        self.assertTrue(content.startswith("exit 0\n1\n2\n3\n"), content[:40])
        self.assertTrue(content.endswith("\n2999\n3000"), content[-40:])
        self.assertIn(f"\n[... 11893 of 13893 bytes left out. The whole output: {saved} ...]\n", content)
        self.assertLess(len(content.encode()), 2000 + 300)

    def test_the_whole_result_is_in_its_file(self):
        r, content = self.shown("long_output")
        expected = "".join(f"{n}\n" for n in range(1, 3001)).encode()
        self.assertEqual((self.output(r) / "call_00001.out").read_bytes(), expected)

    def test_the_record_holds_the_result_as_shown(self):
        r, content = self.shown("long_output")
        self.assertEqual(events_of(r, "tool_result")[0]["message"]["content"], content)

    def test_the_exit_line_is_always_shown(self):
        r, content = self.shown("long_failure")
        self.assertTrue(content.startswith("exit 3\n1\n2\n"), content[:40])

    def test_a_cut_never_falls_inside_a_character(self):
        r, content = self.shown("long_two_byte")
        self.assertIn("bytes left out", content)
        # A character cut in half would show as U+FFFD, the replacement mark.
        self.assertNotIn("\ufffd", content)
        self.assertEqual(set(content.split("\n")[1]), {"x", "\u00e9"})
        self.assertEqual(set(content.split("\n")[-1]), {"\u00e9", "y"})

    def test_a_byte_that_is_not_text_is_shown_as_a_question_mark(self):
        r, content = self.shown("not_utf8")
        self.assertEqual(content, "exit 0\n???")

    def test_a_result_that_exactly_fills_what_is_left_is_shown_whole(self):
        # A window of 4,896 tokens gives the results 1,224 bytes: two
        # results of 612 bytes, to the byte.
        r = self.run_loop("five_in_one_reply", env=self.env(window=4896))
        results = results_in(r.requests[1]["body"])
        self.assertEqual(results["call_00002"], self.WHOLE)
        self.assertTrue(results["call_00003"].startswith("exit 0\n[Not shown"))

    def test_a_result_within_the_allocation_is_shown_whole(self):
        r = self.run_loop("normal", env=self.env(window=8000, tools=("write_file", "run_command")))
        self.assertEqual(tool_results(r, 2)[0]["content"], "exit 0\n0 1 1 2 3 5 8 13 21 34")

    def test_the_calls_of_one_reply_share_the_allocation(self):
        # Five calls in one reply, 612 bytes each, and 2,000 bytes for all.
        r = self.run_loop("five_in_one_reply", env=self.env(window=8000))
        self.assertEqual(r.rc, 0, r.err)
        out = self.output(r)
        results = results_in(r.requests[1]["body"])
        # Three fit whole, and leave 164 bytes.
        for call_id in ("call_00001", "call_00002", "call_00003"):
            self.assertEqual(results[call_id], self.WHOLE)
        # The fourth gets them: 82 from its start and 82 from its end.
        fourth = results["call_00004"]
        self.assertIn(f"\n[... 448 of 612 bytes left out. The whole output: {out}/call_00004.out ...]\n", fourth)
        self.assertTrue(fourth.startswith("exit 0\n1\n2\n"))
        self.assertTrue(fourth.endswith("\n180"))
        # Nothing is left for the fifth. The model is told where it is.
        self.assertEqual(results["call_00005"],
                         "exit 0\n[Not shown: this turn's results have used their allocation. "
                         f"The whole output, 612 bytes: {out}/call_00005.out]")

    def test_every_call_ran_and_every_output_is_saved_whole(self):
        r = self.run_loop("five_in_one_reply", env=self.env(window=8000))
        self.assertEqual(len(events_of(r, "tool_started")), 6)
        for n in range(1, 6):
            self.assertEqual((self.output(r) / f"call_0000{n}.out").stat().st_size, 612)
        self.assertEqual([e["bytes"] for e in events_of(r, "tool_result")], [612] * 5 + [6])

    def test_the_next_turn_starts_with_the_whole_allocation(self):
        r = self.run_loop("five_in_one_reply", env=self.env(window=8000))
        self.assertEqual(results_in(r.requests[2]["body"])["call_00006"], "exit 0\nshort")

    def test_one_reply_with_many_calls_does_not_end_the_run(self):
        # One short call, then eight long ones in one reply. The service
        # counts four bytes to a token.
        r = self.run_loop("many_at_once", env=self.env(window=8000))
        self.assertEqual((r.rc, r.out), (0, "Done.\n"), r.err)
        self.assertEqual(events_of(r, "summary_added"), [])
        shown = sum(len(content.encode()) for content in results_in(r.requests[2]["body"]).values())
        # Nine results: 2,000 bytes of output at most, an exit line and at
        # most one line of the loop's for each.
        self.assertLess(shown, 2000 + 9 * 250)

    def test_the_loops_own_message_is_shown_when_the_allocation_is_spent(self):
        r = self.run_loop("spent_then_unknown", env=self.env(window=8000))
        self.assertEqual(r.rc, 0, r.err)
        results = results_in(r.requests[1]["body"])
        self.assertIn("bytes left out", results["call_00001"])
        self.assertNotIn("Not shown", results["call_00002"])
        self.assertIn("python", results["call_00002"])

    def test_the_loops_own_message_takes_nothing_from_the_allocation(self):
        # A tool that does not exist, then 612 bytes, 612 bytes and 612
        # more: 1,836 of the 2,000 bytes. All three are whole only if the
        # loop's message about the first call took none.
        r = self.run_loop("unknown_then_three", env=self.env(window=8000))
        results = results_in(r.requests[1]["body"])
        for call_id in ("call_00002", "call_00003", "call_00004"):
            self.assertEqual(results[call_id], self.WHOLE)

    def test_a_long_tool_name_is_not_repeated_back_whole(self):
        r = self.run_loop("long_tool_name", env=self.env(window=8000))
        self.assertLess(len(results_in(r.requests[1]["body"])["call_00001"]), 400)


class TestSummary(ViewTest):
    """36. When the history has outgrown its allocation, the model
    summarizes the steps so far, and the summary is shown in their place."""

    def settings(self, window=5000, **more):
        # A window of 5,000 tokens: the reply has 1,250 and one turn's
        # results 1,250 bytes. The static part and the history share the
        # other 2,500. With no token counts from the service the loop sizes
        # both by their bytes.
        return self.env(window=window, **more)

    def run_long(self, scenario="long_run", **more):
        r = self.run_loop(scenario, env=self.settings(**more))
        return r, *turn_requests(r)

    def test_a_long_run_finishes(self):
        r, turns, summaries = self.run_long()
        self.assertEqual((r.rc, r.out), (0, "Done.\n"), r.err)
        self.assertGreaterEqual(len(summaries), 2)
        self.assertEqual(len(events_of(r, "summary_added")), len(summaries))

    def test_no_request_is_over_the_limit(self):
        r, turns, summaries = self.run_long()
        for body in turns:
            # The input, with the exit line and one line of the loop's for
            # the results.
            self.assertLessEqual(len(json.dumps(body)), 3750 + 250)
        for body in summaries:
            self.assertLessEqual(len(json.dumps(body)) + r.record[0]["summary_tokens"], 5000)

    def test_the_summary_takes_the_place_of_the_older_steps(self):
        r, turns, summaries = self.run_long()
        added = events_of(r, "summary_added")[0]
        # The first request for a turn after the first summary.
        after = next(b for b in turns if added["message"] in b["messages"])
        self.assertEqual(after["messages"][0], {"role": "user", "content": "Do it"})
        self.assertEqual(after["messages"][1], added["message"])
        # Then the newest turn, as it was, and nothing older.
        self.assertEqual([m["role"] for m in after["messages"][2:]], ["assistant", "tool"])
        newest = f"call_{int(added['calls'][1][5:]) + 1:05d}"
        self.assertEqual([c["id"] for c in calls_in(after)], [newest])
        self.assertEqual(results_in(after)[newest], TestResults.WHOLE)

    def test_what_the_summary_says_of_itself(self):
        r, turns, summaries = self.run_long()
        added = events_of(r, "summary_added")[0]
        first, last = added["calls"]
        self.assertEqual(first, "call_00001")
        self.assertEqual(added["message"]["role"], "user")
        self.assertEqual(added["message"]["content"],
                         f"[Summary of the earlier steps of this run, call_00001 to {last}. Those steps are no "
                         f"longer shown. Each call's arguments and output are saved under {self.output(r)}]\n"
                         f"SUMMARY ONE")
        # The events it stands for: from the first reply to the last result
        # among the replaced calls.
        low, high = added["replaces"]
        replaced = [e for e in r.record if low <= e["seq"] <= high]
        self.assertEqual(replaced[0]["event"], "model_reply")
        self.assertEqual((replaced[-1]["event"], replaced[-1]["call_id"]), ("tool_result", last))

    def test_the_request_for_a_summary(self):
        r, turns, summaries = self.run_long()
        body = summaries[0]
        self.assertNotIn("tools", body)                 # no tools offered
        # The reply's allocation less the instruction's bytes.
        self.assertEqual(body["max_tokens"], r.record[0]["summary_tokens"])
        self.assertEqual(body["max_tokens"], 1250 - len(json.dumps(body["messages"][-1])))
        messages = body["messages"]
        # The person's request, the older steps, then the instruction.
        self.assertEqual(messages[0], {"role": "user", "content": "Do it"})
        self.assertEqual(messages[-1], {"role": "user", "content": INSTRUCTION.read_text().strip()})
        newest = int(events_of(r, "summary_added")[0]["calls"][1][5:])
        self.assertEqual([c["id"] for c in calls_in(body)], [f"call_{n:05d}" for n in range(1, newest + 1)])
        # The steps are shown as the model saw them.
        self.assertTrue(all(content == TestResults.WHOLE for content in results_in(body).values()))
        # The newest turn is not in it. It stays in the view.
        self.assertNotIn(f"call_{newest + 1:05d}", json.dumps(body))

    def test_it_is_recorded_as_a_call_to_the_model(self):
        r, turns, summaries = self.run_long()
        asked = events_of(r, "model_request")
        self.assertEqual([e["step"] for e in asked], list(range(1, len(asked) + 1)))
        self.assertEqual(len([e for e in asked if e["purpose"] == "summary"]), len(summaries))
        replies = [e for e in events_of(r, "model_reply") if e["purpose"] == "summary"]
        self.assertEqual(len(replies), len(summaries))
        # A summary's reply is not a message of the conversation.
        self.assertTrue(all(e["message"] is None for e in replies))
        # The order: the request, its reply, then the summary.
        at = kinds(r).index("summary_added")
        self.assertEqual(kinds(r)[at - 2:at], ["model_request", "model_reply"])

    def test_a_later_summary_replaces_the_earlier_one(self):
        r, turns, summaries = self.run_long()
        # The request for the second summary shows the first, as the view does.
        first_added = events_of(r, "summary_added")[0]
        self.assertEqual(summaries[1]["messages"][1], first_added["message"])
        # After it the view holds one summary, the second.
        added = events_of(r, "summary_added")[1]
        after = next(b for b in turns if added["message"] in b["messages"])
        self.assertEqual(json.dumps(after).count("[Summary of the earlier steps"), 1)
        self.assertNotIn("SUMMARY ONE", json.dumps(after))
        self.assertEqual(added["calls"][0], "call_00001")

    def test_it_is_said_on_standard_error(self):
        r, turns, summaries = self.run_long()
        last = events_of(r, "summary_added")[0]["calls"][1]
        self.assertIn(f"loop.py: summary: the steps up to {last} are now shown as a summary", r.err)

    def test_a_summary_counts_toward_the_step_limit(self):
        r, turns, summaries = self.run_long()
        first_summary = next(e["step"] for e in events_of(r, "model_request") if e["purpose"] == "summary")
        # Allow one call fewer than the summary needs. The run ends there.
        r = self.run_loop("long_run", env={**self.settings(), "MAX_STEPS": str(first_summary - 1)})
        self.assertEqual(r.rc, 4, r.err)
        self.assertEqual(len(r.requests), first_summary - 1)
        self.assertEqual(r.record[-1]["reason"], "step limit")

    def test_a_summary_that_fails_twice_ends_the_run(self):
        r, turns, summaries = self.run_long("summary_empty_twice")
        self.assertEqual(r.rc, 6, r.err)
        self.assertEqual(len(summaries), 2)
        self.assertEqual(r.record[-1]["reason"], "summary failed")
        self.assertEqual(events_of(r, "summary_added"), [])
        self.assertEqual(r.out, "")

    def test_a_summary_cut_off_gets_one_more_try(self):
        r, turns, summaries = self.run_long("summary_bad_then_good")
        self.assertEqual(r.rc, 0, r.err)
        self.assertTrue(events_of(r, "summary_added")[0]["message"]["content"].endswith("\nSUMMARY ONE"))
        # The cut-off text was not used.
        self.assertNotIn("SUMM\n", json.dumps(turns))

    def test_a_summary_that_carries_a_tool_call_is_not_used(self):
        r, turns, summaries = self.run_long("summary_with_call_twice")
        self.assertEqual(r.rc, 6, r.err)
        self.assertEqual(r.record[-1]["reason"], "summary failed")
        self.assertFalse((r.work / "ran-from-summary").exists())

    def test_nothing_to_summarize_ends_the_run(self):
        # The first reply carries a text longer than the history's
        # allocation, and there is nothing older than it.
        r = self.run_loop("big_reply_at_once", env=self.settings())
        self.assertEqual(r.rc, 6, r.err)
        self.assertEqual(r.record[-1]["reason"], "view too large")
        self.assertIn("no older steps to summarize", r.err)
        self.assertEqual(len(r.requests), 1)   # no request was sent that could not fit

    def test_a_view_still_too_large_after_a_summary_ends_the_run(self):
        # A short turn, then a reply with a very long text. The summary
        # replaces the short turn. The long reply stays, and does not fit.
        r = self.run_loop("long_text_after_short", env=self.settings())
        self.assertEqual(r.rc, 6, r.err)
        self.assertEqual(r.record[-1]["reason"], "view too large")
        self.assertIn("after a summary the history still holds", r.err)
        self.assertEqual(len(events_of(r, "summary_added")), 1)
        # Two turns and the summary were sent. The request that could not
        # fit was not.
        self.assertEqual(len(r.requests), 3)

    def test_a_record_that_cannot_be_read_back_ends_the_run(self):
        r = self.run_loop("deletes_record", env=self.env())
        self.assertEqual(r.rc, 5, r.err)
        self.assertIn("record", r.err)
        self.assertEqual(len(r.requests), 1)

    def test_every_request_can_be_rebuilt(self):
        for scenario in ("long_run", "summary_bad_then_good", "summary_empty_twice"):
            r = self.run_loop(scenario, env=self.settings())
            self.assertEqual(rebuild_requests(r.record), [q["body"] for q in r.requests], scenario)


class TestSizes(ViewTest):
    """37. The loop takes the size of the static part and of the history
    from the service's counts. With no counts it goes by bytes. The
    history's allocation is what the other parts leave of the window."""

    def test_the_first_request_is_the_static_part(self):
        r = self.run_loop("normal", env=self.env(tools=("write_file", "run_command")))
        first = events_of(r, "model_request")[0]
        self.assertEqual(first["bytes"], len(json.dumps(r.requests[0]["body"])))
        self.assertEqual((first["static"], first["history"]), (first["bytes"], 0))
        self.assertEqual(first["purpose"], "turn")

    def test_every_request_records_its_size(self):
        r = self.run_loop("normal", env=self.env(tools=("write_file", "run_command")))
        for asked, sent in zip(events_of(r, "model_request"), r.requests):
            self.assertEqual(asked["bytes"], len(json.dumps(sent["body"])))

    def test_with_no_counts_the_history_is_its_bytes_without_the_newest_results(self):
        r = self.run_loop("long_run", env=self.env(window=100000))
        second, third = r.requests[1]["body"]["messages"], r.requests[2]["body"]["messages"]
        asked = events_of(r, "model_request")
        # The second request: the request, a reply, its result. The reply is
        # the history. The result has its own allocation.
        self.assertEqual(asked[1]["history"], len(json.dumps(second[1])))
        # The third: that result is now history too, with the next reply.
        self.assertEqual(asked[2]["history"], sum(len(json.dumps(m)) for m in third[1:4]))

    def test_with_counts_the_static_part_is_the_first_requests_count(self):
        # The service counts four bytes to a token.
        r = self.run_loop("long_run_measured", env=self.env(window=5000))
        self.assertEqual(r.rc, 0, r.err)
        first = events_of(r, "model_reply")[0]["response"]["usage"]["prompt_tokens"]
        self.assertEqual({e["static"] for e in events_of(r, "model_request")[1:] if e["purpose"] == "turn"}, {first})

    def test_the_historys_allocation_is_what_the_other_parts_leave(self):
        r = self.run_loop("long_run_measured", env=self.env(window=5000))
        asked = [e for e in events_of(r, "model_request") if e["purpose"] == "turn"]
        # The first request has no results waiting, so their allocation is
        # the history's too.
        self.assertEqual(asked[0]["allocation"], 5000 - 1250 - asked[0]["static"])
        for request in asked[1:]:
            self.assertEqual(request["allocation"], 5000 - 1250 - 1250 - request["static"])

    def test_with_counts_the_history_is_the_last_request_and_its_reply_less_the_static_part(self):
        r = self.run_loop("long_run_measured", env=self.env(window=5000))
        events = [e for e in r.record if e["event"] in ("model_request", "model_reply", "summary_added")]
        checked = 0
        for before, reply, asked in zip(events, events[1:], events[2:]):
            if [e["event"] for e in (before, reply, asked)] != ["model_request", "model_reply", "model_request"]:
                continue
            if "turn" != before["purpose"] or "turn" != asked["purpose"]:
                continue
            usage = reply["response"]["usage"]
            self.assertEqual(asked["history"], usage["prompt_tokens"] + usage["completion_tokens"] - asked["static"])
            checked += 1
        self.assertGreater(checked, 10)

    def test_after_a_summary_the_history_is_the_summary_and_the_newest_reply(self):
        r = self.run_loop("long_run_measured", env=self.env(window=5000))
        at = kinds(r).index("summary_added")
        added, asked = r.record[at], r.record[at + 1]
        self.assertEqual(asked["event"], "model_request")
        summary_reply = r.record[at - 1]["response"]["usage"]["completion_tokens"]
        newest_reply = [e for e in r.record[:at] if e["event"] == "model_reply" and e["purpose"] == "turn"][-1]
        own_line = len(added["message"]["content"].split("\n", 1)[0]) + 1
        self.assertEqual(asked["history"],
                         summary_reply + own_line + newest_reply["response"]["usage"]["completion_tokens"])

    def test_no_request_is_sent_with_the_history_over_its_allocation(self):
        r = self.run_loop("long_run_measured", env=self.env(window=5000))
        asked = [e for e in events_of(r, "model_request") if e["purpose"] == "turn"]
        replies = [e for e in events_of(r, "model_reply") if e["purpose"] == "turn"]
        self.assertTrue(events_of(r, "summary_added"))
        for request, reply in zip(asked, replies):
            self.assertLessEqual(request["history"], request["allocation"])
            # The input's parts cover what the service then counted.
            self.assertGreaterEqual(request["static"] + request["history"] + 1250,
                                    reply["response"]["usage"]["prompt_tokens"])

    def test_the_figures_hold_at_a_token_a_byte(self):
        # The service counts one byte to a token, the most there can be.
        # The loop's figures for a request must still cover the service's
        # count of it, for turns and for summaries.
        r = self.run_loop("long_run_dense", env=self.env(window=5000))
        self.assertEqual(r.rc, 0, r.err)
        asked, replies = events_of(r, "model_request"), events_of(r, "model_reply")
        self.assertEqual(len(asked), len(replies))
        self.assertGreaterEqual(len([e for e in asked if e["purpose"] == "summary"]), 2)
        for request, reply in zip(asked, replies):
            truth = reply["response"]["usage"]["prompt_tokens"]
            if request["purpose"] == "summary":
                self.assertGreaterEqual(request["estimate"], truth, request["step"])
            else:
                self.assertGreaterEqual(request["static"] + request["history"] + 1250, truth, request["step"])

    def test_a_summarys_request_is_sized_from_the_last_request_and_the_instruction(self):
        r = self.run_loop("long_run_measured", env=self.env(window=5000))
        at = [n for n, e in enumerate(r.record) if e["event"] == "model_request" and e["purpose"] == "summary"][0]
        last_turn = [e for e in r.record[:at] if e["event"] == "model_reply" and e["purpose"] == "turn"][-1]
        asking = {"role": "user", "content": r.record[0]["summary_instruction"].strip()}
        self.assertEqual(r.record[at]["estimate"],
                         last_turn["response"]["usage"]["prompt_tokens"] + len(json.dumps(asking)))

    def test_summaries_on_turns_one_after_another_leave_one_summary_in_the_view(self):
        # At a token a byte a summary is needed on nearly every turn.
        r = self.run_loop("long_run_dense", env=self.env(window=5000))
        self.assertGreater(len(events_of(r, "summary_added")), 4)
        for q in r.requests:
            marked = [m for m in q["body"]["messages"]
                      if str(m.get("content")).startswith("[Summary of the earlier steps")]
            self.assertLessEqual(len(marked), 1)

    def test_with_counts_a_summary_comes_later(self):
        by_bytes = self.run_loop("long_run", env=self.env(window=5000))
        counted = self.run_loop("long_run_measured", env=self.env(window=5000))
        last_replaced = lambda r: int(events_of(r, "summary_added")[0]["calls"][1][5:])  # noqa: E731
        self.assertGreater(last_replaced(counted), 2 * last_replaced(by_bytes))

    def test_a_reply_that_was_not_kept_does_not_shrink_the_historys_allocation(self):
        # A turn with a long result, then a reply cut off at the output
        # limit. No results are waiting after it: the last ones are already
        # in the history's figure, so the results' allocation is free.
        r = self.run_loop("cut_off_after_results", env=self.env(window=5000))
        self.assertEqual((r.rc, r.out), (0, "Done.\n"), r.err)
        asked = events_of(r, "model_request")
        self.assertEqual(asked[2]["allocation"], 5000 - 1250 - asked[2]["static"])
        self.assertEqual(events_of(r, "summary_added"), [])
        # The history: the cut-off reply's request, less the static part,
        # plus the loop's note at its bytes. The reply itself was not kept.
        usage = events_of(r, "model_reply")[1]["response"]["usage"]
        note = events_of(r, "message_added")[0]["message"]
        self.assertEqual(asked[2]["history"],
                         usage["prompt_tokens"] - asked[2]["static"] + len(json.dumps(note)))

    def test_after_a_summary_that_follows_a_note_the_newest_results_are_in_the_history(self):
        # The third reply is cut off, and the service counted its request at
        # 4,000 tokens, so the history is over its allocation. The summary
        # replaces the first turn. The second turn stays: its reply, its
        # result and the loop's note. No results are waiting, so that result
        # is counted in the history, at its bytes.
        r = self.run_loop("cut_off_then_summary", env=self.env(window=5000))
        self.assertEqual((r.rc, r.out), (0, "Done.\n"), r.err)
        added = events_of(r, "summary_added")[0]
        asked = [e for e in events_of(r, "model_request") if e["purpose"] == "turn"][-1]
        own_line = len(added["message"]["content"].split("\n", 1)[0]) + 1
        note = len(json.dumps(events_of(r, "message_added")[0]["message"]))
        result = len(json.dumps(events_of(r, "tool_result")[1]["message"]))
        self.assertEqual(asked["history"], 20 + own_line + 60 + note + result)
        self.assertEqual(asked["allocation"], 5000 - 1250 - 200)

    def test_a_summary_with_no_counts_is_said_once(self):
        r = self.run_loop("summary_no_count", env=self.env(window=5000))
        self.assertTrue(events_of(r, "summary_added"), r.err)
        self.assertEqual(r.err.count("the service reported no token count"), 1)

    def test_an_allocation_is_never_shown_below_zero(self):
        # At a token a byte the request and one tool's description hold more
        # tokens than a 1,000-token window has left for the history. What is
        # left is 0, and the run ends saying so.
        (Path(self.scratch) / "summary-instruction.txt").write_text("Summarize.")
        r = self.run_loop("long_run_dense", env=self.env(window=1000, reply_share=0.3, results_share=0.3))
        self.assertEqual(r.rc, 6, r.err)
        self.assertIn("its allocation is 0, and there are no older steps to summarize", r.err)
        self.assertEqual(len(r.requests), 1)

    def test_a_static_part_that_leaves_the_history_nothing_ends_the_run(self):
        # At a token a byte the request and one tool's description take
        # most of what a 2,000-token window has left, and the history has
        # too little to hold even a summary and one reply.
        (Path(self.scratch) / "summary-instruction.txt").write_text("Summarize.")
        r = self.run_loop("long_run_dense", env=self.env(window=2000, reply_share=0.3, results_share=0.3))
        self.assertEqual(r.rc, 6, r.err)
        self.assertEqual(r.record[-1]["reason"], "view too large")
        self.assertIn("history still holds", r.err)
        self.assertIn("and its allocation is", r.err)

    def test_measured_runs_can_be_rebuilt(self):
        r = self.run_loop("long_run_measured", env=self.env(window=5000))
        self.assertTrue(events_of(r, "summary_added"))
        self.assertEqual(rebuild_requests(r.record), [q["body"] for q in r.requests])

    def test_a_service_with_no_counts_is_said_once(self):
        r = self.run_loop("no_counts", env=self.env())
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(r.err.count("the service reported no token count"), 1)


class TestCutOffReply(LoopTest):
    """39. A reply cut off at the model's output limit is never used."""

    NOTE = "Your reply was cut off because it reached the output limit."

    def test_it_is_not_the_answer(self):
        r = self.run_loop("cut_off_once")
        self.assertEqual((r.rc, r.out), (0, "The answer is four.\n"), r.err)

    def test_the_model_is_told_and_asked_again(self):
        r = self.run_loop("cut_off_once")
        second = r.requests[1]["body"]["messages"]
        self.assertEqual(len(second), 2)
        self.assertTrue(second[1]["content"].startswith(self.NOTE), second[1])
        # The cut-off reply itself is not shown again.
        self.assertNotIn("The answer is fo", json.dumps(second))

    def test_it_is_in_the_record(self):
        r = self.run_loop("cut_off_once")
        first = events_of(r, "model_reply")[0]
        self.assertIsNone(first["message"])
        self.assertEqual(first["response"]["choices"][0]["message"]["content"], "The answer is fo")
        self.assertTrue(events_of(r, "message_added")[0]["message"]["content"].startswith(self.NOTE))
        self.assertIn("was cut off at its output limit and was not used", r.err)

    def test_two_in_a_row_end_the_run(self):
        r = self.run_loop("cut_off_twice")
        self.assertEqual((r.rc, r.out), (1, ""), r.err)
        self.assertEqual(r.record[-1]["reason"], "two cut-off replies")
        self.assertEqual(len(r.requests), 2)

    def test_its_calls_do_not_run(self):
        r = self.run_loop("cut_off_call")
        self.assertEqual(r.rc, 0, r.err)
        self.assertFalse((r.work / "ran-from-cut-off").exists())
        self.assertTrue((r.work / "ran-whole").exists())
        # The call that did run is the run's first: the cut-off one was
        # never numbered.
        self.assertEqual([e["call_id"] for e in events_of(r, "tool_started")], ["call_00001"])

    def test_cut_off_and_empty_share_one_count(self):
        r = self.run_loop("cut_off_then_empty")
        self.assertEqual(r.rc, 1, r.err)
        self.assertEqual(r.record[-1]["reason"], "two empty replies")

    def test_cut_off_with_no_text_counts_as_cut_off(self):
        r = self.run_loop("cut_off_no_text")
        self.assertEqual((r.rc, r.out), (0, "Hello.\n"), r.err)
        self.assertTrue(r.requests[1]["body"]["messages"][1]["content"].startswith(self.NOTE))

    def test_can_be_rebuilt(self):
        for scenario in ("cut_off_once", "cut_off_call", "cut_off_twice"):
            r = self.run_loop(scenario)
            self.assertEqual(rebuild_requests(r.record), [q["body"] for q in r.requests], scenario)


class TestReadFileInPieces(LoopTest):
    """40. read_file returns a run of a file's lines, and stays under the
    loop's limit by returning whole lines and saying which."""

    def setUp(self):
        super().setUp()
        self.lines = [f"line {n} " + "x" * 30 for n in range(1, 101)]
        (Path(self.work) / "long.txt").write_text("\n".join(self.lines) + "\n")

    def read(self, env=None, **args):
        return run_tool_with(self.work, "read_file", {"path": "long.txt", **args}, env or {})

    def test_the_whole_file_as_before(self):
        rc, out = self.read()
        self.assertEqual((rc, out), (0, "\n".join(self.lines) + "\n"))

    def test_a_run_of_lines(self):
        rc, out = self.read(start_line=3, line_count=2)
        self.assertEqual(rc, 0)
        self.assertEqual(out, f"{self.lines[2]}\n{self.lines[3]}\n"
                              "[lines 3 to 4 of 100. More follow: call read_file again with start_line 5.]\n")

    def test_to_the_end_of_the_file(self):
        rc, out = self.read(start_line=99)
        self.assertEqual(out, f"{self.lines[98]}\n{self.lines[99]}\n[lines 99 to 100 of 100, the end of the file.]\n")

    def test_a_count_that_reaches_the_end_from_the_start_adds_nothing(self):
        rc, out = self.read(line_count=500)
        self.assertEqual((rc, out), (0, "\n".join(self.lines) + "\n"))

    def test_under_the_cap_it_returns_whole_lines_and_says_which(self):
        rc, out = self.read(env={"LOOP_RESULT_BYTES": "400"})
        self.assertEqual(rc, 0)
        self.assertLessEqual(len(out.encode()), 400)
        body, closing = out.rstrip("\n").rsplit("\n", 1)
        shown = body.split("\n")
        self.assertEqual(shown, self.lines[:len(shown)])    # whole lines, from the first
        self.assertEqual(closing, f"[lines 1 to {len(shown)} of 100. More follow: call read_file again "
                                  f"with start_line {len(shown) + 1}.]")

    def test_the_pieces_make_the_whole_file(self):
        got, start = [], 1
        while True:
            rc, out = self.read(env={"LOOP_RESULT_BYTES": "700"}, start_line=start)
            self.assertEqual(rc, 0, out)
            body, closing = out.rstrip("\n").rsplit("\n", 1)
            got += body.split("\n")
            if "the end of the file" in closing:
                break
            start = int(closing.split("start_line ")[1].rstrip(".]"))
        self.assertEqual(got, self.lines)

    def test_a_line_past_the_end(self):
        rc, out = self.read(start_line=101)
        self.assertEqual((rc, out), (1, "error: long.txt has 100 lines, so there is no line 101.\n"))

    def test_bad_numbers(self):
        for args in ({"start_line": 0}, {"line_count": 0}, {"start_line": -3}, {"start_line": "two"}):
            rc, out = self.read(**args)
            self.assertEqual(rc, 1, args)
            self.assertIn("must be a whole number, 1 or more", out, args)

    def test_one_line_longer_than_a_result(self):
        (Path(self.work) / "wide.txt").write_text("y" * 5000 + "\nnext\n")
        rc, out = run_tool_with(self.work, "read_file", {"path": "wide.txt"}, {"LOOP_RESULT_BYTES": "600"})
        self.assertEqual(rc, 0)
        self.assertEqual(out, "y" * 480 + "\n[line 1 of 2 is longer than one result can show. "
                                          "Its first 480 bytes are above. The next line is start_line 2.]\n")

    def test_an_empty_file_read_by_lines_is_empty(self):
        (Path(self.work) / "empty.txt").write_text("")
        rc, out = run_tool_with(self.work, "read_file", {"path": "empty.txt", "line_count": 5}, {})
        self.assertEqual((rc, out), (0, ""))

    def test_what_search_shows_is_the_first_of_what_it_found(self):
        # Two long matches and a short one after them. The second does not
        # fit, so the third is not shown either.
        for name, text in (("a.txt", "match " + "a" * 150), ("b.txt", "match " + "b" * 150), ("c.txt", "match c")):
            (Path(self.work) / name).write_text(text + "\n")
        rc, out = run_tool_with(self.work, "search", {"pattern": "match"}, {"LOOP_RESULT_BYTES": "400"})
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("a.txt:1:match"))
        self.assertTrue(lines[-1].startswith("[... "), out)
        self.assertNotIn("c.txt", out)

    def test_saved_output_can_be_read_when_the_loop_says_where_it_is(self):
        saved = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, saved, ignore_errors=True)
        (Path(saved) / "call_00001.out").write_text("saved\n")
        path = str(Path(saved) / "call_00001.out")
        self.assertEqual(run_tool_with(self.work, "read_file", {"path": path}, {"LOOP_OUTPUT_DIR": saved}),
                         (0, "saved\n"))
        # Without that, it is a path outside the working directory.
        rc, out = run_tool_with(self.work, "read_file", {"path": path}, {"LOOP_OUTPUT_DIR": ""})
        self.assertEqual(rc, 1)
        self.assertIn("outside the working directory", out)

    def test_description(self):
        proc = subprocess.run([str(TOOLS / "read_file"), "--schema"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        parameters = json.loads(proc.stdout)["function"]["parameters"]
        self.assertEqual(sorted(parameters["properties"]), ["line_count", "path", "start_line"])
        self.assertEqual(parameters["required"], ["path"])


class TestSearch(LoopTest):
    """41. search finds text in files and files by name, and its output is
    bounded."""

    def setUp(self):
        super().setUp()
        work = Path(self.work)
        (work / "sub").mkdir()
        (work / "a.txt").write_text("alpha\nThe Denver office\n")
        (work / "sub" / "b.txt").write_text("the denver team\n")
        (work / "sub" / "c.md").write_text("Denver\n")
        (work / "data.bin").write_bytes(b"\x00\x01Denver\x00\n")

    def search(self, env=None, **args):
        rc, out = run_tool_with(self.work, "search", args, env or {})
        return rc, out.rstrip("\n").split("\n")

    def test_text_in_files(self):
        self.assertEqual(self.search(pattern="Denver"), (0, ["a.txt:2:The Denver office", "sub/c.md:1:Denver"]))

    def test_any_case(self):
        rc, found = self.search(pattern="denver", ignore_case=True)
        self.assertEqual(found, ["a.txt:2:The Denver office", "sub/b.txt:1:the denver team", "sub/c.md:1:Denver"])

    def test_files_by_name(self):
        self.assertEqual(self.search(name="*.txt"), (0, ["a.txt", "sub/b.txt"]))
        self.assertEqual(self.search(name="*.TXT", ignore_case=True), (0, ["a.txt", "sub/b.txt"]))

    def test_text_in_files_of_a_name(self):
        self.assertEqual(self.search(pattern="Denver", name="*.md"), (0, ["sub/c.md:1:Denver"]))

    def test_under_a_path(self):
        self.assertEqual(self.search(pattern="enver", path="sub"),
                         (0, ["sub/b.txt:1:the denver team", "sub/c.md:1:Denver"]))
        self.assertEqual(self.search(pattern="Denver", path="a.txt"), (0, ["a.txt:2:The Denver office"]))

    def test_a_regular_expression(self):
        self.assertEqual(self.search(pattern="^alpha$"), (0, ["a.txt:1:alpha"]))
        self.assertEqual(self.search(pattern="Den.er (office|team)"), (0, ["a.txt:2:The Denver office"]))

    def test_nothing_found_is_not_a_failure(self):
        self.assertEqual(self.search(pattern="Zanzibar"), (0, ["No matches."]))
        self.assertEqual(self.search(name="*.pdf"), (0, ["No matches."]))

    def test_a_pattern_that_is_not_a_regular_expression(self):
        rc, said = self.search(pattern="a(b")
        self.assertEqual(rc, 1)
        self.assertTrue(said[0].startswith("error: the pattern is not a valid regular expression"), said)

    def test_nothing_to_search_for(self):
        rc, said = self.search()
        self.assertEqual(rc, 1)
        self.assertIn("nothing to search for", said[0])

    def test_outside_its_two_places(self):
        for path in ("/etc", "..", "sub/../.."):
            rc, said = self.search(pattern="root", path=path)
            self.assertEqual(rc, 1, path)
            self.assertIn("outside the working directory", said[0], path)

    def test_a_path_that_is_not_there(self):
        rc, said = self.search(pattern="x", path="nowhere")
        self.assertEqual(rc, 1)
        self.assertIn("no such file or directory", said[0])

    def test_a_link_out_of_the_working_directory_is_not_followed(self):
        os.symlink("/etc", Path(self.work) / "link")
        self.assertEqual(self.search(pattern="^root:"), (0, ["No matches."]))

    def test_files_that_are_not_text_are_skipped(self):
        rc, found = self.search(pattern="Denver")
        self.assertFalse(any("data.bin" in line for line in found))

    def test_at_most_100_lines(self):
        (Path(self.work) / "many.txt").write_text("".join(f"hit {n}\n" for n in range(1, 151)))
        rc, found = self.search(pattern="^hit ")
        self.assertEqual(len(found), 101)
        self.assertEqual(found[99], "many.txt:100:hit 100")
        self.assertEqual(found[100], "[... 50 more not shown. Narrow the search: a longer pattern, a name, or a path.]")

    def test_each_line_cut_at_200_characters(self):
        (Path(self.work) / "wide.txt").write_text("needle " + "z" * 500 + "\n")
        rc, found = self.search(pattern="needle")
        self.assertEqual(found, [("wide.txt:1:needle " + "z" * 500)[:200]])

    def test_never_more_than_the_loops_cap(self):
        (Path(self.work) / "many.txt").write_text("".join(f"hit {n}\n" for n in range(1, 151)))
        rc, out = run_tool_with(self.work, "search", {"pattern": "^hit "}, {"LOOP_RESULT_BYTES": "400"})
        self.assertEqual(rc, 0)
        self.assertLessEqual(len(out.encode()), 400)
        self.assertIn("more not shown", out.rstrip("\n").split("\n")[-1])

    def test_the_same_order_every_time(self):
        for name in ("z.txt", "m.txt", "b.txt"):
            (Path(self.work) / name).write_text("order\n")
        self.assertEqual(self.search(pattern="order"), (0, ["b.txt:1:order", "m.txt:1:order", "z.txt:1:order"]))

    def test_saved_output_when_the_loop_says_where_it_is(self):
        saved = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, saved, ignore_errors=True)
        (Path(saved) / "call_00001.out").write_text("first\nsecond\n")
        rc, out = run_tool_with(self.work, "search", {"pattern": "second", "path": saved}, {"LOOP_OUTPUT_DIR": saved})
        self.assertEqual((rc, out), (0, f"{saved}/call_00001.out:2:second\n"))
        rc, out = run_tool_with(self.work, "search", {"pattern": "second", "path": saved}, {"LOOP_OUTPUT_DIR": ""})
        self.assertEqual(rc, 1)

    def test_in_the_shipped_policy_it_runs_without_asking(self):
        rules = json.loads(POLICY.read_text())["rules"]
        self.assertIn({"tool": "search", "action": "run"}, rules)


# Run every test when this file is run as a program. verbosity=2 prints one
# line per test.
if __name__ == "__main__":
    unittest.main(verbosity=2)
