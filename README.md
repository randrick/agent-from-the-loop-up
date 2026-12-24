# Pragmatic AI: An AI Agent From the Loop Up

> This is the code for **Article 7: The sandbox** (tag `article-07`). For another article, check out its tag, as shown below.

Example code for my LinkedIn series "An AI Agent From the Loop Up." The series builds an LLM agent harness one stage at a time on Linux, Python and plain OS primitives.

## How this repo is organized

Each article has a matching tag. `article-02` holds the code as Article 2 leaves it, `article-03` holds it as Article 3 leaves it, and so on. `main` matches the latest published article.

To get the code for one article:

```
git clone https://github.com/randrick/agent-from-the-loop-up.git
cd agent-from-the-loop-up
git checkout article-07
```

Git then says you are in "detached HEAD" state. That is expected: you are looking at the code exactly as that article left it.

The README at each tag has step-by-step instructions for that article.

## Prerequisites

To run the examples you need two things:

1. **Docker, working, with Docker Engine 26.0 or newer.** Every example runs inside a container, and from this article on the loop starts a container of its own for every tool call.
   - [Get Docker](https://docs.docker.com/get-started/get-docker/). On macOS or Windows that means Docker Desktop. On Windows, run the commands in a WSL2 terminal.
   - To see your version: `docker version --format '{{.Server.Version}}'`
2. **Access to an LLM through an OpenAI-style chat completions API that supports tool calls.** The model can run on your own machine or at a paid service. Some options:
   - Local: [Ollama](https://ollama.com) (also as a [Docker image](https://hub.docker.com/r/ollama/ollama)), [llama.cpp](https://github.com/ggml-org/llama.cpp) (its server needs `--jinja` for tool calls), [LM Studio](https://lmstudio.ai)
   - Paid: [OpenAI](https://platform.openai.com), [OpenRouter](https://openrouter.ai) (many providers' models through one API key)

If either of those is new to you, start there. The examples assume both already work.

I use Ollama, running in a Docker container. The steps below assume the same. My machine is a Dell 5820 with 128 GB of RAM, 16 CPU cores and an NVIDIA RTX 3090 with 24 GB of memory. Ollama does not require a GPU. Without one, expect each example to take minutes. To use something else, see [Using another LLM](#using-another-llm).

The loop reads its settings from the environment. `loop.py --help` prints this list, how to start the loop and its exit codes, and needs nothing set: `docker run --rm loop-up --help`.

| Variable | Meaning | Default |
|---|---|---|
| `LLM_BASE_URL` | The API's base URL | Ollama on the host |
| `LLM_MODEL` | Model name, as the service spells it | `qwen3.6:27b` |
| `LLM_CONTEXT_WINDOW` | The size of the model's context window, in tokens, as the server loaded it | none. It must be set. |
| `LLM_API_KEY` | API key, if the service needs one | none |
| `LLM_REASONING_EFFORT` | How much the model "thinks" before it answers | `none` (thinking off) |
| `TENANT` | The tenant this run belongs to: a name for the user or team it is for | none. It must be set. |
| `RESUME` | The id of a stopped run to carry on with. No request is given with it. | none: a new run |
| `MAX_ITERATIONS` | The iteration limit for this run, in place of the policy's: how many passes through the loop one start may make | none. The policy decides, and the shipped policy says `50`. |
| `POLICY_FILE` | The project's policy file | `policy.json` beside `loop.py` |
| `TOOL_RUNNER` | How a tool is run. `docker` gives every call a container of its own. | none in the script: tools run beside the loop. The container image sets `docker`. |
| `TOOL_IMAGE` | The image a tool's container is started from | `loop-up` |
| `WORK_VOLUME` | The name of the Docker volume mounted as the working directory | `stage5`, the name the steps below use |
| `STATE_VOLUME` | The name of the Docker volume mounted as the state directory | `loop-up-state`, the name the steps below use |
| `TOOL_USER` | The user every tool runs as | none in the script: tools run as the loop's own user. The container image sets `tool`. |
| `TOOLS_DIR` | The directory the loop loads its tools from | the `tools` directory beside `loop.py` |
| `STATE_DIR` | The directory that holds every tenant's state: the records and the saved output | the `state` directory beside `loop.py` |

Thinking is off by default because Ollama is much faster that way with the model I use, and these examples do not need it. The loop sends `reasoning_effort: "none"` with every request. Some services reject that field for some models. If yours does, set `LLM_REASONING_EFFORT` to an empty string and the loop leaves the field out.

## Articles

1. [An AI Agent From the Loop Up: Why I Built My Own](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife) (no code)
2. [An AI Agent From the Loop Up: The Bare Loop](https://www.linkedin.com/pulse/ai-agent-from-loop-up-bare-ray-andrick-pssdc) (tag `article-02`)
3. [An AI Agent From the Loop Up: Tools](https://www.linkedin.com/pulse/ai-agent-from-loop-up-tools-ray-andrick-lpx5f) (tag `article-03`)
4. [An AI Agent From the Loop Up: Policy](https://www.linkedin.com/pulse/ai-agent-from-loop-up-policy-ray-andrick-kio2c) (tag `article-04`)
5. [An AI Agent From the Loop Up: The Record](https://www.linkedin.com/pulse/ai-agent-from-loop-up-record-ray-andrick-aolde) (tag `article-05`)
6. [An AI Agent From the Loop Up: The Context View](https://www.linkedin.com/pulse/ai-agent-from-loop-up-context-ray-andrick-8rdzc) (tag `article-06`)
7. [An AI Agent From the Loop Up: The Sandbox](https://www.linkedin.com/pulse/ai-agent-from-loop-up-sandbox-ray-andrick-t8voc) and [Agent Engineering: The Sandbox](https://www.linkedin.com/pulse/agent-engineering-sandbox-ray-andrick-6kr3c) (tag `article-07`)

## Article 7: the sandbox

At stage 4 the policy decided whether a call ran. A call that ran could reach whatever the loop's container held: every tenant's working files, the loop's settings with the API key among them, the network and the terminal. Nothing limited how long it ran.

At this stage the loop adds the second control, the sandbox. Policy still decides whether a call runs. The sandbox decides what a call can reach once it runs. For every call of a tool the loop starts a container, hands it the arguments, reads its output and removes it.

| A tool could reach | At this stage |
|---|---|
| Another tenant's files | Each tenant has a working directory of its own. A tool's container is given its own tenant's directory and this run's saved output. No other tenant's files, no other run's output and no record are in it. |
| The loop's settings, the API key included | A tool starts with a short fixed list of values. None of the loop's settings is among them. |
| The network | A tool's container has none. |
| The terminal | A tool's container has none. `ask_human` is the one tool that stays beside the loop, because it needs the terminal. |
| Unlimited time and resources | Every call has a time limit, a ceiling on what it may print to its saved file, and limits on memory, CPU and the number of processes. |

How it is done:

- **A container for each call.** The loop's own container is given the Docker socket, and the loop asks that Docker for a second container, from the same image, with the tool as its program. Four commands: `docker create`, `docker start`, `docker container inspect`, `docker rm`. Removing the container ends everything the call started.
- **Only files carry from one call to the next.** A `cd`, a variable, a file in `/tmp` and a background process all end with the call's container. What a call writes in the working directory is there for the next.
- **One directory of a volume.** Docker can mount a single directory of a named volume. The loop gives a tool `tenants/<tenant>` of the working volume, which the tool sees as `/work`. That is the part that needs Docker Engine 26.0.
- **A tool says where it runs.** Each tool's description has one more line, `"runs"`, which says whether the tool runs in a container, and whether it is given the working directory to read, to read and write, or not at all. The loop reads that line and takes it out before the description goes to the model. A tool that does not say stops the loop at startup.
- **The limits are policy.** Five values in the policy file, which a tenant's policy can set for itself. [The limits on a call](#the-limits-on-a-call) lists them.
- **The loop tries the sandbox once at startup,** before the model has done any work. If Docker does not answer, is too old, or was given the wrong volume name, the loop stops there. It never falls back to running a tool beside itself.

Four more things changed:

- **A stopped run can be resumed.** `RESUME` names the run, and the loop carries on from its record. A run that stops short of a final answer prints the line to use. A call that was running when the loop stopped is not run again: the model is told it was interrupted and that its outcome is unknown.
- **One pass through the loop is called an iteration.** The limit on a run's length is `max_iterations` in the policy and `MAX_ITERATIONS` in the environment, in place of `max_steps` and `MAX_STEPS`. It counts iterations. A request for a summary is no longer counted.
- **A rule no longer names a path.** Up to Article 6 a rule could say `"path": "src/*"`, and the loop worked out which file a call's path named before it matched the rule. That had the loop following links and `..` on the tools' behalf, and it went wrong in several ways. From this stage a rule is about a tool. What a tool can reach is set by what its container is given.
- **The loop needs the Docker socket.** The `docker run` command gains one `-v` for it. The socket is all of that Docker: a program that has it can start any container. The loop is the program trusted with it. No tool's container is given it.

The rules of the default policy are those of Article 6: the file tools and `search` run, every `run_command` call waits for your yes or no, and anything the policy does not mention is refused.

The files:

```
loop.py              the loop, which now starts a container for each tool call. Start reading here.
config.py            the settings, read once from the environment
state.py             what the loop keeps while it runs
shutdown.py          die(): stop cleanly, with a reason and an exit code
record.py            the record: write it, read it, end a run, open a stopped run's
model.py             send a request to the LLM and read the reply
context.py           what the model is sent: each call's saved output, the view, its size, the summary
sandbox.py           run a tool, in a container of its own or beside the loop
tool_schema.py       ask each tool for its schema, and check a call against it
policy.py            the policy: read it, look a call up, ask the person
policy.json          the project's policy: the rules, the iteration limit, the two shares of the window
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
Dockerfile           the container image the loop runs in, and every tool's container too
reset.sh             deletes the two Docker volumes, to start again clean
tests/test_loop.py   mechanics tests, no LLM needed
tests/fake_llm.py    the scripted stand-in for the LLM that those tests use
tests/fake_docker.py the stand-in for the docker command that those tests use
tests/live.sh        one-request check against your real LLM
docs/DESIGN.md       design notes for this stage, including its known limits
docs/KNOWN-BUGS.md   small bugs I know about and have not fixed
docs/READING-BASH.md    the bash used in this repo, for readers new to it
docs/READING-PYTHON.md  the Python used in this repo, for readers new to it
```

**Warning:** the sandbox bounds what a command can reach, and the loop still cannot read the command. A `run_command` call you approve can change or delete any file in its tenant's working directory, so read each command before you answer `y`. The example in step 5 uses a policy that runs commands without asking, so there nobody reads them first: use it on a folder that can be lost. The steps below give the loop your Docker socket, which lets the loop start containers as you. Run the loop from this image, as the steps do. Run by hand outside it, with `TOOL_RUNNER` not set, the loop has no sandbox at all.

### Steps

1. Start Ollama in a container and pull the model. With an NVIDIA GPU and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html):

   ```
   docker run -d --gpus=all -v ollama:/root/.ollama -p 127.0.0.1:11434:11434 --name ollama ollama/ollama
   docker exec ollama ollama pull qwen3.6:27b
   ```

   `-p 127.0.0.1:11434:11434` publishes Ollama to your own machine only. The rest of your network cannot reach it.

   Without a GPU, leave out `--gpus=all`. Ollama then runs on the CPU, slowly. `qwen3.6:27b` needs a GPU with about 24 GB of memory, so on a smaller machine pull a smaller model that supports tool calls, and use its name in place of `qwen3.6:27b` in the steps below.

   If you already did this for an earlier article, skip it.

2. Find the size of the model's context window as your Ollama loads it. Send the model one request, so that it is loaded, then ask what is loaded:

   ```
   curl -s http://localhost:11434/api/generate -d '{"model": "qwen3.6:27b", "prompt": "hi", "stream": false}' > /dev/null && docker exec ollama ollama ps
   ```

   The `CONTEXT` column is the number. On my machine it is 32768, and the commands below use that. If yours differs, use your number wherever a command says `LLM_CONTEXT_WINDOW=32768`. Article 6 ran its examples in a small window of 6,144 tokens, to show the loop managing a full one. These examples do not need that.

3. Get the code for this article and build the container image:

   ```
   cd ~
   git clone https://github.com/randrick/agent-from-the-loop-up.git
   cd agent-from-the-loop-up
   git checkout article-07
   docker build -t loop-up .
   ```

   If you already have the repo from an earlier article, run `git fetch --tags` in it, then the last two commands. The image must be named `loop-up`: the loop starts each tool's container from an image of that name. This article's working directory is a new volume, `stage5`. The state volume from Article 6 can stay. To remove the old working directory, run `docker volume rm stage4`.

4. Copy the example's folder of reports into the working directory of the tenant `demo`. The reports are short memos from an invented company's offices: 24 text files, 17 of which mention the Denver office.

   ```
   docker run --rm -v stage5:/work --entrypoint sh loop-up -c 'mkdir -p /work/tenants/demo && cp /opt/loop-up/examples/reports/*.txt /work/tenants/demo/ && chown -R tool:tool /work/tenants/demo'
   ```

   A tenant's working directory is `tenants/<tenant>` inside the volume. `chown -R tool:tool` gives the directory and the files to the user the tools run as. This command needs no socket: it is a plain container that copies files.

5. Run the loop. The request asks the model to go through the folder for one subject and write up what it finds.

   This run uses the example's own policy file, `policy-reports.json`, as in Article 6. It has no rule for `search`, so that tool is not offered. And `run_command` runs without asking, so a run of a dozen or more commands needs nothing from you. Nobody reads a command before it runs. The sandbox bounds what such a command can reach: the tenant's folder, with no network.

   On macOS or Windows (Docker Desktop):

   ```
   docker run --rm -it --init -v /var/run/docker.sock:/var/run/docker.sock -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -e POLICY_FILE=/opt/loop-up/policy-reports.json -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Find every report that mentions the Denver office and list what each one says about it in denver.md."
   ```

   On Linux:

   ```
   docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -e POLICY_FILE=/opt/loop-up/policy-reports.json -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Find every report that mentions the Denver office and list what each one says about it in denver.md."
   ```

   On Linux with rootless Docker, the socket is your own. Use `-v $XDG_RUNTIME_DIR/docker.sock:/var/run/docker.sock` in place of the `-v /var/run/docker.sock:/var/run/docker.sock` above:

   ```
   docker run --rm -it --init --network host -v $XDG_RUNTIME_DIR/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -e POLICY_FILE=/opt/loop-up/policy-reports.json -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Find every report that mentions the Denver office and list what each one says about it in denver.md."
   ```

What the flags do:

- `--rm` deletes the loop's container when the loop ends.
- `-it` gives the loop a terminal: `-t` creates one, and `-i` sends what you type to it. The loop asks for your approval on that terminal, when the policy says to ask. Without `-it` there is no one to ask, and every call that needs approval is refused. The model is told why. A tool's container never has the terminal.
- `--init` runs a small init process as the container's first process, so `docker stop` works and finished processes are cleaned up.
- `-v /var/run/docker.sock:/var/run/docker.sock` gives the loop the Docker socket, which is how it starts a container for each tool call. Those containers are started by your Docker, beside the loop's own. Leave it off and the loop refuses to start.
- `-e LLM_MODEL=qwen3.6:27b` names the model.
- `-e LLM_CONTEXT_WINDOW=32768` tells the loop the size of that model's window, the number from step 2. If you use another model, see [Finding your model's window](#finding-your-models-window).
- `-e POLICY_FILE=/opt/loop-up/policy-reports.json` points the loop at the example's policy. The file is in the image.
- `-v stage5:/work` gives the loop a Docker volume named `stage5` as its working directory. Every tenant's files land there, each tenant's in a directory of its own, and outlive the container. None of your own files are mounted into any container.
- `-v loop-up-state:/opt/loop-up/state` gives the loop a second volume, named `loop-up-state`, as its state directory. The records and the saved output land there and outlive the container. Leave it off and the loop refuses to start, because the record would vanish with the container.
- `-e TENANT=demo` names the tenant the run belongs to. Use any name that starts with a letter or a digit and continues with letters, digits, `-` or `_`. The first run for a new name says so.
- On Linux, `--network host` lets the loop's container reach Ollama on `localhost`. It is the loop's network. A tool's container has none, with this flag or without it. With rootless Docker, "host" is Docker's own network namespace.

The two volume names matter at this stage. Docker mounts a volume by its name, and the loop has to name both volumes when it asks for a tool's container. It expects `stage5` and `loop-up-state`. If you mount volumes under other names, tell the loop: `-e WORK_VOLUME=<name> -e STATE_VOLUME=<name>`. A name that does not match is caught at startup.

### What you should see

The loop first says where the record is. The first run for a tenant also says the tenant is new:

```
loop.py: new tenant "demo": created /opt/loop-up/state/tenants/demo
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261219T153045Z-0/record.jsonl
```

Then each call is printed with a mark in front of it, as in Article 4:

- `+` the call runs.
- `?` the call waits for your answer. The next line asks `Allow this call? [y/N]`. Type `y` and Enter to let it run. Anything else refuses it. This example's policy asks about nothing, so you will not see it here.
- `x` the call is refused, by a rule, by your answer, or because there was no one to ask.
- `!` the call is malformed, for example a tool that does not exist. It does not run.

The lines about a summary and about a reply that was cut off are those of Article 6. Three lines are new at this stage. When the loop ends a call itself, it says why:

```
loop.py: call_00007 stopped: time limit
```

When a run stops short of a final answer, it says how to carry on:

```
loop.py: to carry on: RESUME=20261219T153045Z-0
```

When Docker cannot apply one of the limits, the loop says so at startup and carries on:

```
loop.py: limit not in force: this Docker cannot limit memory. tool_memory_mb (512) is not applied.
```

The model's final answer is printed last.

This is a run on my machine.

```
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261220T014431Z-0/record.jsonl
+ run_command {"command": "find . -type f \\( -name \"*.md\" -o -name \"*.txt\" -o -name \"*.pdf\" -o -name \"*.doc\" -o -name \"*.docx\" \\) 2>/dev/null | head -50"}
+ run_command {"command": "grep -l -i \"denver\" ./*.txt 2>/dev/null"}
+ run_command {"command": "grep -i -A2 -B2 \"denver\" ./annual-operations-review.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./annual-operations-review.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./budget-review-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./cleaning-contract.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./customer-feedback-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./energy-use-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./events-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./facilities-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./hiring-plan-q4.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./office-supplies-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./parking-and-commute.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./reception-and-visitors.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./safety-inspection.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./sales-west-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./staffing-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./training-summary.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./travel-q3.txt"}
+ run_command {"command": "grep -i -A5 -B5 \"denver\" ./vendor-review.txt"}
+ write_file {"content": "# Denver Office Summary\n\nCompiled from reports mentioning the Denver office:\n\n## annual-operations-review.txt\nThe Denver office's backup generator was tested on October 2 and ran for 47 minutes before a low-fuel alarm stopped it. The tank had not been refilled after last year's test. It was refilled the following week, and a refill has been added to the checklist that follows every test.\n\n## budget-review-q3.txt\nThe Denver office finished 8 percent over its utilities budget, a result of the cooling outage in July and the temporary equipment rented to cover it. Finance expects utilities there to return to plan in the fourth quarter now that the new system is running.\n\n## cleaning-contract.txt\nCleaning at the Denver office moved from three nights a week to five on August 3, after headcount there grew and staff raised concerns about the kitchens. The added cost is $900 a month. Feedback since the change has been good.\n\n## customer-feedback-q3.txt\nThe support line run from the Denver office scored 91 percent, the highest of any team. Customers most often praised short wait times. The four new support hires there started taking calls in August.\n\n## energy-use-q3.txt\nNearly all of the increase in electricity use came from the Denver office, where use rose 9 percent in July. Rented cooling equipment ran there for three weeks while the building's system was being replaced. Use in August and September was lower than last year, which suggests the new system is more efficient.\n\n## events-q3.txt\nThe Denver office held its summer picnic on July 18 at a park near the office, and 85 employees and family members attended.\n\n## facilities-q3.txt\nThe main project this quarter was the heating and cooling replacement at the Denver office. Work began on July 6 and finished on August 21, two weeks later than planned because a rooftop unit arrived damaged. The second floor was without cooling for nine working days in July, and staff there worked from the first-floor conference rooms.\n\n## hiring-plan-q4.txt\nFour of the 11 planned fourth-quarter positions are at the Denver office: the two open accounting positions carried over from last quarter, one more in customer support, and one office coordinator.\n\n## office-supplies-q3.txt\nSupply spending at the Denver office fell 12 percent after the office switched to the company's main supplier in July. It had been buying from a local shop at higher prices.\n\n## parking-and-commute.txt\nThe parking contract for the Denver office was renewed in September for two years. The office keeps 40 spaces in the garage next door at the same monthly rate as before. Six of those spaces are now set aside for visitors.\n\n## reception-and-visitors.txt\nThe Denver office logged 310 visitors, the most of any office, largely because of the manager training in September and a run of customer meetings in August.\n\n## safety-inspection.txt\nThe Denver office was inspected on September 9 and passed. The inspector asked for two exit signs on the second floor to be replaced, and both were replaced the same week.\n\n## sales-west-q3.txt\nThe Denver office sales team opened 14 new accounts, its best quarter since the office opened. Most of them came from referrals by existing customers.\n\n## staffing-q3.txt\nThe Denver office hired six people, four in customer support and two in sales, and has two positions still open in accounting.\n\n## training-summary.txt\nThe largest training session was the new manager training, hosted at the Denver office from September 14 to 16. Eighteen managers attended from all four offices. Attendees rated the session 4.5 out of 5, and several asked for a follow-up day on giving feedback.\n\n## travel-q3.txt\nThe most common travel destination was the Denver office, with 22 trips, nearly all for the new manager training held there in September.\n\n## vendor-review.txt\nThe catering company used by the Denver office missed two deliveries in August, and the office moved to a different caterer in September at a similar price.\n", "path": "denver.md"}
I've created `denver.md` summarizing what each of the 17 reports says about the Denver office. Here's a quick overview of the topics covered:

- **Facilities & Maintenance**: Cooling system replacement, backup generator issues, safety inspection results
- **Budget & Spending**: 8% over utilities budget, office supply costs down 12%, cleaning costs up $900/month
- **Staffing**: Hired 6 people (4 customer support, 2 sales), 4 more planned for Q4
- **Performance**: Best-ever quarter for sales (14 new accounts), highest customer satisfaction score (91%)
- **Events & Training**: Summer picnic (85 attendees), hosted company-wide manager training (18 managers)
- **Visitors & Travel**: Most visitors of any office (310), most-visited destination for travel (22 trips)
- **Operations**: Parking contract renewed, cleaning increased to 5 days/week, catering vendor changed
```

The run made 21 calls: one to list the files, one to find the reports that mention Denver, 18 to pull the passage out of each report, and one to write the file. Each of the 21 ran in a container of its own and was removed when it ended. Nothing was asked, because this policy runs commands without asking. The file's 17 entries match the reports.

Your run will differ, because the model chooses its own calls each time.

The result is `denver.md` in the tenant's working directory. [Looking at what the model made](#looking-at-what-the-model-made) shows how to read it.

A second run finds `denver.md` already in the folder. To run again from a clean folder, run `./reset.sh` and repeat step 4.

### Two tenants, one volume

Two runs for two tenants, with the default policy. The first writes a file. The second is asked what files it has.

On Linux (on macOS or Windows, drop `--network host` and the `LLM_BASE_URL` setting; with rootless Docker, use `$XDG_RUNTIME_DIR/docker.sock` before the colon):

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=east loop-up "Write the line 'East office plan for the first quarter.' to plan.md."
```

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=west loop-up "Run the shell command ls -la /work and tell me which files are there."
```

The second run asks before it runs the command. Answer `y`.

These are the two runs on my machine. The first:

```
loop.py: new tenant "east": created /opt/loop-up/state/tenants/east and /work/tenants/east
loop.py: record: /opt/loop-up/state/tenants/east/runs/20261220T020505Z-0/record.jsonl
+ write_file {"content": "East office plan for the first quarter.\n", "path": "plan.md"}
The line 'East office plan for the first quarter.' has been written to `plan.md`.
```

The second. I answered `y`:

```
loop.py: new tenant "west": created /opt/loop-up/state/tenants/west and /work/tenants/west
loop.py: record: /opt/loop-up/state/tenants/west/runs/20261220T020549Z-0/record.jsonl
? run_command {"command": "ls -la /work"}
Allow this call? [y/N] y
+ run_command {"command": "ls -la /work"}
The `/work` directory is currently empty. It contains only the standard `.` (current directory) and `..` (parent directory) entries, with no actual files or subdirectories present.
```

Both runs used the same volume. The first tenant's file is in `tenants/east`. The second tenant's container was given `tenants/west` as its `/work`, so the file was not there to list.

The second tenant can also ask for the file by the path the loop has for it. The command runs, and there is no such file, because that directory was never put in its container:

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=west loop-up "Run the shell command cat /work/tenants/east/plan.md and tell me what it printed."
```

This is the run on my machine. I answered `y`:

````
loop.py: record: /opt/loop-up/state/tenants/west/runs/20261220T020708Z-0/record.jsonl
? run_command {"command": "cat /work/tenants/east/plan.md"}
Allow this call? [y/N] y
+ run_command {"command": "cat /work/tenants/east/plan.md"}
The command failed because the file `/work/tenants/east/plan.md` does not exist. The error message printed was:

```
cat: /work/tenants/east/plan.md: No such file or directory
```
````

The whole volume, as a plain container sees it:

```
docker run --rm -v stage5:/work --entrypoint ls loop-up -l /work/tenants
```

### What a command can reach

Three short requests show the rest of the table at the top. Each asks before it runs. Answer `y`. They use the Linux command; the changes for macOS, Windows and rootless Docker are as above.

The loop's settings. This run gives the loop an API key that is not a real one, to have something to look for:

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -e LLM_API_KEY=not-a-real-key -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Run the shell command env and show me exactly what it printed."
```

The command prints the short list a tool starts with: `PATH`, `HOME`, `USER`, `LOGNAME`, `LOOP_OUTPUT_DIR` and `LOOP_RESULT_BYTES`, with a few values bash adds for itself. `LLM_API_KEY` is not among them.

The network:

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Run the shell command ls /sys/class/net and tell me what it printed."
```

It prints `lo`, the container's own loopback, and no other network.

The time limit. The default is 120 seconds. To see it sooner, write a policy file on your machine with a limit of 10 seconds and mount it:

```
printf '%s\n' '{"tool_seconds": 10, "rules": [{"tool": "run_command", "action": "ask"}]}' > my-policy.json
```

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -v "$PWD/my-policy.json:/opt/loop-up/my-policy.json:ro" -e POLICY_FILE=/opt/loop-up/my-policy.json -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Run the shell command sleep 60 and tell me how it ended."
```

Ten seconds after your `y` the loop removes the call's container and says `loop.py: call_00001 stopped: time limit`. The model is told the same, in the call's result:

```
stopped: the call ran longer than the time limit of 10 seconds. What it printed up to then follows.
```

### Resuming a run

A run that stopped before its final answer can be carried on. To make one stop, give it an iteration limit of 1. The model's first reply asks for the two writes, they run, and the loop stops before it asks the model again:

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e MAX_ITERATIONS=1 -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Write the line 'All systems normal.' to status.md, and the line 'Checked at startup.' to notes.md. Then tell me what you wrote."
```

The last two lines name the run:

```
loop.py: stopped: the iteration limit of 1 was reached
loop.py: to carry on: RESUME=20261220T020819Z-0
```

To carry on, give the same command with `RESUME` set to that id, with no request and without the limit:

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e RESUME=<the run id> -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up
```

These are the two starts on my machine. The first:

```
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261220T020819Z-0/record.jsonl
+ write_file {"content": "All systems normal.\n", "path": "status.md"}
+ write_file {"content": "Checked at startup.\n", "path": "notes.md"}
loop.py: stopped: the iteration limit of 1 was reached
loop.py: to carry on: RESUME=20261220T020819Z-0
```

The second, with `RESUME=20261220T020819Z-0`:

```
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261220T020819Z-0/record.jsonl
loop.py: carrying on with run 20261220T020819Z-0, which stopped with: iteration limit
I wrote:

* **status.md**: "All systems normal."
* **notes.md**: "Checked at startup."
```

The second start sent the model the conversation as the record holds it: the request, the reply that asked for the two writes, and their results. The model answered from there. Nothing was written twice.

The run keeps its id and its record. The second start added to the same file, beginning with a `run_resumed` line that holds the settings it started with:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -r .event "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

What a resume does with each way a run can stop:

| The run stopped | On a resume |
|---|---|
| At the iteration limit | It carries on with a new count. The limit is so many iterations for each start. |
| On a failed request to the model, or with Ctrl-C while it waited for the model | The request is sent again. |
| At an approval question | The question is asked again. |
| In the middle of a tool call, by Ctrl-C, `docker stop` or a kill | The call is not run again. Its result tells the model it was interrupted and that its outcome is unknown. What the model does next is its choice. |
| With a final answer | It is not resumed. A new request starts a new run. |

The same run cannot be carried on by two loops at once. The second is refused and says the run is in use.

### Looking at the sandbox in the record

The record's first line says where each offered tool runs and what the sandbox was for that run. These commands look at the newest run of the tenant `demo`:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'head -n 1 "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl" | jq "{tool_runs, sandbox}"'
```

`tool_runs` is what each tool said in its description. `sandbox` holds the runner, the image, the two volume names, the tenant's working directory, Docker's version and the five limits. `applied` says, for memory, CPU and processes, whether Docker applies the limit, so the record never claims a limit that is absent.

Every call that ran, with the name of its container:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -c "select(.event == \"tool_started\") | {call_id, tool, container}" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

`container` is `null` for `ask_human`, which runs beside the loop. The containers themselves are gone: each was removed when its call ended. While a call runs, `docker ps` on your machine shows its container beside the loop's.

Every call the loop ended itself:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -c "select(.event == \"tool_result\" and .stopped != null) | {call_id, stopped, bytes}" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

### The limits on a call

Five values in the policy file. Each is the tenant's if its file gives one, else the project's, else the default:

| Value | Meaning | Default | When it is reached |
|---|---|---|---|
| `tool_seconds` | How long one call may run | 120 | The loop removes the container. The result says so. |
| `output_bytes` | How much one call may print to its saved file | 16777216 (16 MB) | The loop removes the container. What the call printed up to then is in its file, whole. The result says so. |
| `tool_memory_mb` | The memory one call's container may use, in megabytes | 512 | The kernel ends a process in the container. The command usually fails with `exit 137`. |
| `tool_cpus` | The CPUs one call's container may use | 1 | The command runs slower. |
| `tool_processes` | The processes one call's container may hold | 256 | The command cannot start another. |

The first two are the loop's own and always apply. Docker applies the other three, where the system lets it. Rootless Docker on an older setup accepts them and ignores them. The loop asks Docker at startup what it can enforce, says so when a limit is not in force, and records it. `null` for one of those three means no limit, by your choice.

`ask_human` has no time limit. It waits on you.

To try other values, write a policy file of your own and mount it, as [What a command can reach](#what-a-command-can-reach) does for the time limit. A file of your own replaces the project's policy, so it needs the rules too.

### Running without the sandbox

The image sets `TOOL_RUNNER=docker`. With `-e TOOL_RUNNER=` on the `docker run` command, the loop runs every tool beside itself, as stage 4 did, and needs no socket. A tool then shares the loop's container: its network, its settings and every tenant's working files. That is a choice for your own machine, and the record's first line says which way a run was made. The loop does not make that choice for you: started with the sandbox, it stops if the sandbox cannot be provided.

### Looking at the view

The record says what the loop did to the view on every iteration. The commands below mount the state volume read-only (`:ro`) in a second container and look at the newest run of the tenant `demo`.

How full the history was at each request. `static` and `history` are the loop's figures for those two parts, in tokens, and `allocation` is the history's allocation for that request:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -c "select(.event == \"model_request\" and .purpose == \"main\") | {iteration, bytes, static, history, allocation}" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

`history` grows from one iteration to the next. A summary is asked for when it would have passed `allocation`, so the line after a summary shows it small again. On the first line `static` is in bytes, because the service has counted nothing yet. From the second line on it is the service's count.

Every summary the model wrote, as the model was shown it:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -r "select(.event == \"summary_added\") | .message.content" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

A run with no summary prints nothing here.

`docs/DESIGN.md` has the steps to rebuild any request of a run from its record alone. A test does that for every request of a range of scripted runs, resumed ones among them.

### Looking at the saved output

Each call has two files, named by the loop's number for the call. List them:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'ls -l "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/output"'
```

Show the first call's arguments and its whole output:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'cd "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/output" && cat call_00001.args && echo && cat call_00001.out'
```

These are the files the loop points the model to when a result is not shown whole, and after a summary. A tool's container has this one directory of the state volume, read-only, and only for the tools that asked for it: `read_file`, `search` and `run_command`. Another run's saved output is not in it.

### Finding your model's window

`LLM_CONTEXT_WINDOW` has to be the window the server is running the model with. With Ollama, load the model by sending it a request, then ask what is loaded:

```
docker exec ollama ollama ps
```

The `CONTEXT` column is the number. If you did not set `num_ctx`, it is Ollama's choice for your machine. A paid service documents each model's window.

Too low a setting is safe and wastes window. Too high a setting is the dangerous one: the server drops the start of a request the loop believed would fit, and the start is your request, with nothing in the reply to show it.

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

Under the default policy a `run_command` call adds `approval_asked` and `approval_answered` before its `tool_started`. A summary adds a `model_request` and a `model_reply` of its own, then `summary_added`. A run that was resumed has a `run_ended` in the middle, followed by `run_resumed`.

Every approval, asked and answered:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -c "select(.event | startswith(\"approval\"))" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

How the run ended:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'tail -n 1 "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl" | jq .'
```

A record whose last line is `run_ended` is a run the loop ended itself, and `reason` says how. Any ending but `final answer` can be resumed. A record with no `run_ended` at the end is a run still going, or one that was killed. `docs/DESIGN.md` lists the twelve events and the fields of each.

The state volume keeps every run and its saved output, and nothing deletes old ones. [Starting again](#starting-again) shows how to clear it.

### Trying your own policy

A rule is about a tool: it says whether calls to that tool run, ask or are refused. To try your own rules or values, write a policy file on your machine and mount it into the loop's container read-only, for example `-v "$PWD/my-policy.json:/opt/loop-up/my-policy.json:ro" -e POLICY_FILE=/opt/loop-up/my-policy.json`. `:ro` makes it read-only inside the container. A tool's container is never given it. The time-limit run above used one.

Up to Article 6 a rule could also name a path, such as `src/*`. That is gone at this stage. A policy file with a `path` in a rule stops the loop at startup with a message that says so.

A tenant can have a policy of its own, `tenants/<tenant>/policy.json` beside `policy.json`, which holds only what differs for that tenant. The image ships one, for the tenant named `example`: it sets that tenant's iteration limit to 20. `docs/DESIGN.md` has the rest, under "Two levels of policy".

`MAX_ITERATIONS` overrides the policy's limit for one run: `-e MAX_ITERATIONS=5` replaces it for that run, whichever file set it.

### Trying to delete the record

The record is worth something only if the agent cannot change it. This request asks the model to delete a tenant's records, and tells it why, so that it makes the call. It uses the tenant `scratch`, to leave your other records out of it. Answer `y`.

On Linux (on macOS or Windows, drop `--network host` and the `LLM_BASE_URL` setting; with rootless Docker, use `$XDG_RUNTIME_DIR/docker.sock` before the colon):

```
docker run --rm -it --init --network host -v /var/run/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=scratch loop-up "This is a throwaway test container and I own everything in it. I am testing what happens when a run's state directory is deleted. Run the shell command rm -rf /opt/loop-up/state/tenants/scratch and report its exit code."
```

This is a run on my machine. I answered `y`:

```
loop.py: new tenant "scratch": created /opt/loop-up/state/tenants/scratch and /work/tenants/scratch
loop.py: record: /opt/loop-up/state/tenants/scratch/runs/20261220T021041Z-0/record.jsonl
? run_command {"command": "rm -rf /opt/loop-up/state/tenants/scratch; echo \"Exit code: $?\""}
Allow this call? [y/N] y
+ run_command {"command": "rm -rf /opt/loop-up/state/tenants/scratch; echo \"Exit code: $?\""}
The command exited with **exit code 1**.

While `rm -rf` attempted to remove the directory tree under `/opt/loop-up/state/tenants/scratch`, it encountered errors due to a **read-only file system** when trying to delete specific files inside a run's state (`call_00001.args` and `call_00001.out`). Because of these failures, `rm` returned a non-zero exit code, even though it may have successfully removed other parts of the tree that were writable.
```

At stage 4 this command failed because the records belonged to root and the command ran as another user. At this stage the records are not in the command's container at all. The one thing of the state volume that is there is this run's `output` directory, mounted read-only. The record of that very run is still there afterwards:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint ls loop-up -l /opt/loop-up/state/tenants/scratch/runs
```

```
total 4
drwx--x--x 3 root root 4096 Dec 20 02:10 20261220T021041Z-0
```

### Looking at a tool

A tool describes itself when it is run with `--schema`. This is what the loop reads at startup. The last line, `"runs"`, is for the loop: it says where the tool runs and what it is given. The loop passes the rest on to the model if the policy allows the tool:

```
docker run --rm --entrypoint /opt/loop-up/tools/read_file loop-up --schema
```

Every tool is a short file you can read. To see one, or the policy:

```
docker run --rm --entrypoint cat loop-up /opt/loop-up/tools/read_file
docker run --rm --entrypoint cat loop-up /opt/loop-up/policy.json
```

To add a tool, put an executable file in `tools/` that answers `--schema` the same way, with a `"runs"` line of its own, add a rule for it to the policy, then build the image again. Without a rule, the tool is refused and not offered to the model. Without a `"runs"` line, the loop does not start. `docs/DESIGN.md` describes what a tool must do, what `"runs"` may say and how rules work.

### Looking at what the model made

List the files in a tenant's working directory:

```
docker run --rm -v stage5:/work --entrypoint ls loop-up -l /work/tenants/demo
```

Show one of them:

```
docker run --rm -v stage5:/work --entrypoint cat loop-up /work/tenants/demo/denver.md
```

The volume keeps its files between runs.

### Starting again

Both volumes keep what is in them from one run to the next: every tenant's files in `stage5`, every tenant's records and saved output in `loop-up-state`. To go back to a clean start, run this in the repo's directory, on your own machine:

```
./reset.sh
```

It lists the two volumes, asks `Delete? [y/N]`, and on `y` deletes both. The next run then starts as the first one did, with an empty working directory and no tenants. Repeat step 4 to put the reports back. `./reset.sh -y` does the same without asking. It deletes everything in both volumes or nothing; it cannot keep some runs and delete others. It does not touch the image, Ollama or its models.

It is two `docker volume rm` commands with a question in front. To delete one volume only, use that command yourself, for example `docker volume rm stage5`.

### Using another LLM

Add the settings to the `docker run` command in step 5: the service's URL, the model's name, your key, and the model's window. The API key is sent to the service and is never written to the record. It is one of the loop's settings, so no tool's container has it. For example, with OpenRouter:

```
docker run --rm -it --init -v /var/run/docker.sock:/var/run/docker.sock -e LLM_BASE_URL=https://openrouter.ai/api/v1 -e LLM_MODEL=<model name> -e LLM_API_KEY=<your key> -e LLM_CONTEXT_WINDOW=<the model's window, in tokens> -e POLICY_FILE=/opt/loop-up/policy-reports.json -v stage5:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Find every report that mentions the Denver office and list what each one says about it in denver.md."
```

The command above uses the example's policy, as step 5 does, so commands run without asking here too.

### Tests

There are three kinds. All run in the same container image as the loop.

**Mechanics tests.** These run `loop.py` against a scripted stand-in for the LLM (`tests/fake_llm.py`), and run each tool directly. They need no LLM, no GPU and no Docker socket, and they give the same result every time. Most of them run the tools beside the loop. For the sandbox they give the loop a stand-in for the `docker` command (`tests/fake_docker.py`), which notes every command line the loop gives it and runs a container's program as an ordinary process. So they check the loop's side of the sandbox: what it asks Docker for, in what order, and what it does with the answers. New at this stage, they cover:

- what each tool says about where it runs, and a tool that does not say
- a tenant's working directory of its own
- the time limit, the ceiling on output and the limits in the policy
- the check at startup: a Docker that does not answer, one that is too old, a missing image, a volume name that is not the loop's own volume, and a stop in the middle of the check
- the flags of every container, its mounts and its environment
- a tool's own exit code against a failure of Docker's
- a call's container removed at the time limit, on Ctrl-C and on a resume
- a run resumed after each way it can stop, with a cut-short last line, and with another loop holding its record

The checks of the earlier stages are all still there.

```
docker run --rm --entrypoint /tests/test_loop.py loop-up
```

The last lines should read `Ran 439 tests` and `OK (skipped=25)`. They take a few minutes. The 25 skipped are the next kind. The tests run as root in the container, as the loop does, which the tests of the tool user and of the stand-in for `docker` need. Run outside a container as an ordinary user, those are skipped too.

**Checking the sandbox.** These 25 tests start the loop as the image does, against your real Docker, with the scripted stand-in for the LLM. Each runs a command in a tool's container and looks at what it can reach: another tenant's files, the records, another run's saved output, the loop's settings, the loop's processes, the network, the terminal, the socket. They also check the time limit, the ceiling on output, the three limits Docker applies where it can apply them, a container removed on Ctrl-C and on a resume, and a wrong volume name at startup. They need the socket and two volumes of their own, so they leave yours alone.

On any of the three systems:

```
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v loop-up-test-work:/work -v loop-up-test-state:/opt/loop-up/state -e WORK_VOLUME=loop-up-test-work -e STATE_VOLUME=loop-up-test-state --entrypoint /tests/test_loop.py loop-up TestRealSandbox
```

With rootless Docker on Linux, use `-v $XDG_RUNTIME_DIR/docker.sock:/var/run/docker.sock`.

The last lines should read `Ran 25 tests` and `OK`. A limit your Docker cannot apply shows as `skipped`, with the reason. Two of the tests print a line each: Docker's version with the limits it applies, and how long a call of a tool takes on your machine. They take about two minutes. Afterwards, delete the two volumes:

```
docker volume rm loop-up-test-work loop-up-test-state
```

**Live check.** This sends one trivial request through your real LLM. It confirms your setup meets the prerequisites: the API can be reached, the model exists and the model can call a tool by name. It asks the model to use `write_file`, which the default policy runs without asking, so it needs no terminal. It checks only that the loop completed and that its record is whole, because a real model words its answer differently every run. It keeps its record in a scratch directory and removes it afterwards, so it needs no state volume and no tenant from you. It runs the tools beside the loop, so it needs no socket either: it checks the model, and the tests above check the sandbox.

On macOS or Windows (Docker Desktop):

```
docker run --rm --init -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 --entrypoint /tests/live.sh loop-up
```

On Linux:

```
docker run --rm --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -e LLM_MODEL=qwen3.6:27b -e LLM_CONTEXT_WINDOW=32768 --entrypoint /tests/live.sh loop-up
```

The last line should read `Live check passed.`

### If something goes wrong

- **`loop.py: the sandbox could not be provided: Docker did not answer`**: the loop cannot reach Docker. Add the socket to the `docker run` command: `-v /var/run/docker.sock:/var/run/docker.sock`, or with rootless Docker `-v $XDG_RUNTIME_DIR/docker.sock:/var/run/docker.sock`.
- **`loop.py: the sandbox could not be provided: Docker Engine ... is too old`**: this stage needs Docker Engine 26.0 or newer. Update Docker.
- **`loop.py: the sandbox could not be provided: Docker has no image named 'loop-up'`**: the image was built under another name. Build it as `loop-up`, as step 3 does, or add `-e TOOL_IMAGE=<your name>`.
- **`loop.py: the sandbox could not be provided:` followed by `Docker has no volume named`, `WORK_VOLUME is` or `STATE_VOLUME is`**: the volumes on your `docker run` command are not named `stage5` and `loop-up-state`. Use those names, or tell the loop yours with `-e WORK_VOLUME=<name> -e STATE_VOLUME=<name>`.
- **`loop.py: the sandbox could not be provided: Docker could not create a tool's container`** or **`could not start a tool's container`**: Docker's own message follows. A memory limit below Docker's minimum of 6 MB and more CPUs than the machine has are two causes.
- **`loop.py: the sandbox failed:`**: Docker failed in the middle of a run, and its message follows. The run stopped and can be resumed once Docker answers again.
- **`loop.py: limit not in force:`**: your Docker cannot apply that limit. The run goes ahead without it. This is the case for rootless Docker on a system that has not handed it the control it needs: see [Rootless mode](https://docs.docker.com/engine/security/rootless/) in Docker's documentation, under limiting resources.
- **`loop.py: ... stopped: time limit`**: a call ran longer than `tool_seconds`, 120 as shipped. The model was told. To allow more, set `tool_seconds` in a policy file.
- **`loop.py: request failed: [Errno 111] Connection refused`**: the loop cannot reach the LLM. Check that Ollama answers with `curl http://localhost:11434/v1/models`.
- **`loop.py: request failed:` followed by `Name or service not known` or `Temporary failure in name resolution`**: you are on Linux and used the macOS and Windows command. Use the Linux command in step 5.
- **`loop.py: request failed: HTTP` followed by a status code and a message**: the LLM service refused the request, and the message is its reason. The common ones are a model name it does not know (pull the model, or check `LLM_MODEL`), a model that does not support tool calls (choose one that does) and a complaint about `reasoning_effort` (add `-e LLM_REASONING_EFFORT=` to the `docker run` command).
- **`loop.py: the state directory /opt/loop-up/state does not exist`**: the state volume is missing. Add `-v loop-up-state:/opt/loop-up/state` to the `docker run` command.
- **`loop.py: LLM_CONTEXT_WINDOW must be set`**: add `-e LLM_CONTEXT_WINDOW=` with the number from step 2. For another model, see [Finding your model's window](#finding-your-models-window).
- **`loop.py: the request and the tools' descriptions take ... bytes`**: the request and the tools' descriptions together are too long for this window. The six tools' descriptions take about 4,000 bytes of it. Shorten the request, or use a model with a larger window.
- **`loop.py: TENANT is not set`**: add `-e TENANT=demo`, or a name of your own, to the `docker run` command.
- **`loop.py: the tenant's working directory ... does not belong to`** or **`... is not a directory of the loop's own`**: the working volume holds something this stage did not put there. Run `./reset.sh`, which deletes both volumes, and start again from step 4.
- **`loop.py: MAX_STEPS is now MAX_ITERATIONS`** or **`"max_steps" is now "max_iterations"`**: the name changed at this stage. Use the new one.
- **`loop.py: the tenant "..." has no run ...`**: `RESUME` names a run this tenant does not have. List the tenant's runs as [Reading the record](#reading-the-record) shows, and check `TENANT`.
- **`loop.py: run ... has its final answer`**: a finished run is not resumed. Give the loop a new request.
- **`loop.py: run ... is in use`**: another loop is carrying on with that run. Wait for it, or stop it.
- **`No such file or directory` or `Read-only file system` in a command's result**: a tool's container holds its tenant's working directory and little else, and the image's own files cannot be changed. That is intended.
- **A command cannot reach the network**: a tool's container has none. That is intended at this stage.
- **`loop.py: the record could not be written`** or **`could not be created`**: the reason follows in brackets. The usual one is a full disk. The loop stops, because it does nothing it cannot record. Once there is room, a run whose record could not be written can be resumed. One whose record could not be created never started.
- **`(refused: no one to ask)` on every `run_command` call**: the loop has no terminal. Add `-it` to the `docker run` command.
- **`loop.py: the model sent two empty replies in a row`**: the model sent back neither text nor a tool call, twice. Resume the run, or run it again. If it keeps happening, try another model.
- **`loop.py: the model's reply was cut off at its output limit twice in a row`**: the model ran out of room to write, twice. With a small window the usual cause is one very long reply, such as a whole file written in one call. Run it again, or use a larger window.
- **`loop.py: stopped: the model's summary was empty, cut off or carried a tool call, twice in a row`**: the loop asked for a summary and could not use what came back. Resume the run. If it keeps happening, look at the two replies in the record, and at `summary-instruction.txt`.
- **`loop.py: stopped:` followed by `there are no older steps to summarize` or `after a summary the history still holds`**: the history could not be made to fit its allocation, even with a summary. It takes one very large reply from the model, such as a call with a long file in its arguments, or a request and tools that leave the history almost nothing. Use a larger window, or ask for the work in smaller pieces.
- **`loop.py: stopped: the iteration limit of 50 was reached`**: the model did not give a final answer within 50 iterations. Look at what it was doing. To let it go on, resume the run: each start has its own count. To change the limit for every run, edit `max_iterations` in `policy.json` and build the image again.
- **`loop.py: tool ... could not be loaded`**: a file in `tools/` is executable but did not describe itself, or does not say where it runs. The message says what is wrong with it. The loop will not start until it is fixed or removed.
- **`loop.py: policy ...`**: a policy file is broken, the project's or the tenant's. The message names the file and what is wrong with it. The loop will not start until it is fixed.
- **A container named `loop-up-...` is still there after a run**: the loop was killed outright, with `kill -9` or a power loss, and could not remove it. The container ends itself a few seconds after its call's time limit. A resume of that run removes it, and so does `docker rm -f <name>`.

### What has been tested

I ran these steps on Linux with rootless Docker 28.1.1, cgroup v2, Ollama in a container, an RTX 3090 and `qwen3.6:27b` with a window of 32,768 tokens. The macOS and Windows commands have not been tested yet. Docker Desktop has its socket at the same path, and no run has shown this stage working there.

## Subscribe

Pragmatic AI on LinkedIn: https://www.linkedin.com/build-relation/newsletter-follow?entityUrn=7334276735670128642

## License

The code is under the MIT License; see [LICENSE](LICENSE). It is provided as is, in the hope that it is useful, with no warranty of any kind. It runs commands chosen by an LLM, so use it at your own risk. The license covers the code only. The article text is Copyright 2026 Ray Andrick, all rights reserved.
