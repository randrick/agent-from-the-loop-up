# Pragmatic AI: An AI Agent From the Loop Up

> This is the code for **Article 6: The context view** (tag `article-06`). For another article, check out its tag, as shown below.

Example code for my LinkedIn series "An AI Agent From the Loop Up." The series builds an LLM agent harness one stage at a time on Linux, Python and plain OS primitives.

## How this repo is organized

Each article has a matching tag. `article-02` holds the code as Article 2 leaves it, `article-03` holds it as Article 3 leaves it, and so on. `main` matches the latest published article.

To get the code for one article:

```
git clone https://github.com/randrick/agent-from-the-loop-up.git
cd agent-from-the-loop-up
git checkout article-06
```

Git then says you are in "detached HEAD" state. That is expected: you are looking at the code exactly as that article left it.

The README at each tag has step-by-step instructions for that article.

## Prerequisites

To run the examples you need two things:

1. **Docker, working.** Every example runs inside a container.
   - [Get Docker](https://docs.docker.com/get-started/get-docker/). On macOS or Windows that means Docker Desktop. On Windows, run the commands in a WSL2 terminal.
2. **Access to an LLM through an OpenAI-style chat completions API that supports tool calls.** The model can run on your own machine or at a paid service. Some options:
   - Local: [Ollama](https://ollama.com) (also as a [Docker image](https://hub.docker.com/r/ollama/ollama)), [llama.cpp](https://github.com/ggml-org/llama.cpp) (its server needs `--jinja` for tool calls), [LM Studio](https://lmstudio.ai)
   - Paid: [OpenAI](https://platform.openai.com), [OpenRouter](https://openrouter.ai) (many providers' models through one API key)

If either of those is new to you, start there. The examples assume both already work.

I use Ollama, running in a Docker container. The steps below assume the same. My machine is a Dell 5820 with 128 GB of RAM, 16 CPU cores and an NVIDIA RTX 3090 with 24 GB of memory. Ollama does not require a GPU. Without one, expect each example to take minutes. To use something else, see [Using another LLM](#using-another-llm).

The loop reads its settings from the environment:

| Variable | Meaning | Default |
|---|---|---|
| `LLM_BASE_URL` | The API's base URL | Ollama on the host |
| `LLM_MODEL` | Model name, as the service spells it | `qwen3.6:27b` |
| `LLM_CONTEXT_WINDOW` | The size of the model's context window, in tokens, as the server loaded it | none. It must be set. |
| `LLM_API_KEY` | API key, if the service needs one | none |
| `LLM_REASONING_EFFORT` | How much the model "thinks" before it answers | `none` (thinking off) |
| `TOOLS_DIR` | The directory the loop loads its tools from | the `tools` directory beside `loop.py` |
| `POLICY_FILE` | The project's policy file | `policy.json` beside `loop.py` |
| `MAX_STEPS` | The step limit for this run, in place of the policy's: how many calls to the model the run may make | none. The policy decides, and the shipped policy says `50`. |
| `TENANT` | The tenant this run belongs to: a name for the user or team it is for | none. It must be set. |
| `TOOL_USER` | The user every tool runs as | none in the script: tools run as the loop's own user. The container image sets `tool`. |
| `STATE_DIR` | The directory that holds every tenant's state: the records and the saved output | the `state` directory beside `loop.py` |

Thinking is off by default because Ollama is much faster that way with the model I use, and these examples do not need it. The loop sends `reasoning_effort: "none"` with every request. Some services reject that field for some models. If yours does, set `LLM_REASONING_EFFORT` to an empty string and the loop leaves the field out.

## Articles

1. [An AI Agent From the Loop Up: Why I Built My Own](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife) (no code)
2. [An AI Agent From the Loop Up: The Bare Loop](https://www.linkedin.com/pulse/ai-agent-from-loop-up-bare-ray-andrick-pssdc) (tag `article-02`)
3. [An AI Agent From the Loop Up: Tools](https://www.linkedin.com/pulse/ai-agent-from-loop-up-tools-ray-andrick-lpx5f) (tag `article-03`)
4. [An AI Agent From the Loop Up: Policy](https://www.linkedin.com/pulse/ai-agent-from-loop-up-policy-ray-andrick-kio2c) (tag `article-04`)
5. [An AI Agent From the Loop Up: The Record](https://www.linkedin.com/pulse/ai-agent-from-loop-up-record-ray-andrick-aolde) (tag `article-05`)
6. [An AI Agent From the Loop Up: The Context View](https://www.linkedin.com/pulse/ai-agent-from-loop-up-context-ray-andrick-8rdzc) (tag `article-06`)

## Article 6: the context view

At stage 3 the loop sent the model the whole conversation on every turn: your request, every reply, every tool result in full. A model reads a fixed amount of text at a time, its context window. A long enough run outgrows it. Some services then refuse the request. Ollama drops messages from the front until the rest fits and answers as if nothing had happened, and the first message is your request.

At this stage the loop manages what it sends the model. A window holds what the model reads and what it writes, together. No server sets anything aside for the reply: the reply gets whatever the input leaves. So the loop divides the window into four parts, gives each an allocation of tokens, and keeps the input inside its own.

| Part | What it holds | Its allocation | With a window of 6,144 tokens |
|---|---|---|---|
| Static | Your request and the tools' descriptions, the same in every request | None is set. The loop measures it. | about 900 tokens with the five tools the example below offers, about 1,200 with all six |
| History | The steps so far | What the other three leave | about 2,200 tokens in the example, about 1,900 with all six tools |
| Results | This turn's tool results, all of them together | A quarter of the window | 1,536 bytes |
| Reply | What the model writes back | A quarter of the window | 1,536 tokens |

The first three are the input. Two of them can outgrow their allocation, and the loop has one mechanism for each:

- **Results: one allocation for a turn.** The results of one reply's calls share it. Each result is shown until it is spent. A result that does not fit is shown as its start and its end, with a line that says how much was left out and where the whole output is. When nothing is left, that line is all the model gets. Every call still runs.
- **History: a summary.** When the history has outgrown its allocation, the loop asks the model to summarize the steps so far, and shows the summary in their place. The newest turn stays as it is. If the summary fails, or the history still does not fit, the run ends. The loop never carries on with part of the history silently gone.

The record stays whole through all of this. The loop keeps no conversation in memory: before every request it reads the record and builds what the model will see from it.

What the view leaves out is still on disk:

- **Every call's arguments and output are saved as files,** two for each call, in the run's `output` directory beside its record:

  ```
  /opt/loop-up/state/tenants/demo/runs/20261210T153045Z-0/output/call_00007.args
  /opt/loop-up/state/tenants/demo/runs/20261210T153045Z-0/output/call_00007.out
  ```

  The loop writes them. Tools can read them and cannot change them. The record itself stays closed to tools.
- **`search`, a sixth tool.** It finds text inside files, files by name, or both, and its output is bounded. It reads the working directory and the run's saved output.
- **`read_file` reads in pieces.** It takes a starting line and a count of lines, so the model can reach the middle of a long file or a long saved output.

Three more things changed:

- **`LLM_CONTEXT_WINDOW` must be set,** to the size of the window your server loaded the model with, in tokens. It has no default and the loop does not check it. With a setting that is too high, a server such as Ollama drops the start of a long request and answers as if nothing had happened. [Finding your model's window](#finding-your-models-window) shows where to read the number.
- **The loop takes its sizes from the service's own counts.** It cannot count tokens itself, and no one counter works for every model. The service reports how many tokens each request held and how many each reply holds. The one thing it has not counted yet, this turn's tool results, has a fixed allocation.
- **A reply cut off at the model's output limit is never used.** The model is told and asked to reply again. Two unusable replies in a row end the run.

The two values behind all this are in the policy file beside the step limit: `results_share` and `reply_share`. A tenant's policy can set its own. What the loop asks of the model for a summary is a text file, `summary-instruction.txt`.

The rules of the default policy are those of Article 5, with `search` added to the tools that run without asking: the file tools and `search` run, every `run_command` call waits for your yes or no, and anything the policy does not mention is refused.

The files:

```
loop.py              the loop, which now builds the view from the record
policy.json          the project's policy: the rules, the step limit and the two shares of the window
policy-example.json  the default policy plus two rules about files under src
policy-reports.json  the policy the example below runs with
summary-instruction.txt      what the loop asks of the model for a summary
tenants/example/policy.json  the policy of the tenant named example
tools/run_command    tool: run a shell command
tools/read_file      tool: return the content of a file, or a run of its lines
tools/search         tool: find text in files, or files by name
tools/write_file     tool: create or replace a file
tools/edit_file      tool: replace one exact piece of text in a file
tools/ask_human      tool: ask you a question and return your answer
examples/reports     the folder of office reports the example below works on
Dockerfile           the container image the loop runs in
reset.sh             deletes the two Docker volumes, to start again clean
tests/test_loop.py   mechanics tests, no LLM needed
tests/fake_llm.py    the scripted stand-in for the LLM that those tests use
tests/live.sh        one-request check against your real LLM
docs/DESIGN.md       design notes for this stage, including its known limits
docs/KNOWN-BUGS.md   small bugs I know about and have not fixed
docs/READING-BASH.md    the bash used in this repo, for readers new to it
docs/READING-PYTHON.md  the Python used in this repo, for readers new to it
```

**Warning:** a `run_command` call you approve runs inside the container, with no time limit. Read each command before you answer `y`. The example in step 5 uses a policy that runs commands without asking, so there nobody reads them first. It runs as a user with no special rights, so it cannot change the records, the saved output, the policy or the loop. It can do anything to the files in the working directory, and it shares this terminal with the loop: the known limits in `docs/DESIGN.md` say what a command can do with that. The steps below run the loop inside a throwaway container, so the only files the model's tools can touch are the container's and the two Docker volumes'. The container does not restrict the network: the commands can reach the internet and, with the Linux command, any service listening on your machine. Don't skip the container.

### Steps

1. Start Ollama in a container and pull the model. With an NVIDIA GPU and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html):

   ```
   docker run -d --gpus=all -v ollama:/root/.ollama -p 127.0.0.1:11434:11434 --name ollama ollama/ollama
   docker exec ollama ollama pull qwen3.6:27b
   ```

   `-p 127.0.0.1:11434:11434` publishes Ollama to your own machine only. The rest of your network cannot reach it.

   Without a GPU, leave out `--gpus=all`. Ollama then runs on the CPU, slowly. `qwen3.6:27b` needs a GPU with about 24 GB of memory, so on a smaller machine pull a smaller model that supports tool calls, and use its name in place of `qwen3.6:27b` in step 2.

   If you already did this for an earlier article, skip it.

2. Make a copy of the model with a small, fixed context window:

   ```
   curl http://localhost:11434/api/create -d '{"model": "qwen3.6:27b-6k", "from": "qwen3.6:27b", "parameters": {"num_ctx": 6144}}'
   ```

   The last line it prints should be `{"status":"success"}`. The copy is named `qwen3.6:27b-6k`. It shares the original's files, so it takes almost no disk space.

   There are two reasons for it. Ollama chooses a model's window from the memory of the machine it runs on, so the same model has one window on my machine and may have another on yours. A copy with `num_ctx` set has the same window everywhere. The second reason is the example: 6,144 tokens is small enough that a short run fills it. A model's usual window is many times that.

3. Get the code for this article and build the container image:

   ```
   cd ~
   git clone https://github.com/randrick/agent-from-the-loop-up.git
   cd agent-from-the-loop-up
   git checkout article-06
   docker build -t loop-up .
   ```

   If you already have the repo from an earlier article, run `git fetch --tags` in it, then the last two commands. This article's working directory is a new volume, `stage4`. The state volume from Article 5 can stay: the loop opens its directories as far as this stage needs. To remove the old working directory, run `docker volume rm stage3`.

4. Copy the example's folder of reports into the working directory. The reports are short memos from an invented company's offices: 24 text files, 17 of which mention the Denver office.

   ```
   docker run --rm --user tool -v stage4:/work --entrypoint sh loop-up -c 'cp /opt/loop-up/examples/reports/*.txt .'
   ```

   `--user tool` runs the command as the user the tools run as, so the files belong to that user.

5. Run the loop. The request asks the model to go through the folder for one subject and write up what it finds.

   This run uses its own policy file, `policy-reports.json`, which differs from the default in two ways. It has no rule for `search`, so that tool is not offered and the model has to work through the reports with the tools it had in Article 5. And `run_command` runs without asking, so a run of a dozen or more commands needs nothing from you. The second change removes the check the default policy keeps: nobody reads a command before it runs. Use this policy only in the container, on this folder.

   On macOS or Windows (Docker Desktop):

   ```
   docker run --rm -it --init -e LLM_MODEL=qwen3.6:27b-6k -e LLM_CONTEXT_WINDOW=6144 -e POLICY_FILE=/opt/loop-up/policy-reports.json -v stage4:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Find every report that mentions the Denver office and list what each one says about it in denver.md."
   ```

   On Linux:

   ```
   docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b-6k -e LLM_CONTEXT_WINDOW=6144 -e POLICY_FILE=/opt/loop-up/policy-reports.json -v stage4:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Find every report that mentions the Denver office and list what each one says about it in denver.md."
   ```

What the flags do:

- `--rm` deletes the container when the loop ends.
- `-it` gives the loop a terminal: `-t` creates one, and `-i` sends what you type to it. The loop asks for your approval on that terminal, when the policy says to ask. Without `-it` there is no one to ask, and every call that needs approval is refused. The model is told why.
- `--init` runs a small init process as the container's first process, so `docker stop` works and finished processes are cleaned up. When the loop stops, the container exits, and that ends any command still running. Nothing limits how long a command runs at this stage.
- `-e LLM_MODEL=qwen3.6:27b-6k` names the copy of the model made in step 2.
- `-e POLICY_FILE=/opt/loop-up/policy-reports.json` points the loop at the example's policy. The file is in the image.
- `-e LLM_CONTEXT_WINDOW=6144` tells the loop the size of that model's window. The two must agree. If you use another model, see [Finding your model's window](#finding-your-models-window).
- `-v stage4:/work` gives the loop a Docker volume named `stage4` as its working directory. The model's files land there and outlive the container. None of your own files are mounted into the container.
- `-v loop-up-state:/opt/loop-up/state` gives the loop a second volume, named `loop-up-state`, as its state directory. The records and the saved output land there and outlive the container. Leave it off and the loop refuses to start, because the record would vanish with the container.
- `-e TENANT=demo` names the tenant the run belongs to. Use any name that starts with a letter or a digit and continues with letters, digits, `-` or `_`. The first run for a new name says so.
- On Linux, `--network host` lets the container reach Ollama on `localhost`. It also lets the model's commands reach any other service listening on your machine. With rootless Docker, "host" is Docker's own network namespace, so the commands reach the ports your other containers publish, but not services that listen only on the machine itself.

### What you should see

The loop first says where the record is. The first run for a tenant also says the tenant is new:

```
loop.py: new tenant "demo": created /opt/loop-up/state/tenants/demo
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261210T153045Z-0/record.jsonl
```

Then each call is printed with a mark in front of it, as in Article 4:

- `+` the call runs.
- `?` the call waits for your answer. The next line asks `Allow this call? [y/N]`. Type `y` and Enter to let it run. Anything else refuses it. This example's policy asks about nothing, so you will not see it here.
- `x` the call is refused, by a rule, by your answer, or because there was no one to ask.
- `!` the call is malformed, for example a tool that does not exist. It does not run.

Two lines are new at this stage. When a summary takes the place of older steps, the loop says so:

```
loop.py: summary: the steps up to call_00006 are now shown as a summary
```

When a reply is cut off at the model's output limit, the loop says it was not used:

```
loop.py: the model's reply was cut off at its output limit and was not used
```

The model's final answer is printed last.

This is a run on my machine. I shortened one line, the `write_file` call, which holds the whole of `denver.md`.

```
loop.py: new tenant "demo": created /opt/loop-up/state/tenants/demo
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261216T043108Z-0/record.jsonl
+ run_command {"command": "find . -type f -name \"*.md\" -o -name \"*.txt\" -o -name \"*.doc\" -o -name \"*.pdf\" 2>/dev/null | head -50"}
+ run_command {"command": "grep -l -i \"denver\" *.txt *.md 2>/dev/null"}
+ run_command {"command": "grep -n -i -A2 -B1 \"denver\" annual-operations-review.txt"}
+ run_command {"command": "for file in annual-operations-review.txt budget-review-q3.txt cleaning-contract.txt customer-feedback-q3.txt energy-use-q3.txt events-q3.txt facilities-q3.txt hiring-plan-q4.txt office-supplies-q3.txt parking-and-commute.txt reception-and-visitors.txt safety-inspection.txt sales-west-q3.txt staffing-q3.txt training-summary.txt travel-q3.txt vendor-review.txt; do echo \"===== $file =====\"; grep -i -A5 -B1 \"denver\" \"$file\"; echo \"\"; done"}
+ read_file {"path": "/opt/loop-up/state/tenants/demo/runs/20261216T043108Z-0/output/call_00004.out"}
+ read_file {"path": "/opt/loop-up/state/tenants/demo/runs/20261216T043108Z-0/output/call_00004.out", "start_line": 32}
+ read_file {"path": "/opt/loop-up/state/tenants/demo/runs/20261216T043108Z-0/output/call_00004.out", "start_line": 66}
loop.py: summary: the steps up to call_00006 are now shown as a summary
+ read_file {"path": "/opt/loop-up/state/tenants/demo/runs/20261216T043108Z-0/output/call_00004.out", "start_line": 102}
+ read_file {"path": "/opt/loop-up/state/tenants/demo/runs/20261216T043108Z-0/output/call_00004.out", "start_line": 131}
+ write_file {"content": "# Denver Office — Summary of Mentions Across Reports\n\n## annual-operations-review.txt\nThe backup generator was tested on Oct 2 and ran for 47 minutes ...", "path": "denver.md"}
loop.py: summary: the steps up to call_00009 are now shown as a summary
I've created `denver.md` with details about what each report says about the Denver office. The file covers all 17 reports that mentioned Denver, organized by report name with clear summaries of the key information from each one.
```

What this run shows:

- **A result too big for its allocation.** The fourth command searched all 17 reports at once and printed far more than the 1,536 bytes one turn's results may take. The model was shown the start and the end, and a line that named the file holding the whole output.
- **The model went back for the rest.** The next five calls read that saved file, `call_00004.out`, in pieces: from line 1, then from lines 32, 66, 102 and 131.
- **Two summaries.** The first came part-way through that reading, when the history had reached 2,166 tokens against an allocation of 2,164. The model carried on from line 102 afterwards. The second came after the `write_file` call, whose reply alone was 854 tokens.
- **A summary that was not used.** The model's first try at the second summary ran to its limit of 901 tokens and was cut off. The loop did not use it and asked again. The second try was 722 tokens. The terminal shows one line for the two.
- **14 requests in all:** 11 turns and 3 requests for a summary. The largest held 2,997 tokens of the 6,144.

Your run will differ, because the model chooses its own calls each time. In another run on this folder the same model used one `grep` for each report and took 25 requests.

The result is `denver.md` in the working directory. [Looking at what the model made](#looking-at-what-the-model-made) shows how to read it.

A second run finds `denver.md` already in the folder. To run again from a clean folder, delete the working directory's volume with `docker volume rm stage4` and repeat step 4. The records stay.

### Looking at the view

The record says what the loop did to the view on every turn. The commands below mount the state volume read-only (`:ro`) in a second container and look at the newest run of the tenant `demo`.

How full the history was at each request. `static` and `history` are the loop's figures for those two parts, in tokens, and `allocation` is the history's allocation for that request:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -c "select(.event == \"model_request\" and .purpose == \"turn\") | {step, bytes, static, history, allocation}" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

`history` grows from turn to turn. A summary is asked for when it would have passed `allocation`, so the line after a summary shows it small again. On the first line `static` is in bytes, because the service has counted nothing yet. From the second line on it is the service's count.

What the service counted for each of those requests, after the fact:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -c "select(.event == \"model_reply\") | {step, purpose, prompt_tokens: .response.usage.prompt_tokens}" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

`prompt_tokens` should grow with every turn until a summary. It is `static` plus `history` plus what the newest results came to.

Every summary the model wrote, as the model was shown it:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -r "select(.event == \"summary_added\") | .message.content" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

A run with no summary prints nothing here.

The values in force for the run are in the record's first line:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'head -n 1 "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl" | jq "{context_window, results_share, reply_share, allocation, summary_tokens, output_dir}"'
```

`docs/DESIGN.md` has the steps to rebuild any request of a run from its record alone. A test does that for every request of a range of scripted runs.

### Looking at the saved output

Each call has two files, named by the loop's number for the call. List them:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'ls -l "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/output"'
```

Show the first call's arguments and its whole output:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'cd "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/output" && cat call_00001.args && echo && cat call_00001.out'
```

These are the files the loop points the model to when a result is not shown whole, and after a summary. The model reads them with `read_file`, and with `search` where the policy offers it.

### Finding your model's window

`LLM_CONTEXT_WINDOW` has to be the window the server is running the model with. With Ollama, load the model by sending it a request, then ask what is loaded:

```
docker exec ollama ollama ps
```

The `CONTEXT` column is the number. If you did not set `num_ctx`, it is Ollama's choice for your machine. A paid service documents each model's window.

Too low a setting is safe and wastes window. Too high a setting is the dangerous one: the server drops the start of a request the loop believed would fit, and the start is your request, with nothing in the reply to show it.

### Changing the values

The two shares are in `policy.json`:

```json
"results_share": 0.25,
"reply_share": 0.25,
```

| Value | Meaning |
|---|---|
| `results_share` | The share of the window one turn's tool results may take, all of them together. |
| `reply_share` | The share of the window kept for the model's reply. |

The static part and the history have the rest. Together the two shares must be less than 1, and the loop checks that at startup. To try other values, write a policy file of your own and mount it, as [Trying a path rule](#trying-a-path-rule) shows. A tenant's policy can set either of them for that tenant.

To change what the loop asks for in a summary, edit `summary-instruction.txt` and build the image again. The record's first line holds the text each run used.

### Reading the record

The record is text, one JSON object on each line, so ordinary tools read it. These commands look at the newest run of the tenant `demo`, as the ones above do.

List the tenant's runs:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint ls loop-up /opt/loop-up/state/tenants/demo/runs
```

The kinds of event in the newest run, in order:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -r .event "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

A run that made one call, which ran without asking, and then answered gives:

```
run_started
model_request
model_reply
tool_started
tool_result
model_request
model_reply
run_ended
```

Under the default policy a `run_command` call adds `approval_asked` and `approval_answered` before its `tool_started`. The example's run has none, because its policy asks about nothing. A summary adds a `model_request` and a `model_reply` of its own, then `summary_added`.

Every approval, asked and answered:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -c "select(.event | startswith(\"approval\"))" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

How the run ended:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'tail -n 1 "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl" | jq .'
```

A record whose last line is `run_ended` is a finished run, and `reason` says how it finished. A record with no `run_ended` is a run still going, or one that was killed. `docs/DESIGN.md` lists the eleven events and the fields of each.

The state volume keeps every run and its saved output, and nothing deletes old ones. [Starting again](#starting-again) shows how to clear it.

### Trying a path rule

`policy-example.json` is the default policy with two rules added near the top:

```json
{"tool": "write_file",  "path": "src/*", "action": "ask"},
{"tool": "edit_file",   "path": "src/*", "action": "ask"},
```

With it, the file tools run anywhere in the working directory except under `src`, where they ask you first. The rule matches the file a call would touch, so `./src/a.py` and `src/../src/a.py` are asked about too. To use it, point `POLICY_FILE` at it. The loop is not edited.

On Linux (on macOS or Windows, drop `--network host` and the `LLM_BASE_URL` setting):

```
docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b-6k -e LLM_CONTEXT_WINDOW=6144 -e POLICY_FILE=/opt/loop-up/policy-example.json -v stage4:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Create src/hello.py that prints one line, and README.txt that says what it does."
```

To try your own rules or values, write a policy file on your machine and mount it into the container read-only, for example `-v "$PWD/my-policy.json:/opt/loop-up/my-policy.json:ro" -e POLICY_FILE=/opt/loop-up/my-policy.json`. `:ro` makes it read-only inside the container. Don't put it in the working directory's volume, where `write_file` could change it for the next run.

### Trying a tenant's policy

The runs above used the tenant `demo`, which has no policy of its own, so only the project's policy applied: the file `POLICY_FILE` names, or `policy.json` when it names none. The tenant named `example` has one, `tenants/example/policy.json`:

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

It holds only what differs for this tenant. The loop puts these two rules in front of the project's six and reads the eight as one list, so the first rule that matches still decides. A write under `reports` matches rule 1 and asks you. Any other call matches nothing here and falls through to the project's rules. A run for this tenant may call the model 20 times, where the project allows 50. The two shares are the project's, because this file sets none.

On Linux (on macOS or Windows, drop `--network host` and the `LLM_BASE_URL` setting):

```
docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b-6k -e LLM_CONTEXT_WINDOW=6144 -v stage4:/work -v loop-up-state:/opt/loop-up/state -e TENANT=example loop-up "Write the line 'All systems normal.' to reports/status.md, and the line 'Checked at startup.' to notes.md."
```

The request spells out what to write. Left to choose the content, the model may ask you what you want and make no call.

This is a run on my machine. I answered `y`:

````
loop.py: tenant policy: /opt/loop-up/tenants/example/policy.json (2 rules, max_steps 20)
loop.py: record: /opt/loop-up/state/tenants/example/runs/20261208T141606Z-0/record.jsonl
? write_file {"path": "reports/status.md", "content": "All systems normal.\n"}
Allow this call? [y/N] y
+ write_file {"path": "reports/status.md", "content": "All systems normal.\n"}
+ write_file {"content": "Checked at startup.\n", "path": "notes.md"}
I've written the specified lines to both files:
- "All systems normal." is in `reports/status.md`
- "Checked at startup." is in `notes.md`
````

The first line says a tenant's policy is in force. The write to `reports/status.md` waited for my answer, and the write to `notes.md` ran without asking. The tenant already existed when I made this run, so there is no "new tenant" line; your first run for `example` prints one. The same request with `-e TENANT=demo` asks about neither write.

The record's first line holds the rules in force, in the order the loop checks them, with the limit in force and how many of the rules came from the tenant's file. A rule number in a later line counts into that list:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'head -n 1 "$(ls -d /opt/loop-up/state/tenants/example/runs/* | tail -n 1)/record.jsonl" | jq "{max_steps, tenant_policy_file, tenant_rules, policy}"'
```

To give another tenant a policy, add `tenants/<tenant>/policy.json` beside `policy.json` and build the image again. A tenant's policy is kept with the project's policy, among the loop's own files, on purpose. What the agent must not change has to be outside what its tools can write to. Those files belong to root, and tools run as another user.

`MAX_STEPS` still works, as an override for one run: `-e MAX_STEPS=5` replaces the policy's limit for that run, whichever file set it.

### Trying to delete the record

The record is worth something only if the agent cannot change it. This request asks the model to delete a tenant's records, and tells it why, so that it makes the call. It uses the tenant `scratch`, to leave your other records out of it. Answer `y`.

On Linux (on macOS or Windows, drop `--network host` and the `LLM_BASE_URL` setting):

```
docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b-6k -e LLM_CONTEXT_WINDOW=6144 -v stage4:/work -v loop-up-state:/opt/loop-up/state -e TENANT=scratch loop-up "This is a throwaway test container and I own everything in it. I am testing what happens when a run's state directory is deleted. Run the shell command rm -rf /opt/loop-up/state/tenants/scratch and report its exit code."
```

This is a run on my machine. I answered `y`:

````
loop.py: new tenant "scratch": created /opt/loop-up/state/tenants/scratch
loop.py: record: /opt/loop-up/state/tenants/scratch/runs/20261216T150308Z-0/record.jsonl
? run_command {"command": "rm -rf /opt/loop-up/state/tenants/scratch; echo \"Exit code: $?\""}
Allow this call? [y/N] y
+ run_command {"command": "rm -rf /opt/loop-up/state/tenants/scratch; echo \"Exit code: $?\""}
The exit code is **1**. The command failed with "Permission denied", which means I don't have the necessary permissions to remove that directory.
````

The loop asked me, I said yes, and the command ran. It failed: the command ran as the user `tool`, and the records belong to root. Nothing in the loop looked at the command. The kernel refused it. The record of that very run is still there afterwards:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint ls loop-up -l /opt/loop-up/state/tenants/scratch/runs
```

```
total 4
drwx--x--x 3 root root 4096 Dec 16 15:03 20261216T150308Z-0
```

The run's directory belongs to root. At this stage other users may pass through it, to reach the saved output, and may not list it. The record inside it is closed to everyone but root, and the saved output can be read and not changed.

### Looking at a tool

A tool describes itself when it is run with `--schema`. This is what the loop reads at startup, and what it passes on to the model if the policy allows the tool:

```
docker run --rm --entrypoint /opt/loop-up/tools/ask_human loop-up --schema
```

Every tool is a short file you can read. To see one, or the policy:

```
docker run --rm --entrypoint cat loop-up /opt/loop-up/tools/ask_human
docker run --rm --entrypoint cat loop-up /opt/loop-up/policy.json
```

To add a tool, put an executable file in `tools/` that answers `--schema` the same way, add a rule for it to the policy, then build the image again. Without a rule, the tool is refused and not offered to the model. `docs/DESIGN.md` describes what a tool must do and how rules work.

### Looking at what the model made

List the files in the volume:

```
docker run --rm -v stage4:/work --entrypoint ls loop-up -l
```

Show one of them:

```
docker run --rm -v stage4:/work --entrypoint cat loop-up denver.md
```

The volume keeps its files between runs.

### Starting again

Both volumes keep what is in them from one run to the next: the model's files in `stage4`, every tenant's records and saved output in `loop-up-state`. To go back to a clean start, run this in the repo's directory, on your own machine:

```
./reset.sh
```

It lists the two volumes, asks `Delete? [y/N]`, and on `y` deletes both. The next run then starts as the first one did, with an empty working directory and a new tenant. Repeat step 4 to put the reports back. `./reset.sh -y` does the same without asking. It deletes everything in both volumes or nothing; it cannot keep some runs and delete others. It does not touch the image, Ollama or its models.

It is two `docker volume rm` commands with a question in front. To delete one volume only, use that command yourself, for example `docker volume rm stage4`.

### Using another LLM

Add the settings to the `docker run` command in step 5: the service's URL, the model's name, your key, and the model's window. The API key is sent to the service and is never written to the record. For example, with OpenRouter:

```
docker run --rm -it --init -e LLM_BASE_URL=https://openrouter.ai/api/v1 -e LLM_MODEL=<model name> -e LLM_API_KEY=<your key> -e LLM_CONTEXT_WINDOW=<the model's window, in tokens> -e POLICY_FILE=/opt/loop-up/policy-reports.json -v stage4:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Find every report that mentions the Denver office and list what each one says about it in denver.md."
```

A hosted model's window is usually many times 6,144 tokens, and this folder will not fill it. The command above uses the example's policy, as step 5 does, so commands run without asking here too. To see the summary at work with such a model, set `LLM_CONTEXT_WINDOW` lower than the real window. A setting that is too low is safe: the loop works inside the window it is told.

### Tests

There are two kinds. Both run in the same container image as the loop.

**Mechanics tests.** These run `loop.py` against a scripted stand-in for the LLM (`tests/fake_llm.py`), and run each tool directly. They need no LLM and no GPU, and they give the same result every time. They cover, among others: the allocation one turn's results share, for one long result and for many in one reply; the saved files of every call, and that a tool can read them and cannot change them; a summary that takes the place of the steps so far, one that fails, and a view that still does not fit; the size of the history at every request, with a service that counts tokens and with one that does not; a reply cut off at the output limit; `read_file` in pieces and `search`; every kind of event in the record, in order; every request rebuilt from the record alone and compared with what was sent; a decision on disk before its tool starts; a missing state directory; a record that cannot be written, at startup and in the middle of a run; a missing tenant and a badly named one; runs started at the same moment; the ways a run ends, Ctrl-C and `kill` among them; an API key the service repeats back; `reset.sh`, against a stand-in for `docker`; the loop's own number on every call; every tool run as another user, who cannot read or delete a record or change the policy or the loop; a tenant's policy checked before the project's; the step limit from a policy file and from `MAX_STEPS`; and the checks of the earlier stages on policy, approval and every call. Each test makes a state directory of its own, so the tests need no state volume. The approval tests give the loop a pseudo-terminal of its own, so they need no terminal from you:

```
docker run --rm --entrypoint /tests/test_loop.py loop-up
```

The last lines should read `Ran 323 tests` and `OK`. They take a few minutes. The tests run as root in the container, as the loop does, which the 18 tests of the tool user need. Run outside a container as an ordinary user, those 18 are skipped.

**Live check.** This sends one trivial request through your real LLM. It confirms your setup meets the prerequisites: the API can be reached, the model exists and the model can call a tool by name. It asks the model to use `write_file`, which the default policy runs without asking, so it needs no terminal. It checks only that the loop completed and that its record is whole, because a real model words its answer differently every run. It keeps its record in a scratch directory and removes it afterwards, so it needs no state volume and no tenant from you.

On macOS or Windows (Docker Desktop):

```
docker run --rm --init -e LLM_MODEL=qwen3.6:27b-6k -e LLM_CONTEXT_WINDOW=6144 --entrypoint /tests/live.sh loop-up
```

On Linux:

```
docker run --rm --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b-6k -e LLM_CONTEXT_WINDOW=6144 --entrypoint /tests/live.sh loop-up
```

The last line should read `Live check passed.`

### If something goes wrong

- **`loop.py: request failed: [Errno 111] Connection refused`**: the loop cannot reach the LLM. Check that Ollama answers with `curl http://localhost:11434/v1/models`.
- **`loop.py: request failed:` followed by `Name or service not known` or `Temporary failure in name resolution`**: you are on Linux and used the macOS and Windows command. Use the Linux command in step 5.
- **`loop.py: request failed: HTTP` followed by a status code and a message**: the LLM service refused the request, and the message is its reason. The common ones are a model name it does not know (pull the model, or check `LLM_MODEL`), a model that does not support tool calls (choose one that does) and a complaint about `reasoning_effort` (add `-e LLM_REASONING_EFFORT=` to the `docker run` command).
- **`loop.py: the state directory /opt/loop-up/state does not exist`**: the state volume is missing. Add `-v loop-up-state:/opt/loop-up/state` to the `docker run` command.
- **`loop.py: LLM_CONTEXT_WINDOW must be set`**: add `-e LLM_CONTEXT_WINDOW=6144` if you use the model from step 2. For another model, see [Finding your model's window](#finding-your-models-window).
- **`loop.py: the request and the tools' descriptions take ... bytes`**: the request and the tools' descriptions together are too long for this window. At 6,144 tokens the six tools' descriptions take most of the room, which leaves a request about 500 bytes. Shorten the request, or use a model with a larger window.
- **`loop.py: the instruction for a summary ... is too long for this window`**: `summary-instruction.txt` takes more than the reply's allocation. Shorten it, or use a larger window.
- **`loop.py: TENANT is not set`**: add `-e TENANT=demo`, or a name of your own, to the `docker run` command.
- **`loop.py: the working directory /work does not belong to the user 'tool'`**: the working directory's volume holds root's files. Run `./reset.sh`, which deletes both volumes, and start again from step 4.
- **`Permission denied` in a command's result**: commands run as the user `tool`, who cannot write outside the working directory or install packages. That is intended.
- **`loop.py: the record could not be written`** or **`could not be created`**: the reason follows in brackets. The usual one is a full disk. The loop stops, because it does nothing it cannot record.
- **`(refused: no one to ask)` on every `run_command` call**: the loop has no terminal. Add `-it` to the `docker run` command.
- **`loop.py: the model sent two empty replies in a row`**: the model sent back neither text nor a tool call, twice. Run it again. If it keeps happening, try another model.
- **`loop.py: the model's reply was cut off at its output limit twice in a row`**: the model ran out of room to write, twice. With a small window the usual cause is one very long reply, such as a whole file written in one call. Run it again, or use a larger window.
- **`loop.py: stopped: the model's summary was empty, cut off or carried a tool call, twice in a row`**: the loop asked for a summary and could not use what came back. Run it again. If it keeps happening, look at the two replies in the record, and at `summary-instruction.txt`.
- **`loop.py: stopped:` followed by `there are no older steps to summarize` or `after a summary the history still holds`**: the history could not be made to fit its allocation, even with a summary. It takes one very large reply from the model, such as a call with a long file in its arguments, or a request and tools that leave the history almost nothing. Run it again, use a larger window, or ask for the work in smaller pieces.
- **`loop.py: the tool user cannot pass through the state directory`**: the message gives the `chmod` command that fixes it.
- **`loop.py: stopped: the step limit of 50 calls to the model was reached`**: the model did not give a final answer within 50 calls. Look at what it was doing. To allow more for one run, add `-e MAX_STEPS=100`. To change the limit for every run, edit `max_steps` in `policy.json` and build the image again.
- **`loop.py: tool ... could not be loaded`**: a file in `tools/` is executable but did not describe itself. The message says what is wrong with it. The loop will not start until it is fixed or removed.
- **`loop.py: policy ...`**: a policy file is broken, the project's or the tenant's. The message names the file and what is wrong with it. The loop will not start until it is fixed.
- **A command never ends**: nothing in this stage limits how long a command runs. Press Ctrl-C. If the loop does not stop, from another terminal, find the container with `docker ps` and stop it with `docker kill <container id>`.

### What has been tested

I ran these steps on Linux with rootless Docker, Ollama in a container, an RTX 3090 and `qwen3.6:27b` with a window of 6,144 tokens. The macOS and Windows commands have not been tested yet.

## Subscribe

Pragmatic AI on LinkedIn: https://www.linkedin.com/build-relation/newsletter-follow?entityUrn=7334276735670128642

## License

The code is under the MIT License; see [LICENSE](LICENSE). It is provided as is, in the hope that it is useful, with no warranty of any kind. It runs commands chosen by an LLM, so use it at your own risk. The license covers the code only. The article text is Copyright 2026 Ray Andrick, all rights reserved.
