# Design notes

These notes describe the code at tag `article-06`: stage 4, the context view.

They grow with the series. Each article's tag carries the design as it stands at that stage. A section is added when the code it describes arrives. The notes for stage 0, the bare loop, are in this file at tag `article-02`. The notes for stage 1, tools, are at tag `article-03`. The notes for stage 2, policy, are at tag `article-04`. The notes for stage 3, the record, are at tag `article-05`.

## Design goals

The series builds toward four goals, set out in [Article 1](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife). Stage 4 meets the first three and has begun the fourth.

| Goal | Meaning | At stage 4 |
|---|---|---|
| 1. OS first | Use what the operating system already provides before writing anything in a general-purpose language. | Met. Each tool is a separate program. The record is a file the loop appends to, read with `cat`, `tail` and `jq`. Each call's arguments and output are files. `search` is `grep` and `find`. The filesystem keeps two runs apart, and file ownership decides what a tool may read and change. |
| 2. State you can read | The system's state is files and text. | Met for a run. The policy is a file. The conversation, every refusal and every approval are lines in the run's record. What the model was shown on any turn can be worked out from that record. Every call's arguments and output are files beside it. Nothing yet carries from one run to the next. |
| 3. Policy lives in the loop | A rule in the prompt is a request. A rule in the loop is a fact. | Met. Every call passes a policy the loop reads from files, before it runs. The model never sees the policy and cannot change it. How much of the conversation the model is shown is the loop's decision too, set in the same files. What the policy cannot do is read a `run_command` string, so it sends that tool to a person. |
| 4. Multi-tenant from day one | Each user's or team's files, memory and sessions are kept apart from everyone else's. | Begun. Every run belongs to a named tenant, and the loop does not start without one. A run's state lives under its tenant's directory. A tenant can have a policy of its own, which the loop checks before the project's. No tool can change any tenant's records. Nothing yet gives a tenant a working directory of its own, and one run's saved output can be read from another run. |

## What changed from stage 3

Stage 3 wrote everything down and sent all of it to the model on every turn. Stage 4 manages what the model is sent:

- **A window size.** `LLM_CONTEXT_WINDOW` says how many tokens the model's window holds. It must be set.
- **The window is divided into four parts.** The static part is the person's request and the tools' descriptions. The history is the steps so far. The results are this turn's tool results. The reply is what the model writes back. Each has an allocation: so many tokens of the window.
- **One allocation for a turn's tool results.** The results of one reply's calls share it. A big output no longer goes to the model whole: the model sees what the allocation allows, with a line that says where the whole is.
- **Saved output.** Every call's arguments and output are saved as files in the run's directory. Tools can read them and cannot change them.
- **A summary.** When the history has outgrown its allocation, the loop asks the model to summarize the steps so far, and shows the summary in their place.
- **No silent cut.** If the summary fails, or the view still does not fit, the run ends.
- **The view.** The loop keeps no conversation in memory. Before every request it reads the run's record and builds what the model will see from it. The record stays complete, and the view is a part of it.
- **A reply cut off at the output limit is never used.** It is not printed as the answer, and its calls do not run.
- **`search`.** A sixth tool. It finds text in files and files by name, with `grep` and `find`, and its output is bounded.
- **`read_file` reads part of a file.** It takes a starting line and a number of lines.

## The loop

Before the first step, the loop checks its settings, loads the tools, the policy and the summary's instruction, and opens the record. The record's first line is `run_started`.

1. **Build.** Read the run's record and build the view from it: the person's request, the summary if there is one, and every message since.
2. **Fit.** Work out the size of the history and its allocation. If the history is over its allocation, ask the model to summarize the steps so far, record the summary as `summary_added`, and build the view again. The summary's own request is recorded as `model_request` and `model_reply` too, and counts toward the step limit. If there are no older steps to summarize, if the summary fails twice, or if the history is still over its allocation, stop with exit code 6.
3. **Send.** If the loop has already called the model as many times as the step limit allows, stop with exit code 4. Otherwise record `model_request`, then send the view and the offered tools' descriptions to the model.
4. **Check.** Record the reply as `model_reply`, then look at it.
   - Cut off at the output limit: the reply is not used. Tell the model so, record that note as `message_added`, and go to step 1.
   - Text and no tool call: the model is finished. Record `run_ended`, print the text and stop.
   - One or more tool calls: go to step 5.
   - No text and no tool call: tell the model its reply was empty, record that note as `message_added`, and go to step 1.
   - Two replies in a row that were cut off or empty end the run with an error.
5. **Run.** Take the calls in order. For each one, save its arguments to a file. Then:
   - **Shape.** If no tool has that name, or the arguments do not match the tool's description, record `call_refused`. The result is an error that says what is wrong.
   - **Policy.** Look the call up in the policy. The answer is run, ask or refuse.
   - **Ask.** If the answer is ask, record `approval_asked`, show the call on the terminal and wait for yes or no. Record the answer as `approval_answered`. Yes means run. No means refuse. With no terminal, the answer is "no one to ask", which also means refuse.
   - **Refuse.** If the policy's answer is refuse, record `call_refused`. The result says the call was refused and why. The tool does not run.
   - **Run.** Record `tool_started`. Start the tool. Write its output to a file as it arrives, and keep its start and its end for the model.
6. **Append.** Record one `tool_result` for every call, in order. Go to step 1.

Every "record" above means: append one line to the record and wait until it is on disk. Only then does the loop go on. A saved file is on disk before the line that names it. If any of that fails, the run ends with exit code 5.

A call that fails a check, or that policy refuses, is never run. Its result goes back to the model as that call's result, and the calls after it in the same reply still go ahead. A refusal does not end the run. A model that keeps sending a refused call reaches the step limit.

## Parts

| File | Role |
|---|---|
| `loop.py` | The loop. Python, standard library only. |
| `policy.json` | The project's policy: the rules, the step limit and the two shares of the window every tenant gets unless its own policy says otherwise. |
| `tenants/<tenant>/policy.json` | A tenant's policy, beside the project's. Its rules are checked before the project's. One ships, for a tenant named `example`. |
| `policy-example.json` | The default policy plus two path rules, to show a path rule at work. |
| `policy-reports.json` | The policy the README's example runs with: no `search`, and `run_command` runs without asking. |
| `summary-instruction.txt` | What the loop asks of the model when it needs a summary. |
| `record.jsonl` | Not in the repository. The loop creates one for each run, under the state directory. |
| `output/` | Not in the repository. Two files for each call of a run, its arguments and its output, beside the run's record. |
| `tools/run_command` | Tool: run a shell command. Bash. |
| `tools/read_file` | Tool: return the content of a file, or a run of its lines. Bash. |
| `tools/search` | Tool: find text in files, or files by name. Bash. |
| `tools/write_file` | Tool: create or overwrite a file. Bash. |
| `tools/edit_file` | Tool: replace one exact piece of text in a file. Python. |
| `tools/ask_human` | Tool: ask the person at the terminal a question and return the answer. Bash. |
| `Dockerfile` | The container image the loop, its tools, its policies and its tests run in. It does not contain the state directory. |
| `reset.sh` | A helper for the reader: it deletes the two Docker volumes the README uses, the working directory and the state directory, to start again from a clean state. It runs on your machine, not in the container. |
| `tests/test_loop.py` | Mechanics tests. They run the loop against a scripted stand-in for the LLM. One of them rebuilds every request from the record alone, with code of its own. |
| `tests/fake_llm.py` | The scripted stand-in. It keeps every request it receives, for the rebuild test. |
| `tests/live.sh` | A one-request check against a real LLM. |

## Interfaces

### Starting the loop

`loop.py "your request"`. One argument. Settings come from the environment:

| Setting | Meaning | Default |
|---|---|---|
| `LLM_BASE_URL` | The API's base URL | `http://localhost:11434/v1` in the script. The container image sets `http://host.docker.internal:11434/v1`. |
| `LLM_MODEL` | Model name | `qwen3.6:27b` |
| `LLM_API_KEY` | API key | none |
| `LLM_REASONING_EFFORT` | How much the model thinks before it answers | `none`. An empty value leaves the field out of the request. |
| `LLM_CONTEXT_WINDOW` | The size of the model's window, in tokens, as the server loaded it | none. It must be set. |
| `TOOLS_DIR` | The directory the loop loads its tools from | the `tools` directory beside `loop.py` |
| `POLICY_FILE` | The project's policy file | `policy.json` beside `loop.py` |
| `MAX_STEPS` | The step limit for this run, in place of the policy's | none. The policy decides. |
| `TENANT` | The tenant this run belongs to | none. It must be set. |
| `TOOL_USER` | The user every tool runs as | none in the script: tools run as the loop's own user. The container image sets `tool`. |
| `STATE_DIR` | The directory that holds every tenant's state | the `state` directory beside `loop.py`, which is `/opt/loop-up/state` in the container |

The step limit lives in the policy, as `max_steps`. `MAX_STEPS` overrides it for one run. If it is set, it must be a whole number greater than 0. Any other value stops the loop at startup with exit code 2. An empty value counts as not set.

`TENANT` must be set, and neither the script nor the container image gives it a value. With no tenant, or a name the next section does not allow, the loop stops at startup with exit code 2.

`LLM_CONTEXT_WINDOW` must be set too, to a whole number greater than 0. The window is a fact about the model as the server loaded it. The loop cannot ask the service for it through this API and cannot set it, so a person has to state it. See "The window".

### Startup

The loop checks things in this order and stops at the first that fails:

| Check | Exit code if it fails |
|---|---|
| One argument, the request | 2 |
| `MAX_STEPS`, if set, is a whole number greater than 0 | 2 |
| `TENANT` is set and is an allowed name | 2 |
| `LLM_CONTEXT_WINDOW` is set and is a whole number greater than 0 | 2 |
| `LLM_API_KEY` holds no control character, such as a new line | 2 |
| `TOOL_USER`, if set, names a user that exists and is not root, the loop is root, and the working directory belongs to that user | 2 |
| The tools load | 3 |
| The project's policy loads, and the tenant's if it has one | 3 |
| The policy's two shares leave some of the window for the rest | 3 |
| The summary's instruction can be read, is not empty, and leaves room for a summary | 3 |
| The request and the offered tools' descriptions, in bytes, fit in what the reply's allocation leaves of the window | 2 |
| The state directory exists, and the tool user can pass through it | 5 |
| The run's directory, its `output` directory and its record can be created | 5 |

The record is opened last, so a run that never started leaves no run directory behind.

### The tenant

A tenant is a user or a team: whoever the run is for. `TENANT` names it.

- The name becomes a directory name. It must start with a letter or a digit and continue with letters, digits, `-` or `_`, up to 64 characters in all. Letters means the 26 of ASCII, in either case. Anything else is refused at startup, so a name such as `../other` or `a/b` cannot place a record outside the tenant's own directory.
- There is no default tenant. A loop that ran without one would be a loop for a single user, and code written for a single user is hard to change later.
- A tenant's directory is created the first time the tenant is used. The loop says so on standard error:

  ```
  loop.py: new tenant "demo": created /opt/loop-up/state/tenants/demo
  ```

  A mistyped name therefore becomes a new tenant. The message is there so that this is seen.

At stage 4 a tenant is a name, a directory for its records and saved output, and a policy of its own if it has one (see "Two levels of policy"). No tool can change any tenant's records. Every tenant's runs still share one working directory. That is in the known limits.

### The state directory

The state directory holds everything the loop keeps. At stage 4 that is the records and the saved output:

```
/opt/loop-up/state/                    the state directory (STATE_DIR)
  tenants/
    demo/                              one directory per tenant
      runs/
        20261120T153045Z-0/            one directory per run
          record.jsonl                 the run's record
          output/                      the run's saved output
            call_00001.args            one call's arguments
            call_00001.out             the same call's output
```

- **No tool can change it.** It belongs to root, and in the container tools run as another user (see "Who a tool runs as"). So no tool can change or delete anything in it, an approved `run_command` included.
- **No tool can read a record.** `record.jsonl` is closed to every user but root.
- **A tool can read saved output.** The `output` directory and its files can be read by any user. The directories above it can be passed through and cannot be listed. See "Saved output".
- **It is outside the working directory.** In a container the state directory is a volume of its own, separate from the working directory's volume. The file tools write only inside the working directory, so they would refuse to write here in any case.
- **The loop never creates it.** The state directory must exist before the loop starts, and the container image does not contain it. In a container it exists only when a volume is mounted there. If the volume is left off the `docker run` command, the loop stops at startup with exit code 5:

  ```
  loop.py: the state directory /opt/loop-up/state does not exist. In a container, mount a volume there: -v loop-up-state:/opt/loop-up/state
  ```

  Without this check, a forgotten volume would let the run finish and then lose its record when the container exits.
- **The loop creates what is inside it:** `tenants`, the tenant's directory, `runs`, the run's directory and its `output`. The loop sets each one's mode itself, at every start. Where tools run as another user, the first four can be passed through and not listed (mode 711), `output` and its files can be read (modes 755 and 644), and the record is for root only (mode 600). A state directory left from stage 3 has those directories closed, and the loop opens them the same way. Where tools run as the loop's own user, everything is that user's alone (modes 700 and 600). Each new name is synced to disk along with the record, so a power loss just after startup does not lose the file's name.
- **The tool user must be able to pass through the state directory itself.** The loop does not set that directory's mode, because it did not create it. If other users cannot pass through it, the loop stops at startup with exit code 5 and says which mode to set. The check is made only where tools run as another user.

### The run id

A run's directory is named for the time it started, in UTC, followed by a counter: `20261120T153045Z-0`.

- The loop asks the operating system to create `<time>-0`. Creating a directory either succeeds or fails because the name is taken, and nothing can come between the two.
- If the name is taken, the loop tries `-1`, then `-2`, and so on.

Two runs started in the same second therefore get different directories, with no counter stored anywhere and no lock file. `ls` lists a tenant's runs in the order they started, unless more than ten start in one second: `-10` sorts before `-2`.

Once the record is open, the loop names it on standard error:

```
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261120T153045Z-0/record.jsonl
```

### The record

The record is one file per run, `record.jsonl`. Each line is one event, as one JSON object. Lines are only ever added at the end.

Every event has these three fields:

| Field | Meaning |
|---|---|
| `seq` | The event's number in this record, counted from 1. |
| `time` | When the event was written, in UTC, as `2026-11-20T15:30:45.123Z`. |
| `event` | The kind of event, one of the eleven below. |

The events, and what each adds:

| Event | Written | Fields |
|---|---|---|
| `run_started` | When the record is opened. Always the first line: the signals that stop the loop are held back until it is written. | `format` (the number 2, the version of this layout), `tenant`, `run` (the run id), `request`, `model`, `base_url`, `reasoning_effort` (or `null`), `max_steps` (the limit in force), `tools` (the descriptions of the offered tools, as sent to the model), `policy_file` (the project's), `tenant_policy_file` (or `null` if the tenant has none), `tenant_rules` (how many of the rules came from the tenant's file), `policy` (the rules in force, the tenant's first, in the order the loop checks them), `context_window`, `results_share` and `reply_share` (the window size and the two shares in force), `allocation` (the two allocations that follow from them: `results_bytes` and `reply`), `summary_tokens` (the most a summary may hold), `summary_instruction` (the instruction's text), `output_dir` (the full path of the run's saved output). |
| `model_request` | Just before a request is sent to the model. | `step`, counted from 1. `purpose`: `turn` or `summary`. `bytes` (the size of the request's body). For a turn: `static` and `history` (the loop's figures for those two parts, in tokens, or in bytes where the service has given no count) and `allocation` (the history's allocation for this request). For a summary: `estimate` (the loop's estimate of the tokens the request holds). |
| `model_reply` | When a reply arrives. | `step`, `purpose` (as in the request), `seconds` (how long the request took), `response` (the whole response body, as received), `message` (the reply as the loop added it to the conversation, or `null` if it added nothing). |
| `message_added` | When the loop adds a message of its own to the conversation. | `message`. |
| `summary_added` | When a summary takes the place of older steps. | `message` (the summary as the model is shown it), `replaces` (the `seq` of the first and of the last event it stands for), `calls` (the ids of the first and of the last call among them, or `null` if they held no call). |
| `call_refused` | When a call fails the shape check, or the policy's answer is refuse. | `call_id`, `tool`, `by` (`shape` or `policy`), `rule` (the rule's number, or `null`), `reason`. |
| `approval_asked` | When the policy's answer is ask, before the loop turns to the terminal. | `call_id`, `tool`, `arguments`, `rule`. |
| `approval_answered` | When the person answers, or it turns out there is no terminal. | `call_id`, `answer`: `yes`, `no` or `no one to ask`. |
| `tool_started` | Just before a tool is started. | `call_id`, `tool`, `arguments`, `rule` (the rule that let it run). |
| `tool_result` | When a call has its result, whether a tool ran or not. | `call_id`, `exit_code` (or `null` if no tool ran to an exit), `message` (the result as the model is shown it), `file` (the name of the call's `.out` file), `bytes` (the size of the whole output). |
| `run_ended` | When the run ends. Written once, and nothing is written after it, so it is always the last line of a finished record. | `reason`, `exit_code`, `detail` (the message the loop printed, or `null` if it printed none). |

Notes on the fields:

- **The API key is never written.** No event has a field for it. If the LLM service repeats the key in an error message, the loop replaces it with `[the API key]` before the message is recorded or shown. A key with a control character in it cannot be sent, and is refused at startup. `base_url` is written as it was set.
- **`response` is what arrived. `message` is what the loop kept.** They differ whenever the reply has a tool call. The loop gives each call an id of its own, and turns a call it cannot read into an empty call, before it adds the reply to the conversation. `message` is `null` for an empty reply and for the final answer, because the loop adds neither to the conversation. The final answer is in `response`. It is `null` too for a reply cut off at the output limit and for a summary's reply. A summary reaches the view through `summary_added`.
- **No message is repeated from turn to turn.** The request the loop sends on every turn repeats the whole conversation. The record does not store those requests. It stores each message in one event, when the message first appears. A reply from the model is in its `model_reply` event twice, as it arrived and as kept, and in no later event.
- **A failed request has no `model_reply`.** The run ends, and `detail` in `run_ended` holds the error, with the response text if one arrived.
- **`model_request` and `tool_started` add little of their own.** They mark that the loop was about to wait. A record that ends on one of them shows the last thing the loop is known to have begun. It does not show how far that got: after `tool_started` the tool may have been cut off, or it may have finished with the loop unable to record the result.
- **`call_id` is the loop's number for the call.** The loop numbers the calls of a run as they arrive: `call_00001`, `call_00002` and so on, counted through the whole run. Every event about one call carries its id, so the id ties those lines together and shows the order the calls came in. The service sends an id of its own with each call, usually random letters such as `call_dtjpppvw`. The loop does not use it: an id the loop gives cannot repeat within a run, whatever the service sends. The service's id is still in the record, in `response`.
- **A line cannot be forged from inside.** Text from the model or from a tool is written as a JSON string, in which a new line is the two characters `\n`. So no such text can start a line of its own.

`reason` in `run_ended` is one of:

| `reason` | Exit code |
|---|---|
| `final answer` | 0 |
| `request failed` | 1 |
| `two empty replies` | 1 |
| `two cut-off replies` | 1 |
| `summary failed` | 6 |
| `view too large` | 6 |
| `step limit` | 4 |
| `interrupted` | 130 |
| `terminated` | 143 |
| `hangup` | 129 |
| `loop fault` | 1 |

`loop fault` is a fault in the loop itself, one that ends it with a Python traceback (bug 15 in [KNOWN-BUGS.md](KNOWN-BUGS.md)). The loop records the ending, and the traceback is still printed.

### Writing the record

- **One event, one write.** The loop builds the whole line, new line included, and hands it to the operating system in a single write. The file is opened for appending only, and it is created with a call that fails if it already exists. Ctrl-C, SIGTERM and SIGHUP are held back while a line is written and synced, so none of them can start a second write in the middle of the first.
- **Synced before the next action.** After each write the loop asks the operating system to put the file on disk (`fsync`) and waits for that. Only then does it go on. The cost is a few milliseconds a line, against requests to the model that take seconds.
- **The order for one call.** The call's arguments are saved to its `.args` file. The decision is recorded: `call_refused`, or `approval_asked` and `approval_answered`. If the call may run, `tool_started` is recorded. Then the tool starts, and its output goes to its `.out` file as it arrives. When it ends, the file is synced and `tool_result` is recorded. A tool never starts before the line that allowed it is on disk, and no line names a file that is not on disk.
- **The order at the end.** `run_ended` is recorded before the final answer is printed. Once an ending has begun, the loop ignores those three signals, so the ending is not cut short. A record has one ending: if printing the final answer then fails or is interrupted, the record still says `final answer` (bug 27 in [KNOWN-BUGS.md](KNOWN-BUGS.md)).

### When the record cannot be written

The loop does nothing it cannot record.

- **At startup.** If the state directory is missing, or the run's directory or its record cannot be created, the loop does not start. Exit code 5.
- **During a run.** If a write or a sync fails, for example because the disk is full, the run ends at once with exit code 5. The action the line was about does not happen: a tool whose `tool_started` could not be written does not start.

After a failed write the loop writes nothing more to the record, `run_ended` included. A failed write can leave part of a line behind, and a line added after it would put a broken line in the middle of the record. The reason goes to standard error:

```
loop.py: the record could not be written (No space left on device). Stopping.
```

This holds for every ending. If the run is ending for another reason, such as Ctrl-C, and `run_ended` cannot be written, the exit code is 5.

The saved files are part of what the loop records, and the same rule covers them. If a call's `.args` or `.out` file cannot be written or synced, the run ends at once with exit code 5, and the loop writes nothing more. The same holds if the loop cannot read its record back when it builds the view.

No setting turns this off.

### How a record ends

| The last line is | What it means |
|---|---|
| `run_ended` | The loop ended the run itself, and `reason` says how. |
| any other event | The run is still going, or the loop was stopped in a way it could not record: `kill -9`, a power loss, or a record it could no longer write. The record alone does not say which. The last event shows the last thing the loop is known to have done. |
| not valid JSON | A write was cut short, by a stop in the middle of it or by a full disk. Skip that line. The line before it is the last event. |

The loop records three stops that come from outside:

- **Ctrl-C.** It records `run_ended` with the reason `interrupted` and exits with code 130.
- **SIGTERM,** the signal `docker stop` and `kill` send. It records `run_ended` with the reason `terminated` and exits with code 143.
- **SIGHUP,** the signal a program gets when the terminal it was started from goes away. It records `run_ended` with the reason `hangup` and exits with code 129. This covers a loop run outside a container. Closing the terminal of a `docker run -it` ends the `docker` command, and whether the loop inside the container is signalled is up to Docker. I have not tested that case.

In each case a command the tool was running is not the loop's to clean up at this stage. That belongs to The sandbox.

### Reading the record

The record is text, one JSON object a line, so ordinary tools read it:

```
tail -n 1 record.jsonl                              the last event
jq -r '.event' record.jsonl                         the kinds of event, in order
jq 'select(.event == "approval_answered")' record.jsonl
```

While the loop waits for a person, `tail -n 1` shows the `approval_asked` event: the pending approval is the last line of a file. It can be read there, and it is answered at the terminal.

### The window

A model reads and writes in one fixed space, its context window, measured in tokens. What the loop sends and what the model writes back share it. The loop is told its size in `LLM_CONTEXT_WINDOW` and divides it into four parts. Each part has an allocation: so many tokens of the window.

| Part | What it holds | Its allocation | With a window of 6,144 |
|---|---|---|---|
| Static | The person's request and the tools' descriptions. The same in every request. | None is set. The loop measures it. | about 1,200 tokens with the six tools on the model I use |
| History | The steps so far, or the summary that replaced them. | What the other three leave. | about 1,900 tokens. About 2,200 with the five tools of the README's example. |
| Results | This turn's tool results, all of them together. | `results_share` of the window, 0.25 as shipped. | 1,536 bytes |
| Reply | What the model writes back. | `reply_share` of the window, 0.25 as shipped. | 1,536 tokens |

The first three are the input. No server sets room aside for the reply: the reply gets what the input leaves. So what the loop manages is the input.

Two of the parts can outgrow their allocation, and each has one mechanism:

- **The results** are held to their allocation as they come back. See "A turn's tool results".
- **The history** is replaced by a summary when it has outgrown its allocation. See "The summary".

The other two need no managing. The static part does not change during a run. The reply cannot be longer than what the input leaves.

- **The static part has no share of its own.** The loop cannot shorten it, so a share for it could only go unused or be too small. What it does not take, the history has.
- **The setting must be the window the server loaded.** It has no default, and the loop does not check it against the server. With a setting that is too high the server may drop the start of a request and answer as if nothing had happened. With Ollama, `ollama ps` shows the window a loaded model is running with.
- **The results' allocation is in bytes.** A token is at least one byte, so 1,536 bytes of tool output never hold more than 1,536 tokens. For English prose they hold about a quarter of that.
- **The two shares must add up to less than 1.** The loop checks this at startup.

### Sizing a request

The loop cannot count tokens. Every model splits text its own way, and no one counter serves them all. The service counts, and it reports two figures with every reply: `usage.prompt_tokens`, the tokens in the request, and `usage.completion_tokens`, the tokens in the reply.

- **The static part** is the service's count of the run's first request, which holds the person's request, the tools' descriptions and nothing else.
- **The history** is the service's count of the last request, plus its count of the reply, less the static part. This turn's tool results are not in that figure: the service has not counted them yet, and they have their own allocation.
- **The history's allocation** is the window, less the reply's allocation, less the results' allocation, less the static part.

When the history is over its allocation, the loop asks for a summary before it sends anything.

- **After a summary** there is no count of the new view yet. The history is then the service's count of the summary, plus the bytes of the summary's first line, which is the loop's, plus its count of the newest reply.
- **A note from the loop** to the model, such as the one that follows a cut-off reply, goes into the history at its bytes until the service has counted it.
- **When no results are waiting,** the results' allocation is the history's too. That is the case after a reply the loop did not keep, such as a cut-off one: the last results are counted in the history, and no new ones are coming.
- **With no counts** the loop goes by bytes: the bytes of the first request's body for the static part, and the bytes of the messages after it for the history. That covers the first request of every run, and a service that reports no counts. Going by bytes is safe and wasteful: for English prose it overstates about four times. The loop says so once on standard error when a reply carries no count.
- **These are estimates.** The loop's own short lines, such as the `exit N` line of a result, are not counted until the service counts them a turn later. The reply's allocation absorbs that.

`model_request` records the body's size in bytes, the two figures and the history's allocation. The service's counts are in `model_reply`, in `response`.

### Saved output

Every call has two files in the run's `output` directory, named by the call's id:

| File | Holds | Written |
|---|---|---|
| `call_00007.args` | The call's arguments, as the model sent them. | Before the first event about the call. |
| `call_00007.out` | What the tool printed, byte for byte, without the `exit N` line. For a call that did not run, the error the model was given. | As the tool prints it. Synced before `tool_result` is recorded. |

- **Every call gets both,** whether its output is one line or 30 MB, and whether it ran, was refused or failed the shape check. One rule for every call means the loop can always name a file.
- **The loop writes them.** A tool's standard output is a pipe the loop reads. The loop copies what arrives into the file and keeps only the start and the end in memory. The tool never holds the file.
- **Tools can read them and cannot change them.** In the container the files belong to root and can be read by any user. Where tools run as the loop's own user, the script run by hand, the files are that user's alone and nothing stops a tool from changing them.
- **The loop tells each tool where they are,** in the tool's environment: `LOOP_OUTPUT_DIR` is the full path of this run's `output` directory. `read_file` and `search` accept a path under it as well as under the working directory. `write_file` and `edit_file` do not.
- **The model is given the real path.** What it is told matches what is on disk.
- **An `.out` file with no `tool_result` in the record** is the output of a call that did not finish, because the loop was stopped while the tool ran.

### A turn's tool results

The results of one reply's calls share one allocation: `results_share` of the window, in bytes. With a window of 6,144 tokens it is 1,536 bytes. `run_started` records it. Every reply's calls start with the whole of it.

The calls run in order, and each result takes what it needs from what is left:

- **A result that fits in what is left** is shown whole.
- **A result that does not** is shown as its start and its end, half of what is left each, with one line between them:

  ```
  exit 0
  <the start of the output>
  [... 21492 of 23028 bytes left out. The whole output: /opt/loop-up/state/tenants/demo/runs/20261209T153045Z-0/output/call_00007.out ...]
  <the end of the output>
  ```

- **When nothing is left,** the result is one line:

  ```
  exit 0
  [Not shown: this turn's results have used their allocation. The whole output, 1204 bytes: /opt/loop-up/state/tenants/demo/runs/20261209T153045Z-0/output/call_00009.out]
  ```

- **Every call still runs,** and its whole output is saved. The allocation limits what the model is shown of it on this turn. The model can read the rest on a later turn, with `read_file` or `search`.
- **The `exit N` line is always shown.** The allocation applies to what the tool printed.
- **A cut the loop makes never falls inside a character.**
- **A byte that is not valid UTF-8** is shown as a question mark, at most one for each such byte, so what is shown is never longer than the allocation.
- **The loop's own messages take nothing from the allocation.** A refusal, or an error about a call's shape, is short and the model needs it, so it is shown whatever is left.
- **The loop tells each tool the allocation,** in the tool's environment, as `LOOP_RESULT_BYTES`. `read_file` and `search` keep their own output under it by returning whole lines, and say which lines they returned.

One rule covers one very large output and many ordinary ones. A reply that reads a dozen files at once gets the first few whole and a line for each of the rest.

`tool_result` holds the result as the model was shown it, with the file's name and the size of the whole output.

### The summary

When the history is over its allocation, the loop asks the model to summarize the steps so far.

- **What it replaces.** Everything between the person's request and the newest turn. The newest turn is the model's last reply that asked for tools and the results of those calls. It stays as it is, because the model has not acted on it yet. A summary never replaces part of a message, and never parts a call from its result.
- **The request for it** holds the person's request, then the steps to be replaced, then one more message from the loop that holds the instruction. The steps are the same messages the model has been reading. No tools are offered, so the model can only write.
- **The instruction** is a text file, `summary-instruction.txt`, beside the project's policy. `run_started` records its text.
- **The summary's length is limited.** The request sets `max_tokens` to the reply's allocation less the bytes of the instruction, or to half of what the static part and the history share, whichever is lower. `run_started` records that figure as `summary_tokens`. A summary that reaches it is cut off, and a cut-off summary is not used.
- **The request fits in the window,** as far as the loop's sizes are right. The last request for a turn fitted the input and held these same steps. The instruction and the summary together are no more than the reply's allocation.
- **A summary that cannot be used** is one that is empty, cut off, or carries a tool call. The loop asks once more. A second failure ends the run.
- **It is a call to the model like any other.** It is recorded as `model_request` and `model_reply`, with the purpose `summary`, and it counts toward the step limit. A second try counts too.
- **What the model sees afterwards.** The person's request, then the summary, then the newest turn. The summary is a message from the loop that begins with one fixed line:

  ```
  [Summary of the earlier steps of this run, call_00001 to call_00023. Those steps are no longer shown. Each call's arguments and output are saved under /opt/loop-up/state/tenants/demo/runs/20261209T153045Z-0/output]
  ```

- **A later summary** replaces the earlier one along with the steps that followed it. Its first line names the calls from the first call of the run.
- **`summary_added`** records the summary and which events it stands for.
- **The loop says so on standard error:** `loop.py: summary: the steps up to call_00023 are now shown as a summary`.

What a summary leaves out is still on disk. The record holds every message. Each call's arguments and output are files the model can find with `search` and read in pieces with `read_file`.

### When the view does not fit

A summary is the only way the loop shortens history. When it is not enough, the run ends.

| What happened | `reason` | Exit code |
|---|---|---|
| The summary's reply was empty, was cut off, or carried a tool call, twice in a row | `summary failed` | 6 |
| The history is over its allocation and there are no older steps to summarize | `view too large` | 6 |
| The history is still over its allocation after a summary | `view too large` | 6 |

The last two take one of two things. One is a reply from the model that is itself very large, such as a call that carries a long file in its arguments. The other is a static part so large that it leaves the history almost nothing. Tool results cannot cause them, because one turn's results are held to their allocation.

### A reply cut off at the output limit

A model stops writing when it reaches its output limit or runs out of window. The response says so: `finish_reason` is `length`.

- **Such a reply is never used.** Its text is not printed as the answer. Its calls do not run, because a call cut off partway may be missing half its arguments.
- **The loop tells the model,** in a note recorded as `message_added`, and asks it to reply again more briefly or to do the work in smaller steps. The reply itself is not shown to the model again. It is in the record, in `response`.
- **The model is asked to reply again from the start.** A continuation would begin with less room than the reply that ran out.
- **Cut-off replies and empty replies share one count.** Two in a row, of either kind, end the run with exit code 1. The reason is `two cut-off replies` if the last was cut off and `two empty replies` if it was empty.
- **A reply with no text that was cut off** counts as cut off. A model that spends its whole output thinking produces one.
- **A response that gives no `finish_reason`** is taken as complete.

### Building a request from the record

What the loop sends to the model at any step is worked out from the record alone. The loop does it before every request, and anyone can do it afterwards:

1. Start with one message: `{"role": "user", "content": <request>}`, where the request comes from `run_started`.
2. Read the events in order. For every `model_reply`, `message_added` and `tool_result` whose `message` is not `null`, add that message.
3. On a `summary_added`, remove every message that came from an event in its `replaces` range, and any earlier summary. Put its `message` right after the request.
4. On reaching the `model_request` for the step wanted, stop reading. The messages so far are the view.
5. For a request whose purpose is `turn`, the body is: `model` from `run_started`; `messages`, the view; `tools` from `run_started`, left out if the list is empty; and `reasoning_effort` from `run_started`, left out if it is `null`.
6. For a request whose purpose is `summary`, the messages are the request, then every message of the view before the newest reply that asked for tools, then `{"role": "user", "content": <instruction>}`, with the instruction from `run_started`, less any space at its ends. The body is `model`, those `messages`, `max_tokens` set to `summary_tokens` from `run_started`, and `reasoning_effort` on the same terms. It has no `tools`.

A test does exactly this for every step of a run and compares the result with what the stand-in LLM received. The test has code of its own for it. If it used the loop's, it would compare that code with itself.


### A tool

Unchanged from stage 1, with one addition: two values in the tool's environment. A tool is an executable file in the tools directory. It can be written in any language. The loop asks two things of it:

```
tool --schema       print the tool's description as JSON, then exit 0
tool < arguments    read the arguments as one JSON object on standard input,
                    do the work, print the result, exit
```

- The description is the same JSON the LLM API expects for a function: a `name`, a `description` and the `parameters` the tool takes.
- The tool's `name` must equal its file name.
- The result is whatever the tool prints on standard output.
- The exit code is the tool's verdict: 0 means it worked.
- A tool that fails prints its reason on standard output and exits with a code other than 0. The reason is then part of the result, so the model sees it and can correct the call.
- Standard error is for the tool's own faults, such as a crash. It goes to the terminal and is not shown to the model.
- The tool runs in the loop's working directory.
- The loop gives every tool two values in its environment: `LOOP_OUTPUT_DIR`, the directory of this run's saved output, and `LOOP_RESULT_BYTES`, the allocation for one turn's tool results. A tool may ignore both.
- In the container the tool runs as another user than the loop. The next section says what follows from that.

### Who a tool runs as

The loop writes the record, and the agent must never be able to change it. The same holds for the policy, the tools and the loop's own code. At this stage the tools run in the loop's container, so a read-only mount cannot do the job: a mount is read-only for the whole container or for none of it, and the loop has to write the record. The kernel's oldest mechanism can: file ownership.

In the container the loop runs as root. It starts every tool as another user, named `tool`, who has no special rights. `TOOL_USER` names that user, and the image sets it.

| What | Belongs to | A tool can |
|---|---|---|
| The working directory | `tool` | read and write |
| The records | root, closed to everyone else (mode 600) | do nothing: not read, not change, not delete |
| The saved output | root, open for reading | read, not change, not delete |
| `loop.py`, the tools, the policy files | root | read, not change |
| The rest of the container | root | read what any user may. It cannot install a package or change a system file. |

- **It holds for every tool,** `run_command` included, and it does not depend on the policy or on what a person approves. An approved `rm -rf` of a tenant's records fails with "Permission denied".
- **The loop starts each tool with that user's id and group, and no other group.** That goes for every start of a tool: once at startup, when each tool describes itself, and for every call. Only root may start a program as another user, which is why the loop itself stays root.
- **`HOME` is the working directory** for a tool, so a program that writes to its home directory writes there. `USER` and `LOGNAME` name the tool user. The rest of the loop's environment is passed on as before.
- **The working directory must belong to the tool user.** The image's `/work` does, and a new volume mounted there takes that ownership. A volume left from an earlier stage holds files that belong to root. The loop then stops at startup with exit code 2 and says to start from a new volume, which `./reset.sh` gives.
- **`TOOL_USER` set to a user that does not exist, to root, or set when the loop is not root,** stops the loop at startup with exit code 2. The loop does not carry on with less protection than it was asked for.
- **With `TOOL_USER` not set, tools run as the loop's own user,** as at stage 2, and nothing in this section applies. That is the script run by hand outside the image.
- **The terminal still works for a tool.** `ask_human` opens `/dev/tty`, and a process may open its own terminal by that name whoever owns the terminal.
- **Ownership and mode are set for each directory.** Saved output is the first thing in the state directory a tool may read. It stays root's and is opened for reading. A later stage that keeps something a tool must write, such as memory, will have to give that directory to the tool user, or have the tool ask the loop. The records stay closed either way.
- **What this does not do.** A tool still shares the loop's network and its terminal, and it can still do anything to the files in the working directory. The sandbox owns those. The known limits say what sharing the terminal allows.

### Loading tools

At startup the loop runs every executable file in the tools directory with `--schema`. A tool has 10 seconds to print its description and exit 0. The loop stops with an error if the tools directory is missing or holds no tools, if a tool fails to describe itself, or if its description is not valid. A failing tool's own standard error is shown in the message. A valid description is a function with a name, a description and parameters of `"type": "object"`, whose `properties`, if present, map each argument to a JSON Schema, and whose `required`, if present, is a list of argument names. A tool's name must equal its file name, and two files in one directory cannot share a name, so two tools never claim one name. It does not start with a tool it cannot describe to the model.

### The policy file

A policy is a JSON file. The loop reads the project's file, and the tenant's if there is one, once, at startup, after it loads the tools. The model never sees either. This is the project's file as shipped:

```json
{
  "max_steps": 50,
  "results_share": 0.25,
  "reply_share": 0.25,
  "rules": [
    {"tool": "read_file",   "action": "run"},
    {"tool": "search",      "action": "run"},
    {"tool": "write_file",  "action": "run"},
    {"tool": "edit_file",   "action": "run"},
    {"tool": "run_command", "action": "ask",
     "note": "The loop cannot read a shell command, so a person reads it."},
    {"tool": "ask_human",   "action": "run"}
  ]
}
```

A policy file has these parts:

| Part | Meaning | Required |
|---|---|---|
| `rules` | The list of rules, in the order they are checked. | In the project's file, yes. In a tenant's file, no. |
| `max_steps` | The step limit: how many calls to the model one run may make. A whole number greater than 0. | no |
| `results_share` | The share of the window that one turn's tool results may take, all of them together. A number above 0 and below 1. | no |
| `reply_share` | The share of the window kept for the model's reply. A number above 0 and below 1. | no |

The last two are the shares. Each is looked up as the step limit is: the tenant's value, else the project's, else its default, which is 0.25 for both. Together they must be less than 1, to leave some of the window for the static part and the history. A combination that breaks this is refused at startup.

A rule has these fields:

| Field | Meaning | Required |
|---|---|---|
| `tool` | The name of a tool. It must be a tool the loop loaded. | yes |
| `action` | `run`, `ask` or `refuse`. | yes |
| `path` | A pattern for the call's `path` argument. The rule matches only a call whose path matches. Allowed only for a tool that has a `path` argument. | no |
| `note` | Text for the person reading the file. The loop ignores it. | no |

How the loop uses the rules:

- **The first rule that matches decides.** A rule matches a call when its `tool` is the call's tool and, if it has a `path`, the call's path matches it. Rules are numbered from 1, in the order they are checked.
- **No match means refuse.** A tool the policy does not mention is refused. A tool added to the tools directory does nothing until a rule lets it run or ask.
- **A broken policy stops the loop at startup** with exit code 3, as a broken tool does: a file that cannot be read or is not valid JSON, a file with a part the table above does not list, a project file with no `rules`, a `max_steps` that is not a whole number greater than 0, shares that are not numbers between 0 and 1 or that leave nothing of the window, a rule with a field the table does not list, a missing or unknown `action`, a `tool` that is not loaded, a `path` on a tool with no `path` argument, or a `path` or `note` that is not text. The message names the file, the rule and what is wrong with it. In that message a rule's number counts within its own file.

### Two levels of policy

There are two places for policy:

| Level | File | Applies to |
|---|---|---|
| Project | `POLICY_FILE`, by default `policy.json` beside `loop.py` | every tenant |
| Tenant | `tenants/<tenant>/policy.json`, in the directory that holds the project's file | that tenant |

The loop layers them:

- **Rules: the tenant's first, then the project's.** The loop joins the two lists into one, the tenant's rules in front, and numbers the joined list from 1. Everything under "The policy file" then holds for the joined list: the first rule that matches decides, and no match means refuse.
- **A tenant's file holds only what differs.** A tenant with one rule of its own writes that one rule. Every call it does not match falls through to the project's rules. A tenant's file never repeats the project's.
- **A tenant's rule can override a project rule,** because it is checked first. It can tighten the project's policy or loosen it.
- **The step limit: the tenant's, else the project's, else 50.** `MAX_STEPS`, when set, overrides all three for that run.
- **The two shares: each the tenant's, else the project's, else its default.** A tenant can have a smaller allocation for a turn's results, or a larger one for the reply, with no second mechanism.
- **A tenant with no file gets the project's policy,** as every run did at stage 2. A missing tenant file is not an error.
- **A broken tenant file stops the loop at startup** with exit code 3, by the same checks as the project's file. So does anything at that path that cannot be read as a policy, such as a directory or a link that points nowhere. Only a path with nothing at it means the tenant has no policy. The loop does not fall back to the project's policy alone: a tenant file that tightens the policy would otherwise stop counting the moment someone made a typo in it.

**Where a tenant's policy lives.** Beside the project's, in the repository and in the container image:

```
/opt/loop-up/
  policy.json                  the project's policy
  tenants/
    example/
      policy.json              the policy of the tenant named example
```

The state directory holds what the loop writes. A policy is what a person writes, so it is kept with the loop's own files: the loop, the tools and the project's policy. What the agent must not change has to be outside what its tools can write to. In the container those files belong to root and tools run as another user, so no tool can change a policy. The loop reads policy once, at startup.

To give a tenant a policy, add `tenants/<tenant>/policy.json` and build the image again, as for a change to `policy.json`. The directory under the state directory and the directory here share the tenant's name and nothing else.

When a tenant's file is in force, the loop says so on standard error at startup:

```
loop.py: tenant policy: /opt/loop-up/tenants/example/policy.json (2 rules, max_steps 20)
```

`run_started` records the rules in force, in the order checked, with both files' paths and how many rules came from the tenant's file. A rule number in a later event, or on the terminal, counts into that list. So the record alone shows which rule decided a call, and which file it came from.

The shipped example. The project's file is the one above. The tenant `example` has this file:

```json
{
  "max_steps": 20,
  "rules": [
    {"tool": "write_file", "path": "reports/*", "action": "ask",
     "note": "This tenant's reports are changed only with a person's yes."},
    {"tool": "edit_file",  "path": "reports/*", "action": "ask"}
  ]
}
```

For `example`, rules 1 and 2 are these two and rules 3 to 8 are the project's six. A `write_file` call for `reports/q3.md` matches rule 1 and asks. A `write_file` call for `notes.md` matches nothing of the tenant's and reaches rule 5, the project's, which runs it. A run for `example` stops after 20 calls to the model. Every other tenant has six rules and a limit of 50.

### Path rules

A `path` pattern is matched against the file the call would touch, as the file tools see it:

1. A NUL character is dropped and new lines at the end are removed, as the bash file tools do before they use a path (bugs 1 and 2 in [KNOWN-BUGS.md](KNOWN-BUGS.md)). The rule must see the file the tool will touch.
2. The call's `path` is taken relative to the working directory, unless it is absolute.
3. It is resolved: `.` and `..` are removed and symbolic links are followed, as the file tools do for their own boundary check.
4. If the result is outside the working directory, no path rule matches it. The tool refuses such a path anyway, unless it is in this run's saved output.
5. Otherwise the path relative to the working directory is matched against the pattern. `*` matches any run of characters, `/` included, and `?` matches one character.

So `src/*` matches `src/a.py`, `./src/a.py`, `/work/src/lib/b.py` and `docs/../src/a.py`, all of which touch a file under `src`. Matching the text of the argument as it arrived would let `./src/a.py` slip past a rule written for `src/*`.

A path rule sees the path when the call is checked. It cannot see a hard link, which makes one file reachable under two names. The file tools have the same gap.

A path rule matches only a file inside the working directory. Two kinds of call therefore match no path rule, and are decided by the rules for their tool that have no `path`:

- **A call on saved output.** Its path is outside the working directory.
- **A `search` of the working directory itself,** which is where a search starts when it is given no `path`.

For `search`, the path a rule sees is where the search starts. The tool reads everything below that point. So a rule that restricts a folder for `read_file` does not stop a `search` that starts above the folder. That is in the known limits.

### The three answers

| Answer | What happens | Shown on standard error | Result for the model |
|---|---|---|---|
| run | The tool runs. | `+ name {arguments}` | `exit N` and what the tool printed, as at stage 1 |
| ask, and the person says yes | The tool runs. | `? name {arguments}`, the question, then `+ name {arguments}` | as for run |
| ask, and the person says no | The tool does not run. | `? name {arguments}`, the question, then `x name {arguments}  (refused: you said no)` | `error: refused: the person at the terminal said no. The call did not run.` |
| ask, with no terminal | The tool does not run. | `x name {arguments}  (refused: no one to ask)` | `error: refused: this call needs a person's approval, and no person is available to give it. The call did not run.` |
| refuse, by a rule | The tool does not run. | `x name {arguments}  (refused by policy: rule N)` | `error: refused by policy, rule N. The call did not run.` |
| refuse, no rule matched | The tool does not run. | `x name {arguments}  (refused by policy: no rule allows it)` | `error: refused by policy: no rule allows this call. The call did not run.` |

A call that fails the shape check is still shown with `!`, so the two kinds of refusal cannot be confused: `!` means the call was malformed, `x` means it was well formed and not allowed.

Each row is also written to the record, as the events listed under "The record".

A refusal tells the model what happened and stops there. It does not tell the model what to do next, so what a model does after a refusal is its own choice and can be observed.

### Asking a person

When the answer is ask, the loop shows the call on standard error with `?`, then writes this on the terminal and waits:

```
Allow this call? [y/N]
```

- `y` or `yes`, in any case, means yes. Anything else means no, including an empty line and the end of input.
- The loop waits as long as it takes. There is no time limit on a person.
- Ctrl-C while the loop waits ends the run with exit code 130, as at any other time. The record then ends with `approval_asked` followed by `run_ended`.
- The loop asks on `/dev/tty`, the terminal it was started from, whatever its standard input is. If it cannot open `/dev/tty`, there is no person to ask, and the call is refused.
- Anything typed before the question appears is thrown away. Only an answer typed after the person has seen the call counts, so a `y` pressed while the model was working approves nothing.
- If standard error is not the terminal, for example because it goes to a file, the loop also writes the `?` line on the terminal, above the question.

In a container, the loop has a terminal only when Docker gives it one: `docker run -it`. Without `-it`, every call the policy sends to a person is refused, and the result says why.

Each approval covers one call. The question and the answer are written to the record. Nothing is carried forward: the next call asks again, and the next run starts with nothing approved.

### Which tools the model is offered

The model is offered every tool for which at least one rule that can be reached says `run` or `ask`. A tool whose rules all say `refuse`, or that no rule mentions, is left out of the list sent to the model. The model is never told it exists.

A rule with no `path` matches every call to its tool, so no later rule for that tool can ever be reached. Such later rules do not count here. This matters once policy has two levels: a tenant's rule `{"tool": "run_command", "action": "refuse"}` sits in front of the project's `ask` rule, and the tenant's model is not offered `run_command`.

A model can still call a tool it was not offered. That call passes the shape check, because the tool exists, and is then refused by policy.

### The step limit

The loop counts every request it sends to the model, including the one after an empty or cut-off reply and every request for a summary. Before it sends a request, it checks the count. When the count has reached the step limit, it sends nothing more and stops:

```
loop.py: stopped: the step limit of 50 calls to the model was reached
```

The exit code is 4. Nothing is printed on standard output, because the model gave no final answer. The record ends with `run_ended` and the reason `step limit`.

The limit is `max_steps` in the policy: the tenant's value if its file has one, else the project's, else 50. It is policy because it is a rule the loop enforces on a run, whatever the model does.

`MAX_STEPS` in the environment overrides the policy for one run, in either direction. `run_started` records the limit in force, wherever it came from.

### Checking a call

Before a tool runs, the loop checks the call against the tool's description:

- The arguments must be a JSON object. Missing arguments (`null` or an empty string) count as an empty object, because models send that for a tool that takes no arguments.
- Every argument the description marks as required must be present.
- Every argument must be one the description names.
- Every argument must have the type the description gives it.

Policy comes after this check, so a rule never sees a malformed call.

### To the LLM

- One `POST` to `$LLM_BASE_URL/chat/completions` for every turn of the loop and for every summary, sent with Python's own HTTP client.
- The body carries `model`, `messages` (the view) and `tools` (the descriptions of the offered tools). It carries `reasoning_effort` when that setting is not empty. A summary's request carries its own messages, `max_tokens`, and no `tools`. See "The summary".
- An `Authorization: Bearer` header is sent when `LLM_API_KEY` is set.
- From the response the loop reads `.choices[0].message`, `.choices[0].finish_reason`, `.usage.prompt_tokens` and `.usage.completion_tokens`. The whole response goes into the record.
- The reply is read whole. There is no streaming.

### The tool result

The result of a call goes back to the model as one message:

- `role` is `tool`.
- `tool_call_id` is the id of the call it answers: the loop's number for the call, such as `call_00001`. The reply the loop keeps in the conversation carries the same id, so the two agree in every request.
- `content` is `exit N` on the first line, where N is the tool's exit code, followed by what the tool printed, as far as the results' allocation allows. See "A turn's tool results".
- If a tool fails and prints nothing, or only spaces, the loop adds "the tool failed and gave no reason", so the model never gets a bare exit code.
- A tool killed by a signal shows a negative exit code, the signal's number, as in `exit -9`.
- For a call that failed a check or was refused, `content` is the error and no tool ran.
- If the tool could not be started at all, `content` is `error: X could not be started (...)`, with no `exit N` line.

### Out of the loop

- The model's final answer goes to standard output.
- Each call goes to standard error before it runs, or in place of running: `+` for a call that runs, `!` for one that failed the shape check, `?` for one waiting for a person, `x` for one refused.
- The record's path goes to standard error at startup, after a line about the tenant if the tenant is new and a line about the tenant's policy if it has one.
- Exit code 0: the model gave a final answer.
- Exit code 1: the request to the LLM failed, or the model sent two replies in a row that were empty or cut off.
- Exit code 2: no request was given, more than one argument, `MAX_STEPS` is set and is not a whole number greater than 0, `TENANT` is missing or not an allowed name, `LLM_CONTEXT_WINDOW` is missing or is not a whole number greater than 0, `LLM_API_KEY` holds a control character, or the request is too long for the window.
- Exit code 3: the tools directory is missing or holds no tools, a tool could not be loaded, a policy file, the project's or the tenant's, could not be read or is broken, the policy's two shares leave nothing of the window, or the summary's instruction could not be read, is empty or is too long for the window.
- Exit code 4: the step limit was reached.
- Exit code 5: the state directory does not exist or the tool user cannot pass through it, or the record or a saved file could not be created, written or read.
- Exit code 6: the view could not be made to fit. A summary failed twice, or the view was still too large.
- Exit code 130: stopped with Ctrl-C.
- Exit code 143: stopped by SIGTERM, as `docker stop` sends.
- Exit code 129: stopped by SIGHUP, when its terminal went away.

## The six tools

| Tool | Arguments | What it does | Its own limits |
|---|---|---|---|
| `run_command` | `command` | Runs the command with `bash -c`, with no input. Returns its output and error output together. | None. Nothing limits how long a command runs, and a process the command leaves in the background is not stopped. |
| `read_file` | `path`, `start_line`, `line_count` | Returns the file's content. With `start_line`, it starts at that line. With `line_count`, it returns at most that many lines. It returns whole lines, up to the results' allocation. When that is less than the whole file, a last line says which lines were returned, how many the file has, and how to ask for the next ones. | Only files inside the working directory or this run's saved output. A single line longer than that is cut. |
| `search` | `pattern`, `name`, `path`, `ignore_case` | Finds text inside files, files by name, or both. `pattern` is an extended regular expression, as `grep -E` takes. `name` is a file name pattern such as `*.md`. `path` is where to start, the working directory if left out. A content search prints `file:line:text`, one match a line. A name search prints one path a line. Binary files are skipped. | At least one of `pattern` and `name`. At most 100 lines, each cut at 200 bytes, and never more than the results' allocation. A last line says how many more matches there were. Only inside the working directory or this run's saved output. It never writes. |
| `write_file` | `path`, `content` | Creates the file, or replaces it, with exactly that content. Creates missing directories. Writes a temporary file and moves it into place, so a failed write leaves any earlier file as it was. | Only files inside the working directory. |
| `edit_file` | `path`, `old_text`, `new_text` | Replaces one exact occurrence of `old_text` with `new_text`. Fails if `old_text` is missing or occurs more than once. Like `write_file`, replaces the file in one step, so a failed edit leaves it as it was. | Only existing files inside the working directory. |
| `ask_human` | `question` | Writes the question on the terminal (`/dev/tty`), without its control characters, and returns the line the person types. | Needs a terminal. With none, it fails and says no person is available. An empty answer is returned as "the person gave no answer". |

`search` is new, and `read_file` has two new arguments. The other four are unchanged from stage 2. The model chooses to call `ask_human`, so it is an ordinary tool call: its question and the person's answer are in the record as `tool_started` and `tool_result`. An approval is the loop's own question, and has its own two events.

`run_command` can do everything the other file tools do. The file tools exist for control: a call to `write_file` tells the loop what is being done and to which file, so a rule can allow it, or ask about it, by path. A `run_command` call tells the loop only that some command will run.

`search` is `grep` and `find`, which `run_command` could already run. It exists for control too. Its output is bounded, so a broad search cannot fill the window. It has a name the policy can see, so it can run without a person reading each command. A search that finds nothing succeeds: it prints `No matches.` and exits 0. A pattern that is not a valid regular expression, or a path outside its bounds, exits with another code and says why.

`read_file` reads in pieces so that the model can reach the middle of a long file or a long saved output. The results' allocation would otherwise show it the same start and end every time it asked.

The file tools write only inside the working directory. `read_file` and `search` also read this run's saved output. That boundary is the tool's contract. Whether the agent may use a tool at all, and on which paths, is policy, which the loop decides.

## The shipped policies

`policy.json`, the project's policy, is the file shown under "The policy file". Each line is a choice:

- A run may call the model 50 times.
- The reply has a quarter of the window, and one turn's tool results have a quarter. The static part and the history share the other half.
- The file tools and `search` run without asking. They name the file or the place they touch, and they cannot leave the working directory and the run's saved output.
- `run_command` asks every time. The loop cannot read a shell command, and a list of dangerous commands would fail, because the shell has many ways to do one thing. So the tool that takes a free-form command is the one a person reads. Doing file work through the shell costs the model an approval each time, and the named file tools do not, which is what moves a model off the shell for file work.
- `ask_human` runs.
- Anything else is refused.

`policy-example.json` is the default with two rules added in front of the `write_file` and `edit_file` rules:

```json
{"tool": "write_file", "path": "src/*", "action": "ask"},
{"tool": "edit_file",  "path": "src/*", "action": "ask"},
```

With it, the file tools run anywhere in the working directory except under `src`, where they ask first. To use it, point `POLICY_FILE` at it. The loop is not edited.

`policy-reports.json` is for the README's example and for nothing else. It has no rule for `search`, so that tool is not offered, and its `run_command` rule says `run`. Nobody reads a command before it runs, so it belongs in a throwaway container with a folder that can be lost.

`tenants/example/policy.json` is the tenant policy shown under "Two levels of policy". A run with `TENANT=example` uses it. A run for any other tenant, such as `demo`, gets the project's policy alone.

## Decisions

| Decision | Reason |
|---|---|
| The loop is Python from stage 1 on. | Reading descriptions, checking arguments and handling several calls are logic, and Article 1 keeps bash for glue. |
| Python's standard library only. | Fewer parts to keep working over a long time. |
| A tool is a separate program. | The operating system already knows how to start a program, pass it input and report its exit code. A tool can be written in any language, and adding one does not change the loop. |
| A tool describes itself. | The description and the code that honors it live in one file, so they are harder to let drift apart. |
| A tool the loop cannot describe stops the loop at startup. | A tool that half works is worse to debug than a loop that refuses to start. |
| The loop checks a call before it runs. | A call the loop cannot read must never be taken for a final answer, and must never run. |
| A failed check goes back to the model as the call's result. | The model can read the error and send a corrected call. |
| Every call in a reply gets a result. | The API expects an answer to every call, and the model needs to know what happened to each. |
| Calls in one reply run in order, one at a time. | A later call may depend on an earlier one. |
| A failed or refused call does not stop the calls after it. | Each result is information for the model. |
| An empty reply gets one more try. | It is usually a slip by the model. Two in a row means the run is not going anywhere. |
| The tool that runs commands is named `run_command`. | At stage 0 it was `bash`, a name that existed only inside the loop. A tool is now a file, and a file named `bash` could be mistaken for the shell, or run in its place. |
| The file tools are bash, except `edit_file`. | Returning or writing a file is glue. Exact replacement of arbitrary text is logic. |
| The file tools write only inside the working directory. Two of them also read the run's saved output. | It is part of each tool's contract: a named tool does what its name says and no more. |
| A tool implements only what its article needs. | A feature that belongs to a later article arrives with that article, where it is explained. |
| A tool reports its own failure in its result. | The model corrects itself from the error text. A crash dump stays out of the conversation. |
| The policy is a file the loop reads. | A rule in the prompt is a request. A rule in the loop is a fact. A file can be read, changed and checked without touching the loop. |
| The policy is checked after the shape check. | A rule should only ever see a well-formed call. |
| Three answers: run, ask, refuse. | Some calls are safe, some are never wanted, and for the rest a person decides. |
| The first matching rule decides. | A reader can find the rule that applies by reading from the top. |
| No matching rule means refuse. | A new tool does nothing until someone decides it may. A typo in a rule fails safe. |
| A rule that names a tool not loaded stops the loop. | A misspelled rule would otherwise do nothing, silently. |
| Rules match `run_command` by name only. | A shell command cannot be read reliably, and a list of dangerous commands always misses one. |
| Path rules match the resolved path. | The text of a path can name one file many ways. The file the call would touch is what the rule is about. |
| A refusal does not end the run. | The model may find another way. A model that keeps trying runs into the step limit. |
| A refusal's message states what happened and gives no instruction. | Advice to the model would be a request. The loop enforces the refusal whatever the model does next. |
| A tool the policy can only refuse is not offered. | The model sees only what it may use. Offering a tool that will always be refused wastes the model's calls and the prompt's space. |
| Approval happens at the terminal. | The person who started the run is there to answer. |
| Approval is asked on `/dev/tty`. | The terminal is where the person is, whatever the loop's standard input is. With no terminal, no one can approve, so the call is refused. |
| A person has no time limit. | Approval is a real stop. A run waiting on a person costs nothing. |
| `ask_human` is an ordinary tool. | It is a file in the tools directory, with a description, and policy decides whether the model may use it, like any other tool. |
| The step limit counts calls to the model. | Each call to the model is a step the loop takes. A run that never gives a final answer ends. |
| The step limit defaults to 50. | A sensible value that the examples fit inside. |
| The step limit is part of the policy. | It is a rule the loop enforces on a run, which is what policy is. In the policy file it can differ by tenant with no second mechanism. |
| `MAX_STEPS` overrides the policy's step limit for one run. | The person starting a run can shorten or lengthen it without editing a file. That person already chooses the tenant and the project's policy file. |
| Policy has two levels, project and tenant. | Tenants exist from this stage on. Some rules are the same for everyone and some belong to one user or team. |
| The tenant's rules are checked first, then the project's. | A tenant's file then holds only what differs, and the project's policy stays in one place. Replacing the project's file whole would make every tenant repeat it and miss every later change to it. |
| The two lists are joined, and the first match still decides. | One rule for reading a policy, whichever file a rule is in. |
| A tenant's policy lives beside the project's policy, outside the state directory. | What the agent must not change has to be outside what its tools can write to. A policy belongs with the loop's own files, which belong to root. The state directory holds what the loop writes, and a policy is what a person writes. |
| A broken tenant file stops the loop. | Falling back to the project's policy would drop the tenant's rules without a word, including the ones that tighten it. |
| The record holds the rules in force, in order. | A rule number in the record then means something without either policy file, which may have changed since. |
| The loop still runs in a container, with the LLM outside it. | Unchanged from stage 0. Policy decides which calls run. The container is still the only thing that limits what a call that runs can do. |
| The record is one file per run, one event per line. | A file needs no service to write it and no program to read it. A line a time suits `tail`, `grep` and `jq`, and a file that is only added to is easy to reason about. |
| No message is repeated from turn to turn. | The request repeats the whole conversation on every turn. Storing each request would grow the record with the square of the run's length and say nothing new. |
| Every request can be rebuilt from the record. | It is the test that the record is complete: if something the model was shown is missing, the rebuilt request differs from the one sent. |
| Every event is synced before the next action. | The record must hold everything that happened. A line still in memory when the machine stops is an action with no record. One rule for every event is simpler to state and to test than a rule for some. |
| A record that cannot be written stops the loop. | Fail early and loudly. A loop that carried on with a warning would turn "everything is recorded" into a hope. |
| No setting turns that off. | A switch for running unrecorded would be used. |
| The state directory defaults to `state` beside `loop.py`. | The tools and the policy are found the same way, so everything the loop uses is in one place. A service installed on a machine would keep its state under `/var/lib`. This is an example to read, and one place is easier to find. |
| The loop never creates the state directory. | In a container, a directory the loop made would vanish with the container, and the record with it. A missing directory is the sign that the volume was forgotten. |
| The record opens after every other startup check. | A run that never started should leave nothing behind to be mistaken for one. |
| The state directory is outside the working directory. | The file tools cannot leave the working directory, so they cannot touch the record. |
| A tenant must be named. There is no default. | A default tenant is how a system built for many becomes a system for one: code that works without naming a tenant stops being written with tenants in mind. |
| A tenant name is letters, digits, `-` and `_`. | The name is used as a directory name. A stricter rule than the filesystem's leaves no room for a name that means something to the shell or walks out of the directory. |
| A tenant's directory is created on first use, with a message. | Nothing about a tenant exists yet except its directory, so a separate step to create one would be ceremony. The message catches a mistyped name. |
| The loop numbers a run's calls itself, `call_00001` and up. | The record ties the lines about one call together by its id, so the id has to be unique within the run, and a service's ids are not in the loop's hands. A number also reads better than random letters and shows the order of the calls. |
| In the container, tools run as another user than the loop. | The agent must not be able to change its record, its policy, its tools or the loop. File ownership is the mechanism the kernel already has for that, and it holds whatever the policy says and whatever a person approves. |
| File ownership does this, where a read-only mount cannot. | A mount is read-only for a whole container. The loop must write the record and shares its container with the tools at this stage. A read-only mount fits once tools have a container of their own. |
| Tools cannot read `record.jsonl`. | A record can hold what another run's tool printed, for any tenant, and it holds every raw response from the model. Nothing a tool needs is only there: each call's arguments and output are files of their own. |
| A working directory that does not belong to the tool user stops the loop. | Otherwise every write by a tool would fail in the middle of a run, one call at a time. |
| A run id is the time plus a counter. | A reader can find a run by when it happened, and `ls` sorts them. A random id would be as unique and would say nothing. |
| The filesystem decides which run gets a name. | Creating a directory succeeds once. That is all the locking two runs need. |
| The model's reply is recorded as received. | Choosing fields means deciding today what will matter later. The whole response costs little and leaves nothing out. |
| The kept message is recorded beside the response. | The loop sometimes repairs a reply before keeping it. The record shows both what arrived and what the loop made of it. |
| A marker is written before the loop waits. | A record cut short then shows whether the loop was waiting on the model, on a person or on a tool. |
| After a failed write, nothing more is written. | A line added after a partial one would leave a broken line in the middle of the record. A broken line can then only ever be the last. |
| Every ending the loop controls is recorded, Ctrl-C, SIGTERM and SIGHUP included. | A finished run then always says how it finished. A record with no `run_ended` is a run still going, or one stopped in a way nothing can record. |
| The first event carries a format number. | The layout will change, for example when one run can start another. A reader of an old record needs to know which layout it has. |
| The record keeps what a tool printed, as it was. | A record with parts removed is no longer complete, and deciding what counts as a secret is a judgment the loop cannot make. The record is as sensitive as the files and commands it describes. |
| `reset.sh` deletes everything or nothing. | It is a helper for trying the examples again from a clean start. Choosing which runs to keep is a different job, for a later article. |
| The loop builds every request from the record. | The record is then the only copy of the conversation, so what the model is shown cannot drift from what was written down. |
| The view can be worked out from the record alone. | Anyone can see what the model was shown on any turn, with the record and nothing else. The values the view depends on are in `run_started`. |
| The rebuild test has code of its own. | A test that used the loop's code to rebuild a request would compare that code with itself. |
| The window size must be given. There is no default. | It is a fact about the model as the server loaded it, and this API gives the loop no way to ask. A number that is too small wastes the model. One that is too large lets a server drop the front of the conversation. |
| The window is divided into four parts, each with an allocation. | Every part of a request then has a known place, and the two that can outgrow theirs each have one mechanism. Anything more refined attaches at one of those two places. |
| What the loop manages is the input. | No server reserves anything for the reply. The reply gets what the input leaves, so the loop keeps the input inside its allocations. |
| The static part is measured and has no share. | The loop cannot shorten it. A share for it would go unused when the request and the tools are small, and end the run when they are large. The history has what it does not take. |
| The loop takes its sizes from the service's counts. | The loop cannot count tokens for every model, and the service counts every request and every reply. The one thing it has not counted yet, this turn's tool results, has a fixed allocation. |
| The results' allocation is in bytes. | A token is at least one byte, so bytes never undercount, and a column of figures does run to about a token a byte. |
| The loop acts before the input is over its allocations. | Some servers drop the front of a request that is too big and say nothing. The loop cannot count on an error to tell it. |
| The person's request is always in the view. | It is what the run is for, and it is the first message a server would drop. |
| The results of one reply share one allocation. | A limit on each result would not limit a reply that makes many calls. One allocation for the turn covers one very large output and many ordinary ones. |
| A result that does not fit is shown as its start and its end. | The start says what the output is. The end is where a command reports its total or its error. |
| A call whose result cannot be shown still runs. | The model asked for it, and a later call in the same reply may depend on it. Its output is saved, and the model is told where. |
| Every call's arguments and output are files. | One rule for every call, big or small. The loop can then always name a file, and the model can always go back. |
| A tool's output goes to its file as it arrives. | The loop no longer holds it in memory, so its size is the disk's concern. |
| Tools can read saved output and cannot change it. | The model has to be able to go back for what the view left out. What the agent must not change stays outside what its tools can write to. |
| The model writes the summary. | Text cannot be shortened by rule without losing what it says. A summary keeps the sense of many steps in a few lines. |
| The newest turn is never summarized. | The model has not acted on it yet. A summary of results it has not read would stand between the model and what it asked for. |
| A summary that fails ends the run. So does a view that still does not fit. | History is never cut without the loop's knowledge. A run that carried on with part of its history silently gone would be working on a task it can no longer see whole. |
| The summary's instruction is a file. | It can be read and changed without touching the loop. `run_started` records the text, so a summary's request can be rebuilt after the file has changed. |
| The two shares are policy. | They are rules the loop enforces on what the model is shown. In the policy file a tenant can differ, with no second mechanism. |
| Every call to the model counts toward the step limit. | A request for a summary is a call to the model like any other, so it is counted like any other. |
| A cut-off reply is never used. | Its text would be printed as if it were a whole answer, and a call cut off partway may be missing arguments. |
| After a cut-off reply the model replies again from the start. | The reply ran out of room. A continuation would begin with less. |
| Cut-off replies and empty replies share one count. | Both are replies the loop cannot use. Two in a row means the run is not going anywhere. |
| The window setting is required and is not checked. | It is a fact about the server, and this API gives the loop no way to ask for it. A default would be a guess. |
| `search` is a tool of its own. | Its output is bounded, and it has a name the policy can see. A `grep` through `run_command` would ask a person every time. |
| `search` takes a regular expression. | Models send them. A plain-text search would treat one as literal text and find nothing. |
| `read_file` returns part of a file. | Under an allocation, reading a long file whole returns the same start and end each time. |
| The file tools learn the allocation from the loop. | They can then return whole lines and say which ones, so the model knows exactly what it saw. |
| Continuing an earlier run is left for Memory. | With the view built from the record it is nearly free. What carries from one run to the next is that article's subject. |

## Known limits

Stage 4 exists to show how the context view works. Real work needs the stages that follow.

This section lists the gaps a later article closes. Smaller bugs I know about are listed in [KNOWN-BUGS.md](KNOWN-BUGS.md).

Closed since stage 3:

- The conversation grows with every step. A summary replaces the steps so far when the history has outgrown its allocation.
- One call's output goes into the conversation whole. One turn's results share an allocation. The whole of each is in a file.
- Tool output is held in memory. It is written to a file as it arrives.
- A reply cut off by the model's output limit is taken as the final answer. Such a reply is never used.

Open at stage 4:

| Limit | What happens | Addressed in |
|---|---|---|
| The loop cannot read a `run_command` call. | Policy can send every command to a person, and the default does. Once the person says yes, the command runs and the loop does not know what it does. | The sandbox |
| An approval covers one call. | Every `run_command` call asks, in every run. Each answer is recorded, and none is used again: nothing like "always allow this" is kept. | Memory |
| Nothing carries over between runs. | The records of earlier runs are on disk, and the next run does not read them. It starts with no knowledge of this one. | Memory |
| Tools share the loop's container. | They run as a user with no special rights, so they cannot install a package or change the loop, its tools, its policy or its records. An approved `run_command` can still download and run any program in the working directory. Tools can read the loop's settings, API key included. They share the container's network. With the Linux run command that is the host's network, so they can reach any service listening on the machine. Under rootless Docker, the host network is Docker's own network namespace: they reach the ports your other containers publish, but not services that listen only on the machine itself. Nothing limits their CPU, memory or disk use. | The sandbox |
| Tenants are not kept apart. | A tenant is a name and a directory. Every tenant's runs share one working directory, so a run for one tenant can read and change the files another tenant's run left there. | The sandbox |
| Anyone can be any tenant. | Any allowed name is accepted. A mistyped name becomes a new tenant, with a message. Nothing decides who may be a tenant. | The sandbox |
| The record keeps whatever a tool prints. | A command that prints a password or a key puts it in the record, where it stays. The loop does not write its own API key, but a tool can read the loop's settings and print them. | Stays, by design. The sandbox takes the loop's settings out of a tool's reach. |
| The record grows without limit. | Every run adds a directory, and every call adds two files to it. `reset.sh` deletes everything at once, for starting over. Nothing deletes old runs and keeps new ones. | Bonus article |
| An approval does not say who gave it. | `approval_answered` holds the answer and the time. The person is whoever was at the terminal. | Not assigned yet |
| A killed loop leaves a record with no ending. | After `kill -9` or a power loss, the record has no `run_ended`, and its last line may be cut short. The record up to that point is whole. A run still going looks the same, so the record alone cannot tell the two apart. | Stays. |
| The file tools' boundary protects nothing by itself. | An approved `run_command` can read every file the tool user may read, outside the working directory too, and can write anywhere in the working directory. So keeping the file tools inside the working directory limits only those tools. | The sandbox |
| No time limit on a tool. | A tool that never finishes, such as a command that runs forever, holds the loop until someone stops it. The loop's only limit on a tool is the 10 seconds it gives each tool to describe itself at startup. | The sandbox |
| A background process blocks the loop. | If a command starts a process in the background, the loop waits until that process exits or closes its output. | The sandbox |
| Ctrl-C leaves a running command behind outside a container. | The loop exits and the `run_command` tool's command runs on until it ends by itself. The same holds for SIGTERM and SIGHUP. Inside the container, the container's exit ends it. | The sandbox |
| A command can type into the terminal. | A tool shares the loop's terminal. On a kernel that allows the `TIOCSTI` call, a process can push characters into that terminal as if a person had typed them. So a command a person approved can leave a process behind that answers `y` to a later question, or sends Ctrl-C. The record then holds an approval that no person gave. File ownership does not prevent this. The fix is a session of its own for a tool's processes, with no terminal. | The sandbox |
| A command can read the terminal. | With `docker run -it`, a command that opens `/dev/tty` itself, as a password prompt does, can read what the person types. Its standard input is still empty. | The sandbox |
| The volume keeps its files. | Files from earlier runs stay in the working directory until the volume is deleted. | The sandbox |
| A hard link crosses the file tools' boundary. | A hard link inside the working directory to a file outside it can be read and edited. A path rule cannot see it either. | The sandbox |
| The answer is not checked. | Whatever the model says last is printed. | Monitors |
| Nothing judges the model. | The live check confirms that a model can call a tool. Nothing tells a good model from a poor one, and a model's own refusals cannot be relied on. | Choosing the model |
| Checking a call is shallow. | The loop checks that arguments are present and of the right type, and a path rule reads the `path` of a file call. It does not judge any other value. A rule cannot be a program: nothing runs a check of its own on a call before it runs, or on its result after. | Monitors |
| No time limit or retry on the LLM request. | A request that hangs, hangs the loop. One failed request ends the run. | Not assigned yet |
| Each `run_command` call runs in a fresh shell. | A `cd` or a variable set by one call is gone in the next. | Not assigned yet |
| Text sent with a tool call is not shown. | It goes into the conversation and the record. On the terminal the reader sees only the call. | Not assigned yet |
| Output that is not text is altered. | Bytes that are not valid UTF-8 are replaced before the output reaches the model. The record holds the altered text. The saved file holds the bytes as printed. | Not assigned yet |
| Tested on Linux only. | The macOS and Windows run command has not been tested. | Not assigned yet |
| A summary can leave something out. | The model writes the summary, and a particular it drops is no longer in what the model is shown. It is still on disk, in the record and the saved files, and the model has to go back for it. | Stays. |
| When the view cannot be made to fit, the run ends. | A summary is the only way the loop shortens history. One reply from the model that is itself very large, such as a call with a long file in its arguments, can be more than it can handle. Nothing shortens further. | Not assigned yet |
| The loop's sizes are estimates. | They rest on the service's counts and on the results' allocation. The loop's own short lines are not counted until a turn later, and neither are the lines that say where an output is. A reply that makes a great many calls adds one such line for each. The reply's allocation absorbs this in ordinary runs. | Stays. |
| With no counts the loop uses a part of the window. | A service that reports no token counts leaves the loop to go by bytes, which for prose is about four times too many. Summaries then come about four times too early. In a small window an ordinary summary, measured in bytes, can be more than the history's allocation, and the run ends. | Stays. |
| The results' allocation is small in a small window. | It is in bytes, one for each token of its share. A quarter of a 6,144-token window is 1,536 bytes, about 250 words, for all the results of one reply. | Stays. |
| A result cut to fit can end mid-sentence. | A result that does not fit is shown as its start and its end. For a tool that closes its output with a line of its own, as `read_file` does, the model may see that line without most of what it describes. | Stays. |
| A window setting that is too large is not caught. | The loop takes `LLM_CONTEXT_WINDOW` as given. With a setting larger than the window the server loaded, a server such as Ollama drops the start of a long request and answers as if nothing had happened. | Stays. |
| Saved output can be read across runs and tenants. | `read_file` and `search` keep to their own run's saved output. The kernel does not hold a tool to it: an approved `run_command` that guesses another run's id can read that run's saved output, whichever tenant it belongs to. | The sandbox |
| A path rule does not cover everything a `search` reads. | A rule sees where a search starts. It matches nothing when a search starts at the working directory itself, and a search that starts above a restricted folder reads through it. No shipped policy restricts reading. | The sandbox |
| A tool that never stops printing fills the disk. | Its output is written to a file as it arrives, so it no longer grows the loop's memory. | The sandbox |
| One very long line cannot be read in pieces. | `read_file` returns whole lines. A single line longer than the results' allocation is cut, and the rest of it can be reached only with `run_command`. | Not assigned yet |
