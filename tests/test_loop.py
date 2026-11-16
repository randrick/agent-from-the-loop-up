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
import shutil
import subprocess
import sys
import tempfile
import termios
import threading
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


class Run:
    """The outcome of one run of the loop: rc, out (standard output: the final
    answer), err (standard error: the "+ tool {...}" lines and any error),
    requests (what the fake received) and work (the working directory)."""


def run_loop(work, scenario=None, request="Do it", env=None, args=None, tty=None, typed_early=""):
    """Run loop.py in the directory work against the fake playing scenario.
    The timeout turns a loop that hangs into a failed test.

    Unless env sets POLICY_FILE, the loop gets a policy that lets every tool
    run, so the tests of stage 1's mechanics are not about policy.

    The loop has no terminal, so a call the policy sends to a person is
    refused. With tty set to a list of answers, the loop gets a terminal of
    its own (a pseudo-terminal, which a program cannot tell from a real one).
    Each time a question appears on it, the next answer is typed, followed by
    Enter. typed_early is typed before the loop starts, as if someone pressed
    keys while the model was working.
    """
    env = dict(env or {})
    scratch = Path(tempfile.mkdtemp())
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
                if k not in ("LLM_API_KEY", "LLM_REASONING_EFFORT", "TOOLS_DIR", "POLICY_FILE", "MAX_STEPS")}
    full_env.update({"LLM_BASE_URL": url, "LLM_MODEL": "fake", **env})
    # The loop starts in a session of its own (start_new_session), which has
    # no terminal. For a test that wants one, a pseudo-terminal is made and
    # attached to that session before the loop starts (TIOCSCTTY).
    master = slave = None
    setup = None
    if tty is not None:
        master, slave = os.openpty()
        setup = lambda: fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
        os.write(master, typed_early.encode())
    # Run the loop as a separate program, the way a reader would, and collect
    # its output, error output and exit code. Stop the fake afterwards,
    # whatever happened ("finally").
    shown = []
    try:
        proc = subprocess.Popen([sys.executable, str(LOOP)] + ([request] if args is None else args),
                                cwd=work, env=full_env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True, preexec_fn=setup,
                                pass_fds=(slave,) if slave is not None else ())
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
        shutil.rmtree(scratch, ignore_errors=True)
    r = Run()
    r.rc, r.out, r.err, r.requests, r.work = proc.returncode, out, err, requests, Path(work)
    r.tty = "".join(shown)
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
                os.write(master, ((answers.pop(0) if answers else "") + "\n").encode())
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
        self.assertEqual([m["tool_call_id"] for m in results], ["call_1", "call_2", "call_3"])
        # read_file saw what edit_file changed, which write_file created.
        self.assertEqual(results[2]["content"], "exit 0\ntwo")
        self.assertEqual(len([l for l in r.err.splitlines() if l.startswith("+ ")]), 3)


class TestUnknownTool(LoopTest):
    """3. A call to a tool that does not exist is refused, and the model is told."""

    def test_refused(self):
        r = self.run_loop("unknown_tool")
        self.assertEqual(r.rc, 0, r.err)
        (result,) = tool_results(r, 1)
        self.assertEqual(result["tool_call_id"], "call_1")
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
        self.assertEqual([m["tool_call_id"] for m in results], ["call_1", "call_2", "call_3", "call_4"])
        self.assertTrue(all(m["content"].startswith("error: there is no tool named") for m in results[:3]))
        self.assertEqual(results[3]["content"], "exit 0\nno-id")
        # The reply kept in the conversation carries the same ids.
        kept = r.requests[1]["body"]["messages"][1]["tool_calls"]
        self.assertEqual([c["id"] for c in kept], ["call_1", "call_2", "call_3", "call_4"])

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
    """16. The step limit: the loop stops after MAX_STEPS calls to the model."""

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
        for value in ("0", "-1", "ten", "2.5", "", "\u00b2"):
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


# Run every test when this file is run as a program. verbosity=2 prints one
# line per test.
if __name__ == "__main__":
    unittest.main(verbosity=2)
