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
EXAMPLE_TENANT_POLICY = LOOP.resolve().parent / "tenants" / "example" / "policy.json"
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
    to the model. This follows "Rebuilding a request" in docs/DESIGN.md."""
    first = events[0]
    conversation = [{"role": "user", "content": first["request"]}]
    bodies = []
    for e in events[1:]:
        if e["event"] == "model_request":
            body = {"model": first["model"], "messages": list(conversation)}
            if first["tools"]:
                body["tools"] = first["tools"]
            if first["reasoning_effort"] is not None:
                body["reasoning_effort"] = first["reasoning_effort"]
            bodies.append(body)
        elif e["event"] in ("model_reply", "message_added", "tool_result") and e["message"] is not None:
            conversation.append(e["message"])
    return bodies


def run_loop(work, scenario=None, request="Do it", env=None, args=None, tty=None, typed_early="",
             file_limit=None, started=None, out_to=None):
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
    """
    env = dict(env or {})
    scratch = Path(tempfile.mkdtemp())
    env.setdefault("TENANT", "test")
    if "STATE_DIR" not in env:
        (scratch / "state").mkdir()
        env["STATE_DIR"] = str(scratch / "state")
    if "POLICY_FILE" not in env:
        tools_dir = Path(env.get("TOOLS_DIR") or TOOLS)
        names = [t.name for t in tools_dir.iterdir()] if tools_dir.is_dir() else []
        rules = [{"tool": n, "action": "run"} for n in sorted(names) if not n.startswith(".")]
        (scratch / "policy.json").write_text(json.dumps({"rules": rules}))
        env["POLICY_FILE"] = str(scratch / "policy.json")
    # With a scenario, start the fake and point the loop at it. Without one,
    # point the loop at an address where nothing is listening.
    server, url, requests = fake_llm.start(scenario) if scenario else (None, "http://127.0.0.1:1/v1", [])
    # The loop's environment: this process's, minus any settings it holds,
    # plus the ones for this test.
    full_env = {k: v for k, v in os.environ.items()
                if k not in ("LLM_API_KEY", "LLM_REASONING_EFFORT", "TOOLS_DIR", "POLICY_FILE", "MAX_STEPS",
                             "TENANT", "STATE_DIR", "TOOL_USER")}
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
    # The events of the run's record, when the state directory holds one.
    r.record = read_record(list(records.values())[0]) if len(records) == 1 else None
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
                         ["ask_human", "edit_file", "read_file", "run_command", "write_file"])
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
        self.assertIn("edit_file, read_file, run_command, write_file", result["content"])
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
    """11. The five tools' contracts, run directly as the loop runs them."""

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

    def test_all_five_tools_offered(self):
        r = self.run_loop("answer", env={"POLICY_FILE": str(POLICY)})
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(sorted(t["function"]["name"] for t in r.requests[0]["body"]["tools"]),
                         ["ask_human", "edit_file", "read_file", "run_command", "write_file"])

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
        self.assertEqual(first["format"], 1)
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
            "tenant_rules", "policy"]))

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
        self.assertEqual([e["rule"] for e in started], [4])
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
        env = {**os.environ, "TENANT": "test", "TOOL_USER": self.user.pw_name}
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
        self.make("stage3", "loop-up-state", "ollama")
        r = self.reset(typed="y\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("  stage3   the model's working directory", r.stdout)
        self.assertIn("  loop-up-state   the loop's state", r.stdout)
        self.assertIn("deleted stage3\ndeleted loop-up-state\n", r.stdout)
        # Any other volume is left alone.
        self.assertEqual(self.left(), ["ollama"])

    def test_anything_else_deletes_nothing(self):
        for typed in ("n\n", "\n", "yes\n", ""):
            self.make("stage3", "loop-up-state")
            r = self.reset(typed=typed)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Nothing was deleted.", r.stdout)
            self.assertEqual(self.left(), ["loop-up-state", "stage3"], repr(typed))

    def test_dash_y_does_not_ask(self):
        self.make("stage3", "loop-up-state")
        r = self.reset("-y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Delete?", r.stdout + r.stderr)
        self.assertEqual(self.left(), [])

    def test_only_one_exists(self):
        self.make("loop-up-state")
        r = self.reset("-y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("stage3", r.stdout)
        self.assertEqual(self.left(), [])

    def test_nothing_to_reset(self):
        r = self.reset()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "Nothing to reset: neither volume exists.\n")

    def test_volume_in_use(self):
        self.make("stage3", "loop-up-state")
        r = self.reset("-y", busy="stage3")
        self.assertEqual(r.returncode, 1)
        self.assertIn("volume is in use", r.stderr)
        self.assertIn("not everything was deleted", r.stderr)
        # The other volume was still deleted.
        self.assertEqual(self.left(), ["stage3"])

    def test_unknown_argument(self):
        self.make("stage3")
        r = self.reset("--all")
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage: reset.sh [-y]", r.stderr)
        self.assertEqual(self.left(), ["stage3"])

    def test_no_docker(self):
        # A PATH that holds bash and nothing named docker.
        bash_only = self.scratch / "bash-only"
        bash_only.mkdir()
        (bash_only / "bash").symlink_to(shutil.which("bash"))
        (bash_only / "env").symlink_to(shutil.which("env"))
        r = self.reset(path=str(bash_only))
        self.assertEqual(r.returncode, 1)
        self.assertIn("docker was not found", r.stderr)


# Run every test when this file is run as a program. verbosity=2 prints one
# line per test.
if __name__ == "__main__":
    unittest.main(verbosity=2)
