# Known bugs

Small bugs in this code that I know about and have not fixed. The larger gaps, the ones each later article closes, are in the known-limits table of [DESIGN.md](DESIGN.md).

This file describes the code at tag `article-07`: stage 5, the sandbox.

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
| 29 | A loop killed outright during the check at startup leaves the check's marker file, `.loop-up-check-` and 16 letters, in the tenant's working directory and in the run's `output` directory. It can also leave a stopped container whose name ends in `-check`. Nothing removes them. A loop stopped with Ctrl-C or `docker stop` removes all three. | `loop.py` |
| 30 | A loop killed outright after it recorded the model's final answer and before it recorded `run_ended` leaves a run that can be resumed. The resume sends the request again, and the model answers a second time. | `loop.py` |
| 31 | Where Docker cannot limit swap, the loop says so at startup and does not put it in the record. | `loop.py` |
| 32 | The loop does not check that a container was removed. If Docker fails to remove one, nothing says so, and a stopped container is left behind. A resume of the same run removes it. | `loop.py` |
| 33 | The loop gives Docker 60 seconds to create a container and 60 to report how one ended. A Docker slower than that ends the run with `sandbox failed`. | `loop.py` |
| 39 | A container's name and label are made from the tenant and the run id. Two loops on one Docker, with different state volumes, the same tenant and a start in the same second, give their containers the same names, and each can remove the other's. | `loop.py` |
| 40 | A record line that is a JSON object and is missing a field the loop reads, which only damage to the file can produce, ends a resume with a Python traceback. Nothing is written. | `loop.py` |
| 41 | Started with `nohup`, the loop still stops when the terminal closes. It sets its own handling of that signal in place of the one it was started with. | `loop.py` |

## A later stage addresses it

None at this stage. The three entries that were here, 16, 17 and 19, are under "Fixed".

## Won't fix

| # | Behaviour | Why |
|---|---|---|
| 20 | An executable file in the tools directory that is not a tool, such as an editor backup named `run_command~`, stops the loop at startup. | Intended. The loop does not start with a file it cannot describe to the model. |
| 21 | With the working directory set to `/`, the file tools refuse every path. | The container image uses `/work`. |
| 22 | A tool that leaves a background process running when asked to describe itself delays the loop's startup. | A tool that does this is broken. |
| 23 | A tool run by hand with arguments the loop would have refused can misbehave. | The loop checks every call before a tool runs. |
| 24 | A fault in the loop before the record is opened, or a Ctrl-C then, leaves no record. | No run had started. |
| 25 | `LLM_BASE_URL` is written to the record as it was set. A URL with a user name and password in it puts them in the record. | The API key belongs in `LLM_API_KEY`, which is never written. |
| 34 | On a resume, what is left of the results' allocation for a reply whose calls were under way can be up to six bytes less than the stopped loop had left. | The record holds each result's size, and the loop works the figure out from that. Six bytes are not worth a field in the record. |
| 35 | A resumed run starts with a clean count of unusable replies. A run that ended with `two empty replies` gets two more tries. | A resume is a person deciding the run should go on. |
| 36 | `ask_human` runs beside the loop, as the tool user, in the loop's own container, where every tenant's working directory can be reached. | It is the one tool that needs the terminal. It is part of the image, it hands none of the model's text to a shell, and it opens no file. |
| 37 | A `tool_memory_mb` below 6 stops the loop at startup with Docker's own message about its minimum. | The check at startup creates a container with the limits in force, so Docker's answer arrives before the model has done any work. |
| 38 | With `TOOL_RUNNER` not set, a call past its time limit has only the tool's own process ended. A command the tool started can be left running, and bugs 16 and 17 are back. | That is the loop with the sandbox switched off, which the person chose. |

## Fixed

| # | What was wrong | Fixed at | How |
|---|---|---|---|
| 11 | Call ids were not made unique. When the model sent a call without an id, the loop invented one, and it could collide with a real one. | `article-05` | The loop gives every call of a run an id of its own, `call_00001` and up, and does not use the service's. |
| 13 | A reply cut off by the model's output limit was taken as the final answer. | `article-06` | The loop reads the reason the model stopped. A cut-off reply is never used: the model is told and asked to reply again from the start. Two unusable replies in a row end the run. |
| 18 | One call's output went into the conversation whole, so a call that printed 30 MB added 30 MB to every later request. | `article-06` | The whole output is saved as a file. The model is shown what the allocation for one iteration's results allows. |
| 16 | A process a command left in the background held the loop until it exited. | `article-07` | Each call runs in a container of its own, which ends when the command does and takes the background process with it. Every call also has a time limit. |
| 17 | Outside a container, Ctrl-C, SIGTERM or SIGHUP ended the loop and left the `run_command` tool's command running. | `article-07` | The loop removes the call's container before it records the ending, and removing a container ends every process in it. |
| 19 | A hard link inside the working directory to a file outside it could be read and edited. | `article-07` | A tool's container holds the tenant's working directory and the run's saved output. Nothing else is there to link to. |
| 26 | A tool could read `STATE_DIR` and `TENANT` from its environment, and so learn where the record is. | `article-07` | A tool starts with a short fixed list of values. None of the loop's settings is among them, and the record is not in its container. |
