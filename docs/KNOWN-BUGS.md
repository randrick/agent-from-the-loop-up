# Known bugs

Small bugs in this code that I know about and have not fixed. The larger gaps, the ones each later article closes, are in the known-limits table of [DESIGN.md](DESIGN.md).

This file describes the code at tag `article-04`: stage 2, policy.

Every entry has a decision:

- **Fix later.** A real bug with small impact.
- **A later stage addresses it.** The code involved is replaced or wrapped by a later article.
- **Won't fix.** Intended behaviour, or not worth a line of code at this stage.

When a bug is fixed, it moves to "Fixed" at the tag that fixes it. A number, once given, is never reused, so an entry removed with its code leaves a gap.

## Fix later

| # | Bug | Where |
|---|---|---|
| 1 | A NUL character in a command or a path is dropped without notice. `echo a\u0000b` runs as `echo ab`. | `run_command`, `read_file`, `write_file` |
| 2 | `read_file` and `write_file` strip trailing newlines from a path. `edit_file` does not. | the file tools |
| 3 | A command that starts with `-` is read as an option to bash. The command `-c` gives "option requires an argument". | `tools/run_command` |
| 4 | Some error texts mislead. The path `.` is reported as outside the working directory. A directory is reported as "no such file". | the file tools |
| 5 | `write_file` with the path `newdir/` writes a file named `newdir`. | `tools/write_file` |
| 7 | `edit_file` counts matches without overlap, so `aa` in `aaa` counts as one match and is replaced. | `tools/edit_file` |
| 8 | When an argument has the wrong type, the error message calls `true` a "number". | `loop.py` |
| 9 | The argument check accepts `NaN` and infinity as numbers and passes them to the tool. It refuses `1.0` for an integer. | `loop.py` |
| 10 | A tool name or argument text from the model is printed as it arrived. A name that contains a newline can forge a `+`, `?` or `x` line on the terminal. The call waiting for approval is the `?` line directly above the question. | `loop.py` |
| 11 | Call ids are not made unique. When the model sends a call without an id, the loop invents one, and it can collide with a real one. | `loop.py` |
| 12 | A call whose `function` part is malformed, for example one that is text where an object should be, is kept in the conversation as it arrived and sent back to the LLM service, which may reject the next request. The loop repairs two other faults before it keeps a call: a call with no id is given one, and a call that is not an object becomes an empty call. | `loop.py` |
| 13 | A reply cut off by the model's output limit is taken as the final answer. The loop ignores the reason the model stopped. | `loop.py` |
| 14 | An old-style `function_call` reply, or a tool call the model writes out as text, is taken as the final answer. | `loop.py` |
| 15 | A few rare inputs end the run with a Python traceback. Examples: very deeply nested JSON in a reply, an API key that contains a newline. | `loop.py` |

## A later stage addresses it

| # | Bug | Where | Addressed in |
|---|---|---|---|
| 16 | A process a command leaves in the background holds the loop until it exits. `sleep 8 &` holds the loop for 8 seconds. | `loop.py`, `tools/run_command` | The sandbox |
| 17 | Outside a container, Ctrl-C ends the loop and leaves the `run_command` tool's command running until it ends by itself. Inside the container, the container's exit ends it. | `loop.py`, `tools/run_command` | The sandbox |
| 18 | One call's output goes into the conversation whole. A `read_file` call on a 30 MB file, or a `run_command` call that prints 30 MB, adds 30 MB to every later request. | `loop.py` | The context view |
| 19 | A hard link inside the working directory to a file outside it can be read and edited. | the file tools | The sandbox |

## Won't fix

| # | Behaviour | Why |
|---|---|---|
| 20 | An executable file in the tools directory that is not a tool, such as an editor backup named `run_command~`, stops the loop at startup. | Intended. The loop does not start with a file it cannot describe to the model. |
| 21 | With the working directory set to `/`, the file tools refuse every path. | The container image uses `/work`. |
| 22 | A tool that leaves a background process running when asked to describe itself delays the loop's startup. | A tool that does this is broken. |
| 23 | A tool run by hand with arguments the loop would have refused can misbehave. | The loop checks every call before a tool runs. |

## Fixed

None yet.
