# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""The LLM.

Send one request to the service and read what comes back: the reply's text,
its tool calls, whether it was cut off, and the service's token counts.

What goes into a request, and its body, are built in context.py.

loop.py is the program. Start there.
"""
import http.client
import json
import sys
import urllib.error
import urllib.request

from config import API_KEY, BASE_URL
from state import TOLD
from record import end_run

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
#      {"id": "call_dtjpppvw", "type": "function",
#       "function": {"name": "write_file",
#                    "arguments": "{\"path\": \"fib.py\", \"content\": \"...\"}"}},
#      {"id": "call_k3m9x2ab", "type": "function",
#       "function": {"name": "run_command",
#                    "arguments": "{\"command\": \"python3 fib.py\"}"}}]}
#
# The arguments arrive as JSON written inside a string, so the loop has to
# unpack them, and they may not unpack. The ids are the service's, usually
# random letters. The loop replaces each with a number of its own, counted
# through the run: call_00001, call_00002. It answers every call with a
# message tagged with the id of the call it answers:
#
#   {"role": "tool", "tool_call_id": "call_00002",
#    "content": "exit 0\n0 1 1 2 3 5 8 13 21 34"}
#
# A reply with text and no "tool_calls", and that was not cut off, is the
# model's final answer.


# ---------------------------------------------------------------- the LLM

def ask_model(body):
    """Send one request to the LLM. body is the request's body, as a
    dictionary. Returns (response, reply): the whole response as it arrived,
    and the model's reply, which is the message at .choices[0].message of
    the response. The server keeps no state between calls, so every call
    carries everything. Ends the run (exit 1) if the request fails."""
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    try:
        # Build the request, send it and read the whole response as text.
        # json.dumps turns the body into JSON text. "with" closes the
        # connection when its block ends.
        request = urllib.request.Request(f"{BASE_URL}/chat/completions", method="POST",
                                         data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(request) as response:
            text = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        # The service answered with an error status. Its body usually says why.
        end_run("request failed", 1, f"request failed: HTTP {e.code}: {e.read().decode('utf-8', 'replace')}")
    except (urllib.error.URLError, OSError) as e:
        end_run("request failed", 1, f"request failed: {getattr(e, 'reason', e)}")
    except (http.client.HTTPException, ValueError) as e:
        # A response that is not valid HTTP, one cut short, or a base URL
        # that is not a URL.
        end_run("request failed", 1, f"request failed: {type(e).__name__}: {e}")
    try:
        # Parse the response and take the model's message out of it. If any
        # step fails, the response is not what the API promises.
        response = json.loads(text)
        reply = response["choices"][0]["message"]
        if not isinstance(reply, dict):
            raise TypeError
    except (ValueError, KeyError, IndexError, TypeError):
        end_run("request failed", 1, f"request failed: no message in the response: {text}")
    return response, reply


def count(response, name):
    """One of the token counts in a response, or None if it is not there.
    name is "prompt_tokens", the service's count of the request, or
    "completion_tokens", its count of the reply."""
    usage = response.get("usage") if isinstance(response, dict) else None
    value = usage.get(name) if isinstance(usage, dict) else None
    # True and False count as whole numbers in Python, so they are excluded.
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def say_if_no_count(response):
    """Say once, on standard error, that the service reports no token
    counts. The loop then sizes everything by bytes."""
    if TOLD["no_count"]:
        return
    if count(response, "prompt_tokens") is None or count(response, "completion_tokens") is None:
        TOLD["no_count"] = True
        print("loop.py: the service reported no token count, so the loop sizes requests by their "
              "bytes alone and can use only a part of the window", file=sys.stderr, flush=True)


def cut_off(response):
    """True if the model stopped because it reached its output limit or ran
    out of window. The response says so: finish_reason is "length"."""
    try:
        return response["choices"][0].get("finish_reason") == "length"
    except (KeyError, IndexError, TypeError, AttributeError):
        return False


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


def tidy_calls(calls, seen):
    """The tool calls of a reply, as a list of call objects, each with an id
    the loop gives it. seen is how many calls this run has had before this
    reply.

    The loop numbers the calls of a run as they arrive: call_00001,
    call_00002 and so on. A service sends an id of its own with each call,
    usually random letters, such as call_dtjpppvw. The loop does not use it,
    for two reasons. The loop's ids cannot repeat within a run, whatever the
    service sends, and the record uses the id to tie together every line
    about one call. A number also shows the order the calls came in. The
    service's id is not lost: the record keeps the reply as it arrived.

    A model can send a malformed reply. Rather than crash, the loop makes
    every call something it can check, so that a malformed call is reported
    back to the model as an error it can correct."""
    if not calls:
        return []
    if not isinstance(calls, list):
        calls = [calls]
    tidy = []
    for n, call in enumerate(calls, seen + 1):
        # Copy the call, so the reply as it arrived is left alone. A call that
        # is not a dictionary becomes an empty call, which fails the check.
        call = dict(call) if isinstance(call, dict) else {"type": "function", "function": {}}
        # {n:05d} writes the number with five digits, zeros in front, so the
        # ids line up in a listing and sort in the order the calls came.
        call["id"] = f"call_{n:05d}"
        tidy.append(call)
    return tidy
