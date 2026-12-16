# Known bugs

Small bugs in this code that I know about and have not fixed. The larger gaps, the ones each later article closes, are in the known-limits table of [DESIGN.md](DESIGN.md).

This file describes the code at tag `article-06`: stage 4, the context view.

Every entry has a decision:

- **Fix later.** A real bug with small impact.
- **A later stage addresses it.** The code involved is replaced or wrapped by a later article.
- **Won't fix.** Intended behaviour, or not worth a line of code at this stage.

When a bug is fixed, it moves to "Fixed" at the tag that fixes it. A number, once given, is never reused, so an entry removed with its code leaves a gap.

## Fix later

| # | Bug | Where |
|---|---|---|
| 1 | A NUL character in a command or a path is dropped without notice. `echo a\u0000b` runs as `echo ab`. | `run_command`, `read_file`, `search`, `write_file` |
| 2 | `read_file`, `search` and `write_file` strip trailing newlines from a path. `edit_file` does not. | the file tools |
| 3 | A command that starts with `-` is read as an option to bash. The command `-c` gives "option requires an argument". | `tools/run_command` |
| 4 | Some error texts mislead. The path `.` is reported as outside the working directory. A directory is reported as "no such file". | the file tools |
| 5 | `write_file` with the path `newdir/` writes a file named `newdir`. | `tools/write_file` |
| 7 | `edit_file` counts matches without overlap, so `aa` in `aaa` counts as one match and is replaced. | `tools/edit_file` |
| 8 | When an argument has the wrong type, the error message calls `true` a "number". | `loop.py` |
| 9 | The argument check accepts `NaN` and infinity as numbers and passes them to the tool. It refuses `1.0` for an integer. | `loop.py` |
| 10 | A tool name or argument text from the model is printed as it arrived. A name that contains a newline can forge a `+`, `?` or `x` line on the terminal. The call waiting for approval is the `?` line directly above the question. | `loop.py` |
| 12 | A call whose `function` part is malformed, for example one that is text where an object should be, is kept in the conversation as it arrived and sent back to the LLM service, which may reject the next request. The loop repairs one other fault before it keeps a call: a call that is not an object becomes an empty call. Every call, well formed or not, gets the loop's own id. | `loop.py` |
| 14 | An old-style `function_call` reply, or a tool call the model writes out as text, is taken as the final answer. | `loop.py` |
| 15 | A few rare inputs end the run with a Python traceback. Example: very deeply nested JSON in a reply. The record ends with `run_ended` and the reason `loop fault`. | `loop.py` |
| 27 | The ending is recorded before the final answer is printed. If printing then fails, for example because the output is piped into a program that has exited, or is interrupted, the record says `final answer` with exit code 0 and the loop exits with another code. | `loop.py` |
| 28 | A response from the LLM service that holds `NaN` or `Infinity` is written to the record with those bare words, which strict JSON does not allow. `jq` reads the line. | `loop.py` |

## A later stage addresses it

| # | Bug | Where | Addressed in |
|---|---|---|---|
| 16 | A process a command leaves in the background holds the loop until it exits. `sleep 8 &` holds the loop for 8 seconds. | `loop.py`, `tools/run_command` | The sandbox |
| 17 | Outside a container, Ctrl-C, SIGTERM or SIGHUP ends the loop and leaves the `run_command` tool's command running until it ends by itself. Inside the container, the container's exit ends it. | `loop.py`, `tools/run_command` | The sandbox |
| 19 | A hard link inside the working directory to a file outside it can be read and edited. | the file tools | The sandbox |

## Won't fix

| # | Behaviour | Why |
|---|---|---|
| 20 | An executable file in the tools directory that is not a tool, such as an editor backup named `run_command~`, stops the loop at startup. | Intended. The loop does not start with a file it cannot describe to the model. |
| 21 | With the working directory set to `/`, the file tools refuse every path. | The container image uses `/work`. |
| 22 | A tool that leaves a background process running when asked to describe itself delays the loop's startup. | A tool that does this is broken. |
| 23 | A tool run by hand with arguments the loop would have refused can misbehave. | The loop checks every call before a tool runs. |
| 24 | A fault in the loop before the record is opened, or a Ctrl-C then, leaves no record. | No run had started. |
| 25 | `LLM_BASE_URL` is written to the record as it was set. A URL with a user name and password in it puts them in the record. | The API key belongs in `LLM_API_KEY`, which is never written. |
| 26 | A tool can read `STATE_DIR` and `TENANT` from its environment, and so learn where the record is. In the container it cannot open the record: tools run as another user. | Tools share the loop's settings at this stage. The sandbox takes them out of a tool's reach. |

## Fixed

| # | What was wrong | Fixed at | How |
|---|---|---|---|
| 11 | Call ids were not made unique. When the model sent a call without an id, the loop invented one, and it could collide with a real one. | `article-05` | The loop gives every call of a run an id of its own, `call_00001` and up, and does not use the service's. |
| 13 | A reply cut off by the model's output limit was taken as the final answer. | `article-06` | The loop reads the reason the model stopped. A cut-off reply is never used: the model is told and asked to reply again from the start. Two unusable replies in a row end the run. |
| 18 | One call's output went into the conversation whole, so a call that printed 30 MB added 30 MB to every later request. | `article-06` | The whole output is saved as a file. The model is shown what the allocation for one turn's results allows. |
