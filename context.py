# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""What the model is sent.

Every call's arguments and output are saved whole as files, and the model
is shown a result that fits its allocation. Before each request the loop
builds the view from the record, works out how big it is, and asks the
model for a summary when the history has outgrown its allocation.

Sending the request is in model.py.

loop.py is the program. Start there.
"""
import json
import os
import signal
import sys
import time

from config import MODEL, REASONING_EFFORT, STOP_SIGNALS
from state import AS_TOOL_USER, CONTEXT, RECORD, RUN
from shutdown import die
from record import end_run, record, sync_dir
from model import ask_model, count, cut_off, reply_text, say_if_no_count


# ---------------------------------------------------------------- saved output

# What saved output looks like
#
# Two files for every call, in the run's output directory, named by the
# call's id:
#
#   call_00007.args   the call's arguments, as the model sent them
#   call_00007.out    what the tool printed, byte for byte. For a call that
#                     did not run, the error the model was given.
#
# The model is shown only part of a long result. The whole is here, where
# the model can find it with search and read it in pieces with read_file.
# A tool in a container can read these files and cannot change them: the
# directory is mounted read-only in its container, and only in the
# containers of the tools that asked for it.
#
# The files are part of what the loop records. A file is on disk before the
# line in the record that names it, and a file that cannot be written stops
# the loop (exit 5), as a record that cannot be written does.

def save_failed(error):
    """A saved file could not be written. Write nothing more, and stop."""
    RECORD["broken"] = True
    die(5, f"a saved file could not be written ({error.strerror or error}). Stopping.")


def open_saved(name, again=False):
    """Create one file in the run's output directory, for writing, and
    return its file descriptor. The file must not exist yet (O_EXCL).

    again=True is for a resumed run, which may find the file a stopped start
    left behind. It is then opened as it is and emptied (O_TRUNC).
    """
    mode = 0o644 if AS_TOOL_USER else 0o600
    how = os.O_TRUNC if again else os.O_EXCL
    try:
        fd = os.open(RUN["output_dir"] / name, os.O_WRONLY | os.O_CREAT | how, mode)
        # Set the mode exactly: the system may have removed bits from it.
        os.fchmod(fd, mode)
        return fd
    except OSError as e:
        save_failed(e)


def write_saved(fd, data):
    """Write all of data to a saved file. os.write may take only part of a
    large piece, so it is called until nothing is left."""
    try:
        while data:
            data = data[os.write(fd, data):]
    except OSError as e:
        save_failed(e)


def close_saved(fd):
    """Put a saved file on disk, with its name, and close it."""
    try:
        os.fsync(fd)
        os.close(fd)
        sync_dir(RUN["output_dir"])
    except OSError as e:
        save_failed(e)


def save(name, data, again=False):
    """Save data as one file in the run's output directory, and return only
    when it is on disk. The stop signals are held back meanwhile, as they are
    while a line of the record is written."""
    held_before = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        fd = open_saved(name, again)
        write_saved(fd, data)
        close_saved(fd)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held_before)


def saved_path(name):
    """The full path of a saved file, as the model is told it."""
    return str(RUN["output_dir"] / name)


def to_bytes(text):
    """Text as UTF-8 bytes. A character that cannot be written as UTF-8 (a
    rare fault in a model's reply) becomes a question mark."""
    return text.encode("utf-8", "replace")


def cut_end(data):
    """data, shortened by up to three bytes so that it does not end partway
    through a character. In UTF-8 a character takes one to four bytes: a
    first byte that says how many, then bytes that all start with the bits
    10."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte & 0xC0 != 0x80:  # not one of the following bytes: a first byte
            needs = 1 if byte < 0x80 else 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
            return data if back >= needs else data[:-back]
    return data


def cut_start(data):
    """data, without up to three leading bytes that are the rest of a
    character whose first byte was cut away."""
    skip = 0
    while skip < min(3, len(data)) and data[skip] & 0xC0 == 0x80:
        skip += 1
    return data[skip:]


def as_text(data):
    """Bytes as text for the conversation. A byte that is not valid UTF-8
    becomes a question mark, at most one for each such byte, so the text is
    never longer than the bytes it came from."""
    return bytes(data).decode("utf-8", "replace").replace("\ufffd", "?")


def shown_result(first, last, total, name, room, exit_code=None):
    """What the model is shown of one result: room bytes of the result or
    fewer, and a line of the loop's own if some of it is left out. Returns
    (text, used): the text, and how many bytes of the result are in it.

    first is the result's first bytes and last is its last bytes, as many
    of each as were kept. total is its whole size. A result that fits in
    the room is shown whole. A longer one is shown as its start and its
    end, half the room each, with one line between them that says how much
    was left out and where the whole is. With no room left, that line is
    all there is.

    Bytes that are not valid UTF-8 are replaced, because the conversation is
    text. See as_text. Trailing new lines are dropped, as the shell's $(...)
    does.
    """
    if total <= room:
        text = as_text(first).rstrip("\n")
        if exit_code not in (None, 0) and not text.strip():
            text = "the tool failed and gave no reason"
        return text, total
    half = room // 2
    start = cut_end(bytes(first[:half]))
    # last[-half:] is the last "half" bytes. With half at 0 it would be all
    # of them, so that case is written out.
    end = cut_start(bytes(last[-half:])) if half else b""
    used = len(start) + len(end)
    if not used:
        return (f"[Not shown: this iteration's results have used their allocation. "
                f"The whole output, {total} bytes: {saved_path(name)}]"), 0
    return (as_text(start).rstrip("\n")
            + f"\n[... {total - used} of {total} bytes left out. The whole output: {saved_path(name)} ...]\n"
            + as_text(end).rstrip("\n")), used


def loop_result(call_id, text, again=False):
    """The result of a call that did not run: an error the loop wrote. It is
    saved as the call's .out file, like any other result. Returns (content,
    exit code, size, stopped): there is no exit code, because no tool ran to
    an exit, and the loop did not stop anything.

    The loop's own messages are short and the model needs them, so they are
    shown whatever is left of the results' allocation, and take nothing
    from it. again=True is for a resumed run: see open_saved.
    """
    data = to_bytes(text)
    save(f"{call_id}.out", data, again)
    whole = CONTEXT["results_bytes"]
    shown, used = shown_result(data[:whole], data[-(whole // 2 or 1):], len(data), f"{call_id}.out", whole)
    return shown, None, len(data), None


# ---------------------------------------------------------------- the view

# What the view is
#
# The record holds everything. The view is what the model is shown of it on
# one iteration: a list of messages, built from the record and from nothing
# else.
#
#   the person's request                         always first, always whole
#   a summary of older steps                     if one has been written
#   every message since, in order                the model's replies, each
#                                                call's result, the loop's notes
#
# One thing shortens it. When the history has outgrown its allocation, a
# summary takes the place of the older steps. The record does not change.
#
# In the code a view is a list of items, one for each message:
#
#   {"seq": 12, "message": {...}}
#
# "seq" is the number of the event the message came from.

def calls_of(message):
    """The tool calls in a message: a list, empty for any message but a
    reply that asked for tools. Every call in it has the id the loop gave."""
    calls = message.get("tool_calls")
    return calls if isinstance(calls, list) else []


def view_of(events):
    """Build the view from the record's events. This follows "Building a
    request from the record" in docs/DESIGN.md."""
    first = events[0]
    # Start with one message: the person's request.
    items = [{"seq": first["seq"], "message": {"role": "user", "content": first["request"]}}]
    for e in events[1:]:
        kind = e["event"]
        # A summary's reply has no message: it is not part of the
        # conversation. The summary arrives with summary_added.
        if kind in ("model_reply", "message_added", "tool_result") and e["message"] is not None:
            items.append({"seq": e["seq"], "message": e["message"]})
        elif kind == "summary_added":
            # Take out every message the summary stands for, and any earlier
            # summary, and put this one right after the request.
            low, high = e["replaces"]
            items = [i for i in items
                     if i is items[0] or not (i.get("summary") or low <= i["seq"] <= high)]
            items.insert(1, {"seq": e["seq"], "message": e["message"], "summary": True})
    return items


def main_body(items, tool_list):
    """The body of the loop's main request to the model, the one each
    iteration sends: the view, the offered tools' descriptions, and how
    much the model should think."""
    body = {"model": MODEL, "messages": [i["message"] for i in items]}
    # Some services reject an empty tool list, so leave it out when the policy
    # offers no tool.
    if tool_list:
        body["tools"] = tool_list
    if REASONING_EFFORT:
        body["reasoning_effort"] = REASONING_EFFORT
    return body


# ---------------------------------------------------------------- sizing a request

# How the loop knows how big the history is
#
# The loop cannot count tokens: every model splits text its own way. The
# service can, and it reports two counts with every reply: how many tokens
# the request held, and how many the reply holds.
#
# The first request of a run holds the static part and nothing else, so the
# service's count of it is the size of the static part. After that:
#
#   history = the service's count of the last request
#             + its count of the reply
#             - the static part
#
# This iteration's tool results are not in that figure. The service has not
# counted them yet, and they have an allocation of their own.
#
# The history's allocation is what the other parts leave:
#
#   the window - the reply's allocation - the results' allocation
#              - the static part
#
# When no tool results are waiting to be sent, the results' allocation is
# the history's too.
#
# Before the service has counted anything, and with a service that reports
# no counts, the loop goes by bytes. A token is at least one byte, so text
# never holds more tokens than it has bytes. English runs to about 4 bytes
# a token, so going by bytes overstates it about four times.
#
# A run can be resumed with another model, or with another window. The
# counts the record holds were then made by a different counter, so the loop
# forgets them at that point and starts again from bytes.

def json_bytes(value):
    """How many bytes a value takes as JSON, the way a request carries it."""
    return len(json.dumps(value).encode())


def counted(events):
    """What the service's counts say about the view these events give.
    Returns (static, history, last_request), or (None, None, None) if the
    service has not counted every main request and every summary since the
    counts began.

    static is the size of the static part in tokens: the service's count of
    the run's first request, or, once the counts have begun again, no more
    than the static part's bytes. history is the size of the history:
    everything after the static part, up to and including the newest reply
    and the loop's notes since, without tool results that are still waiting
    to be sent. last_request is the service's count of the last main
    request.
    """
    static = None
    history = None
    last_request = None
    reply_tokens = 0    # the newest reply the view keeps
    results = 0         # bytes of that reply's tool results
    notes = 0           # bytes of the loop's notes added since that reply
    summary_tokens = 0
    made_by = None      # the model and the window the counts so far are for
    began_again = False
    uncounted = False   # whether a reply since the counts began has no count
    for e in events:
        kind = e["event"]
        if kind in ("run_started", "run_resumed"):
            # Each start records its model and its window. If they differ
            # from the ones before, the counts so far are another counter's.
            now = (e["model"], e["context_window"])
            if made_by is not None and now != made_by:
                static = history = last_request = None
                reply_tokens = results = notes = summary_tokens = 0
                began_again = True
                # A reply the old counter did not count no longer matters.
                uncounted = False
            made_by = now
        elif kind == "model_reply" and e.get("purpose") == "main":
            request, reply = count(e["response"], "prompt_tokens"), count(e["response"], "completion_tokens")
            if request is None or reply is None:
                uncounted = True
                continue
            if static is None:
                # The run's first request holds the static part and nothing
                # else. After the counts began again that is no longer so:
                # the first request counted holds history too. The static
                # part is then taken at its bytes, which never undercount,
                # and never as more than the whole request.
                static = min(request, CONTEXT["static_bytes"]) if began_again else request
            last_request = request
            # A reply the loop did not keep, such as an empty one, is not in
            # the view, so it adds nothing.
            if e["message"] is not None:
                reply_tokens, results, notes = reply, 0, 0
                history = request + reply - static
            else:
                history = request - static
        elif kind == "model_reply" and e.get("purpose") == "summary":
            summary_tokens = count(e["response"], "completion_tokens")
            if summary_tokens is None:
                uncounted = True
                summary_tokens = 0
        elif kind == "tool_result" and e["message"] is not None:
            results += json_bytes(e["message"])
        elif kind == "message_added" and history is not None:
            # A note from the loop to the model. The service has not counted
            # it yet, so it goes in at its bytes.
            notes += json_bytes(e["message"])
            history += json_bytes(e["message"])
        elif kind == "summary_added" and static is not None:
            # The history is now the summary, the newest reply and what
            # followed it. The summary's first line is the loop's.
            own_line = len(to_bytes(str(e["message"]["content"]).split("\n", 1)[0])) + 1
            history = summary_tokens + own_line + reply_tokens + notes
            # A note after the newest results means they are no longer
            # waiting for their own allocation, so they count here, at
            # their bytes.
            if notes:
                history += results
    if uncounted or history is None:
        # A reply came back with no count, or no main request has been
        # counted since the counts began.
        return None, None, None
    return static, history, last_request


def newest_results(items):
    """How many items at the end of the view are tool results: the results
    of the newest reply's calls, which have their own allocation."""
    n = 0
    while n < len(items) - 1 and items[-1 - n]["message"].get("role") == "tool":
        n += 1
    return n


def sizes_of(events, items, body, tool_list):
    """Returns (bytes, static, history, allocation) for a main request:
    the size of its body in bytes, the sizes of its static part and of its
    history in tokens, and the history's allocation.

    With no counts from the service the two sizes are the bytes of those
    parts of the body, which are never fewer than their tokens.

    The history's allocation is what the reply's allocation, the results'
    and the static part leave of the window. When the view does not end
    with tool results, no results are waiting to be counted: the last ones
    are already in the history's figure. The results' allocation is then
    free, and the history has it as well.
    """
    nbytes = json_bytes(body)
    waiting = newest_results(items)
    static, history, last_request = counted(events)
    if static is None:
        static = json_bytes(main_body(items[:1], tool_list))
        history = sum(json_bytes(i["message"]) for i in items[1:len(items) - waiting])
    allocation = CONTEXT["window"] - CONTEXT["reply"] - static - (CONTEXT["results_bytes"] if waiting else 0)
    # A static part larger than the rest of the input leaves nothing.
    return nbytes, static, history, max(0, allocation)


# ---------------------------------------------------------------- the summary

# What a summary replaces
#
# Everything between the person's request and the newest iteration: the
# model's last reply that asked for tools, and the results of those calls.
# The newest iteration stays as it is, because the model has not acted on it
# yet.
#
# The model writes the summary, in a request of its own: the person's
# request and the steps to be replaced, then the instruction, with no tools
# offered. The loop then shows the summary right after the request, in place
# of the steps it stands for.
#
# A summary is the only way the loop shortens history. If the summary fails,
# or the view still does not fit, the run ends.
#
# A request for a summary is a call to the model of another kind than the
# loop's main one. It is not an iteration and is not counted toward the
# iteration limit. It cannot run away: one iteration asks once, and once
# more if that fails.

def older_steps(items):
    """The items a summary would replace, or an empty list if there is
    nothing to summarize."""
    # Where the replies that asked for tools are in the view.
    replies = [index for index, item in enumerate(items) if calls_of(item["message"])]
    # The newest of them stays, with everything after it. A summary never
    # replaces part of a message, and never parts a call from its result.
    boundary = replies[-1] if replies else len(items)
    steps = items[1:boundary]
    # An earlier summary by itself is not something to summarize.
    return steps if any(not i.get("summary") for i in steps) else []


def summarize(events, items, iteration, history, allocation):
    """Ask the model to summarize the older steps, and record the summary.
    iteration is the number of the iteration that needs it. Ends the run
    (exit 6) if there is nothing to summarize, if the request for the
    summary would not fit the window, or if the summary fails twice.
    """
    room = CONTEXT["summary_tokens"]
    older = older_steps(items)
    if not older:
        end_run("view too large", 6, f"stopped: the history holds about {history} tokens, its allocation is "
                                     f"{allocation}, and there are no older steps to summarize")
    # The request: the person's request and the older steps, as the view
    # shows them, then one more message that holds the instruction. No tools
    # are offered, so the model can only write.
    asking = {"seq": None, "message": {"role": "user", "content": CONTEXT["instruction"].strip()}}
    sent = [items[0]] + older + [asking]
    # max_tokens is the most the model may write. See summary_tokens, in
    # divide_window(), in loop.py.
    body = {"model": MODEL, "messages": [i["message"] for i in sent], "max_tokens": room}
    if REASONING_EFFORT:
        body["reasoning_effort"] = REASONING_EFFORT
    # The estimate of this request. The last main request held these same
    # steps, so the service's count of it, plus the instruction's bytes,
    # covers this one. The body's bytes are the other figure.
    nbytes = json_bytes(body)
    estimate = nbytes
    static, history, last_request = counted(events)
    if last_request is not None:
        estimate = min(estimate, last_request + json_bytes(asking["message"]))
    # It fits in the window with room for the summary: the last main request
    # fitted the input, and a summary may be no longer than the reply's
    # allocation less the instruction. A run that is carried on with a
    # smaller window is the exception: its older steps were sized for the
    # window it had. Sending them would let the service cut the front of the
    # request off without a word, so the run ends here.
    if estimate + room > CONTEXT["window"]:
        end_run("view too large", 6, f"stopped: the request for a summary would take about {estimate} tokens "
                                     f"and the summary up to {room}, and LLM_CONTEXT_WINDOW is "
                                     f"{CONTEXT['window']}. The older steps do not fit this window. Carry on "
                                     f"with a larger one")
    for attempt in (1, 2):
        record("model_request", iteration=iteration, purpose="summary", bytes=nbytes, estimate=estimate)
        started = time.monotonic()
        response, reply = ask_model(body)
        seconds = round(time.monotonic() - started, 3)
        say_if_no_count(response)
        # The reply is not a message of the conversation, so "message" is
        # None. The summary reaches the view through summary_added, below.
        record("model_reply", iteration=iteration, purpose="summary", seconds=seconds, response=response,
               message=None)
        summary = reply_text(reply.get("content")).strip()
        if summary and not reply.get("tool_calls") and not cut_off(response):
            break
    else:
        # "else" on a "for" runs when the loop was not left with "break":
        # both tries failed.
        end_run("summary failed", 6, "stopped: the model's summary was empty, cut off or carried a "
                                     "tool call, twice in a row")
    ids = [c["id"] for item in older for c in calls_of(item["message"])]
    seqs = [item["seq"] for item in older if not item.get("summary")]
    # If these steps began with an earlier summary, this one stands for the
    # calls that one stood for too.
    earlier = [e["calls"] for e in events if e["event"] == "summary_added" and e["calls"]]
    if earlier:
        ids = [earlier[-1][0]] + ids
    if ids:
        first_line = (f"[Summary of the earlier steps of this run, {ids[0]} to {ids[-1]}. Those steps are no "
                      f"longer shown. Each call's arguments and output are saved under {RUN['output_dir']}]")
    else:
        first_line = "[Summary of the earlier steps of this run. Those steps are no longer shown.]"
    message = {"role": "user", "content": first_line + "\n" + summary}
    record("summary_added", message=message, replaces=[min(seqs), max(seqs)],
           calls=[ids[0], ids[-1]] if ids else None)
    print(f"loop.py: summary: the steps up to {ids[-1] if ids else 'here'} are now shown as a summary",
          file=sys.stderr, flush=True)
