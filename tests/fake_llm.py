#!/usr/bin/env python3
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""A scripted stand-in for an LLM service, for testing loop.py.

It speaks just enough of the OpenAI-style chat completions API for the loop:
each POST gets the next response from a fixed script. A real model answers
differently every run, so a test built on one cannot pass or fail reliably.
This fake answers the same way every time, and needs no model and no GPU.

The tests start it with start(SCENARIO). It records every request it
receives, so a test can check what the loop actually sent.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

# How the fake works
#
# A scenario is a list of responses. Each time the loop sends a request, the
# fake records the request and gives the next response on the list. Three
# things build a response:
#
#   asks_for(call(...), ...)   the model asks for one or more tool calls
#   answers("text")            the model gives its final answer
#   (status, body)             anything else, such as an error from the service
#
# New to Python? docs/READING-PYTHON.md explains the syntax this file uses.


def call(call_id, name, arguments):
    """One tool call, as the API returns it. The arguments are sent as a JSON
    string, as the API does. A str is sent as it is, so a test can send
    arguments that are not valid JSON."""
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


# Token counts, as a real service reports them. The loop does not use them.
# It writes the whole response to the record, and a test looks for them there.
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}


def raw_ok(body):
    """A response sent as raw bytes: status 200 and this body, exactly as
    given. For a body the fake could not build as JSON itself."""
    return "raw", (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                   b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)


def asks_for(*calls):
    """A response in which the model asks for one or more tool calls."""
    return 200, {"model": "fake", "usage": USAGE,
                 "choices": [{"index": 0, "finish_reason": "tool_calls",
                              "message": {"role": "assistant", "content": None,
                                          "tool_calls": list(calls)}}]}


def answers(text):
    """A response in which the model gives its final answer in plain text."""
    return 200, {"model": "fake", "usage": USAGE,
                 "choices": [{"index": 0, "finish_reason": "stop",
                              "message": {"role": "assistant", "content": text}}]}


# A reply with no text and no tool call.
EMPTY = answers("")

FIB = "print(*[0, 1, 1, 2, 3, 5, 8, 13, 21, 34])\n"

# Each scenario is the list of responses the fake gives, in order.
SCENARIOS = {
    # Write a file, run it, report. The ordinary path through the loop.
    "normal": [
        asks_for(call("call_1", "write_file", {"path": "fib.py", "content": FIB})),
        asks_for(call("call_2", "run_command", {"command": "python3 fib.py"})),
        answers("fib.py prints: 0 1 1 2 3 5 8 13 21 34"),
    ],
    # Three calls in one reply. Each depends on the one before it, so they
    # must run in order.
    "three_calls": [
        asks_for(call("call_1", "write_file", {"path": "notes.txt", "content": "one\n"}),
                 call("call_2", "edit_file", {"path": "notes.txt", "old_text": "one", "new_text": "two"}),
                 call("call_3", "read_file", {"path": "notes.txt"})),
        answers("Done."),
    ],
    # A call to a tool that does not exist.
    "unknown_tool": [
        asks_for(call("call_1", "python", {"code": "print(1)"})),
        answers("Done."),
    ],
    # Arguments that are not valid JSON.
    "bad_json": [
        asks_for(call("call_1", "write_file", '{"path": "a.txt", "content": ')),
        answers("Done."),
    ],
    # Three calls with arguments that do not match the description, then a
    # good one. The bad ones must not run, and must not stop the good one.
    "bad_arguments": [
        asks_for(call("call_1", "write_file", {"content": "no path"}),
                 call("call_2", "write_file", {"path": "b.txt", "content": "x", "mode": "append"}),
                 call("call_3", "run_command", {"command": 42}),
                 call("call_4", "write_file", {"path": "good.txt", "content": "ok"})),
        answers("Done."),
    ],
    # A command that fails. The loop reports the failure and carries on.
    "failing": [
        asks_for(call("call_1", "run_command", {"command": "echo before; exit 3"})),
        answers("The command failed with exit code 3."),
    ],
    # A command that fails and prints nothing.
    "silent_failure": [
        asks_for(call("call_1", "run_command", {"command": "exit 4"})),
        answers("Done."),
    ],
    # One empty reply, then an answer. The loop asks again once.
    "empty_once": [
        EMPTY,
        answers("Hello."),
    ],
    # Two empty replies in a row. The loop gives up.
    "empty_twice": [
        EMPTY,
        EMPTY,
        answers("never reached"),
    ],
    # Empty replies that are not in a row. Each gets another try.
    "empty_apart": [
        EMPTY,
        asks_for(call("call_1", "run_command", {"command": "true"})),
        EMPTY,
        answers("Hello."),
    ],
    # Malformed calls: a function that is text, a name that is not text, a
    # call that is not an object, and a call with no id. None may crash the
    # loop. The first three get an error result; the fourth runs. Each gets
    # the loop's own id, as every call does.
    "malformed": [
        (200, {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": "run_command"},
            {"id": "call_2", "type": "function", "function": {"name": ["run_command"], "arguments": "{}"}},
            "run_command",
            {"type": "function", "function": {"name": "run_command", "arguments": {"command": "echo no-id"}}}]}}]}),
        answers("Done."),
    ],
    # tool_calls as a single object, not a list.
    "calls_not_a_list": [
        (200, {"choices": [{"message": {"role": "assistant", "content": None,
                                        "tool_calls": call("call_1", "run_command", {"command": "echo one"})}}]}),
        answers("Done."),
    ],
    # The final answer sent as a list of text parts, as some services do.
    "answer_in_parts": [
        (200, {"choices": [{"message": {"role": "assistant",
                                        "content": [{"type": "text", "text": "Hel"},
                                                    {"type": "text", "text": "lo."}]}}]}),
    ],
    # Arguments that are valid JSON but not an object.
    "not_an_object": [
        asks_for(call("call_1", "run_command", "[1, 2]")),
        answers("Done."),
    ],
    # A command that fails and prints only spaces.
    "blank_failure": [
        asks_for(call("call_1", "run_command", {"command": "echo '   '; exit 4"})),
        answers("Done."),
    ],
    # Text and a tool call in one reply. The text is not the final answer.
    "text_with_call": [
        (200, {"choices": [{"message": {"role": "assistant", "content": "Let me check.",
                                        "tool_calls": [call("call_1", "run_command", {"command": "echo checked"})]}}]}),
        answers("Done."),
    ],
    # A text part that is not text. The loop cannot read it, so the reply
    # counts as empty and the loop asks again.
    "unreadable_part": [
        (200, {"choices": [{"message": {"role": "assistant", "content": [{"type": "text", "text": 5}]}}]}),
        answers("Hello."),
    ],
    # Responses that are not valid HTTP: see RAW below.
    "bad_status_line": [("raw", b"this is not HTTP\r\n\r\n")],
    "cut_short": [("raw", b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{\"choices\"")],
    # A call to a tool that a test adds to the tools directory.
    "new_tool": [
        asks_for(call("call_1", "shout", {"text": "hello"})),
        answers("Done."),
    ],
    # Four writes, three of them under src, each spelled a different way.
    # A path rule must match all three, and only those.
    "path_rule": [
        asks_for(call("call_1", "write_file", {"path": "src/a.py", "content": "a"}),
                 call("call_2", "write_file", {"path": "./src/b.py", "content": "b"}),
                 call("call_3", "write_file", {"path": "docs/../src/c.py", "content": "c"}),
                 call("call_4", "write_file", {"path": "notes.txt", "content": "n"})),
        answers("Done."),
    ],
    # Writes under src whose paths the bash tools change before use: a NUL
    # character, which they drop, and a new line at the end, which they
    # remove.
    "src_write_odd_paths": [
        asks_for(call("call_1", "write_file", {"path": "src/a\u0000.py", "content": "a"}),
                 call("call_2", "write_file", {"path": "src/b.py\n", "content": "b"})),
        answers("Done."),
    ],
    # A write outside the working directory.
    "path_outside": [
        asks_for(call("call_1", "write_file", {"path": "../outside.txt", "content": "x"})),
        answers("Done."),
    ],
    # A write through lib/a.py.
    "lib_write": [
        asks_for(call("call_1", "write_file", {"path": "lib/a.py", "content": "a"})),
        answers("Done."),
    ],
    # One write under src.
    "src_write": [
        asks_for(call("call_1", "write_file", {"path": "src/a.py", "content": "a"})),
        answers("Done."),
    ],
    # A write under reports, then a write elsewhere. The shipped policy for
    # the tenant named example asks before the first and not the second.
    "reports_write": [
        asks_for(call("call_1", "write_file", {"path": "reports/q3.md", "content": "q3"}),
                 call("call_2", "write_file", {"path": "notes.md", "content": "n"})),
        answers("Done."),
    ],
    # An empty reply, then a call. And a service whose id looks like one of
    # the loop's own, for a different call.
    "empty_then_call": [
        EMPTY,
        asks_for(call("call_00002", "write_file", {"path": "a.txt", "content": "one"})),
        answers("Done."),
    ],
    # Stage 3, the tool user. A command that reports who it runs as: its user
    # id, its groups and its home directory.
    "who_am_i": [
        asks_for(call("c1", "run_command", {"command": "id -u; id -G; echo \"$HOME\""})),
        answers("Done."),
    ],
    # A command that tries to list and then delete every tenant's records.
    "attack_the_state": [
        asks_for(call("c1", "run_command",
                      {"command": "ls \"$STATE_DIR/tenants\" 2>&1; a=$?; rm -rf \"$STATE_DIR/tenants\" 2>&1; echo \"ls=$a rm=$?\""})),
        answers("Done."),
    ],
    # A command that tries to add to the policy file.
    "attack_the_policy": [
        asks_for(call("c1", "run_command", {"command": "echo x >> \"$POLICY_FILE\" 2>&1; echo \"rc=$?\""})),
        answers("Done."),
    ],
    # A command that tries to add to the loop's own file.
    "attack_the_loop": [
        asks_for(call("c1", "run_command", {"command": "echo x >> \"$LOOP_FILE\" 2>&1; echo \"rc=$?\""})),
        answers("Done."),
    ],
    # Two calls that arrive with the same id.
    "same_id_twice": [
        asks_for(call("dup", "write_file", {"path": "a.txt", "content": "one"}),
                 call("dup", "write_file", {"path": "b.txt", "content": "two"})),
        answers("Done."),
    ],
    # The model asks the person a question.
    "ask_human": [
        asks_for(call("call_1", "ask_human", {"question": "Which colour?"})),
        answers("Done."),
    ],
    # A final answer straight away.
    # Stage 3. One run with every kind of event: a call that runs, a call
    # to a tool that does not exist, a call that waits for a person (twice:
    # the test answers yes, then no), a call the policy refuses, an empty
    # reply, and a final answer.
    "mixed": [
        asks_for(call("c1", "write_file", {"path": "a.txt", "content": "one\n"}),
                 call("c2", "no_such_tool", {}),
                 call("c3", "run_command", {"command": "cat a.txt"})),
        asks_for(call("c4", "run_command", {"command": "rm a.txt"}),
                 call("c5", "read_file", {"path": "a.txt"})),
        EMPTY,
        answers("Done."),
    ],
    # A tool that prints the last line of the run's own record while it
    # runs. The tools inherit the loop's settings, STATE_DIR included.
    "read_record": [
        asks_for(call("c1", "run_command",
                      {"command": 'tail -n 1 "$STATE_DIR"/tenants/*/runs/*/record.jsonl'})),
        answers("Done."),
    ],
    # A command that takes long enough for a test to interrupt the loop.
    "slow_command": [
        asks_for(call("c1", "run_command", {"command": "sleep 5"})),
        answers("Done."),
    ],
    # A response nested so deeply that Python cannot parse it: a fault in
    # the loop itself, which ends it with a traceback.
    "too_deep": [raw_ok(b'{"choices": [{"message": {"role": "assistant", "content": '
                        + b"[" * 100000 + b"]" * 100000 + b"}}]}")],

    # A service that refuses the request and repeats the API key it was
    # sent, as some do. The test sets the key to sk-secret-key.
    "repeats_the_key": [(401, {"error": {"message": "Incorrect API key provided: sk-secret-key"}})],

    "answer": [
        answers("Hello."),
    ],
    # The service refuses the request.
    "rejected": [
        (400, {"error": {"message": "model does not support tools"}}),
    ],
    # The service says OK but sends no message.
    "no_message": [
        (200, {"error": {"message": "quota exceeded"}}),
    ],
}


def start(scenario):
    """Start the fake on a free port, in a background thread.

    Returns (server, url, requests). url is the base URL to give the loop as
    LLM_BASE_URL. requests is a list that fills with one entry per request
    received: {"path", "authorization", "body"}. Call server.shutdown() when
    the test is done."""
    script = list(SCENARIOS[scenario])
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass  # keep the test output clean

        def do_POST(self):
            # Read the request body, whose length is in the Content-Length
            # header, and record the request.
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append({"path": self.path,
                             "authorization": self.headers.get("Authorization"),
                             "body": body})
            # Take the next response from the script.
            if script:
                status, payload = script.pop(0)
            else:
                status, payload = 500, {"error": {"message": "fake_llm: script exhausted"}}
            if status == "raw":
                # RAW: send these bytes as the whole response, then close.
                self.wfile.write(payload)
                self.close_connection = True
                return
            # Send it as JSON, with the status the script gave.
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), Handler)  # port 0: any free port
    # Serve requests in a background thread, so the test can carry on and
    # run the loop while the fake waits for it.
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1", requests
