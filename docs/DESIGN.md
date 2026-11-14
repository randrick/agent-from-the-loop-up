# Design notes

These notes describe the code at tag `article-03`: stage 1, tools.

They grow with the series. Each article's tag carries the design as it stands at that stage. A section is added when the code it describes arrives. The notes for stage 0, the bare loop, are in this file at tag `article-02`.

## Design goals

The series builds toward four goals, set out in [Article 1](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife). Stage 1 meets the first.

| Goal | Meaning | At stage 1 |
|---|---|---|
| 1. OS first | Use what the operating system already provides before writing anything in a general-purpose language. | Met. Each tool is a separate program. The loop starts it as a process, passes it text and reads its output and exit code. |
| 2. State you can read | The system's state is files and text. | Not yet. The conversation lives in the loop's memory and is gone when the loop exits. |
| 3. Policy lives in the loop | A rule in the prompt is a request. A rule in the loop is a fact. | Not yet. The loop checks that a tool call is well formed. It still runs every well-formed call. |
| 4. Multi-tenant from day one | Each user's or team's files, memory and sessions are kept apart from everyone else's. | Not yet. There is one user and no stored state to keep apart. |

## What changed from stage 0

Stage 0 offered the model one tool, a shell, built into the loop. Every action arrived as a free-form shell string, so the loop could not tell one action from another.

Stage 1 makes a tool a separate, named program:

- The loop offers the model several tools. Each call names the tool it wants.
- The loop finds its tools at startup and reads each tool's description from the tool itself. Adding a tool means adding a file. The loop is not edited.
- The loop checks every call before anything runs: the tool must exist and the arguments must match the tool's description.
- The loop is now Python. Stage 0 was all glue, so it was bash. Reading descriptions, checking arguments and handling several calls are logic.

## The loop

1. **Send.** Send the conversation and the tool descriptions to the model.
2. **Check.** Look at the reply.
   - Text and no tool call: the model is finished. Print the text and stop.
   - One or more tool calls: go to step 3.
   - No text and no tool call: tell the model its reply was empty and go to step 1. A second empty reply in a row ends the run with an error.
3. **Run.** Take the calls in order. For each one:
   - If no tool has that name, the result is an error that lists the tools that exist.
   - If the arguments do not match the tool's description, the result is an error that says what is wrong.
   - Otherwise start the tool and collect its output and exit code.
4. **Append.** Add one result to the conversation for every call, in order. Go to step 1.

A call that fails a check is never run, and its error goes back to the model as that call's result. The model can then correct the call. A failed call does not stop the calls after it in the same reply.

## Parts

| File | Role |
|---|---|
| `loop.py` | The loop. Python, standard library only. |
| `tools/run_command` | Tool: run a shell command. Bash. |
| `tools/read_file` | Tool: return the content of a file. Bash. |
| `tools/write_file` | Tool: create or overwrite a file. Bash. |
| `tools/edit_file` | Tool: replace one exact piece of text in a file. Python. |
| `Dockerfile` | The container image the loop, its tools and its tests run in. |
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
| `RUN_COMMAND_TIMEOUT` | Read by the `run_command` tool: seconds a command may run | `60` |

### A tool

A tool is an executable file in the tools directory. It can be written in any language. The loop asks two things of it:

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

### Checking a call

Before a tool runs, the loop checks the call against the tool's description:

- The arguments must be a JSON object. Missing arguments (`null` or an empty string) count as an empty object, because models send that for a tool that takes no arguments.
- Every argument the description marks as required must be present.
- Every argument must be one the description names.
- Every argument must have the type the description gives it.

### To the LLM

- One `POST` to `$LLM_BASE_URL/chat/completions` per turn of the loop, sent with Python's own HTTP client.
- The body carries `model`, `messages` (the whole conversation) and `tools` (every loaded tool's description). It carries `reasoning_effort` when that setting is not empty.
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
- For a call that failed a check, `content` is the error and no tool ran.
- If the tool could not be started at all, `content` is `error: X could not be started (...)`, with no `exit N` line.

### Out of the loop

- The model's final answer goes to standard output.
- Each call goes to standard error before it runs: `+`, the tool's name and its arguments. A call that fails a check is shown with `!` in place of `+`, followed by `(refused)`, and does not run.
- Exit code 0: the model gave a final answer.
- Exit code 1: the request to the LLM failed, or the model sent two empty replies in a row.
- Exit code 2: no request was given, or more than one argument.
- Exit code 3: the tools directory is missing or holds no tools, or a tool could not be loaded.
- Exit code 130: stopped with Ctrl-C.

## The four tools

| Tool | Arguments | What it does | Its own limits |
|---|---|---|---|
| `run_command` | `command` | Runs the command with `bash -c`, with no input. Returns its output and error output together. | Stops the command after 60 seconds (`RUN_COMMAND_TIMEOUT`), and kills it 5 seconds later if it ignores that. Says so in its result only when the limit was reached. Does not stop a process the command leaves in the background. |
| `read_file` | `path` | Returns the file's content. | Only files inside the working directory. Returns at most the first 64 KB, and says so when it cuts a file off. |
| `write_file` | `path`, `content` | Creates the file, or replaces it, with exactly that content. Creates missing directories. Writes a temporary file and moves it into place, so a failed write leaves any earlier file as it was. | Only files inside the working directory. |
| `edit_file` | `path`, `old_text`, `new_text` | Replaces one exact occurrence of `old_text` with `new_text`. Fails if `old_text` is missing or occurs more than once. Like `write_file`, replaces the file in one step, so a failed edit leaves it as it was. | Only existing files inside the working directory. |

`run_command` can do everything the other three do. The three file tools exist for control: a call to `read_file` tells the loop what is being done and to which file.

The file tools work only inside the working directory. That boundary is part of what each tool is, in the same way that `read_file` reads a file and never deletes one. It is the tool's contract. Whether the agent may use a tool at all is policy, which the loop decides, and that arrives in a later article.

The boundary protects nothing at this stage, because `run_command` can still reach every file in the container.

## Decisions

| Decision | Reason |
|---|---|
| The loop is Python from this stage on. | Reading descriptions, checking arguments and handling several calls are logic, and Article 1 keeps bash for glue. |
| Python's standard library only. | Fewer parts to keep working over a long time. |
| A tool is a separate program. | The operating system already knows how to start a program, pass it input and report its exit code. A tool can be written in any language, and adding one does not change the loop. |
| A tool describes itself. | The description and the code that honors it live in one file, so they are harder to let drift apart. |
| A tool the loop cannot describe stops the loop at startup. | A tool that half works is worse to debug than a loop that refuses to start. |
| The loop checks a call before it runs. | A call the loop cannot read must never be taken for a final answer, and must never run. |
| A failed check goes back to the model as the call's result. | The model can read the error and send a corrected call. |
| Every call in a reply gets a result. | The API expects an answer to every call, and the model needs to know what happened to each. |
| Calls in one reply run in order, one at a time. | A later call may depend on an earlier one. |
| A failed call does not stop the calls after it. | Each result is information for the model. |
| An empty reply gets one more try. | It is usually a slip by the model. Two in a row means the run is not going anywhere. |
| The tool that runs commands is named `run_command`. | At stage 0 it was `bash`, a name that existed only inside the loop. A tool is now a file, and a file named `bash` could be mistaken for the shell, or run in its place. |
| Four tools to start. | `run_command` runs things. The three file tools make reading, creating and changing a file into actions the loop can name. Other tools arrive with the article that needs them. |
| The file tools are bash, except `edit_file`. | Returning or writing a file is glue. Exact replacement of arbitrary text is logic. |
| The file tools stay inside the working directory. | It is part of each tool's contract: a named tool does what its name says and no more. Policy, which decides whether a tool may be used at all, belongs to the loop and arrives later. |
| A tool reports its own failure in its result. | The model corrects itself from the error text. A crash dump stays out of the conversation. |
| The loop still runs in a container, with the LLM outside it. | Unchanged from stage 0. The container is still the only protection. |

## Known limits

Stage 1 exists to show how tools work. Real work needs the stages that follow.

This section lists the gaps a later article closes. Smaller bugs I know about are listed in [KNOWN-BUGS.md](KNOWN-BUGS.md).

Closed since stage 0:

- The loop could not tell one action from another. Each call now names its tool.
- The tool's name was not checked. A call to a tool that does not exist is refused.
- Only the first tool call in a reply was kept. Every call is now handled.
- An unreadable tool call looked like a final answer. It is now reported back to the model.
- A size limit of about 128 KB on the conversation. The Python loop does not pass the conversation on a command line.
- No time limit on a command. The `run_command` tool stops a command after 60 seconds.

Open at stage 1:

| Limit | What happens | Addressed in |
|---|---|---|
| A `run_command` call is still a free-form shell string. | The loop knows the call is to `run_command`. It does not know what the command does. | Policy |
| The model can skip the named tools. | Nothing stops it doing all its file work through `run_command`. | Policy |
| No approval. | The loop runs every well-formed call the model asks for. | Policy |
| No step limit. | A model that never gives a final answer keeps the loop running until someone stops it. | Policy |
| Nothing is written down. | The conversation exists only while the loop runs. | The record |
| The conversation grows with every step. | Every reply and every tool result is added. Nothing shortens it, so a long run stops fitting in the model's context. | The context view |
| Nothing carries over between runs. | The next run starts with no knowledge of this one. | Memory |
| Tools share the loop's container. | They run as root inside it, so `run_command` can install any package with `apt-get install`, or download and run any program. They can read the loop's settings, API key included. They share the container's network. With the Linux run command that is the host's network, so they can reach any service listening on the machine. Under rootless Docker, the host network is Docker's own network namespace: they reach the ports your other containers publish, but not services that listen only on the machine itself. Nothing limits their CPU, memory or disk use. | The sandbox |
| The file tools' boundary protects nothing yet. | `run_command` can read and write every file in the container, so keeping the file tools inside the working directory limits only those three tools. | The sandbox |
| The volume keeps its files. | Files from earlier runs stay in the working directory until the volume is deleted. | The sandbox |
| The answer is not checked. | Whatever the model says last is printed. | Monitors |
| Nothing judges the model. | The live check confirms that a model can call a tool. Nothing tells a good model from a poor one. | Choosing the model |
| Checking a call is shallow. | The loop checks that arguments are present and of the right type. It does not judge their values. | Not assigned yet |
| No time limit or retry on the LLM request. | A request that hangs, hangs the loop. One failed request ends the run. | Not assigned yet |
| Tool output is held in memory. | A tool that never stops printing grows the loop's memory until the tool ends or is stopped. | Not assigned yet |
| Only `run_command` has a time limit. | A tool that hangs, hangs the loop. The loop's only limit on a tool is the 10 seconds it gives each tool to describe itself at startup. | Policy |
| A reply cut off by the model's output limit is taken as the final answer. | The loop ignores why the model stopped, so half an answer is printed as if it were whole. | Not assigned yet |
| One call's output goes into the conversation whole. | Only `read_file` caps what it returns. A `run_command` call that prints 30 MB adds 30 MB to every later request. | The context view |
| Call ids are not made unique. | A call the model sends without an id gets an invented one, which can collide with a real one. | Not assigned yet |
| A hard link crosses the file tools' boundary. | A hard link inside the working directory to a file outside it can be read and edited. | The sandbox |
| Ctrl-C leaves a running command behind outside a container. | The loop exits and the `run_command` tool's command runs on until its time limit. Inside the container, the container's exit ends it. | Not assigned yet |
| A background process blocks the loop. | If a command starts a process in the background, the loop waits until that process exits or closes its output. | Not assigned yet |
| Each `run_command` call runs in a fresh shell. | A `cd` or a variable set by one call is gone in the next. | Not assigned yet |
| Text sent with a tool call is not shown. | It goes into the conversation. The reader sees only the call. | Not assigned yet |
| Output that is not text is altered. | Bytes that are not valid UTF-8 are replaced before the output reaches the model. | Not assigned yet |
| Tested on Linux only. | The macOS and Windows run command has not been tested. | Not assigned yet |
