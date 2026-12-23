# Design notes

These notes describe the code at tag `article-07`: stage 5, the sandbox.

They grow with the series. Each article's tag carries the design as it stands at that stage. A section is added when the code it describes arrives. The notes for stage 0, the bare loop, are in this file at tag `article-02`. The notes for stage 1, tools, are at tag `article-03`. The notes for stage 2, policy, are at tag `article-04`. The notes for stage 3, the record, are at tag `article-05`. The notes for stage 4, context, are at tag `article-06`.

## Design goals

The series builds toward four goals, set out in [Article 1](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife). Stage 5 meets the first three and most of the fourth.

| Goal | Meaning | At stage 5 |
|---|---|---|
| 1. OS first | Use what the operating system already provides before writing anything in a general-purpose language. | Met. Each tool is a separate program. The record is a file the loop appends to, read with `cat`, `tail` and `jq`. Each call's arguments and output are files. `search` is `grep` and `find`. The filesystem keeps two runs apart. Each call of a tool runs in a container of its own, which is how the operating system keeps one process apart from the rest, and a mount decides what that tool may read and change. |
| 2. State you can read | The system's state is files and text. | Met for a run. The policy is a file. The conversation, every refusal and every approval are lines in the run's record. What the model was shown on any iteration can be worked out from that record. Every call's arguments and output are files beside it. A run that stopped can be resumed from its record. Nothing yet carries from one run to the next. |
| 3. Policy lives in the loop | A rule in the prompt is a request. A rule in the loop is a fact. | Met. Every call passes a policy the loop reads from files, before it runs. The model never sees the policy and cannot change it. How much of the conversation the model is shown is the loop's decision too, set in the same files. So is what a call can reach once it runs: the loop builds each tool's container, and the limits on it are in those files. What the policy cannot do is read a `run_command` string, so it sends that tool to a person. |
| 4. Multi-tenant from day one | Each user's or team's files, memory and sessions are kept apart from everyone else's. | Met for what a tool can reach. Every run belongs to a named tenant, and the loop does not start without one. A run's state lives under its tenant's directory. A tenant has a policy of its own if it wants one, and a working directory of its own. A tool is given its own tenant's working directory and its own run's saved output, and nothing of any other tenant's. The series does not manage who a person is: the loop takes the tenant's name from whoever starts it. Memory and sessions arrive with later stages. |

## What changed from stage 4

At stage 4, policy decided whether a call ran. A call that ran could reach whatever the loop's container held. Stage 5 adds the second control, the sandbox: it decides what a call can reach once it runs.

- **A container for each tool call.** The loop starts a container for the call, hands it the arguments, reads its output and removes it. Files in the working directory are all that carry from one call to the next.
- **A working directory for each tenant.** A tool is given its own tenant's directory and its own run's saved output. No other tenant's files, no other run's output and no record are in its container.
- **None of the loop's settings.** A tool starts with a short fixed list of values. The API key is not among them.
- **No network.** A tool's container has none.
- **No terminal.** A tool's container has none either. `ask_human` is the one tool that stays beside the loop, because it needs the terminal.
- **Limits on every call.** A time limit, a ceiling on what the call may print to its saved file, and limits on memory, CPU and the number of processes.
- **A tool says where it runs.** Its description carries that, and the loop refuses to start with a tool that does not say.
- **The loop needs Docker.** Its own container is given the Docker socket, which is how it starts a tool's container. Docker Engine 26.0 or newer.
- **A stopped run can be resumed.** `RESUME` names the run. It carries on from its record.
- **Iterations.** One pass through the loop is an iteration. The limit on a run's length is `max_iterations`, in place of `max_steps`, and it counts iterations. A request for a summary is a different kind of call from the loop's main one and is left out of the count.

## The loop

Before the first iteration, the loop checks its settings, loads the tools, the policy and the summary's instruction, tries the sandbox once, and opens the record. The record's first line is `run_started`. One pass through the six steps below is an iteration.

1. **Build.** Read the run's record and build the view from it: the person's request, the summary if there is one, and every message since.
2. **Fit.** Work out the size of the history and its allocation. If the history is over its allocation, ask the model to summarize the steps so far, record the summary as `summary_added`, and build the view again. The summary's own request is recorded as `model_request` and `model_reply` too. It is not an iteration. If there are no older steps to summarize, if the summary fails twice, or if the history is still over its allocation, stop with exit code 6.
3. **Send.** If the loop has already made as many iterations as the iteration limit allows, stop with exit code 4. Otherwise record `model_request`, then send the view and the offered tools' descriptions to the model.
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
   - **Run.** Record `tool_started`. Start the tool in a container of its own. Write its output to a file as it arrives, and keep its start and its end for the model. If the call passes its time limit, or its output reaches the ceiling, remove the container and say so in the result.
6. **Append.** Record one `tool_result` for every call, in order. Go to step 1.

Every "record" above means: append one line to the record and wait until it is on disk. Only then does the loop go on. A saved file is on disk before the line that names it. If any of that fails, the run ends with exit code 5.

A call that fails a check, or that policy refuses, is never run. Its result goes back to the model as that call's result, and the calls after it in the same reply still go ahead. A refusal does not end the run. A model that keeps sending a refused call reaches the iteration limit.

## Parts

| File | Role |
|---|---|
| `loop.py` | The loop: the program that is run. Python, standard library only. It holds the startup, the loop itself and the handling of a call, and uses the nine files below. |
| `config.py` | The settings, read once from the environment, and the fixed values more than one file uses. |
| `state.py` | What the loop keeps while it runs: the parts of the window, the sandbox, the run, the open record. |
| `shutdown.py` | `die()`: stop a call that is running, discard a run that never started, print the reason and exit. |
| `record.py` | The record: the state directories, writing and reading events, ending a run, opening a stopped run's record. |
| `model.py` | The request to the LLM, and reading the reply. |
| `context.py` | What the model is sent: each call's saved output and the result shown, the view, sizing a request, the summary. |
| `sandbox.py` | Running a tool, in a container of its own or beside the loop, the check of the sandbox at startup, and who a tool runs as. |
| `tool_schema.py` | Loading the tools by asking each for its schema, and checking a call against the schema of the tool it names. |
| `policy.py` | The policy: reading the files, the tools offered, looking a call up, asking the person. |
| `policy.json` | The project's policy: the rules, the iteration limit, the two shares of the window and the limits on a tool's call that every tenant gets unless its own policy says otherwise. |
| `tenants/<tenant>/policy.json` | A tenant's policy, beside the project's. Its rules are checked before the project's. One ships, for a tenant named `example`. |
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
| `Dockerfile` | The container image the loop, its tools, its policies and its tests run in. Each tool's container is started from the same image. It holds the Docker client and does not contain the state directory. |
| `reset.sh` | A helper for the reader: it deletes the two Docker volumes the README uses, the working directory and the state directory, to start again from a clean state. It runs on your machine, not in the container. |
| `tests/test_loop.py` | Mechanics tests. They run the loop against a scripted stand-in for the LLM. One of them rebuilds every request from the record alone, with code of its own. |
| `tests/fake_llm.py` | The scripted stand-in. It keeps every request it receives, for the rebuild test. |
| `tests/fake_docker.py` | A stand-in for the `docker` command, for the mechanics tests of the sandbox. It notes every command line it is given and runs a container's program as an ordinary process. |
| `tests/live.sh` | A one-request check against a real LLM. |

## Interfaces

### Starting the loop

`loop.py "your request"`. One argument. To resume a stopped run, no argument, with `RESUME` set. `loop.py --help`, or `-h`, prints how to start the loop, its settings and its exit codes on standard output and exits 0. It is looked for before any setting is read, so it needs nothing set, and a request that is exactly `--help` or `-h` cannot be sent. Settings come from the environment:

| Setting | Meaning | Default |
|---|---|---|
| `LLM_BASE_URL` | The API's base URL | `http://localhost:11434/v1` in the script. The container image sets `http://host.docker.internal:11434/v1`. |
| `LLM_MODEL` | Model name | `qwen3.6:27b` |
| `LLM_API_KEY` | API key | none |
| `LLM_REASONING_EFFORT` | How much the model thinks before it answers | `none`. An empty value leaves the field out of the request. |
| `LLM_CONTEXT_WINDOW` | The size of the model's window, in tokens, as the server loaded it | none. It must be set. |
| `TOOLS_DIR` | The directory the loop loads its tools from | the `tools` directory beside `loop.py` |
| `POLICY_FILE` | The project's policy file | `policy.json` beside `loop.py` |
| `MAX_ITERATIONS` | The iteration limit for this run, in place of the policy's | none. The policy decides. |
| `RESUME` | The id of a stopped run to carry on with | none |
| `TENANT` | The tenant this run belongs to | none. It must be set. |
| `TOOL_RUNNER` | How a tool is run: `docker` for a container of its own | none in the script: tools run beside the loop. The container image sets `docker`. |
| `TOOL_IMAGE` | The image a tool's container is started from | `loop-up` |
| `WORK_VOLUME` | The name of the Docker volume mounted as the working directory | `stage5`, the name the README uses |
| `STATE_VOLUME` | The name of the Docker volume mounted as the state directory | `loop-up-state`, the name the README uses |
| `TOOL_USER` | The user every tool runs as | none in the script: tools run as the loop's own user. The container image sets `tool`. |
| `STATE_DIR` | The directory that holds every tenant's state | the `state` directory beside `loop.py`, which is `/opt/loop-up/state` in the container |

The iteration limit lives in the policy, as `max_iterations`. `MAX_ITERATIONS` overrides it for one run. If it is set, it must be a whole number greater than 0. Any other value stops the loop at startup with exit code 2. An empty value counts as not set. `MAX_STEPS`, the setting's name at earlier stages, also stops the loop with exit code 2 if it is set, and the message gives the new name. Ignoring it would let a run that was meant to be short go on to the policy's limit.

A path given in `TOOLS_DIR`, `POLICY_FILE` or `STATE_DIR` may be relative. It is read from the directory the loop is started in.

`TENANT` must be set, and neither the script nor the container image gives it a value. With no tenant, or a name the next section does not allow, the loop stops at startup with exit code 2.

`WORK_VOLUME` and `STATE_VOLUME` are the two volume names on the `docker run` command. The loop asks Docker to give a tool one directory of each volume, and Docker knows a volume by its name. A container has no dependable way to learn the names of its own volumes. A reader who follows the README uses its names and sets neither. Someone who mounts volumes under other names sets both. A name that does not match is caught at startup (see "Startup").

`LLM_CONTEXT_WINDOW` must be set too, to a whole number greater than 0. The window is a fact about the model as the server loaded it. The loop cannot ask the service for it through this API and cannot set it, so a person has to state it. See "The window".

### Startup

The loop checks things in this order and stops at the first that fails:

| Check | Exit code if it fails |
|---|---|
| One argument, the request. With `RESUME` set, no argument. | 2 |
| `MAX_STEPS` is not set | 2 |
| `MAX_ITERATIONS`, if set, is a whole number greater than 0 | 2 |
| `TENANT` is set and is an allowed name | 2 |
| `LLM_CONTEXT_WINDOW` is set and is a whole number greater than 0 | 2 |
| `LLM_API_KEY` holds no control character, such as a new line | 2 |
| `TOOL_RUNNER` is `docker` or not set | 2 |
| `TOOL_USER`, if set, names a user that exists and is not root, and the loop is root | 2 |
| With `TOOL_RUNNER` set to `docker`: `TOOL_USER` is set, `TOOLS_DIR` is the image's own tools directory, each of `WORK_VOLUME` and `STATE_VOLUME` has the form of a volume's name, and `STATE_DIR` holds no comma or quote | 2 |
| The tools load, and each says where it runs | 3 |
| The project's policy loads, and the tenant's if it has one | 3 |
| The policy's two shares leave some of the window for the rest | 3 |
| The summary's instruction can be read, is not empty, and leaves room for a summary | 3 |
| For a new run: the request and the offered tools' descriptions, in bytes, fit in what the reply's allocation leaves of the window | 2 |
| The state directory exists | 5 |
| With `RESUME` set: it has the form of a run id, and the run exists for this tenant | 2 |
| The tenant's working directory exists or can be created, and belongs to the tool user | 2 |
| With `RESUME` set: the run's record can be opened and locked, it is in this stage's format, it did not end with a final answer, and its request still fits the window | 2 |
| The run's directory and its `output` directory can be created, or, on a resume, found | 5 |
| With `TOOL_RUNNER` set to `docker`: Docker answers on its socket, is version 26.0 or newer, has the image and both volumes, and starts one empty container that sees the two directories a tool will be given | 7 |
| For a new run, the record can be created and locked | 5 |

A new run's record is created last. On a resume the record is opened early, because the loop has to read it, and nothing is written to it until every check has passed. A `RESUME` that names no run is refused before the tenant's working directory is looked at, so a mistyped resume creates nothing. A record that cannot be read back stops the loop with exit code 5. The empty container is the sandbox tried once before anything depends on it. It is given the tenant's working directory and the new run's `output` directory, as a tool will be, so one start checks the socket, the image, both volume names and both directories together. It is ten `docker` commands, one of which starts a container. How long that takes has not been measured. If it fails, or the loop is stopped before the record exists, the loop removes the empty run directory it had just made, so a run that never started leaves nothing behind.

The check proves the volumes are the loop's own. Before the start, the loop writes a marker file with a random name into each of the two directories. The container reads its input to the end, as a tool reads its arguments, and looks for both markers. The loop then removes them. A container that does not see a marker was given a different volume from the one the loop has, which is what a wrong or forgotten name leads to. The loop stops with exit code 7 and names the setting to correct. Without this, tools could work in one volume while the loop looked at another.

### The tenant

A tenant is a user or a team: whoever the run is for. `TENANT` names it.

- The name becomes a directory name. It must start with a letter or a digit and continue with letters, digits, `-` or `_`, up to 64 characters in all. Letters means the 26 of ASCII, in either case. Anything else is refused at startup, so a name such as `../other` or `a/b` cannot place a record outside the tenant's own directory.
- There is no default tenant. A loop that ran without one would be a loop for a single user, and code written for a single user is hard to change later.
- A tenant's directories are created the first time the tenant is used: one for its state and one for its work. The loop says so on standard error:

  ```
  loop.py: new tenant "demo": created /opt/loop-up/state/tenants/demo and /work/tenants/demo
  ```

  A mistyped name therefore becomes a new tenant. The message is there so that this is seen. Such a run starts in an empty working directory of its own and cannot touch the files of the tenant that was meant. When the working directory was put there ahead of the run, as the README's seeding step does, the message names the state directory alone. When only the working directory is new, the line reads `loop.py: tenant "demo": created its working directory /work/tenants/demo`.

At stage 5 a tenant is a name, a directory for its records and saved output, a working directory of its own, and a policy of its own if it has one. A tool is given only its own tenant's working directory (see "A tool's container"). The loop takes the tenant's name from the person who starts it. The series does not manage who that person is. That is in the known limits.

### The state directory

The state directory holds everything the loop keeps. At stage 5 that is still the records and the saved output:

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

- **It is not in a tool's container.** A tool is given one directory of it, its own run's `output`, read-only (see "A tool's container"). So no tool can change or delete anything in the state directory, an approved `run_command` included.
- **No tool can read a record.** No record is in any tool's container. `record.jsonl` is also closed to every user but root, which covers `ask_human`, the tool that runs beside the loop.
- **A tool can read its own run's saved output** and no other run's. See "Saved output".
- **It is outside the working directory.** In a container the state directory is a volume of its own, separate from the working directory's volume. The file tools write only inside the working directory, so they would refuse to write here in any case.
- **The loop never creates it.** The state directory must exist before the loop starts, and the container image does not contain it. In a container it exists only when a volume is mounted there. If the volume is left off the `docker run` command, the loop stops at startup with exit code 5:

  ```
  loop.py: the state directory /opt/loop-up/state does not exist. In a container, mount a volume there: -v loop-up-state:/opt/loop-up/state
  ```

  Without this check, a forgotten volume would let the run finish and then lose its record when the container exits.
- **The loop creates what is inside it:** `tenants`, the tenant's directory, `runs`, the run's directory and its `output`. The loop sets each one's mode itself, at every start. Where tools run as another user, the first four can be passed through and not listed (mode 711), `output` and its files can be read (modes 755 and 644), and the record is for root only (mode 600). Where tools run as the loop's own user, everything is that user's alone (modes 700 and 600). Each new name is synced to disk along with the record, so a power loss just after startup does not lose the file's name.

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
| `event` | The kind of event, one of the twelve below. |

The events, and what each adds:

| Event | Written | Fields |
|---|---|---|
| `run_started` | When the record is opened. Always the first line: the signals that stop the loop are held back until it is written. | `format` (the number 3, the version of this layout), `tenant`, `run` (the run id), `request`, `model`, `base_url`, `reasoning_effort` (or `null`), `max_iterations` (the limit in force), `tools` (the descriptions of the offered tools, as sent to the model), `policy_file` (the project's), `tenant_policy_file` (or `null` if the tenant has none), `tenant_rules` (how many of the rules came from the tenant's file), `policy` (the rules in force, the tenant's first, in the order the loop checks them), `context_window`, `results_share` and `reply_share` (the window size and the two shares in force), `allocation` (the two allocations that follow from them: `results_bytes` and `reply`), `summary_tokens` (the most a summary may hold), `summary_instruction` (the instruction's text), `output_dir` (the full path of the run's saved output), `tool_runs` (for each offered tool, where it runs and what it is given), `sandbox` (the runner, the image, the two volume names, the tenant's working directory, Docker's version, and the limits on a call: `tool_seconds`, `output_bytes`, `tool_memory_mb`, `tool_cpus`, `tool_processes`, and for each of the last three whether Docker applies it). |
| `run_resumed` | When a stopped run is started again. It is the first event of that start. | Everything `run_started` carries except `format`, `tenant`, `run` and `request`, as those values stand now. `after` (how the run had stopped: the `reason` of its last `run_ended`, or `no ending`), `torn_line` (the line number of the cut-short line this start found at the end of the record, or `null`; see "How a record ends"), `containers_removed` (the names of any tool containers left over from the run). |
| `model_request` | Just before a request is sent to the model. | `iteration`, counted from 1 at each start. A summary's request carries the number of the iteration that needed it, which is the number of the main request that follows. `purpose`: `main` or `summary`. `bytes` (the size of the request's body). For a main request: `static` and `history` (the loop's figures for those two parts, in tokens, or in bytes where the service has given no count) and `allocation` (the history's allocation for this request). For a summary: `estimate` (the loop's estimate of the tokens the request holds). |
| `model_reply` | When a reply arrives. | `iteration`, `purpose` (as in the request), `seconds` (how long the request took), `response` (the whole response body, as received), `message` (the reply as the loop added it to the conversation, or `null` if it added nothing). |
| `message_added` | When the loop adds a message of its own to the conversation. | `message`. |
| `summary_added` | When a summary takes the place of older steps. | `message` (the summary as the model is shown it), `replaces` (the `seq` of the first and of the last event it stands for), `calls` (the ids of the first and of the last call among them, or `null` if they held no call). |
| `call_refused` | When a call fails the shape check, or the policy's answer is refuse. | `call_id`, `tool`, `by` (`shape` or `policy`), `rule` (the rule's number, or `null`), `reason`. |
| `approval_asked` | When the policy's answer is ask, before the loop goes to the terminal. | `call_id`, `tool`, `arguments`, `rule`. |
| `approval_answered` | When the person answers, or there proves to be no terminal. | `call_id`, `answer`: `yes`, `no` or `no one to ask`. |
| `tool_started` | Just before a tool is started. | `call_id`, `tool`, `arguments`, `rule` (the rule that let it run), `container` (the name of the call's container, or `null` for a tool that runs beside the loop). |
| `tool_result` | When a call has its result, whether a tool ran or not. | `call_id`, `exit_code` (or `null` if no tool ran to an exit), `message` (the result as the model is shown it), `file` (the name of the call's `.out` file), `bytes` (the size of the whole output), `stopped` (`null`, or why the loop ended the call: `time limit`, `output limit` or `interrupted`). |
| `run_ended` | When the run ends. Nothing is written after it unless the run is resumed, so it is the last line of a record whose run is over. | `reason`, `exit_code`, `detail` (the message the loop printed, or `null` if it printed none). |

Notes on the fields:

- **The API key is never written.** No event has a field for it. If the LLM service repeats the key in an error message, the loop replaces it with `[the API key]` before the message is recorded or shown. A key with a control character in it cannot be sent, and is refused at startup. `base_url` is written as it was set.
- **`response` is what arrived. `message` is what the loop kept.** They differ whenever the reply has a tool call. The loop gives each call an id of its own, and makes a call it cannot read into an empty call, before it adds the reply to the conversation. `message` is `null` for an empty reply and for the final answer, because the loop adds neither to the conversation. The final answer is in `response`. It is `null` too for a reply cut off at the output limit and for a summary's reply. A summary reaches the view through `summary_added`.
- **No message is repeated from one iteration to the next.** The request the loop sends on every iteration repeats the whole conversation. The record does not store those requests. It stores each message in one event, when the message first appears. A reply from the model is in its `model_reply` event twice, as it arrived and as kept, and in no later event.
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
| `iteration limit` | 4 |
| `sandbox failed` | 7 |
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
| `run_ended` | The loop ended the run itself, and `reason` says how. Any ending except `final answer` can be resumed. |
| any other event | The run is still going, or the loop was stopped in a way it could not record: `kill -9`, a power loss, or a record it could no longer write. The record alone does not say which. The last event shows the last thing the loop is known to have done. |
| not a whole JSON object | A write was cut short, by a stop in the middle of it or by a full disk. Skip that line. The line before it is the last event. If the run is resumed, the cut-short line stays where it is and the `run_resumed` that follows names it. |

The loop records three stops that come from outside:

- **Ctrl-C.** It records `run_ended` with the reason `interrupted` and exits with code 130.
- **SIGTERM,** the signal `docker stop` and `kill` send. It records `run_ended` with the reason `terminated` and exits with code 143.
- **SIGHUP,** the signal a program gets when the terminal it was started from goes away. It records `run_ended` with the reason `hangup` and exits with code 129. This covers a loop run outside a container. Closing the terminal of a `docker run -it` ends the `docker` command, and whether the loop inside the container is signalled is up to Docker. I have not tested that case.

In each case the loop removes the container of a call that was running, and with it every process the call started, before it records the ending. The call has no `tool_result`. If the run is resumed, it gets one that says it was interrupted.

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
| Results | This iteration's tool results, all of them together. | `results_share` of the window, 0.25 as shipped. | 1,536 bytes |
| Reply | What the model writes back. | `reply_share` of the window, 0.25 as shipped. | 1,536 tokens |

The first three are the input. No server sets room aside for the reply: the reply gets what the input leaves. So what the loop manages is the input.

Two of the parts can outgrow their allocation, and each has one mechanism:

- **The results** are held to their allocation as they come back. See "An iteration's tool results".
- **The history** is replaced by a summary when it has outgrown its allocation. See "The summary".

The other two need no managing. The static part does not change during a run. The reply cannot be longer than what the input leaves.

- **The static part has no share of its own.** The loop cannot shorten it, so a share for it could only go unused or be too small. What it does not take, the history has.
- **The setting must be the window the server loaded.** It has no default, and the loop does not check it against the server. With a setting that is too high the server may drop the start of a request and answer as if nothing had happened. With Ollama, `ollama ps` shows the window a loaded model is running with.
- **The results' allocation is in bytes.** A token is at least one byte, so 1,536 bytes of tool output never hold more than 1,536 tokens. For English prose they hold about a quarter of that.
- **The two shares must add up to less than 1.** The loop checks this at startup.

### Sizing a request

The loop cannot count tokens. Every model splits text its own way, and no one counter serves them all. The service counts, and it reports two figures with every reply: `usage.prompt_tokens`, the tokens in the request, and `usage.completion_tokens`, the tokens in the reply.

- **The static part** is the service's count of the run's first request, which holds the person's request, the tools' descriptions and nothing else.
- **The history** is the service's count of the last request, plus its count of the reply, less the static part. This iteration's tool results are not in that figure: the service has not counted them yet, and they have their own allocation.
- **The history's allocation** is the window, less the reply's allocation, less the results' allocation, less the static part.

When the history is over its allocation, the loop asks for a summary before it sends anything.

- **After a summary** there is no count of the new view yet. The history is then the service's count of the summary, plus the bytes of the summary's first line, which is the loop's, plus its count of the newest reply.
- **A note from the loop** to the model, such as the one that follows a cut-off reply, goes into the history at its bytes until the service has counted it.
- **When no results are waiting,** the results' allocation is the history's too. That is the case after a reply the loop did not keep, such as a cut-off one: the last results are counted in the history, and no new ones are coming.
- **With no counts** the loop goes by bytes: the bytes of the first request's body for the static part, and the bytes of the messages after it for the history. That covers the first request of every run, and a service that reports no counts. Going by bytes is safe and wasteful: for English prose it overstates about four times. The loop says so once on standard error when a reply carries no count.
- **These are estimates.** The loop's own short lines, such as the `exit N` line of a result, are not counted until the service counts them an iteration later. The reply's allocation absorbs that.

`model_request` records the body's size in bytes, the two figures and the history's allocation. The service's counts are in `model_reply`, in `response`.

### Saved output

Every call has two files in the run's `output` directory, named by the call's id:

| File | Holds | Written |
|---|---|---|
| `call_00007.args` | The call's arguments, as the model sent them. | Before the first event about the call. |
| `call_00007.out` | What the tool printed, byte for byte, without the `exit N` line. For a call that did not run, the error the model was given. | As the tool prints it. Synced before `tool_result` is recorded. |

- **Every call gets both,** whether its output is one line or 30 MB, and whether it ran, was refused or failed the shape check. One rule for every call means the loop can always name a file.
- **The loop writes them.** A tool's standard output is a pipe the loop reads. The loop copies what arrives into the file and keeps only the start and the end in memory. The tool never holds the file.
- **Tools can read them and cannot change them.** The run's `output` directory is mounted read-only in the containers of `read_file`, `search` and `run_command`, at the same path it has for the loop. `write_file` and `edit_file` are not given it. Where tools run beside the loop as its own user, the script run by hand, the files are that user's alone and nothing stops a tool from changing them.
- **A tool is given its own run's saved output and no other.** Another run's `output` directory is not in its container, whichever tenant that run belongs to.
- **A call's saved output has a ceiling.** See "Limits on a call". Reaching it ends the call. What the tool had printed by then is in the file, whole.
- **The loop tells each tool where they are,** in the tool's environment: `LOOP_OUTPUT_DIR` is the full path of this run's `output` directory. `read_file` and `search` accept a path under it as well as under the working directory. `write_file` and `edit_file` do not.
- **The model is given the real path.** What it is told matches what is on disk.
- **An `.out` file with no `tool_result` in the record** is the output of a call that did not finish, because the loop was stopped while the tool ran. A resume gives that call a `tool_result` that says so.

### An iteration's tool results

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
  [Not shown: this iteration's results have used their allocation. The whole output, 1204 bytes: /opt/loop-up/state/tenants/demo/runs/20261209T153045Z-0/output/call_00009.out]
  ```

- **Every call still runs,** and its whole output is saved. The allocation limits what the model is shown of it on this iteration. The model can read the rest on a later iteration, with `read_file` or `search`.
- **The first line is always shown,** whether it is `exit N` or, for a call the loop stopped, `stopped:` and the reason. The allocation applies to what the tool printed.
- **A cut the loop makes never falls inside a character.**
- **A byte that is not valid UTF-8** is shown as a question mark, at most one for each such byte, so what is shown is never longer than the allocation.
- **The loop's own messages take nothing from the allocation.** A refusal, or an error about a call's shape, is short and the model needs it, so it is shown whatever is left.
- **The loop tells each tool the allocation,** in the tool's environment, as `LOOP_RESULT_BYTES`. `read_file` and `search` keep their own output under it by returning whole lines, and say which lines they returned.

One rule covers one very large output and many ordinary ones. A reply that reads a dozen files at once gets the first few whole and a line for each of the rest.

`tool_result` holds the result as the model was shown it, with the file's name and the size of the whole output.

### The summary

When the history is over its allocation, the loop asks the model to summarize the steps so far.

- **What it replaces.** Everything between the person's request and the newest iteration. The newest iteration is the model's last reply that asked for tools and the results of those calls. It stays as it is, because the model has not acted on it yet. A summary never replaces part of a message, and never parts a call from its result.
- **The request for it** holds the person's request, then the steps to be replaced, then one more message from the loop that holds the instruction. The steps are the same messages the model has been reading. No tools are offered, so the model can only write.
- **The instruction** is a text file, `summary-instruction.txt`, beside the project's policy. `run_started` records its text.
- **The summary's length is limited.** The request sets `max_tokens` to the reply's allocation less the bytes of the instruction, or to half of what the static part and the history share, whichever is lower. `run_started` records that figure as `summary_tokens`. A summary that reaches it is cut off, and a cut-off summary is not used.
- **The request fits in the window,** as far as the loop's sizes are right. The last main request fitted the input and held these same steps. The instruction and the summary together are no more than the reply's allocation.
- **A summary that cannot be used** is one that is empty, cut off, or carries a tool call. The loop asks once more. A second failure ends the run.
- **It is a call to the model of its own kind.** It is recorded as `model_request` and `model_reply`, with the purpose `summary`. It is not an iteration and does not count toward the iteration limit. It cannot run away: one iteration asks for a summary once, and tries once more if that fails.
- **What the model sees afterwards.** The person's request, then the summary, then the newest iteration. The summary is a message from the loop that begins with one fixed line:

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
| The request for a summary, with room for the summary, would not fit the window. This takes a run carried on with a smaller window than it had | `view too large` | 6 |

The second and third take one of two things. One is a reply from the model that is itself very large, such as a call that carries a long file in its arguments. The other is a static part so large that it leaves the history almost nothing. Tool results cannot cause them, because one iteration's results are held to their allocation.

### A reply cut off at the output limit

A model stops writing when it reaches its output limit or runs out of window. The response says so: `finish_reason` is `length`.

- **Such a reply is never used.** Its text is not printed as the answer. Its calls do not run, because a call cut off partway may be missing half its arguments.
- **The loop tells the model,** in a note recorded as `message_added`, and asks it to reply again more briefly or to do the work in smaller steps. The reply itself is not shown to the model again. It is in the record, in `response`.
- **The model is asked to reply again from the start.** A continuation would begin with less room than the reply that ran out.
- **Cut-off replies and empty replies share one count.** Two in a row, of either kind, end the run with exit code 1. The reason is `two cut-off replies` if the last was cut off and `two empty replies` if it was empty.
- **A reply with no text that was cut off** counts as cut off. A model that spends its whole output thinking produces one.
- **A response that gives no `finish_reason`** is taken as complete.

### Building a request from the record

What the loop sends to the model in any request is worked out from the record alone. The loop does it before every request, and anyone can do it afterwards:

1. Start with one message: `{"role": "user", "content": <request>}`, where the request comes from `run_started`. The settings named below come from `run_started` too, or from the nearest `run_resumed` above the request wanted, if there is one.
2. Read the events in order. For every `model_reply`, `message_added` and `tool_result` whose `message` is not `null`, add that message.
3. On a `summary_added`, remove every message that came from an event in its `replaces` range, and any earlier summary. Put its `message` right after the request.
4. On reaching the `model_request` wanted, stop reading. The messages so far are the view.
5. For a request whose purpose is `main`, the body is: `model` from `run_started`; `messages`, the view; `tools` from `run_started`, left out if the list is empty; and `reasoning_effort` from `run_started`, left out if it is `null`.
6. For a request whose purpose is `summary`, the messages are the request, then every message of the view before the newest reply that asked for tools, then `{"role": "user", "content": <instruction>}`, with the instruction from `run_started`, less any space at its ends. The body is `model`, those `messages`, `max_tokens` set to `summary_tokens` from `run_started`, and `reasoning_effort` on the same terms. It has no `tools`.

A test does exactly this for every request of a run, a resumed run included, and compares the result with what the stand-in LLM received. The test has code of its own for it. If it used the loop's, it would compare that code with itself.

### Resuming a run

A run that stopped before its final answer can be carried on. `RESUME` names it, and no request is given:

```
docker run ... -e TENANT=demo -e RESUME=20261120T153045Z-0 loop-up
```

Everything a resume needs was already in place. The record holds every event, written before the loop's next action. The loop keeps no conversation in memory and builds the view from the record on every iteration, so a loop that has just started is where a running one would be. Summaries are events in the record. Every call's arguments and output are files. The volumes outlive the container.

What a resume does, in order:

1. **Finds the run** under this tenant's `runs` directory. `RESUME` must have the form of a run id, a time and a counter, or the loop stops with exit code 2. So it cannot name a path, and a run of another tenant is not found.
2. **Opens the record and takes its lock.** Every start holds a lock on the run's record (`flock`) until it exits. A new run takes it when it creates the record. If another loop holds it, this one stops with exit code 2 and says the run is in use.
3. **Removes any container left over from the run,** found by its label. A loop that was killed outright can leave one.
4. **Closes a cut-short last line.** If the record does not end with a line break, the loop adds one. The fragment stays where it is.
5. **Records `run_resumed`,** the first event of this start, with the settings in force for it: the model, the window, the policy and the limits as they are now. They may differ from the first start's.
6. **Gives an interrupted call its result.** A call with a `tool_started` and no `tool_result` was running when the loop stopped. Its result says so, and the call is not run again.
7. **Carries on** at the point the record shows.

| The run stopped | On a resume |
|---|---|
| At the iteration limit | It carries on with a new count. The limit is so many iterations for each start, and a resume is a person deciding the run should go on. |
| On a failed or interrupted request to the model | The request is sent again. |
| At an approval question | The question is asked again. |
| Between the calls of one reply | The calls that had not started go through the checks and run, in order. What is left of the results' allocation is worked out from the results already recorded for that reply. |
| After a call was refused, before its result was recorded | The result is written from the refusal in the record. The call is not checked again. |
| After a person said yes to a call, before it started | The recorded yes stands, and the call runs. The policy in force now is still looked up: if it refuses the call, the call is refused. |
| After a person said no to a call, before its result was recorded | The result is written from the recorded no. So it is when the record says there was no one to ask. |
| In the middle of a tool call | The call gets the result below. |
| By a kill, with a cut-short last line | The line is closed, and `run_resumed` names it. |
| Because the view could not be made to fit | It stops the same way. |
| With a final answer | It is not resumed. The loop stops with exit code 2. |
| At an earlier stage, with a record in an earlier format | It is not resumed. The loop stops with exit code 2. |

The result of an interrupted call:

```
error: interrupted: the loop stopped while this call was running, so its outcome is unknown. It was not run again. What it printed before the stop: /opt/loop-up/state/tenants/demo/runs/20261120T153045Z-0/output/call_00007.out
```

- **The loop does not run the call again.** A command half done may have taken effect, and running it twice can do harm that running it once did not.
- **What to do next is the model's choice.** It can look at what the call left behind, run it again, or ask the person with `ask_human`.
- **The call is certain to be over, where tools run in containers.** Its container was removed in step 3, so nothing it started is still running when the model reads the result. A run whose tools ran beside the loop has no such guarantee.
- **A cut-short line is skipped only when it is named.** `run_resumed` gives its line number in `torn_line`, and a reader skips every line from that number up to the `run_resumed` itself. That is nearly always the one line. It is more when a resume was itself cut short while it wrote its `run_resumed`, as on a disk that stayed full: the cut-short lines then follow one another, and the next `run_resumed` names the first. Any other line that is not a whole JSON object is an error, as before.
- **A line is cut short when it is not a whole JSON object.** A whole event whose line break alone is missing is an event. The resume adds the line break.
- **The record stays append-only.** A resume adds lines. It changes none.
- **A call that had not started has its `.args` file saved again,** from the reply in the record. A stopped start may have left the file empty.
- **The sizes start again from bytes** when the model or the window differs from the one that made the record's counts. Otherwise the loop goes on from the service's last counts. After such a change the first request counted holds history as well as the static part, so the static part is taken at its bytes from then on, and never as more than a whole request's count.
- **What is left of the results' allocation** for a reply whose calls were under way is worked out from the results in the record: a result that fitted took its size, and one that did not took what was left. This can be up to six bytes less than a run that was never stopped would have had left.
- **When a run stops short of a final answer, the loop says how to carry on,** on standard error: `loop.py: to carry on: RESUME=20261120T153045Z-0`.

A follow-up, which is a new request added to a finished run, arrives with Sessions.

### A tool

Unchanged from stage 1 in what the loop asks of it, with two additions: two values in the tool's environment, and a line in its description that says where it runs. A tool is an executable file in the tools directory. It can be written in any language. The loop asks two things of it:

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
- The tool runs in the tenant's working directory, which its container shows it as `/work`.
- The loop gives every tool two values in its environment: `LOOP_OUTPUT_DIR`, the directory of this run's saved output, and `LOOP_RESULT_BYTES`, the allocation for one iteration's tool results. A tool may ignore both.
- The tool runs in a container of its own. The next sections say what that container holds.

### Where a tool runs

A tool's description says where it runs and what it is given. That is one more key beside `function`, and the loop takes it out before the description goes to the model:

```json
{"type": "function",
 "function": {"name": "read_file", "description": "...", "parameters": {"...": "..."}},
 "runs": {"in": "container", "work": "read", "output": "read"}}
```

| Key | Values | Meaning |
|---|---|---|
| `in` | `container` or `loop` | In a container of its own, or beside the loop. |
| `work` | `read`, `write` or `none` | What the tool is given of the tenant's working directory. `write` is read and write. |
| `output` | `read` or `none` | Whether the tool is given this run's saved output. |

What the six tools say:

| Tool | `in` | `work` | `output` |
|---|---|---|---|
| `read_file` | `container` | `read` | `read` |
| `search` | `container` | `read` | `read` |
| `write_file` | `container` | `write` | `none` |
| `edit_file` | `container` | `write` | `none` |
| `run_command` | `container` | `write` | `read` |
| `ask_human` | `loop` | `none` | `none` |

- **A tool that does not say stops the loop at startup,** with exit code 3, as a tool that cannot describe itself does. So does one that gives a value this table does not have. No tool is placed by default.
- **"Read" is a fact about the mount.** `read_file` cannot change a file, because its container has the directory read-only. At stage 4 that rested on the tool's code.
- **`ask_human` runs beside the loop** because it needs the terminal, and a tool's container has none. It hands none of the model's text to a shell: it prints the question and returns the line the person types. It runs as the tool user, as every tool did at stage 4, and starts with the same short environment a container is given.
- **`run_started` records what each offered tool said,** in `tool_runs`.

### A tool's container

For every call of a tool that runs in a container, the loop creates one, starts it, reads from Docker how it ended, and removes it. What the container is given:

| What | How | `docker run` flag |
|---|---|---|
| The tenant's working directory, at `/work` | One directory of the working volume, read-only or read and write, as the tool said | `--mount type=volume,src=<WORK_VOLUME>,dst=/work,volume-subpath=tenants/<tenant>,volume-nocopy`, with `,readonly` for `read` |
| This run's saved output, if the tool asked for it | One directory of the state volume, read-only, at the path the loop has it | `--mount type=volume,src=<STATE_VOLUME>,dst=<the output directory>,volume-subpath=tenants/<tenant>/runs/<run id>/output,volume-nocopy,readonly` |
| A place for temporary files | 64 MB held in memory, gone with the container | `--tmpfs /tmp:size=64m` |
| The rest of its files | The image, read-only | `--read-only` |
| No network | | `--network none` |
| No terminal | Its input is the call's arguments, and its output is a pipe the loop reads | `-i`, with no `-t` |
| The tool user | | `--user tool` |
| No extra rights | Every capability dropped, and no way to gain one | `--cap-drop ALL`, `--security-opt no-new-privileges` |
| Limits | Memory, CPU and the number of processes, from the policy. No swap beyond the memory limit, where Docker can limit swap. Where it cannot, the loop says so at startup. A limit Docker cannot apply is left off. | `--memory`, `--memory-swap`, `--cpus`, `--pids-limit` |
| The tool as its program | In place of the image's own, which is the loop. The program named is `env`, which clears the environment, sets the fixed list below and runs `timeout`, which runs the tool. | `--entrypoint` |
| `/work` as its working directory | | `--workdir /work` |
| A name and a label | `loop-up-<tenant>-<run id>-<call id>`, and a label that holds the tenant and the run | `--name`, `--label` |

- **The image is the loop's own** (`TOOL_IMAGE`, by default `loop-up`). The tools are already in it, so there is one image to build.
- **What is not mounted is not there.** Another tenant's working directory, another run's saved output, the records and the Docker socket are not in the container. A path to one of them names nothing.
- **The environment is a fixed list:** `PATH`, `HOME` (`/work`), `USER` and `LOGNAME` (the tool user), `LOOP_OUTPUT_DIR` and `LOOP_RESULT_BYTES`. The tool is started through `env -i`, which clears everything else, the values the image itself sets included. None of the loop's settings is passed on, so `LLM_API_KEY` is not there to read. The loop's processes cannot be seen from another container.
- **The tool user is given by number.** `--user` takes the user's id and group id as the loop knows them, so it does not depend on a name inside the image.
- **Create, start, ask, remove.** The loop creates the container (`docker create`), starts it and reads its output (`docker start -ai`), asks Docker how it ended (`docker container inspect`), and removes it (`docker rm`). A tool's own exit code can then never be taken for a failure of Docker's: a command that exits 125 or 127 has done so itself, and a container that could not be created or started says so in what Docker reports.
- **The image's own files can still be read:** `loop.py`, the tools and the policy files, every tenant's included. They are in the image, which anyone with the repository has. They cannot be changed.
- **Only files in `/work` carry from one call to the next.** A `cd`, a variable, a file in `/tmp` and a background process all end with the container.
- **A call costs about four tenths of a second** on the machine I use, on top of what the tool itself takes. That is all four steps for a tool that does nothing: 0.39 seconds in the middle of 20 calls, the fastest 0.36 and the slowest 0.42, with rootless Docker 28.1.1. A test prints the figure for your machine.
- **`volume-subpath` needs Docker Engine 26.0 or newer.** It mounts one directory of a named volume. The loop checks the version at startup.
- **`volume-nocopy` goes with it.** Docker treats an empty directory it mounts as a new volume: it copies in what the image has at that path and gives the directory that path's owner. A tenant's new, empty working directory would stop being the tool user's at its first call. `volume-nocopy` tells Docker to leave the directory as it is. The image's own `/work` also belongs to the tool user, so the owner Docker would copy is the right one.

### The tenant's working directory

```
/work/                         the working volume, as the loop sees it
  tenants/
    demo/                      demo's working directory. A tool of demo's sees it as /work.
    example/
```

- **The loop creates `tenants/<tenant>`** in the working volume the first time the tenant is used, and gives it to the tool user.
- **A tool sees its tenant's directory as `/work`,** so the paths a model uses are the ones it used at stage 4.
- **The loop sees the whole volume.** It creates the tenant's directory there and makes it its own working directory. It does not read or follow the paths a model sends: a rule is about a tool, and what a path names is the tool's business.
- **Files from stage 4 stay at the top of the volume.** They are in no tenant's directory, so no tool sees them. `./reset.sh` starts from an empty volume.
- **The tenant's directory must belong to the tool user.** If it does not, the loop stops at startup with exit code 2 and says to start from a new volume.

### Limits on a call

| Limit | Policy value | Default | When it is reached |
|---|---|---|---|
| Time | `tool_seconds` | 120 | The loop removes the container. The result says so. |
| Saved output | `output_bytes` | 16,777,216 (16 MB) | The loop removes the container. What the tool printed up to then is in its file, whole. The result says so. |
| Memory | `tool_memory_mb` | 512 | The kernel ends a process in the container. The tool fails by itself, usually with `exit 137`. |
| CPU | `tool_cpus` | 1 | The tool runs slower. |
| Processes | `tool_processes` | 256 | The tool cannot start another. |

- **Each is looked up as the iteration limit is:** the tenant's value, else the project's, else the default.
- **A call the loop stopped has `stopped` in its `tool_result`,** and its result begins with a line of the loop's in place of `exit N`:

  ```
  stopped: the call ran longer than the time limit of 120 seconds. What it printed up to then follows.
  ```

  The output follows as far as the results' allocation allows, as for any call. On the terminal the loop adds `loop.py: call_00007 stopped: time limit`.
- **The ceiling ends the call. It never cuts the file.** Everything a tool prints is on disk, as at stage 4.
- **`ask_human` has no time limit.** It waits on a person. The rule is for any tool that says it runs beside the loop.
- **Beside the loop the two limits of the loop's own still hold.** With `TOOL_RUNNER` not set, a call past its time limit or its ceiling is ended the only way the loop can there: it ends the tool's own process. A command the tool started can be left running.
- **The container ends itself too.** The tool is started under `timeout`, set a few seconds past the time limit, with `-k` so that a command which ignores the first signal is killed a moment later. A loop that was killed outright cannot stop a container, and the container still ends. It is then a stopped container, which a resume removes.
- **The loop says which limits are in force.** Docker applies the memory, CPU and process limits only where the system lets it. Rootless Docker on an older setup accepts the flags and ignores them. At startup the loop asks Docker what it can enforce. For a limit it cannot, the loop says so on standard error and carries on:

  ```
  loop.py: limit not in force: this Docker cannot limit memory. tool_memory_mb (512) is not applied.
  ```

  `run_started` records each limit as it is applied, so the record never claims one that is absent. The time limit and the ceiling on saved output are the loop's own and always apply.
- **`null` turns a limit off.** `tool_memory_mb`, `tool_cpus` or `tool_processes` set to `null` in the policy means no limit, by the person's choice.
- **A call that runs out of memory is not labelled.** The kernel ends the process, and the tool fails with `exit 137`, often after the word "Killed". The loop adds nothing to that. That is in the known limits.
- **Disk has two ceilings and one gap.** Saved output and `/tmp` are bounded. The working volume is an ordinary Docker volume, which is a directory on the host's disk, and a tool can fill it. That is in the known limits.

### Starting containers

The loop's own container is given the Docker socket:

```
-v /var/run/docker.sock:/var/run/docker.sock
```

Under rootless Docker the socket is the user's own: `-v $XDG_RUNTIME_DIR/docker.sock:/var/run/docker.sock`.

- **The loop talks to the Docker that started it.** A tool's container is started beside the loop's, by that Docker. The loop uses the `docker` client, which the image holds.
- **The socket is all of that Docker.** A program that has it can start any container and mount any volume. The loop is the program trusted with it. No tool's container is given it. `ask_human`, beside the loop, runs as the tool user, who cannot open it.
- **A volume's name is checked, never assumed.** Docker mounts a volume by its name. The loop has both names from `WORK_VOLUME` and `STATE_VOLUME`, and proves at startup that they name the volumes it has.
- **If Docker fails during a run,** the run ends with the reason `sandbox failed` and exit code 7. A tool that cannot be given its container does not run. The loop never runs it beside itself in the container's place. The loop knows a failure of Docker's from what Docker reports about the container, never from an exit code, since a tool may exit with any code.
- **The tools in a container are the image's.** With `TOOL_RUNNER` set to `docker`, the loop refuses a `TOOLS_DIR` other than the image's own, since the tool it described at startup would then be a different file from the one the container runs. It also refuses to start without `TOOL_USER`.
- **With `TOOL_RUNNER` not set, tools run beside the loop,** as at stage 4, as whatever user `TOOL_USER` names. That is the script run by hand outside the image, and most of the mechanics tests. The image sets `TOOL_RUNNER` to `docker`. A person who unsets it on the start command has chosen to run without the sandbox, on their own machine, and `run_started` records the runner in force. What the loop never does is make that choice for them: with `TOOL_RUNNER` set to `docker` and Docker out of reach, it stops.

### Stopping a tool

Removing a container ends every process in it. A call's container is removed by the loop:

- when the tool exits;
- at the time limit or the output ceiling;
- on Ctrl-C, SIGTERM and SIGHUP, before the ending is recorded;
- on a resume, if the stopped loop left one behind.

On a stop signal the loop does things in this order: it holds back any further signal, ends the `docker` client it started and waits for it, removes the container by name, and only then records the ending. A container that is already gone counts as removed. Waiting for the client first matters: a removal sent while the client was still creating the container would find nothing, and the container would start after the loop had left.

So a command cannot outlive its call where tools run in containers. A process it put in the background ends with it, and nothing it started is left running after Ctrl-C. A resume finds a run's leftover containers by their label.

With `TOOL_RUNNER` not set, a tool beside the loop is stopped as at stage 4, which is to say a command can be left running.

### Loading tools

At startup the loop runs every executable file in the tools directory with `--schema`, beside itself, as the tool user. Describing itself takes nothing from the model, so this needs no container. A tool has 10 seconds to print its description and exit 0. The loop stops with an error if the tools directory is missing or holds no tools, if a tool fails to describe itself, or if its description is not valid. A failing tool's own standard error is shown in the message. A valid description says where the tool runs (see "Where a tool runs") and is a function with a name, a description and parameters of `"type": "object"`, whose `properties`, if present, map each argument to a JSON Schema, and whose `required`, if present, is a list of argument names. A tool's name must equal its file name, and two files in one directory cannot share a name, so two tools never claim one name. It does not start with a tool it cannot describe to the model.

### The policy file

A policy is a JSON file. The loop reads the project's file, and the tenant's if there is one, once, at startup, after it loads the tools. The model never sees either. This is the project's file as shipped:

```json
{
  "max_iterations": 50,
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
| `max_iterations` | The iteration limit: how many iterations one start of a run may make. A whole number greater than 0. | no |
| `results_share` | The share of the window that one iteration's tool results may take, all of them together. A number above 0 and below 1. | no |
| `reply_share` | The share of the window kept for the model's reply. A number above 0 and below 1. | no |
| `tool_seconds` | The time limit on one call of a tool, in seconds. A whole number greater than 0, and no more than 31,536,000, which is a year. | no |
| `output_bytes` | The ceiling on one call's saved output, in bytes. A whole number greater than 0. | no |
| `tool_memory_mb` | The memory one call's container may use, in megabytes. A whole number greater than 0, or `null` for no limit. | no |
| `tool_cpus` | The CPUs one call's container may use. A number greater than 0, or `null` for no limit. | no |
| `tool_processes` | The processes one call's container may hold. A whole number greater than 0, or `null` for no limit. | no |

`results_share` and `reply_share` are the shares. Each is looked up as the iteration limit is: the tenant's value, else the project's, else its default, which is 0.25 for both. Together they must be less than 1, to leave some of the window for the static part and the history. A combination that breaks this is refused at startup. The last five are the limits on a call. See "Limits on a call" for their defaults.

A rule has these fields:

| Field | Meaning | Required |
|---|---|---|
| `tool` | The name of a tool. It must be a tool the loop loaded. | yes |
| `action` | `run`, `ask` or `refuse`. | yes |
| `note` | Text for the person reading the file. The loop ignores it. | no |

How the loop uses the rules:

- **The first rule for a tool decides.** A rule matches a call when its `tool` is the call's tool. Rules are numbered from 1, in the order they are checked.
- **No match means refuse.** A tool the policy does not mention is refused. A tool added to the tools directory does nothing until a rule lets it run or ask.
- **A broken policy stops the loop at startup** with exit code 3, as a broken tool does: a file that cannot be read or is not valid JSON, a file with a part the table above does not list, a project file with no `rules`, a `max_iterations` that is not a whole number greater than 0, shares that are not numbers between 0 and 1 or that leave nothing of the window, a limit on a call that is not a number of the kind the table gives, a rule with a field the table does not list, a missing or unknown `action`, a `tool` that is not loaded, a `path` on a tool with no `path` argument, or a `path` or `note` that is not text. The message names the file, the rule and what is wrong with it. In that message a rule's number counts within its own file. A policy file written for an earlier stage has `max_steps`, which the table no longer lists. The message says the part is now `max_iterations`.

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
- **The iteration limit: the tenant's, else the project's, else 50.** `MAX_ITERATIONS`, when set, overrides all three for that run.
- **The limits on a call: each the tenant's, else the project's, else its default.**
- **The two shares: each the tenant's, else the project's, else its default.** A tenant can have a smaller allocation for an iteration's results, or a larger one for the reply, with no second mechanism.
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

The state directory holds what the loop writes. A policy is what a person writes, so it is kept with the loop's own files: the loop, the tools and the project's policy. What the agent must not change has to be outside what its tools can write to. In the image those files belong to root, a tool's container has the image read-only, and tools run as another user, so no tool can change a policy. The loop reads policy once, at startup.

To give a tenant a policy, add `tenants/<tenant>/policy.json` and build the image again, as for a change to `policy.json`. The directory under the state directory and the directory here share the tenant's name and nothing else.

When a tenant's file is in force, the loop says so on standard error at startup:

```
loop.py: tenant policy: /opt/loop-up/tenants/example/policy.json (0 rules, max_iterations 20)
```

`run_started` records the rules in force, in the order checked, with both files' paths and how many rules came from the tenant's file. A rule number in a later event, or on the terminal, counts into that list. So the record alone shows which rule decided a call, and which file it came from.

The shipped example. The project's file is the one above. The tenant `example` has this file:

```json
{
  "max_iterations": 20
}
```

It has no rules of its own, so `example` has the project's six. A run for `example` stops after 20 iterations. Every other tenant has a limit of 50.

### A rule is about a tool

A rule names a tool and an answer. It does not read the call's arguments. Up to stage 4 a rule could also have a `path`, a pattern matched against the file a call would touch. That is removed at stage 5.

- **Why it is removed.** To match a pattern, the loop had to work out which file a path names: follow links, remove `..`. At stage 5 the tool sees its directory under another name than the loop does, so the loop could no longer ask the operating system and had to imitate it. Every way round a path rule that was found lay in that imitation. The loop imitates none of it now.
- **What takes its place.** Nothing in the loop. What a tool can reach is set by what its container is given: its tenant's working directory, and this run's saved output read-only.
- **A policy file that still has a `path`** stops the loop at startup with exit code 3 and a message that says so. Dropping the field without a word would turn a rule for `src/*` into a rule for every call to its tool.
- **Earlier stages keep path rules** as their tags have them.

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

A rule matches every call to its tool, so no later rule for that tool can ever be reached. Such later rules do not count here. This matters once policy has two levels: a tenant's rule `{"tool": "run_command", "action": "refuse"}` sits in front of the project's `ask` rule, and the tenant's model is not offered `run_command`.

A model can still call a tool it was not offered. That call passes the shape check, because the tool exists, and is then refused by policy.

### The iteration limit

The loop counts its iterations. Each one sends the main request to the model once, and the pass that follows an empty or cut-off reply is an iteration like any other. A request for a summary is not counted. Before the loop sends the main request, it checks the count. When the count has reached the iteration limit, it sends nothing more and stops:

```
loop.py: stopped: the iteration limit of 50 was reached
loop.py: to carry on: RESUME=20261120T153045Z-0
```

The exit code is 4. Nothing is printed on standard output, because the model gave no final answer. The record ends with `run_ended` and the reason `iteration limit`.

The limit is `max_iterations` in the policy: the tenant's value if its file has one, else the project's, else 50. It is policy because it is a rule the loop enforces on a run, whatever the model does. The count begins again at every start of a run, a resume included.

`MAX_ITERATIONS` in the environment overrides the policy for one run, in either direction. `run_started` records the limit in force, wherever it came from.

### Checking a call

Before a tool runs, the loop checks the call against the tool's description:

- The arguments must be a JSON object. Missing arguments (`null` or an empty string) count as an empty object, because models send that for a tool that takes no arguments.
- Every argument the description marks as required must be present.
- Every argument must be one the description names.
- Every argument must have the type the description gives it.

Policy comes after this check, so a rule never sees a malformed call.

### To the LLM

- One `POST` to `$LLM_BASE_URL/chat/completions` for every iteration of the loop and for every summary, sent with Python's own HTTP client.
- The body carries `model`, `messages` (the view) and `tools` (the descriptions of the offered tools). It carries `reasoning_effort` when that setting is not empty. A summary's request carries its own messages, `max_tokens`, and no `tools`. See "The summary".
- An `Authorization: Bearer` header is sent when `LLM_API_KEY` is set.
- From the response the loop reads `.choices[0].message`, `.choices[0].finish_reason`, `.usage.prompt_tokens` and `.usage.completion_tokens`. The whole response goes into the record.
- The reply is read whole. There is no streaming.

### The tool result

The result of a call goes back to the model as one message:

- `role` is `tool`.
- `tool_call_id` is the id of the call it answers: the loop's number for the call, such as `call_00001`. The reply the loop keeps in the conversation carries the same id, so the two agree in every request.
- `content` is `exit N` on the first line, where N is the tool's exit code, followed by what the tool printed, as far as the results' allocation allows. See "An iteration's tool results".
- If a tool fails and prints nothing, or only spaces, the loop adds "the tool failed and gave no reason", so the model never gets a bare exit code.
- A tool killed by a signal inside its container shows the code Docker reports, 128 plus the signal's number, as in `exit 137`. A tool beside the loop shows the signal's number as a negative code, as in `exit -9`.
- For a call the loop stopped, the first line is `stopped:` and the reason, in place of `exit N`. See "Limits on a call".
- For a call that was interrupted and is given its result on a resume, `content` is the error under "Resuming a run".
- For a call that failed a check or was refused, `content` is the error and no tool ran.
- If a tool beside the loop could not be started at all, `content` is `error: X could not be started (...)`, with no `exit N` line. If a tool's container could not be started, the run ends.

### Out of the loop

- The model's final answer goes to standard output.
- Each call goes to standard error before it runs, or in place of running: `+` for a call that runs, `!` for one that failed the shape check, `?` for one waiting for a person, `x` for one refused.
- The record's path goes to standard error at startup, after a line about the tenant if the tenant is new and a line about the tenant's policy if it has one.
- When a run stops short of a final answer, how to carry on goes to standard error.
- Exit code 0: the model gave a final answer.
- Exit code 1: the request to the LLM failed, or the model sent two replies in a row that were empty or cut off.
- Exit code 2: no request was given, more than one argument, a request was given with `RESUME`, `MAX_STEPS` is set, `MAX_ITERATIONS` is set and is not a whole number greater than 0, `TENANT` is missing or is not an allowed name, `RESUME` does not have the form of a run id, or names no run of this tenant, a run that has its final answer, a run recorded at an earlier stage or a run another loop has, `TOOL_RUNNER` is neither `docker` nor unset, `TOOL_RUNNER` is `docker` with `TOOL_USER` not set, with a `TOOLS_DIR` that is not the image's or with a volume name that could not be one, the tenant's working directory does not belong to the tool user, `LLM_CONTEXT_WINDOW` is missing or is not a whole number greater than 0, `LLM_API_KEY` holds a control character, or the request is too long for the window.
- Exit code 3: the tools directory is missing or holds no tools, a tool could not be loaded or does not say where it runs, a policy file, the project's or the tenant's, could not be read or is broken, the policy's two shares leave nothing of the window, or the summary's instruction could not be read, is empty or is too long for the window.
- Exit code 4: the iteration limit was reached.
- Exit code 5: the state directory does not exist, or the record or a saved file could not be created, opened, written or read.
- Exit code 6: the view could not be made to fit. A summary failed twice, or the view was still too large.
- Exit code 7: the sandbox could not be provided. Docker did not answer, is older than 26.0, lacks the image or a volume, was given a volume name that does not match the loop's own volume, or failed to start a tool's container.
- Exit code 130: stopped with Ctrl-C.
- Exit code 143: stopped by SIGTERM, as `docker stop` sends.
- Exit code 129: stopped by SIGHUP, when its terminal went away.

## The six tools

| Tool | Arguments | What it does | Its own limits |
|---|---|---|---|
| `run_command` | `command` | Runs the command with `bash -c`, with no input. Returns its output and error output together. | None of its own. The limits on a call apply to it as to every tool, and it has no network. |
| `read_file` | `path`, `start_line`, `line_count` | Returns the file's content. With `start_line`, it starts at that line. With `line_count`, it returns at most that many lines. It returns whole lines, up to the results' allocation. When that is less than the whole file, a last line says which lines were returned, how many the file has, and how to ask for the next ones. | Only files inside the working directory or this run's saved output. A single line longer than that is cut. |
| `search` | `pattern`, `name`, `path`, `ignore_case` | Finds text inside files, files by name, or both. `pattern` is an extended regular expression, as `grep -E` takes. `name` is a file name pattern such as `*.md`. `path` is where to start, the working directory if left out. A content search prints `file:line:text`, one match a line. A name search prints one path a line. Binary files are skipped. | At least one of `pattern` and `name`. At most 100 lines, each cut at 200 bytes, and never more than the results' allocation. A last line says how many more matches there were. Only inside the working directory or this run's saved output. It never writes. |
| `write_file` | `path`, `content` | Creates the file, or replaces it, with exactly that content. Creates missing directories. Writes a temporary file and moves it into place, so a failed write leaves any earlier file as it was. | Only files inside the working directory. |
| `edit_file` | `path`, `old_text`, `new_text` | Replaces one exact occurrence of `old_text` with `new_text`. Fails if `old_text` is missing or occurs more than once. Like `write_file`, replaces the file in one step, so a failed edit leaves it as it was. | Only existing files inside the working directory. |
| `ask_human` | `question` | Writes the question on the terminal (`/dev/tty`), without its control characters, and returns the line the person types. | Needs a terminal. With none, it fails and says no person is available. An empty answer is returned as "the person gave no answer". |

The six tools do what they did at stage 4. Each now says where it runs. The model chooses to call `ask_human`, so it is an ordinary tool call: its question and the person's answer are in the record as `tool_started` and `tool_result`. An approval is the loop's own question, and has its own two events.

`run_command` can do everything the other file tools do. The file tools exist for control: a call to `write_file` tells the loop what is being done and to which file, so a rule can allow it, or ask about it, by path. A `run_command` call tells the loop only that some command will run.

`search` is `grep` and `find`, which `run_command` could already run. It exists for control too. Its output is bounded, so a broad search cannot fill the window. It has a name the policy can see, so it can run without a person reading each command. A search that finds nothing succeeds: it prints `No matches.` and exits 0. A pattern that is not a valid regular expression, or a path outside its bounds, exits with another code and says why.

`read_file` reads in pieces so that the model can reach the middle of a long file or a long saved output. The results' allocation would otherwise show it the same start and end every time it asked.

The file tools write only inside the working directory. `read_file` and `search` also read this run's saved output. That boundary is the tool's contract. At stage 5 the container holds it too: only the tenant's working directory and the run's saved output are there to reach. Whether the agent may use a tool at all, and on which paths, is policy, which the loop decides.

## The shipped policies

`policy.json`, the project's policy, is the file shown under "The policy file". Each line is a choice:

- A run may make 50 iterations at each start.
- The reply has a quarter of the window, and one iteration's tool results have a quarter. The static part and the history share the other half.
- The file tools and `search` run without asking. They name the file or the place they touch, and they cannot leave the working directory and the run's saved output.
- `run_command` asks every time. The loop cannot read a shell command, and a list of dangerous commands would fail, because the shell has many ways to do one thing. So the tool that takes a free-form command is the one a person reads. Doing file work through the shell costs the model an approval each time, and the named file tools do not, which is what moves a model off the shell for file work.
- `ask_human` runs.
- Anything else is refused.

`policy-reports.json` is for the README's example and for nothing else. It has no rule for `search`, so that tool is not offered, and its `run_command` rule says `run`. Nobody reads a command before it runs. The sandbox bounds what such a command can reach, the tenant's folder with no network, and the folder should be one that can be lost.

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
| A refusal does not end the run. | The model may find another way. A model that keeps trying runs into the iteration limit. |
| A refusal's message states what happened and gives no instruction. | Advice to the model would be a request. The loop enforces the refusal whatever the model does next. |
| A tool the policy can only refuse is not offered. | The model sees only what it may use. Offering a tool that will always be refused wastes the model's calls and the prompt's space. |
| Approval happens at the terminal. | The person who started the run is there to answer. |
| Approval is asked on `/dev/tty`. | The terminal is where the person is, whatever the loop's standard input is. With no terminal, no one can approve, so the call is refused. |
| A person has no time limit. | Approval is a real stop. A run waiting on a person costs nothing. |
| `ask_human` is an ordinary tool. | It is a file in the tools directory, with a description, and policy decides whether the model may use it, like any other tool. |
| The iteration limit counts iterations. | An iteration is one pass through the loop, with one main call to the model. A run that never gives a final answer ends. |
| The iteration limit defaults to 50. | A sensible value that the examples fit inside. |
| The iteration limit is part of the policy. | It is a rule the loop enforces on a run, which is what policy is. In the policy file it can differ by tenant with no second mechanism. |
| `MAX_ITERATIONS` overrides the policy's iteration limit for one run. | The person starting a run can shorten or lengthen it without editing a file. That person already chooses the tenant and the project's policy file. |
| Policy has two levels, project and tenant. | Tenants exist from this stage on. Some rules are the same for everyone and some belong to one user or team. |
| The tenant's rules are checked first, then the project's. | A tenant's file then holds only what differs, and the project's policy stays in one place. Replacing the project's file whole would make every tenant repeat it and miss every later change to it. |
| The two lists are joined, and the first match still decides. | One rule for reading a policy, whichever file a rule is in. |
| A tenant's policy lives beside the project's policy, outside the state directory. | What the agent must not change has to be outside what its tools can write to. A policy belongs with the loop's own files, which belong to root. The state directory holds what the loop writes, and a policy is what a person writes. |
| A broken tenant file stops the loop. | Falling back to the project's policy would drop the tenant's rules without a word, including the ones that tighten it. |
| The record holds the rules in force, in order. | A rule number in the record then means something without either policy file, which may have changed since. |
| The loop still runs in a container, with the LLM outside it. | Unchanged from stage 0. From this stage the loop's container holds the loop, and each tool has its own. |
| The record is one file per run, one event per line. | A file needs no service to write it and no program to read it. A line a time suits `tail`, `grep` and `jq`, and a file that is only added to is easy to reason about. |
| No message is repeated from one iteration to the next. | The request repeats the whole conversation on every iteration. Storing each request would grow the record with the square of the run's length and say nothing new. |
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
| A tenant's directories are created on first use, with a message. | Nothing about a tenant exists yet except its directories, so a separate step to create one would be ceremony. The message catches a mistyped name. |
| The series does not manage who a person is. | Multi-tenant support keeps tenants apart. Deciding who may act for a tenant takes accounts and passwords, which is a subject of its own and outside this series. |
| The loop numbers a run's calls itself, `call_00001` and up. | The record ties the lines about one call together by its id, so the id has to be unique within the run, and a service's ids are not in the loop's hands. A number also reads better than random letters and shows the order of the calls. |
| Tools run as another user than the loop. | A tool needs no special rights, in a container of its own or beside the loop. File ownership still keeps `ask_human`, the one tool beside the loop, from the record, the policy and the loop's code. |
| A mount keeps a tool from the record now. | A tool has a container of its own, and what is not mounted in it is not there. File ownership did this while tools shared the loop's container. |
| Tools cannot read `record.jsonl`. | A record can hold what another run's tool printed, for any tenant, and it holds every raw response from the model. Nothing a tool needs is only there: each call's arguments and output are files of their own. |
| A tenant's working directory that does not belong to the tool user stops the loop. | Otherwise every write by a tool would fail in the middle of a run, one call at a time. |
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
| The view can be worked out from the record alone. | Anyone can see what the model was shown on any iteration, with the record and nothing else. The values the view depends on are in `run_started`. |
| The rebuild test has code of its own. | A test that used the loop's code to rebuild a request would compare that code with itself. |
| The window size must be given. There is no default. | It is a fact about the model as the server loaded it, and this API gives the loop no way to ask. A number that is too small wastes the model. One that is too large lets a server drop the front of the conversation. |
| The window is divided into four parts, each with an allocation. | Every part of a request then has a known place, and the two that can outgrow theirs each have one mechanism. Anything more refined attaches at one of those two places. |
| What the loop manages is the input. | No server reserves anything for the reply. The reply gets what the input leaves, so the loop keeps the input inside its allocations. |
| The static part is measured and has no share. | The loop cannot shorten it. A share for it would go unused when the request and the tools are small, and end the run when they are large. The history has what it does not take. |
| The loop takes its sizes from the service's counts. | The loop cannot count tokens for every model, and the service counts every request and every reply. The one thing it has not counted yet, this iteration's tool results, has a fixed allocation. |
| The results' allocation is in bytes. | A token is at least one byte, so bytes never undercount, and a column of figures does run to about a token a byte. |
| The loop acts before the input is over its allocations. | Some servers drop the front of a request that is too big and say nothing. The loop cannot count on an error to tell it. |
| The person's request is always in the view. | It is what the run is for, and it is the first message a server would drop. |
| The results of one reply share one allocation. | A limit on each result would not limit a reply that makes many calls. One allocation for the iteration covers one very large output and many ordinary ones. |
| A result that does not fit is shown as its start and its end. | The start says what the output is. The end is where a command reports its total or its error. |
| A call whose result cannot be shown still runs. | The model asked for it, and a later call in the same reply may depend on it. Its output is saved, and the model is told where. |
| Every call's arguments and output are files. | One rule for every call, big or small. The loop can then always name a file, and the model can always go back. |
| A tool's output goes to its file as it arrives. | The loop no longer holds it in memory, so its size is the disk's concern. |
| Tools can read saved output and cannot change it. | The model has to be able to go back for what the view left out. What the agent must not change stays outside what its tools can write to. |
| The model writes the summary. | Text cannot be shortened by rule without losing what it says. A summary keeps the sense of many steps in a few lines. |
| The newest iteration is never summarized. | The model has not acted on it yet. A summary of results it has not read would stand between the model and what it asked for. |
| A summary that fails ends the run. So does a view that still does not fit. | History is never cut without the loop's knowledge. A run that carried on with part of its history silently gone would be working on a task it can no longer see whole. |
| The summary's instruction is a file. | It can be read and changed without touching the loop. `run_started` records the text, so a summary's request can be rebuilt after the file has changed. |
| The two shares are policy. | They are rules the loop enforces on what the model is shown. In the policy file a tenant can differ, with no second mechanism. |
| A request for a summary is not an iteration. | It is a different kind of call from the loop's main one. It is bounded by other means: one iteration asks for a summary once and tries once more. |
| A cut-off reply is never used. | Its text would be printed as if it were a whole answer, and a call cut off partway may be missing arguments. |
| After a cut-off reply the model replies again from the start. | The reply ran out of room. A continuation would begin with less. |
| Cut-off replies and empty replies share one count. | Both are replies the loop cannot use. Two in a row means the run is not going anywhere. |
| The window setting is required and is not checked. | It is a fact about the server, and this API gives the loop no way to ask for it. A default would be a guess. |
| `search` is a tool of its own. | Its output is bounded, and it has a name the policy can see. A `grep` through `run_command` would ask a person every time. |
| `search` takes a regular expression. | Models send them. A plain-text search would treat one as literal text and find nothing. |
| `read_file` returns part of a file. | Under an allocation, reading a long file whole returns the same start and end each time. |
| The file tools learn the allocation from the loop. | They can then return whole lines and say which ones, so the model knows exactly what it saw. |
| A stopped run can be resumed. A follow-up waits for Sessions. | The record, and the view built from it, already hold everything a resume needs, so it arrives at the first stage after them. A new request on a finished run makes a conversation out of several runs, which is the subject of Sessions. |
| A tool runs in a container of its own. | Policy decides whether a call runs. Something has to decide what it can reach once it does. A container is how the operating system keeps a process apart: its own files, its own processes, and its own network or none. |
| One container for one call. | Removing it ends everything the call started. Each tool gets the mounts it asked for. Every call starts from the same state, so what happened is in the record and the working directory and nowhere else. The price is about four tenths of a second a call, and a `cd` that does not carry over. |
| The loop starts containers through the Docker socket. | The loop already runs in a container, and the reader already has Docker. Running the loop on the machine itself would ask for Python there as well. The socket is a real grant, and it goes to the loop alone. |
| A tool's container has no network. | A command that can read the tenant's files and reach the network can send them anywhere. No tool at this stage needs the network. |
| A tool starts with a fixed environment. | Passing the loop's on would hand every tool the API key. |
| A tool says where it runs, and one that does not stops the loop. | The description and the code it describes are in one file. A tool nobody placed must not be placed by default. |
| `ask_human` runs beside the loop. | It needs the terminal, which no tool's container has. It runs none of the model's text. |
| The limits on a call are policy. | They are rules the loop enforces on a call, and in the policy file a tenant can differ. |
| A limit Docker cannot enforce is reported, and the run goes on. | The tool still has its own container, no network and only its tenant's files. What is missing is a cap on how hard a call can work the machine before the time limit stops it, which no earlier stage had either. The loop says so and records it, so nothing claims a limit that is absent. |
| Reaching the output ceiling ends the call. | Cutting the file would end "everything a tool prints is on disk". Ending the call keeps it true. |
| The volumes' names are settings with defaults, and are proved at startup. | Docker mounts a volume by name, and a container has no dependable way to learn the names of its own. The defaults are the README's names, so a reader who follows it types nothing more. A marker file shows that a name points at the volume the loop itself has. |
| The sandbox is tried once at startup. | A wrong volume name or a missing image should stop the loop before the model has done any work. |
| A sandbox that fails ends the run. | Running the tool beside the loop would remove, without a word, the protection the run was started with. A person's yes to a command means one thing with the sandbox and another without it. |
| Running without the sandbox is a setting a person can choose. | It is their machine and their risk. The loop records which way a run was made, and never chooses it for them. |
| A tenant's working directory is a directory of one volume. | One volume is one thing to mount and one thing to reset. Docker can give a container a single directory of it. |
| An interrupted call is not run again. | The loop cannot know how far it got. The model can find out and decide. |
| Each start of a run has its own count of iterations. | A resume is a person saying the run should go on. A count that carried over would stop a run resumed at the limit at once. |
| A resume records the settings it starts with. | The model, the window or the policy may have changed since the run began. A request has to be rebuilt with the settings that were in force when it was sent. |
| Every start locks the run's record. | Two loops appending to one record would mix their lines. With the lock, the second start fails at once and says why. |
| One pass through the loop is an iteration. | "Turn" is what a person takes in a conversation, and later stages have conversations. |

## Known limits

Stage 5 exists to show how the sandbox works. Real work needs the stages that follow.

This section lists the gaps a later article closes. Smaller bugs I know about are listed in [KNOWN-BUGS.md](KNOWN-BUGS.md).

Closed since stage 4:

- Tools share the loop's container. Each call of a tool runs in a container of its own, with no network, no terminal and none of the loop's settings.
- Tenants are not kept apart. Each tenant has a working directory of its own, and a tool is given only its own tenant's.
- Saved output can be read across runs and tenants. A tool is given its own run's saved output and no other.
- The file tools' boundary protects nothing by itself. The container holds only the tenant's working directory and the run's saved output, whatever the tool.
- A hard link crosses the file tools' boundary. Nothing outside the tenant's directory is in the container to link to.
- No time limit on a tool. Every call has one.
- A background process blocks the loop. It ends with the call's container.
- Ctrl-C leaves a running command behind. The loop removes the call's container.
- A command can type into the terminal, and read it. A tool's container has no terminal.
- A tool that never stops printing fills the disk. The call ends at the time limit or at the ceiling on its saved output.
- A stopped run cannot be carried on. It can be resumed.

Open at stage 5:

| Limit | What happens | Addressed in |
|---|---|---|
| The loop cannot read a `run_command` call. | Policy can send every command to a person, and the default does. Once the person says yes, the command runs and the loop does not know what it does. What it can reach is bounded: the tenant's working directory and the run's saved output, with no network and with limits. | Monitors |
| An approved command can change or delete any of its tenant's files. | The sandbox keeps a command inside the tenant's working directory. Inside it, an approved command can do anything. | Stays. |
| An approval covers one call. | Every `run_command` call asks, in every run. Each answer is recorded, and none is used again: nothing like "always allow this" is kept. | Memory |
| Nothing carries over between runs. | The records of earlier runs are on disk, and the next run does not read them. It starts with no knowledge of this one. A stopped run can be resumed. A finished one cannot be added to. | Sessions, then Memory |
| Anyone can name any tenant. | The loop takes `TENANT` from the person who starts it, and any allowed name is accepted. A mistyped name becomes a new tenant, with a message and an empty working directory. Nothing checks who the person is. | Stays. The series does not manage who a person is. |
| The record keeps whatever a tool prints. | A command that prints a password or a key puts it in the record, where it stays. A tool cannot read the loop's settings, so the loop's own API key is not among the things it can print. | Stays, by design. |
| The record grows without limit. | Every run adds a directory, and every call adds two files to it. `reset.sh` deletes everything at once, for starting over. Nothing deletes old runs and keeps new ones. | Bonus article |
| An approval does not say who gave it. | `approval_answered` holds the answer and the time. The person is whoever was at the terminal. | Not assigned yet |
| A killed loop leaves a record with no ending. | After `kill -9` or a power loss, the record has no `run_ended`, and its last line may be cut short. The record up to that point is whole, and the run can be resumed from it. A run still going looks the same, so the record alone cannot tell the two apart. | Stays. |
| A killed loop leaves its tool's container behind. | The container ends itself a few seconds past the call's time limit and stays as a stopped container. A resume removes it. | Stays. |
| With the sandbox switched off, stage 4's limits return. | A person can unset `TOOL_RUNNER`. Tools then run beside the loop, with its network, its settings and every tenant's files in reach, and a command can be left running after Ctrl-C. `run_started` records which way a run was made. | Stays. It is the person's choice. |
| The volume keeps its files. | Files from earlier runs stay in a tenant's working directory until the volume is deleted. | Stays. |
| A tool can fill the working volume. | An ordinary Docker volume is a directory on the host's disk. Docker can cap a volume's size, and each way asks the reader to set up storage first. | Not assigned yet |
| A tool has no network. | The agent cannot install a package or fetch a page. | Bonus article |
| The loop holds the Docker socket. | The socket is all of the Docker that started the loop. Anything that made the loop misuse it would act with the rights of the person who started the run. No tool has it. | Stays. |
| Each call takes about four tenths of a second more. | That is the cost of a container for each call. A run of 20 calls spends about 8 seconds on it. | Stays. |
| Docker older than 26.0 cannot run this stage. | Giving a tool one directory of a volume needs it. | Stays. |
| Docker may be unable to enforce a limit. | Rootless Docker on an older setup ignores the memory, CPU and process limits. The loop says which are not in force and records it. The time limit and the ceiling on saved output still apply. | Stays. |
| A call that runs out of memory is not labelled. | The model sees `exit 137` and has to work out that memory was the cause. The terminal shows nothing more. | Not assigned yet |
| The answer is not checked. | Whatever the model says last is printed. | Monitors |
| Nothing judges the model. | The live check confirms that a model can call a tool. Nothing tells a good model from a poor one, and a model's own refusals cannot be relied on. | Choosing the model |
| Checking a call is shallow. | The loop checks that arguments are present and of the right type. It does not judge any value. A rule cannot be a program: nothing runs a check of its own on a call before it runs, or on its result after. | Monitors |
| No time limit or retry on the LLM request. | A request that hangs, hangs the loop. One failed request ends the run. | Not assigned yet |
| Each call runs in a fresh container. | A `cd`, a variable or a background process from one call is gone in the next. Only files in the working directory carry over. | Stays. |
| Text sent with a tool call is not shown. | It goes into the conversation and the record. On the terminal the reader sees only the call. | Not assigned yet |
| Output that is not text is altered. | Bytes that are not valid UTF-8 are replaced before the output reaches the model. The record holds the altered text. The saved file holds the bytes as printed. | Not assigned yet |
| Tested on Linux only. | The macOS and Windows run command has not been tested. Docker Desktop has its socket at the same path, and no run has shown this stage working there. | Not assigned yet |
| A summary can leave something out. | The model writes the summary, and a particular it drops is no longer in what the model is shown. It is still on disk, in the record and the saved files, and the model has to go back for it. | Stays. |
| When the view cannot be made to fit, the run ends. | A summary is the only way the loop shortens history. One reply from the model that is itself very large, such as a call with a long file in its arguments, can be more than it can handle. Nothing shortens further. | Not assigned yet |
| The loop's sizes are estimates. | They rest on the service's counts and on the results' allocation. The loop's own short lines are not counted until an iteration later, and neither are the lines that say where an output is. A reply that makes a great many calls adds one such line for each. The reply's allocation absorbs this in ordinary runs. | Stays. |
| With no counts the loop uses a part of the window. | A service that reports no token counts leaves the loop to go by bytes, which for prose is about four times too many. Summaries then come about four times too early. In a small window an ordinary summary, measured in bytes, can be more than the history's allocation, and the run ends. | Stays. |
| The results' allocation is small in a small window. | It is in bytes, one for each token of its share. A quarter of a 6,144-token window is 1,536 bytes, about 250 words, for all the results of one reply. | Stays. |
| A result cut to fit can end mid-sentence. | A result that does not fit is shown as its start and its end. For a tool that closes its output with a line of its own, as `read_file` does, the model may see that line without most of what it describes. | Stays. |
| A window setting that is too large is not caught. | The loop takes `LLM_CONTEXT_WINDOW` as given. With a setting larger than the window the server loaded, a server such as Ollama drops the start of a long request and answers as if nothing had happened. | Stays. |
| One very long line cannot be read in pieces. | `read_file` returns whole lines. A single line longer than the results' allocation is cut, and the rest of it can be reached only with `run_command`. | Not assigned yet |
