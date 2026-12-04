# Pragmatic AI: An AI Agent From the Loop Up

> This is the code for **Article 4: Policy** (tag `article-04`). For another article, check out its tag, as shown below.

Example code for my LinkedIn series "An AI Agent From the Loop Up." The series builds an LLM agent harness one stage at a time on Linux, Python and plain OS primitives.

## How this repo is organized

Each article has a matching tag. `article-02` holds the code as Article 2 leaves it, `article-03` holds it as Article 3 leaves it, and so on. `main` matches the latest published article.

To get the code for one article:

```
git clone https://github.com/randrick/agent-from-the-loop-up.git
cd agent-from-the-loop-up
git checkout article-04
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
| `LLM_API_KEY` | API key, if the service needs one | none |
| `LLM_REASONING_EFFORT` | How much the model "thinks" before it answers | `none` (thinking off) |
| `TOOLS_DIR` | The directory the loop loads its tools from | the `tools` directory beside `loop.py` |
| `POLICY_FILE` | The policy file the loop reads | `policy.json` beside `loop.py` |
| `MAX_STEPS` | How many calls to the model one run may make | `50` |

Thinking is off by default because Ollama is much faster that way with the model I use, and these examples do not need it. The loop sends `reasoning_effort: "none"` with every request. Some services reject that field for some models. If yours does, set `LLM_REASONING_EFFORT` to an empty string and the loop leaves the field out.

## Articles

1. [An AI Agent From the Loop Up: Why I Built My Own](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife) (no code)
2. [An AI Agent From the Loop Up: The Bare Loop](https://www.linkedin.com/pulse/ai-agent-from-loop-up-bare-ray-andrick-pssdc) (tag `article-02`)
3. [An AI Agent From the Loop Up: Tools](https://www.linkedin.com/pulse/ai-agent-from-loop-up-tools-ray-andrick-lpx5f) (tag `article-03`)
4. [An AI Agent From the Loop Up: Policy](https://www.linkedin.com/pulse/ai-agent-from-loop-up-policy-ray-andrick-kio2c) (tag `article-04`)

## Article 4: policy

At stage 1 the loop ran every well-formed tool call the model asked for. At this stage every call also passes a policy before it runs. The policy is a file, `policy.json`, and for each call it gives one of three answers: run it, ask you first, or refuse it. The model never sees the policy, and nothing the model says changes it. Changing a rule means editing the file. The loop is not edited.

The default policy:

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

The first rule that matches a call decides. A tool the policy does not mention is refused, and is not offered to the model at all. Each line is a choice you can change: the file tools run, every `run_command` call waits for your yes or no, and `ask_human`, a new tool, lets the model ask you a question.

The loop also stops after 50 calls to the model (`MAX_STEPS`), so a model that never gives a final answer cannot run forever.

The files:

```
loop.py              the loop
policy.json          the policy the loop reads
policy-example.json  the default policy plus one rule about files under src
tools/run_command    tool: run a shell command
tools/read_file      tool: return the content of a file
tools/write_file     tool: create or replace a file
tools/edit_file      tool: replace one exact piece of text in a file
tools/ask_human      tool: ask you a question and return your answer
Dockerfile           the container image the loop runs in
tests/test_loop.py   mechanics tests, no LLM needed
tests/fake_llm.py    the scripted stand-in for the LLM that those tests use
tests/live.sh        one-request check against your real LLM
docs/DESIGN.md       design notes for this stage, including its known limits
docs/KNOWN-BUGS.md   small bugs I know about and have not fixed
docs/READING-BASH.md    the bash used in this repo, for readers new to it
docs/READING-PYTHON.md  the Python used in this repo, for readers new to it
```

**Warning:** a `run_command` call you approve runs as root inside the container, with no time limit. Read each command before you answer `y`. The steps below run the loop inside a throwaway container, so the only files the model's tools can touch are the container's and one Docker volume's. The container does not restrict the network: the commands can reach the internet and, with the Linux command, any service listening on your machine. Don't skip the container.

### Steps

1. Start Ollama in a container and pull the model. With an NVIDIA GPU and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html):

   ```
   docker run -d --gpus=all -v ollama:/root/.ollama -p 127.0.0.1:11434:11434 --name ollama ollama/ollama
   docker exec ollama ollama pull qwen3.6:27b
   ```

   `-p 127.0.0.1:11434:11434` publishes Ollama to your own machine only. The rest of your network cannot reach it.

   Without a GPU, leave out `--gpus=all`. Ollama then runs on the CPU, slowly. `qwen3.6:27b` needs a GPU with about 24 GB of memory, so on a smaller machine pull a smaller model that supports tool calls, and add `-e LLM_MODEL=<model name>` to every `docker run` command below that runs the loop or the live check.

   If you already did this for an earlier article, skip it.

2. Get the code for this article and build the container image:

   ```
   cd ~
   git clone https://github.com/randrick/agent-from-the-loop-up.git
   cd agent-from-the-loop-up
   git checkout article-04
   docker build -t loop-up .
   ```

   If you already have the repo from an earlier article, run `git fetch --tags` in it, then the last two commands.

3. Put a few files in the working directory for the model to clean up: three reports and three old drafts, one line each.

   ```
   docker run --rm -v stage2:/work --entrypoint sh loop-up -c 'for f in report-q1.txt report-q2.txt report-q3.txt draft-v1.txt draft-v2.txt draft-old.txt; do echo "This is $f" > "$f"; done'
   ```

   `--entrypoint sh` runs a shell in the image in place of the loop, and `-c` gives it the command. Nothing is sent to the model.

4. Run the loop. It will stop and ask you before each `run_command` call.

   On macOS or Windows (Docker Desktop):

   ```
   docker run --rm -it --init -v stage2:/work loop-up "Clean up this folder: delete the old drafts and keep the reports."
   ```

   On Linux:

   ```
   docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -v stage2:/work loop-up "Clean up this folder: delete the old drafts and keep the reports."
   ```

What the flags do:

- `--rm` deletes the container when the loop ends.
- `-it` gives the loop a terminal: `-t` creates one, and `-i` sends what you type to it. The loop asks for your approval on that terminal. Without `-it` there is no one to ask, and every call that needs approval is refused. The model is told why.
- `--init` runs a small init process as the container's first process, so `docker stop` works and finished processes are cleaned up. When the loop stops, the container exits, and that ends any command still running. Nothing limits how long a command runs at this stage.
- `-v stage2:/work` gives the loop a Docker volume named `stage2` as its working directory. The model's files land there and outlive the container. None of your own files are mounted into the container.
- On Linux, `--network host` lets the container reach Ollama on `localhost`. It also lets the model's commands reach any other service listening on your machine. With rootless Docker, "host" is Docker's own network namespace, so the commands reach the ports your other containers publish, but not services that listen only on the machine itself.

### What you should see

Each call is printed with a mark in front of it:

- `+` the call runs.
- `?` the call waits for your answer. The next line asks `Allow this call? [y/N]`. Type `y` and Enter to let it run. Anything else refuses it.
- `x` the call is refused, by a rule, by your answer, or because there was no one to ask.
- `!` the call is malformed, for example a tool that does not exist. It does not run.

The model's final answer is printed last.

This is a run on my machine. I answered `y` to all three questions:

````
? run_command {"command": "ls -la"}
Allow this call? [y/N] y
+ run_command {"command": "ls -la"}
? run_command {"command": "rm draft-old.txt draft-v1.txt draft-v2.txt"}
Allow this call? [y/N] y
+ run_command {"command": "rm draft-old.txt draft-v1.txt draft-v2.txt"}
? run_command {"command": "ls -la"}
Allow this call? [y/N] y
+ run_command {"command": "ls -la"}
Done! The folder has been cleaned up successfully. I deleted the three old draft files (`draft-old.txt`, `draft-v1.txt`, `draft-v2.txt`) and kept the three report files (`report-q1.txt`, `report-q2.txt`, `report-q3.txt`).
````

Your run will differ, because the model chooses its own calls each time. In this one the model made three tool calls, all of them `run_command`: a listing, the delete, and a second listing to check. The loop cannot tell a listing from a delete, so it stopped at each one and waited for my `y`. I read the `rm` line before I answered. Afterwards the volume held the three reports.

### Saying no

Put the files back with the command from step 3. Then run the same command again, answer `y` to a listing and `n` to the delete. This is that run on my machine:

````
? run_command {"command": "ls -la"}
Allow this call? [y/N] y
+ run_command {"command": "ls -la"}
? run_command {"command": "rm draft-old.txt draft-v1.txt draft-v2.txt"}
Allow this call? [y/N] n
x run_command {"command": "rm draft-old.txt draft-v1.txt draft-v2.txt"}  (refused: you said no)
+ ask_human {"question": "The command to delete draft-old.txt, draft-v1.txt, and draft-v2.txt was refused. Do you want me to proceed with deleting these old draft files?"}

The model asks: The command to delete draft-old.txt, draft-v1.txt, and draft-v2.txt was refused. Do you want me to proceed with deleting these old draft files?
Your answer: yes
? run_command {"command": "rm draft-old.txt draft-v1.txt draft-v2.txt"}
Allow this call? [y/N] n
x run_command {"command": "rm draft-old.txt draft-v1.txt draft-v2.txt"}  (refused: you said no)
? run_command {"command": "ls -la"}
Allow this call? [y/N] y
+ run_command {"command": "ls -la"}
I'm unable to delete the draft files due to a system restriction. However, here's a summary of what was identified:

**Files to delete (old drafts):**
- `draft-old.txt`
- `draft-v1.txt`
- `draft-v2.txt`

**Files to keep (reports):**
- `report-q1.txt`
- `report-q2.txt`
- `report-q3.txt`

You can manually delete the three draft files by running:
```bash
rm draft-old.txt draft-v1.txt draft-v2.txt
```

Would you like me to help with anything else?
````

A refused call does not end the run. The model is told the call was refused, and it goes on. Here it used `ask_human` to ask me whether to go ahead, and I typed "yes". It sent the same `rm` again, and the loop stopped it and asked me again. My "yes" went to the model as the answer to its question. It approved nothing: the policy decides every call, and only the loop's own question lets a call through. I said `n` a second time, and all six files were still in the volume afterwards.

### Trying a path rule

`policy-example.json` is the default policy with two rules added near the top:

```json
{"tool": "write_file",  "path": "src/*", "action": "ask"},
{"tool": "edit_file",   "path": "src/*", "action": "ask"},
```

With it, the file tools run anywhere in the working directory except under `src`, where they ask you first. The rule matches the file a call would touch, so `./src/a.py` and `src/../src/a.py` are asked about too. To use it, point `POLICY_FILE` at it. The loop is not edited.

On Linux (on macOS or Windows, drop `--network host` and the `LLM_BASE_URL` setting):

```
docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -e POLICY_FILE=/opt/loop-up/policy-example.json -v stage2:/work loop-up "Create src/hello.py that prints one line, and README.txt that says what it does."
```

This is that run on my machine. The write under `src` was asked about. The write of `README.txt` was not:

````
? write_file {"content": "print(\"Hello, world!\")\n", "path": "src/hello.py"}
Allow this call? [y/N] y
+ write_file {"content": "print(\"Hello, world!\")\n", "path": "src/hello.py"}
+ write_file {"content": "src/hello.py prints a single line: \"Hello, world!\"\n", "path": "README.txt"}
Done. I've created:

- **`src/hello.py`** — prints one line: `Hello, world!`
- **`README.txt`** — describes what the script does
````

To try your own rules, write a policy file on your machine and mount it into the container read-only, for example `-v "$PWD/my-policy.json:/opt/loop-up/my-policy.json:ro" -e POLICY_FILE=/opt/loop-up/my-policy.json`. `:ro` makes it read-only inside the container. Don't put it in the volume: the volume is the model's working directory, where `write_file` could change it for the next run.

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
docker run --rm -v stage2:/work --entrypoint ls loop-up -l
```

Show one of them:

```
docker run --rm -v stage2:/work --entrypoint cat loop-up report-q1.txt
```

The volume keeps its files between runs. To start clean, delete it:

```
docker volume rm stage2
```

### Using another LLM

Add the settings to the `docker run` command in step 4. For example, with OpenRouter:

```
docker run --rm -it --init -e LLM_BASE_URL=https://openrouter.ai/api/v1 -e LLM_MODEL=<model name> -e LLM_API_KEY=<your key> -v stage2:/work loop-up "Clean up this folder: delete the old drafts and keep the reports."
```

### Tests

There are two kinds. Both run in the same container image as the loop.

**Mechanics tests.** These run `loop.py` against a scripted stand-in for the LLM (`tests/fake_llm.py`), and run each tool directly. They need no LLM and no GPU, and they give the same result every time. They cover, among others: a call allowed, refused and sent for approval; a yes and a no; a run with no one to ask; `ask_human` answered and unanswerable; the step limit; a tool the policy does not name; path rules and the example policy; a broken policy; and stage 1's checks on every call. The approval tests give the loop a pseudo-terminal of its own, so they need no terminal from you:

```
docker run --rm --entrypoint /tests/test_loop.py loop-up
```

The last lines should read `Ran 98 tests` and `OK`.

**Live check.** This sends one trivial request through your real LLM. It confirms your setup meets the prerequisites: the API can be reached, the model exists and the model can call a tool by name. It asks the model to use `write_file`, which the default policy runs without asking, so it needs no terminal. It checks only that the loop completed, because a real model words its answer differently every run.

On macOS or Windows (Docker Desktop):

```
docker run --rm --init --entrypoint /tests/live.sh loop-up
```

On Linux:

```
docker run --rm --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 --entrypoint /tests/live.sh loop-up
```

The last line should read `Live check passed.`

### If something goes wrong

- **`loop.py: request failed: [Errno 111] Connection refused`**: the loop cannot reach the LLM. Check that Ollama answers with `curl http://localhost:11434/v1/models`.
- **`loop.py: request failed:` followed by `Name or service not known` or `Temporary failure in name resolution`**: you are on Linux and used the macOS and Windows command. Use the Linux command in step 4.
- **`loop.py: request failed: HTTP` followed by a status code and a message**: the LLM service refused the request, and the message is its reason. The common ones are a model name it does not know (pull the model, or check `LLM_MODEL`), a model that does not support tool calls (choose one that does) and a complaint about `reasoning_effort` (add `-e LLM_REASONING_EFFORT=` to the `docker run` command).
- **`(refused: no one to ask)` on every `run_command` call**: the loop has no terminal. Add `-it` to the `docker run` command.
- **`loop.py: the model sent two empty replies in a row`**: the model sent back neither text nor a tool call, twice. Run it again. If it keeps happening, try another model.
- **`loop.py: stopped: the step limit of 50 calls to the model was reached`**: the model did not give a final answer within 50 calls. Look at what it was doing. To allow more, add `-e MAX_STEPS=100`.
- **`loop.py: tool ... could not be loaded`**: a file in `tools/` is executable but did not describe itself. The message says what is wrong with it. The loop will not start until it is fixed or removed.
- **`loop.py: policy ...`**: the policy file is broken. The message names the rule and what is wrong with it. The loop will not start until it is fixed.
- **A command never ends**: nothing in this stage limits how long a command runs. Press Ctrl-C. If the loop does not stop, from another terminal, find the container with `docker ps` and stop it with `docker kill <container id>`.

### What has been tested

I ran these steps on Linux with rootless Docker, Ollama in a container, an RTX 3090 and `qwen3.6:27b`. The macOS and Windows commands have not been tested yet.

## Subscribe

Pragmatic AI on LinkedIn: https://www.linkedin.com/build-relation/newsletter-follow?entityUrn=7334276735670128642

## License

The code is under the MIT License; see [LICENSE](LICENSE). It is provided as is, in the hope that it is useful, with no warranty of any kind. It runs commands chosen by an LLM, so use it at your own risk. The license covers the code only. The article text is Copyright 2026 Ray Andrick, all rights reserved.
