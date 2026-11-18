# Design notes

These notes describe the code at tag `article-04`: stage 2, policy.

They grow with the series. Each article's tag carries the design as it stands at that stage. A section is added when the code it describes arrives. The notes for stage 0, the bare loop, are in this file at tag `article-02`. The notes for stage 1, tools, are at tag `article-03`.

## Design goals

The series builds toward four goals, set out in [Article 1](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife). Stage 2 meets the first and the third.

| Goal | Meaning | At stage 2 |
|---|---|---|
| 1. OS first | Use what the operating system already provides before writing anything in a general-purpose language. | Met. Each tool is a separate program. The loop starts it as a process, passes it text and reads its output and exit code. |
| 2. State you can read | The system's state is files and text. | Not yet. The policy is a file. The conversation lives in the loop's memory and is gone when the loop exits. A pending approval is a question on the terminal. It becomes a file with The record. |
| 3. Policy lives in the loop | A rule in the prompt is a request. A rule in the loop is a fact. | Met. Every call passes a policy the loop reads from a file, before it runs. The model never sees the policy and cannot change it. What the policy cannot do is read a `run_command` string, so it sends that tool to a person. |
| 4. Multi-tenant from day one | Each user's or team's files, memory and sessions are kept apart from everyone else's. | Not yet. There is one user and one policy file. |

## What changed from stage 1

Stage 1 ran every well-formed call the model asked for. Stage 2 adds the loop's own rules:

- **A policy file.** After a call passes the shape check from stage 1, the loop looks it up in the policy and gets one of three answers: run it, ask a person first, or refuse it. Changing a rule means editing the file. The loop is not edited.
- **Approval.** A call the policy sends to a person waits at the terminal for yes or no. A "no" is a refusal.
- **A tool for asking a person.** `ask_human` is an ordinary tool, a file in the tools directory. The model may choose to call it.
- **A step limit.** The loop counts its calls to the model and stops at a limit.
- **Only tools the policy might allow are offered.** A tool the policy refuses outright is left out of the list the model sees.

## What stays out

Each of these belongs to a later article and is not built at stage 2:

| Left out | Article |
|---|---|
| Writing approvals and refusals down. A pending approval as a file. | The record |
| Remembering an approval from one run to the next, such as "always allow this". | Memory |
| Time limits on tools. A process a tool leaves in the background. Ctrl-C leaving a command behind outside a container. | The sandbox |
| Taking root away, cutting the network, limiting CPU, memory and disk. Limiting what an approved `run_command` can do. | The sandbox |
| Bounding one call's output. | The context view |
| Checking the answer. | Monitors |
| A check written as a program: a hook that runs before a call or after it, and a model that judges calls as well as answers. A rule here can only name a tool and, for a file tool, a path. | Monitors |
| Judging a model's own refusals. Stage 2 shows they can't be relied on. It does not rank models. | Choosing the model |
| Per-tenant policy. | Not assigned yet |

## The loop

1. **Send.** If the loop has already called the model `MAX_STEPS` times, stop with exit code 4. Otherwise send the conversation and the offered tools' descriptions to the model.
2. **Check.** Look at the reply.
   - Text and no tool call: the model is finished. Print the text and stop.
   - One or more tool calls: go to step 3.
   - No text and no tool call: tell the model its reply was empty and go to step 1. A second empty reply in a row ends the run with an error.
3. **Run.** Take the calls in order. For each one:
   - **Shape.** If no tool has that name, or the arguments do not match the tool's description, the result is an error that says what is wrong. Unchanged from stage 1.
   - **Policy.** Look the call up in the policy. The answer is run, ask or refuse.
   - **Ask.** If the answer is ask, show the call on the terminal and wait for yes or no. Yes means run. No means refuse. With no terminal, the answer is refuse.
   - **Refuse.** The result says the call was refused and why. The tool does not run.
   - **Run.** Start the tool and collect its output and exit code, as at stage 1.
4. **Append.** Add one result to the conversation for every call, in order. Go to step 1.

A call that fails a check, or that policy refuses, is never run. Its result goes back to the model as that call's result, and the calls after it in the same reply still go ahead. A refusal does not end the run. A model that keeps sending a refused call reaches the step limit.

## Parts

| File | Role |
|---|---|
| `loop.py` | The loop. Python, standard library only. |
| `policy.json` | The policy the loop reads by default. |
| `policy-example.json` | The default policy plus one path rule, to show a path rule at work. |
| `tools/run_command` | Tool: run a shell command. Bash. |
| `tools/read_file` | Tool: return the content of a file. Bash. |
| `tools/write_file` | Tool: create or overwrite a file. Bash. |
| `tools/edit_file` | Tool: replace one exact piece of text in a file. Python. |
| `tools/ask_human` | Tool: ask the person at the terminal a question and return the answer. Bash. |
| `Dockerfile` | The container image the loop, its tools, its policies and its tests run in. |
| `tests/test_loop.py` | Mechanics tests. They run the loop against a scripted stand-in for the LLM. |
| `tests/fake_llm.py` | The scripted stand-in. |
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
| `TOOLS_DIR` | The directory the loop loads its tools from | the `tools` directory beside `loop.py` |
| `POLICY_FILE` | The policy file the loop reads | `policy.json` beside `loop.py` |
| `MAX_STEPS` | How many calls to the model one run may make | `50` |

`MAX_STEPS` must be a whole number greater than 0. Any other value stops the loop at startup with exit code 2.

### A tool

Unchanged from stage 1. A tool is an executable file in the tools directory. It can be written in any language. The loop asks two things of it:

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

### Loading tools

At startup the loop runs every executable file in the tools directory with `--schema`. A tool has 10 seconds to print its description and exit 0. The loop stops with an error if the tools directory is missing or holds no tools, if a tool fails to describe itself, or if its description is not valid. A failing tool's own standard error is shown in the message. A valid description is a function with a name, a description and parameters of `"type": "object"`, whose `properties`, if present, map each argument to a JSON Schema, and whose `required`, if present, is a list of argument names. A tool's name must equal its file name, and two files in one directory cannot share a name, so two tools never claim one name. It does not start with a tool it cannot describe to the model.

### The policy file

The policy is a JSON file. The loop reads it once, at startup, after it loads the tools. The model never sees it.

```json
{
  "rules": [
    {"tool": "read_file",   "action": "run"},
    {"tool": "write_file",  "action": "run"},
    {"tool": "edit_file",   "action": "run"},
    {"tool": "run_command", "action": "ask",
     "note": "The loop cannot read a shell command, so a person reads it."},
    {"tool": "ask_human",   "action": "run"}
  ]
}
```

A rule has these fields:

| Field | Meaning | Required |
|---|---|---|
| `tool` | The name of a tool. It must be a tool the loop loaded. | yes |
| `action` | `run`, `ask` or `refuse`. | yes |
| `path` | A pattern for the call's `path` argument. The rule matches only a call whose path matches. Allowed only for a tool that has a `path` argument. | no |
| `note` | Text for the person reading the file. The loop ignores it. | no |

How the loop uses the rules:

- **The first rule that matches decides.** A rule matches a call when its `tool` is the call's tool and, if it has a `path`, the call's path matches it. Rules are numbered from 1, in the order they appear.
- **No match means refuse.** A tool the policy does not mention is refused. A tool added to the tools directory does nothing until a rule lets it run or ask.
- **A broken policy stops the loop at startup** with exit code 3, as a broken tool does: a file that cannot be read or is not valid JSON, a file that is not `{"rules": [...]}`, a rule with a field the table does not list, a missing or unknown `action`, a `tool` that is not loaded, a `path` on a tool with no `path` argument, or a `path` or `note` that is not text. The message names the rule and what is wrong with it.

### Path rules

A `path` pattern is matched against the file the call would touch, as the file tools see it:

1. A NUL character is dropped and new lines at the end are removed, as the bash file tools do before they use a path (bugs 1 and 2 in [KNOWN-BUGS.md](KNOWN-BUGS.md)). The rule must see the file the tool will touch.
2. The call's `path` is taken relative to the working directory, unless it is absolute.
3. It is resolved: `.` and `..` are removed and symbolic links are followed, as the file tools do for their own boundary check.
4. If the result is outside the working directory, no path rule matches it. The tool refuses such a path anyway.
5. Otherwise the path relative to the working directory is matched against the pattern. `*` matches any run of characters, `/` included, and `?` matches one character.

So `src/*` matches `src/a.py`, `./src/a.py`, `/work/src/lib/b.py` and `docs/../src/a.py`, all of which touch a file under `src`. Matching the text of the argument as it arrived would let `./src/a.py` slip past a rule written for `src/*`.

A path rule sees the path when the call is checked. It cannot see a hard link, which makes one file reachable under two names. The file tools have the same gap.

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

A refusal tells the model what happened and stops there. It does not tell the model what to do next, so what a model does after a refusal is its own choice and can be observed.

### Asking a person

When the answer is ask, the loop shows the call on standard error with `?`, then writes this on the terminal and waits:

```
Allow this call? [y/N]
```

- `y` or `yes`, in any case, means yes. Anything else means no, including an empty line and the end of input.
- The loop waits as long as it takes. There is no time limit on a person.
- Ctrl-C while the loop waits ends the run with exit code 130, as at any other time.
- The loop asks on `/dev/tty`, the terminal it was started from, whatever its standard input is. If it cannot open `/dev/tty`, there is no person to ask, and the call is refused.
- Anything typed before the question appears is thrown away. Only an answer typed after the person has seen the call counts, so a `y` pressed while the model was working approves nothing.
- If standard error is not the terminal, for example because it goes to a file, the loop also writes the `?` line on the terminal, above the question.

In a container, the loop has a terminal only when Docker gives it one: `docker run -it`. Without `-it`, every call the policy sends to a person is refused, and the result says why.

Each approval covers one call. Nothing is kept: the next call asks again, and the next run starts with nothing approved.

### Which tools the model is offered

The model is offered every tool for which at least one rule says `run` or `ask`. A tool whose rules all say `refuse`, or that no rule mentions, is left out of the list sent to the model. The model is never told it exists.

A model can still call a tool it was not offered. That call passes the shape check, because the tool exists, and is then refused by policy.

### The step limit

The loop counts every request it sends to the model, including the one after an empty reply. Before it sends a request, it checks the count. When the count has reached `MAX_STEPS`, it sends nothing more and stops:

```
loop.py: stopped: the step limit of 50 calls to the model was reached
```

The exit code is 4. Nothing is printed on standard output, because the model gave no final answer.

### Checking a call

Before a tool runs, the loop checks the call against the tool's description:

- The arguments must be a JSON object. Missing arguments (`null` or an empty string) count as an empty object, because models send that for a tool that takes no arguments.
- Every argument the description marks as required must be present.
- Every argument must be one the description names.
- Every argument must have the type the description gives it.

Policy comes after this check, so a rule never sees a malformed call.

### To the LLM

- One `POST` to `$LLM_BASE_URL/chat/completions` per turn of the loop, sent with Python's own HTTP client.
- The body carries `model`, `messages` (the whole conversation) and `tools` (the descriptions of the offered tools). It carries `reasoning_effort` when that setting is not empty.
- An `Authorization: Bearer` header is sent when `LLM_API_KEY` is set.
- From the response the loop reads `.choices[0].message`. Everything else is ignored.
- The reply is read whole. There is no streaming.

### The tool result

The result of a call goes back to the model as one message:

- `role` is `tool`.
- `tool_call_id` is the id of the call it answers.
- `content` is `exit N` on the first line, where N is the tool's exit code, followed by what the tool printed.
- If a tool fails and prints nothing, or only spaces, the loop adds "the tool failed and gave no reason", so the model never gets a bare exit code.
- A tool killed by a signal shows a negative exit code, the signal's number, as in `exit -9`.
- For a call that failed a check or was refused, `content` is the error and no tool ran.
- If the tool could not be started at all, `content` is `error: X could not be started (...)`, with no `exit N` line.

### Out of the loop

- The model's final answer goes to standard output.
- Each call goes to standard error before it runs, or in place of running: `+` for a call that runs, `!` for one that failed the shape check, `?` for one waiting for a person, `x` for one refused.
- Exit code 0: the model gave a final answer.
- Exit code 1: the request to the LLM failed, or the model sent two empty replies in a row.
- Exit code 2: no request was given, more than one argument, or `MAX_STEPS` is not a whole number greater than 0.
- Exit code 3: the tools directory is missing or holds no tools, a tool could not be loaded, or the policy file could not be read or has a broken rule.
- Exit code 4: the step limit was reached.
- Exit code 130: stopped with Ctrl-C.

## The five tools

| Tool | Arguments | What it does | Its own limits |
|---|---|---|---|
| `run_command` | `command` | Runs the command with `bash -c`, with no input. Returns its output and error output together. | None. Nothing limits how long a command runs, and a process the command leaves in the background is not stopped. |
| `read_file` | `path` | Returns the file's content, whole. | Only files inside the working directory. |
| `write_file` | `path`, `content` | Creates the file, or replaces it, with exactly that content. Creates missing directories. Writes a temporary file and moves it into place, so a failed write leaves any earlier file as it was. | Only files inside the working directory. |
| `edit_file` | `path`, `old_text`, `new_text` | Replaces one exact occurrence of `old_text` with `new_text`. Fails if `old_text` is missing or occurs more than once. Like `write_file`, replaces the file in one step, so a failed edit leaves it as it was. | Only existing files inside the working directory. |
| `ask_human` | `question` | Writes the question on the terminal (`/dev/tty`), without its control characters, and returns the line the person types. | Needs a terminal. With none, it fails and says no person is available. An empty answer is returned as "the person gave no answer". |

`run_command` can do everything the three file tools do. The file tools exist for control: a call to `write_file` tells the loop what is being done and to which file, so a rule can allow it, or ask about it, by path. A `run_command` call tells the loop only that some command will run.

The file tools work only inside the working directory. That boundary is part of what each tool is. It is the tool's contract. Whether the agent may use a tool at all, and on which paths, is policy, which the loop decides.

## The shipped policies

`policy.json`, the default, is the file shown under "The policy file". Each line is a choice:

- The file tools run without asking. They name the file they touch, and they cannot leave the working directory.
- `run_command` asks every time. The loop cannot read a shell command, and a list of dangerous commands would fail, because the shell has many ways to do one thing. So the tool that takes a free-form command is the one a person reads. Doing file work through the shell costs the model an approval each time, and the named file tools do not, which is what moves a model off the shell for file work.
- `ask_human` runs.
- Anything else is refused.

`policy-example.json` is the default with two rules added in front of the `write_file` and `edit_file` rules:

```json
{"tool": "write_file", "path": "src/*", "action": "ask"},
{"tool": "edit_file",  "path": "src/*", "action": "ask"},
```

With it, the file tools run anywhere in the working directory except under `src`, where they ask first. To use it, point `POLICY_FILE` at it. The loop is not edited.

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
| The file tools stay inside the working directory. | It is part of each tool's contract: a named tool does what its name says and no more. |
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
| Approval happens at the terminal. | It keeps stage 2 to one command. A pending approval as a file needs something to watch for the answer, and it arrives with The record. |
| Approval is asked on `/dev/tty`. | The terminal is where the person is, whatever the loop's standard input is. With no terminal, no one can approve, so the call is refused. |
| A person has no time limit. | Approval is a real stop. A run waiting on a person costs nothing. |
| `ask_human` is an ordinary tool. | It is a file in the tools directory, with a description, and policy decides whether the model may use it, like any other tool. |
| The step limit counts calls to the model. | Each call to the model is a step the loop takes. A run that never gives a final answer ends. |
| The step limit defaults to 50. | A sensible value that the examples fit inside. It is a setting. |
| The loop still runs in a container, with the LLM outside it. | Unchanged from stage 0. Policy decides which calls run. The container is still the only thing that limits what a call that runs can do. |

## Known limits

Stage 2 exists to show how policy works. Real work needs the stages that follow.

This section lists the gaps a later article closes. Smaller bugs I know about are listed in [KNOWN-BUGS.md](KNOWN-BUGS.md).

Closed since stage 1:

- No approval. A call the policy sends to a person waits for yes or no.
- No step limit. The loop stops after `MAX_STEPS` calls to the model.
- The model can skip the named tools. It still can, but under the default policy every `run_command` call costs an approval, and the file tools do not.

Open at stage 2:

| Limit | What happens | Addressed in |
|---|---|---|
| The loop cannot read a `run_command` call. | Policy can send every command to a person, and the default does. Once the person says yes, the command runs as root and the loop does not know what it does. | The sandbox |
| A pending approval is not a file. | The loop asks at the terminal. With no terminal, every call that needs approval is refused. | The record |
| Nothing is written down. | The conversation, every approval and every refusal exist only while the loop runs. | The record |
| An approval covers one call. | Every `run_command` call asks, in every run. Nothing like "always allow this" is kept. | Memory |
| The conversation grows with every step. | Every reply and every tool result is added. Nothing shortens it, so a long run stops fitting in the model's context. | The context view |
| Nothing carries over between runs. | The next run starts with no knowledge of this one. | Memory |
| Tools share the loop's container. | They run as root inside it, so an approved `run_command` can install any package with `apt-get install`, or download and run any program. They can read the loop's settings, API key included. They share the container's network. With the Linux run command that is the host's network, so they can reach any service listening on the machine. Under rootless Docker, the host network is Docker's own network namespace: they reach the ports your other containers publish, but not services that listen only on the machine itself. Nothing limits their CPU, memory or disk use. | The sandbox |
| The file tools' boundary protects nothing by itself. | An approved `run_command` can read and write every file in the container, so keeping the file tools inside the working directory limits only those tools. | The sandbox |
| No time limit on a tool. | A tool that never finishes, such as a command that runs forever, holds the loop until someone stops it. The loop's only limit on a tool is the 10 seconds it gives each tool to describe itself at startup. | The sandbox |
| A background process blocks the loop. | If a command starts a process in the background, the loop waits until that process exits or closes its output. | The sandbox |
| Ctrl-C leaves a running command behind outside a container. | The loop exits and the `run_command` tool's command runs on until it ends by itself. Inside the container, the container's exit ends it. | The sandbox |
| A command can read the terminal. | With `docker run -it`, a command that opens `/dev/tty` itself, as a password prompt does, can read what the person types. Its standard input is still empty. | The sandbox |
| The volume keeps its files. | Files from earlier runs stay in the working directory until the volume is deleted. | The sandbox |
| A hard link crosses the file tools' boundary. | A hard link inside the working directory to a file outside it can be read and edited. A path rule cannot see it either. | The sandbox |
| The answer is not checked. | Whatever the model says last is printed. | Monitors |
| Nothing judges the model. | The live check confirms that a model can call a tool. Nothing tells a good model from a poor one, and a model's own refusals cannot be relied on. | Choosing the model |
| One call's output goes into the conversation whole. | A `read_file` call on a 30 MB file, or a `run_command` call that prints 30 MB, adds 30 MB to every later request. | The context view |
| One policy for everyone. | There is one policy file. Article 1's per-tenant `policy.json` waits for tenants. | Not assigned yet |
| Checking a call is shallow. | The loop checks that arguments are present and of the right type, and a path rule reads the `path` of a file call. It does not judge any other value. A rule cannot be a program: nothing runs a check of its own on a call before it runs, or on its result after. | Monitors |
| No time limit or retry on the LLM request. | A request that hangs, hangs the loop. One failed request ends the run. | Not assigned yet |
| Tool output is held in memory. | A tool that never stops printing grows the loop's memory until the tool ends or is stopped. | Not assigned yet |
| A reply cut off by the model's output limit is taken as the final answer. | The loop ignores why the model stopped, so half an answer is printed as if it were whole. | Not assigned yet |
| Call ids are not made unique. | A call the model sends without an id gets an invented one, which can collide with a real one. | Not assigned yet |
| Each `run_command` call runs in a fresh shell. | A `cd` or a variable set by one call is gone in the next. | Not assigned yet |
| Text sent with a tool call is not shown. | It goes into the conversation. The reader sees only the call. | Not assigned yet |
| Output that is not text is altered. | Bytes that are not valid UTF-8 are replaced before the output reaches the model. | Not assigned yet |
| Tested on Linux only. | The macOS and Windows run command has not been tested. | Not assigned yet |
