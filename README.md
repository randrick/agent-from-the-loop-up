# Pragmatic AI: An AI Agent From the Loop Up

> This is the code for **Article 3: Tools** (tag `article-03`). For another article, check out its tag, as shown below.

Example code for my LinkedIn series "An AI Agent From the Loop Up." The series builds an LLM agent harness one stage at a time on Linux, Python and plain OS primitives.

## How this repo is organized

Each article has a matching tag. `article-02` holds the code as Article 2 leaves it, `article-03` holds it as Article 3 leaves it, and so on. `main` matches the latest published article.

To get the code for one article:

```
git clone https://github.com/randrick/agent-from-the-loop-up.git
cd agent-from-the-loop-up
git checkout article-03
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
| `RUN_COMMAND_TIMEOUT` | Seconds the `run_command` tool lets a command run | `60` |

Thinking is off by default because Ollama is much faster that way with the model I use, and these examples do not need it. The loop sends `reasoning_effort: "none"` with every request. Some services reject that field for some models. If yours does, set `LLM_REASONING_EFFORT` to an empty string and the loop leaves the field out.

## Articles

1. [An AI Agent From the Loop Up: Why I Built My Own](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife) (no code)
2. [An AI Agent From the Loop Up: The Bare Loop](https://www.linkedin.com/pulse/ai-agent-from-loop-up-bare-ray-andrick-pssdc) (tag `article-02`)
3. Tools (tag `article-03`)

## Article 3: tools

At stage 0 the model had one tool, a shell, built into the loop. Every action was a free-form shell command, so the loop could not tell one action from another.

At this stage a tool is a separate, named program in the `tools` directory. The loop asks each tool to describe itself, offers those descriptions to the model, checks every call the model makes against them, and only then runs the tool. Adding a tool means adding a file. The loop is not edited.

The loop is now Python, standard library only. The tools are small programs: three in bash, one in Python.

The files:

```
loop.py              the loop
tools/run_command    tool: run a shell command
tools/read_file      tool: return the content of a file
tools/write_file     tool: create or replace a file
tools/edit_file      tool: replace one exact piece of text in a file
Dockerfile           the container image the loop runs in
tests/test_loop.py   mechanics tests, no LLM needed
tests/fake_llm.py    the scripted stand-in for the LLM that those tests use
tests/live.sh        one-request check against your real LLM
docs/DESIGN.md       design notes for this stage, including its known limits
docs/KNOWN-BUGS.md   small bugs I know about and have not fixed
docs/READING-BASH.md    the bash used in this repo, for readers new to it
docs/READING-PYTHON.md  the Python used in this repo, for readers new to it
```

**Warning:** the loop runs every well-formed tool call the model asks for, and the `run_command` tool runs any command. Nothing in the loop asks you first or limits it. The steps below run it inside a throwaway container, so the only files the model's tools can touch are the container's and one Docker volume's. The container does not restrict the network: the commands can reach the internet and, with the Linux command, any service listening on your machine. The commands run as root inside the container, so the model can install any package or download and run any program. Don't skip the container.

### Steps

1. Start Ollama in a container and pull the model. With an NVIDIA GPU and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html):

   ```
   docker run -d --gpus=all -v ollama:/root/.ollama -p 127.0.0.1:11434:11434 --name ollama ollama/ollama
   docker exec ollama ollama pull qwen3.6:27b
   ```

   `-p 127.0.0.1:11434:11434` publishes Ollama to your own machine only. The rest of your network cannot reach it.

   Without a GPU, leave out `--gpus=all`. Ollama then runs on the CPU, slowly. `qwen3.6:27b` needs a GPU with about 24 GB of memory, so on a smaller machine pull a smaller model that supports tool calls, and add `-e LLM_MODEL=<model name>` to every `docker run` command below that runs the loop or the live check.

   If you already did this for Article 2, skip it.

2. Get the code for this article and build the container image:

   ```
   cd ~
   git clone https://github.com/randrick/agent-from-the-loop-up.git
   cd agent-from-the-loop-up
   git checkout article-03
   docker build -t loop-up .
   ```

   If you already have the repo from Article 2, run `git fetch --tags` in it, then the last two commands.

3. Run the loop.

   On macOS or Windows (Docker Desktop):

   ```
   docker run --rm --init -v stage1:/work loop-up "Create fib.py that prints the first 10 Fibonacci numbers, and run it. Then change it to print the first 15, run it again, and report both outputs."
   ```

   On Linux:

   ```
   docker run --rm --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -v stage1:/work loop-up "Create fib.py that prints the first 10 Fibonacci numbers, and run it. Then change it to print the first 15, run it again, and report both outputs."
   ```

What the flags do:

- `--rm` deletes the container when the loop ends.
- `--init` runs a small init process as the container's first process, so `docker stop` works and finished processes are cleaned up. Ctrl-C stops the loop with or without it. When the loop stops, the container exits, and that ends any command still running. (Run outside a container, the loop leaves a running command behind, until the `run_command` tool's time limit stops it.) The `run_command` tool stops a command after 60 seconds, or kills it 5 seconds later if it ignores the request. A process left running in the background is not stopped.
- `-v stage1:/work` gives the loop a Docker volume named `stage1` as its working directory. The model's files land there and outlive the container. None of your own files are mounted into the container.
- On Linux, `--network host` lets the container reach Ollama on `localhost`. It also lets the model's commands reach any other service listening on your machine. With rootless Docker, "host" is Docker's own network namespace, so the commands reach the ports your other containers publish, but not services that listen only on the machine itself.

### What you should see

Each tool call is printed before it runs, with a leading `+`, the tool's name and its arguments. A call the loop refuses, such as one to a tool that does not exist, is printed with a leading `!` and the word `refused`. The model's final answer is printed last. This is a run on my machine, which took about 8 seconds:

````
+ write_file {"path": "fib.py", "content": "def fibonacci(n):\n    \"\"\"Generate the first n Fibonacci numbers.\"\"\"\n    fib_numbers = []\n    a, b = 0, 1\n    for _ in range(n):\n        fib_numbers.append(a)\n        a, b = b, a + b\n    return fib_numbers\n\n# Print the first 10 Fibonacci numbers\nresult = fibonacci(10)\nprint(result)\n"}
+ run_command {"command": "python fib.py"}
+ run_command {"command": "python3 fib.py"}
+ edit_file {"path": "fib.py", "old_text": "# Print the first 10 Fibonacci numbers\nresult = fibonacci(10)", "new_text": "# Print the first 15 Fibonacci numbers\nresult = fibonacci(15)"}
+ run_command {"command": "python3 fib.py"}
Here are both outputs:

**First 10 Fibonacci numbers:**
```
[0, 1, 1, 2, 3, 5, 8, 13, 21, 34]
```

**First 15 Fibonacci numbers:**
```
[0, 1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377]
```

The script generates the Fibonacci sequence starting from 0, where each subsequent number is the sum of the two preceding ones.
````

Your run will differ, because the model chooses its own calls each time. In this one the model made five calls, each to a named tool:

1. It created the file with `write_file`.
2. It tried to run it with `python`, which the container does not have. The call failed, and the loop sent the failure back.
3. It ran it with `python3`.
4. It changed two lines with `edit_file`.
5. It ran it again.

### Looking at a tool

A tool describes itself when it is run with `--schema`. This is what the loop reads at startup, and what it passes on to the model:

```
docker run --rm --entrypoint /opt/loop-up/tools/read_file loop-up --schema
```

Every tool is a short file you can read. To see one:

```
docker run --rm --entrypoint cat loop-up /opt/loop-up/tools/read_file
```

To add a tool, put an executable file in `tools/` that answers `--schema` the same way, then build the image again. `tests/test_loop.py` adds one in its test `TestNewTool`, and `docs/DESIGN.md` describes what a tool must do.

### Looking at what the model made

List the files in the volume:

```
docker run --rm -v stage1:/work --entrypoint ls loop-up -l
```

Show one of them:

```
docker run --rm -v stage1:/work --entrypoint cat loop-up fib.py
```

The volume keeps its files between runs. To start clean, delete it:

```
docker volume rm stage1
```

### Using another LLM

Add the settings to the `docker run` command in step 3. For example, with OpenRouter:

```
docker run --rm --init -e LLM_BASE_URL=https://openrouter.ai/api/v1 -e LLM_MODEL=<model name> -e LLM_API_KEY=<your key> -v stage1:/work loop-up "Create fib.py that prints the first 10 Fibonacci numbers, and run it. Then change it to print the first 15, run it again, and report both outputs."
```

### Tests

There are two kinds. Both run in the same container image as the loop.

**Mechanics tests.** These run `loop.py` against a scripted stand-in for the LLM (`tests/fake_llm.py`), and run each tool directly. They need no LLM and no GPU, and they give the same result every time. They cover a call to a tool that does not exist, arguments that cannot be read, several calls in one reply, an empty reply and a tool added without touching the loop, among others:

```
docker run --rm --entrypoint /tests/test_loop.py loop-up
```

The last lines should read `Ran 60 tests` and `OK`.

**Live check.** This sends one trivial request through your real LLM. It confirms your setup meets the prerequisites: the API can be reached, the model exists and the model can call a tool by name. It checks only that the loop completed, because a real model words its answer differently every run.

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
- **`loop.py: request failed:` followed by `Name or service not known` or `Temporary failure in name resolution`**: you are on Linux and used the macOS and Windows command. Use the Linux command in step 3.
- **`loop.py: request failed: HTTP` followed by a status code and a message**: the LLM service refused the request, and the message is its reason. The common ones are a model name it does not know (pull the model, or check `LLM_MODEL`), a model that does not support tool calls (choose one that does) and a complaint about `reasoning_effort` (add `-e LLM_REASONING_EFFORT=` to the `docker run` command).
- **`loop.py: the model sent two empty replies in a row`**: the model sent back neither text nor a tool call, twice. Run it again. If it keeps happening, try another model.
- **`loop.py: tool ... could not be loaded`**: a file in `tools/` is executable but did not describe itself. The message says what is wrong with it. The loop will not start until it is fixed or removed.
- **The loop never ends**: nothing in this stage limits how many steps the model takes. Press Ctrl-C. If the loop does not stop, from another terminal, find the container with `docker ps` and stop it with `docker kill <container id>`.

### What has been tested

I ran these steps on Linux with rootless Docker, Ollama in a container, an RTX 3090 and `qwen3.6:27b`. The macOS and Windows commands have not been tested yet.

## Subscribe

Pragmatic AI on LinkedIn: https://www.linkedin.com/build-relation/newsletter-follow?entityUrn=7334276735670128642

## License

The code is under the MIT License; see [LICENSE](LICENSE). It is provided as is, in the hope that it is useful, with no warranty of any kind. It runs commands chosen by an LLM, so use it at your own risk. The license covers the code only. The article text is Copyright 2026 Ray Andrick, all rights reserved.
