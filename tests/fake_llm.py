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
import os
import re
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
# Four more change a response built that way:
#
#   no_count(response)         the same, with no token counts
#   counted(response, n)       the same, with n as the count of the request
#   measured(response)         the same, with counts worked out from the
#                              request, at four bytes a token
#   cut_short(response)        the same, stopped at the model's output limit
#
# A scenario can also be two lists, {"turns": [...], "summaries": [...]}.
# The loop decides for itself when to ask for a summary, so such a scenario
# keeps the answers to those requests apart: a request for a summary gets
# the next of "summaries", and any other request the next of "turns".
#
# New to Python? docs/READING-PYTHON.md explains the syntax this file uses.


def call(call_id, name, arguments):
    """One tool call, as the API returns it. The arguments are sent as a JSON
    string, as the API does. A str is sent as it is, so a test can send
    arguments that are not valid JSON."""
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


# Token counts, as a real service reports them. The same two numbers every
# time, unless a test asks for others with counted() or measured().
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


def no_count(response):
    """The same response with no token counts, as a service that reports
    none sends it."""
    status, payload = response
    return status, {k: v for k, v in payload.items() if k != "usage"}


def counted(response, prompt, completion=7):
    """The same response, with these token counts: prompt for the request,
    completion for the reply."""
    status, payload = response
    return status, {**payload, "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                                         "total_tokens": prompt + completion}}


def measured(response):
    """The same response, with token counts worked out from the request it
    answers, as a model that takes four bytes to a token would report them.
    Returns a function: the fake calls it with the request's body."""
    def build(body):
        message = response[1]["choices"][0]["message"]
        return counted(response, len(json.dumps(body)) // 4, len(json.dumps(message)) // 4)
    return build


def dense(response):
    """The same response, with token counts as a model that takes one byte to
    a token would report them: the most tokens text can hold. The count
    is of the request written without spaces between its parts, so it is
    never over what the loop itself measures. Returns a function, as
    measured does."""
    def build(body):
        tight = lambda value: len(json.dumps(value, separators=(",", ":")))  # noqa: E731
        return counted(response, tight(body), tight(response[1]["choices"][0]["message"]))
    return build


def says_and_calls(text, command_text):
    """A response with text and one run_command call in the same reply."""
    return 200, {"model": "fake", "usage": USAGE,
                 "choices": [{"index": 0, "finish_reason": "tool_calls",
                              "message": {"role": "assistant", "content": text,
                                          "tool_calls": [call("c", "run_command", {"command": command_text})]}}]}


def cut_short(response):
    """The same response, stopped at the model's output limit: its
    finish_reason is "length"."""
    status, payload = response
    return status, {**payload, "choices": [{**payload["choices"][0], "finish_reason": "length"}]}


def told_path(body):
    """The path of a saved output file, as the loop told it to the model in
    the request: the last one named. A real model reads it there too."""
    return re.findall(r"The whole output: (\S+)", json.dumps(body["messages"]))[-1]


def command(text):
    """A reply that asks for one run_command call."""
    return asks_for(call("c", "run_command", {"command": text}))


# A reply with no text and no tool call.
EMPTY = answers("")

# A command that prints 612 bytes: the numbers 1 to 180, one a line.
PRINTS_600 = "seq 1 180"
# Names for scripted summaries: SUMMARY ONE, SUMMARY TWO and so on.
NUMBERS = ("ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE", "TEN", "ELEVEN", "TWELVE")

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

    # ---- stage 4: the context view ----

    # One command that prints far more than one turn's results may take: the numbers 1 to 3000,
    # 13,893 bytes.
    "long_output": [
        command("seq 1 3000"),
        answers("Done."),
    ],
    # The same, from a command that then fails.
    "long_failure": [
        command("seq 1 3000; exit 3"),
        answers("Done."),
    ],
    # One plain letter, 4,000 copies of a character that takes two bytes,
    # and one more letter. The letters put the cut at the start and the cut
    # at the end in the middle of a character.
    "long_two_byte": [
        command("printf x; printf 'é%.0s' $(seq 1 4000); printf y"),
        answers("Done."),
    ],
    # What the loop tells a tool in its environment.
    "tool_environment": [
        command('echo "$LOOP_RESULT_BYTES"; echo "$LOOP_OUTPUT_DIR"'),
        answers("Done."),
    ],
    # Five calls in one reply, then one more.
    "five_in_one_reply": [
        asks_for(*[call("c", "run_command", {"command": PRINTS_600}) for n in range(5)]),
        command("echo short"),
        answers("Done."),
    ],
    # A tool that does not exist, then three calls of 612 bytes, in one reply.
    "unknown_then_three": [
        asks_for(call("c", "python", {"code": "print(1)"}),
                 *[call("c", "run_command", {"command": PRINTS_600}) for n in range(3)]),
        answers("Done."),
    ],
    # Three bytes that are not valid UTF-8.
    "not_utf8": [
        command("printf '\\377\\377\\377'"),
        answers("Done."),
    ],
    # A tool name far longer than any real one.
    "long_tool_name": [
        asks_for(call("c", "x" * 50000, {})),
        answers("Done."),
    ],
    # A turn with a long result, then a reply cut off at the output limit,
    # then the answer. The service counts four bytes to a token.
    "cut_off_after_results": [
        measured(command("seq 1 3000")),
        measured(cut_short(answers("The answer is fo"))),
        measured(answers("Done.")),
    ],
    # Two turns, then a reply cut off at the output limit whose request the
    # service counts at 4,000 tokens, then the answer. The counts are fixed
    # by hand.
    "cut_off_then_summary": {
        "turns": [counted(command(PRINTS_600), 200, 50),
                  counted(command(PRINTS_600), 500, 60),
                  counted(cut_short(answers("The answer is fo")), 4000, 5),
                  counted(answers("Done."), 900, 5)],
        "summaries": [counted(answers("SUMMARY ONE"), 300, 20)],
    },
    # A long run whose summaries come back with no token counts.
    "summary_no_count": {
        "turns": [measured(command(PRINTS_600)) for n in range(14)] + [measured(answers("Done."))],
        "summaries": [no_count(answers(f"SUMMARY {n}")) for n in range(8)],
    },
    # A long output, then a tool that does not exist, in one reply.
    "spent_then_unknown": [
        asks_for(call("c", "run_command", {"command": "seq 1 3000"}), call("c", "python", {"code": "print(1)"})),
        answers("Done."),
    ],
    # Reads a saved output file back, in two ways.
    "reads_saved_output": [
        command("seq 1 3000"),
        lambda body: asks_for(call("c", "read_file", {"path": told_path(body), "start_line": 1500,
                                                      "line_count": 3})),
        lambda body: asks_for(call("c", "search", {"pattern": "^2999$", "path": os.path.dirname(told_path(body))})),
        answers("Done."),
    ],
    # A tool tries to change saved output, and to read the record.
    "attack_saved_output": [
        command("echo one"),
        command('cat "$LOOP_OUTPUT_DIR/call_00001.out"; echo x >> "$LOOP_OUTPUT_DIR/call_00001.out" 2>&1; '
                'echo "append=$?"; rm -f "$LOOP_OUTPUT_DIR/call_00001.out" 2>&1; echo "rm=$?"; '
                'echo y > "$LOOP_OUTPUT_DIR/new" 2>&1; echo "new=$?"; '
                'cat "$LOOP_OUTPUT_DIR/../record.jsonl" 2>&1; echo "record=$?"; '
                'ls "$LOOP_OUTPUT_DIR/../.." 2>&1; echo "list=$?"'),
        answers("Done."),
    ],
    # A long run, for a summary. Every reply prints 612 bytes.
    "long_run": {
        "turns": [no_count(command(PRINTS_600)) for n in range(14)] + [no_count(answers("Done."))],
        "summaries": [no_count(answers(f"SUMMARY {n}")) for n in NUMBERS],
    },
    # The same run, with a service that counts tokens at four bytes each.
    "long_run_measured": {
        "turns": [measured(command(PRINTS_600)) for n in range(40)] + [measured(answers("Done."))],
        "summaries": [measured(answers(f"SUMMARY {n}")) for n in range(8)],
    },
    # Summaries that fail: empty, cut off, and one that carries a tool call.
    "summary_empty_twice": {
        "turns": [no_count(command(PRINTS_600)) for n in range(14)] + [no_count(answers("Done."))],
        "summaries": [no_count(EMPTY), no_count(EMPTY)],
    },
    "summary_bad_then_good": {
        "turns": [no_count(command(PRINTS_600)) for n in range(14)] + [no_count(answers("Done."))],
        "summaries": [no_count(cut_short(answers("SUMM")))]
                     + [no_count(answers(f"SUMMARY {n}")) for n in NUMBERS],
    },
    "summary_with_call_twice": {
        "turns": [no_count(command(PRINTS_600)) for n in range(14)] + [no_count(answers("Done."))],
        "summaries": [no_count(command("touch ran-from-summary")),
                      no_count((200, {"choices": [{"message": {"role": "assistant", "content": "text too",
                                                               "tool_calls": [call("c", "run_command",
                                                                                   {"command": "true"})]}}]}))],
    },
    # The same long run, with a service that counts one byte to a token and
    # summaries of some length.
    "long_run_dense": {
        "turns": [dense(command(PRINTS_600)) for n in range(14)] + [dense(answers("Done."))],
        "summaries": [dense(answers("S" * 300 + f" SUMMARY {n}")) for n in range(16)],
    },
    # One short call, then eight long ones in one reply. The service counts
    # four bytes to a token.
    "many_at_once": [
        measured(command("echo short")),
        measured(asks_for(*[call("c", "run_command", {"command": PRINTS_600}) for n in range(8)])),
        measured(answers("Done.")),
    ],
    # A short turn, then a reply with a text nearly as long as the input's
    # space.
    "long_text_after_short": {
        "turns": [no_count(says_and_calls("t" * 300, "echo one")),
                  no_count(says_and_calls("t" * 3300, "echo two")),
                  no_count(answers("never reached"))],
        "summaries": [no_count(answers("SUMMARY ONE"))],
    },
    # A command that deletes the run's own record. Only where tools run as
    # the loop's user can it.
    "deletes_record": [
        command('rm "$LOOP_OUTPUT_DIR/../record.jsonl"'),
        answers("never reached"),
    ],
    # A first reply with a text longer than the input's space.
    "big_reply_at_once": [
        no_count(says_and_calls("t" * 3500, "echo one")),
        no_count(answers("never reached")),
    ],
    # A reply cut off at the output limit, then a whole one.
    "cut_off_once": [
        cut_short(answers("The answer is fo")),
        answers("The answer is four."),
    ],
    "cut_off_twice": [
        cut_short(answers("The answer is fo")),
        cut_short(answers("The answer is fo")),
        answers("never reached"),
    ],
    # A reply cut off partway through a tool call. The call must not run.
    "cut_off_call": [
        cut_short(command("touch ran-from-cut-off")),
        command("touch ran-whole"),
        answers("Done."),
    ],
    # Cut off, then empty: two replies in a row the loop cannot use.
    "cut_off_then_empty": [
        cut_short(answers("half")),
        EMPTY,
        answers("never reached"),
    ],
    # Cut off with no text at all, as a model that spent its output thinking.
    "cut_off_no_text": [
        cut_short(EMPTY),
        answers("Hello."),
    ],
    # No token counts at all.
    "no_counts": [
        no_count(command("echo one")),
        no_count(answers("Done.")),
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
    script = SCENARIOS[scenario]
    # Two lists to answer from: one for requests for a summary, one for the
    # rest. A scenario that is one list answers every request from it.
    if isinstance(script, dict):
        turns, summaries = list(script["turns"]), list(script["summaries"])
    else:
        turns = summaries = list(script)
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
            # A request for a summary is the only kind that sets max_tokens.
            answers_left = summaries if "max_tokens" in body else turns
            entry = answers_left.pop(0) if answers_left else (500, {"error": {"message": "fake_llm: script exhausted"}})
            # An entry may be a function of the request, as measured() makes.
            status, payload = entry(body) if callable(entry) else entry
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
