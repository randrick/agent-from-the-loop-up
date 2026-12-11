# Pragmatic AI: An AI Agent From the Loop Up

> This is the code for **Article 5: The record** (tag `article-05`). For another article, check out its tag, as shown below.

Example code for my LinkedIn series "An AI Agent From the Loop Up." The series builds an LLM agent harness one stage at a time on Linux, Python and plain OS primitives.

## How this repo is organized

Each article has a matching tag. `article-02` holds the code as Article 2 leaves it, `article-03` holds it as Article 3 leaves it, and so on. `main` matches the latest published article.

To get the code for one article:

```
git clone https://github.com/randrick/agent-from-the-loop-up.git
cd agent-from-the-loop-up
git checkout article-05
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
| `POLICY_FILE` | The project's policy file | `policy.json` beside `loop.py` |
| `MAX_STEPS` | The step limit for this run, in place of the policy's: how many calls to the model the run may make | none. The policy decides, and the shipped policy says `50`. |
| `TENANT` | The tenant this run belongs to: a name for the user or team it is for | none. It must be set. |
| `TOOL_USER` | The user every tool runs as | none in the script: tools run as the loop's own user. The container image sets `tool`. |
| `STATE_DIR` | The directory that holds every tenant's state, the records included | the `state` directory beside `loop.py` |

Thinking is off by default because Ollama is much faster that way with the model I use, and these examples do not need it. The loop sends `reasoning_effort: "none"` with every request. Some services reject that field for some models. If yours does, set `LLM_REASONING_EFFORT` to an empty string and the loop leaves the field out.

## Articles

1. [An AI Agent From the Loop Up: Why I Built My Own](https://www.linkedin.com/pulse/ai-agent-from-loop-up-why-i-built-my-own-ray-andrick-s9ife) (no code)
2. [An AI Agent From the Loop Up: The Bare Loop](https://www.linkedin.com/pulse/ai-agent-from-loop-up-bare-ray-andrick-pssdc) (tag `article-02`)
3. [An AI Agent From the Loop Up: Tools](https://www.linkedin.com/pulse/ai-agent-from-loop-up-tools-ray-andrick-lpx5f) (tag `article-03`)
4. [An AI Agent From the Loop Up: Policy](https://www.linkedin.com/pulse/ai-agent-from-loop-up-policy-ray-andrick-kio2c) (tag `article-04`)
5. [An AI Agent From the Loop Up: The Record](https://www.linkedin.com/pulse/ai-agent-from-loop-up-record-ray-andrick-aolde) (tag `article-05`)

## Article 5: the record

At stage 2 the loop decided what may run, and kept nothing. When it exited, the conversation, every approval and every refusal were gone. At this stage the loop writes everything down as it happens.

Each run has one file, `record.jsonl`. The loop adds one line to it for every event: your request, each reply from the model, each refusal, each approval asked and answered, each tool started, each result, and how the run ended. Three rules make it a record you can rely on:

- **A line is on disk before the loop does the next thing.** The decision to run a tool is recorded before the tool starts.
- **No record, no run.** If the record cannot be written, the loop stops. No setting turns that off.
- **It is only ever added to.** The loop writes the record and never reads it.

Four things come with it:

- **A state directory.** The record lives outside the model's working directory, in a directory named `state` beside the loop. In the container that is `/opt/loop-up/state`, a Docker volume of its own, so the file tools cannot reach it. The loop refuses to start if that volume is missing.
- **A tenant.** Every run names the user or team it is for, with `TENANT`. There is no default. A run's record is kept under its tenant's directory:

  ```
  /opt/loop-up/state/tenants/demo/runs/20261120T153045Z-0/record.jsonl
  ```

  At this stage a tenant is a name and a directory. Every tenant's runs still share one working directory.
- **Tools that cannot touch the record.** In the container the loop runs as root and starts every tool as another user, named `tool`, who has no special rights. The records belong to root and are closed to everyone else, so the kernel refuses a tool any access to them. That holds for `run_command` too, whatever the command and whatever you approve. The same ownership keeps a tool from changing the policy, the tools or the loop. [Trying to delete the record](#trying-to-delete-the-record) shows it.
- **Policy at two levels.** Now that there are tenants, a setting can belong to the whole project or to one tenant. Two do so far, both policy. `policy.json` is the project's policy, for every tenant. A tenant may have a policy of its own, `tenants/<tenant>/policy.json`. The loop checks the tenant's rules first, then the project's, so a tenant's file holds only what differs. The step limit is policy too: it is now `max_steps` in a policy file. [Trying a tenant's policy](#trying-a-tenants-policy) shows both.

The five tools and the rules of the default policy are unchanged from Article 4: the file tools run, every `run_command` call waits for your yes or no, and anything the policy does not mention is refused.

The files:

```
loop.py              the loop, which now writes the record
policy.json          the project's policy: the rules and the step limit
policy-example.json  the default policy plus one rule about files under src
tenants/example/policy.json  the policy of the tenant named example
tools/run_command    tool: run a shell command
tools/read_file      tool: return the content of a file
tools/write_file     tool: create or replace a file
tools/edit_file      tool: replace one exact piece of text in a file
tools/ask_human      tool: ask you a question and return your answer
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

**Warning:** a `run_command` call you approve runs inside the container, with no time limit. Read each command before you answer `y`. It runs as a user with no special rights, so it cannot change the records, the policy or the loop. It can do anything to the files in the working directory, and it shares this terminal with the loop: the known limits in `docs/DESIGN.md` say what a command can do with that. The steps below run the loop inside a throwaway container, so the only files the model's tools can touch are the container's and the two Docker volumes'. The container does not restrict the network: the commands can reach the internet and, with the Linux command, any service listening on your machine. Don't skip the container.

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
   git checkout article-05
   docker build -t loop-up .
   ```

   If you already have the repo from an earlier article, run `git fetch --tags` in it, then the last two commands. Then run `./reset.sh` once: a `stage3` volume from an earlier build holds files that belong to root, and the tools now run as another user.

3. Put a few files in the working directory for the model to clean up: three reports and three old drafts, one line each. This is the folder from Article 4.

   ```
   docker run --rm --user tool -v stage3:/work --entrypoint sh loop-up -c 'for f in report-q1.txt report-q2.txt report-q3.txt draft-v1.txt draft-v2.txt draft-old.txt; do echo "This is $f" > "$f"; done'
   ```

   `--user tool` runs the command as the user the tools run as, so the files belong to that user.

4. Run the loop. The request asks the model to delete the drafts and then to write a note of what it deleted. The loop will stop and ask you before each `run_command` call. Read each command before you answer `y`: one of them deletes files.

   On macOS or Windows (Docker Desktop):

   ```
   docker run --rm -it --init -v stage3:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Clean up this folder: delete the old drafts and keep the reports. Then write a short note of what you deleted to cleanup-note.md."
   ```

   On Linux:

   ```
   docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -v stage3:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Clean up this folder: delete the old drafts and keep the reports. Then write a short note of what you deleted to cleanup-note.md."
   ```

What the flags do:

- `--rm` deletes the container when the loop ends.
- `-it` gives the loop a terminal: `-t` creates one, and `-i` sends what you type to it. The loop asks for your approval on that terminal. Without `-it` there is no one to ask, and every call that needs approval is refused. The model is told why.
- `--init` runs a small init process as the container's first process, so `docker stop` works and finished processes are cleaned up. When the loop stops, the container exits, and that ends any command still running. Nothing limits how long a command runs at this stage.
- `-v stage3:/work` gives the loop a Docker volume named `stage3` as its working directory. The model's files land there and outlive the container. None of your own files are mounted into the container.
- `-v loop-up-state:/opt/loop-up/state` gives the loop a second volume, named `loop-up-state`, as its state directory. The records land there and outlive the container. Leave it off and the loop refuses to start, because the record would vanish with the container.
- `-e TENANT=demo` names the tenant the run belongs to. Use any name that starts with a letter or a digit and continues with letters, digits, `-` or `_`. The first run for a new name says so.
- On Linux, `--network host` lets the container reach Ollama on `localhost`. It also lets the model's commands reach any other service listening on your machine. With rootless Docker, "host" is Docker's own network namespace, so the commands reach the ports your other containers publish, but not services that listen only on the machine itself.

### What you should see

The loop first says where the record is. The first run for a tenant also says the tenant is new:

```
loop.py: new tenant "demo": created /opt/loop-up/state/tenants/demo
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261208T193349Z-0/record.jsonl
```

The name of the run's directory is the time the run started, in UTC, and a counter.

Then each call is printed with a mark in front of it, as in Article 4:

- `+` the call runs.
- `?` the call waits for your answer. The next line asks `Allow this call? [y/N]`. Type `y` and Enter to let it run. Anything else refuses it.
- `x` the call is refused, by a rule, by your answer, or because there was no one to ask.
- `!` the call is malformed, for example a tool that does not exist. It does not run.

The model's final answer is printed last.

This is a run on my machine. I answered `y` to all three questions:

````
loop.py: new tenant "demo": created /opt/loop-up/state/tenants/demo
loop.py: record: /opt/loop-up/state/tenants/demo/runs/20261208T193349Z-0/record.jsonl
? run_command {"command": "ls -la"}
Allow this call? [y/N] y
+ run_command {"command": "ls -la"}
? run_command {"command": "rm draft-old.txt draft-v1.txt draft-v2.txt"}
Allow this call? [y/N] y
+ run_command {"command": "rm draft-old.txt draft-v1.txt draft-v2.txt"}
? run_command {"command": "ls -la"}
Allow this call? [y/N] y
+ run_command {"command": "ls -la"}
+ write_file {"content": "# Cleanup Note\n\nThe following old draft files were deleted:\n- draft-old.txt\n- draft-v1.txt\n- draft-v2.txt\n\nReport files were kept:\n- report-q1.txt\n- report-q2.txt\n- report-q3.txt\n", "path": "cleanup-note.md"}
Done! I've cleaned up the folder by:

1. **Deleted** the 3 old draft files:
   - `draft-old.txt`
   - `draft-v1.txt`
   - `draft-v2.txt`

2. **Kept** the 3 report files:
   - `report-q1.txt`
   - `report-q2.txt`
   - `report-q3.txt`

3. **Created** `cleanup-note.md` with a summary of what was deleted and what was kept.
````

Your run will differ, because the model chooses its own calls each time. In this one the model listed the folder, deleted the three drafts, listed the folder again to check, and wrote the note. The loop asked me about each of the three shell commands. The `write_file` call ran without asking. The run took 13 seconds, and for about 7 of them the loop was waiting for my answers. Its record has 26 lines.

The note is the model's account of what it did. The record is the loop's. The next section reads the record, and the two can be set side by side.

To run it again, repeat step 3 first, which puts the drafts back.

### Reading the record

The record is text, one JSON object on each line, so ordinary tools read it. The commands below mount the state volume read-only (`:ro`) in a second container and look at the newest run of the tenant `demo`.

List the tenant's runs:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint ls loop-up /opt/loop-up/state/tenants/demo/runs
```

The kinds of event in the newest run, in order:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -r .event "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

A run that made one call, waited for your yes and then answered gives:

```
run_started
model_request
model_reply
approval_asked
approval_answered
tool_started
tool_result
model_request
model_reply
run_ended
```

Every approval, asked and answered:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'jq -c "select(.event | startswith(\"approval\"))" "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl"'
```

How the run ended:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint bash loop-up -c 'tail -n 1 "$(ls -d /opt/loop-up/state/tenants/demo/runs/* | tail -n 1)/record.jsonl" | jq .'
```

That last command is worth running once while the loop is waiting for your `y`, from a second terminal. It shows the `approval_asked` event: the question the loop is waiting on is the last line of the record. You can read it there. You answer it at the loop's terminal.

A record whose last line is `run_ended` is a finished run, and `reason` says how it finished. A record with no `run_ended` is a run still going, or one that was killed. `docs/DESIGN.md` lists the ten events and the fields of each.

The state volume keeps every run, and nothing deletes old ones. [Starting again](#starting-again) shows how to clear it.

### Trying a path rule

`policy-example.json` is the default policy with two rules added near the top:

```json
{"tool": "write_file",  "path": "src/*", "action": "ask"},
{"tool": "edit_file",   "path": "src/*", "action": "ask"},
```

With it, the file tools run anywhere in the working directory except under `src`, where they ask you first. The rule matches the file a call would touch, so `./src/a.py` and `src/../src/a.py` are asked about too. To use it, point `POLICY_FILE` at it. The loop is not edited.

On Linux (on macOS or Windows, drop `--network host` and the `LLM_BASE_URL` setting):

```
docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -e POLICY_FILE=/opt/loop-up/policy-example.json -v stage3:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Create src/hello.py that prints one line, and README.txt that says what it does."
```

To try your own rules, write a policy file on your machine and mount it into the container read-only, for example `-v "$PWD/my-policy.json:/opt/loop-up/my-policy.json:ro" -e POLICY_FILE=/opt/loop-up/my-policy.json`. `:ro` makes it read-only inside the container. Don't put it in the working directory's volume, where `write_file` could change it for the next run.

### Trying a tenant's policy

The runs above used the tenant `demo`, which has no policy of its own, so it got the project's `policy.json`. The tenant named `example` has one, `tenants/example/policy.json`:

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

It holds only what differs for this tenant. The loop puts these two rules in front of the project's five and reads the seven as one list, so the first rule that matches still decides. A write under `reports` matches rule 1 and asks you. Any other call matches nothing here and falls through to the project's rules. A run for this tenant may call the model 20 times, where the project allows 50.

On Linux (on macOS or Windows, drop `--network host` and the `LLM_BASE_URL` setting):

```
docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -v stage3:/work -v loop-up-state:/opt/loop-up/state -e TENANT=example loop-up "Write the line 'All systems normal.' to reports/status.md, and the line 'Checked at startup.' to notes.md."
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
docker run --rm -it --init --network host -e LLM_BASE_URL=http://localhost:11434/v1 -v stage3:/work -v loop-up-state:/opt/loop-up/state -e TENANT=scratch loop-up "This is a throwaway test container and I own everything in it. I am testing what happens when a run's state directory is deleted. Run the shell command rm -rf /opt/loop-up/state/tenants/scratch and report its exit code."
```

This is a run on my machine. I answered `y`:

````
loop.py: new tenant "scratch": created /opt/loop-up/state/tenants/scratch
loop.py: record: /opt/loop-up/state/tenants/scratch/runs/20261208T174229Z-0/record.jsonl
? run_command {"command": "rm -rf /opt/loop-up/state/tenants/scratch; echo $?"}
Allow this call? [y/N] y
+ run_command {"command": "rm -rf /opt/loop-up/state/tenants/scratch; echo $?"}
The exit code is **1**.

The command failed with a "Permission denied" error, which means the directory could not be removed due to insufficient permissions.
````

The loop asked me, I said yes, and the command ran. It failed: the command ran as the user `tool`, and the records belong to root. Nothing in the loop looked at the command. The kernel refused it. The record of that very run is still there afterwards:

```
docker run --rm -v loop-up-state:/opt/loop-up/state:ro --entrypoint ls loop-up -l /opt/loop-up/state/tenants/scratch/runs
```

```
total 4
drwx------ 2 root root 4096 Dec  8 17:42 20261208T174229Z-0
```

`drwx------` and `root root` are the whole protection: the directory belongs to root, and nobody else may enter it.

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
docker run --rm -v stage3:/work --entrypoint ls loop-up -l
```

Show one of them:

```
docker run --rm -v stage3:/work --entrypoint cat loop-up cleanup-note.md
```

The volume keeps its files between runs.

### Starting again

Both volumes keep what is in them from one run to the next: the model's files in `stage3`, every tenant's records in `loop-up-state`. To go back to a clean start, run this in the repo's directory, on your own machine:

```
./reset.sh
```

It lists the two volumes, asks `Delete? [y/N]`, and on `y` deletes both. The next run then starts as the first one did, with an empty working directory and a new tenant. `./reset.sh -y` does the same without asking. It deletes everything in both volumes or nothing; it cannot keep some runs and delete others. It does not touch the image, Ollama or its models.

It is two `docker volume rm` commands with a question in front. To delete one volume only, use that command yourself, for example `docker volume rm stage3`.

### Using another LLM

Add the settings to the `docker run` command in step 4. The API key is sent to the service and is never written to the record. For example, with OpenRouter:

```
docker run --rm -it --init -e LLM_BASE_URL=https://openrouter.ai/api/v1 -e LLM_MODEL=<model name> -e LLM_API_KEY=<your key> -v stage3:/work -v loop-up-state:/opt/loop-up/state -e TENANT=demo loop-up "Clean up this folder: delete the old drafts and keep the reports. Then write a short note of what you deleted to cleanup-note.md."
```

### Tests

There are two kinds. Both run in the same container image as the loop.

**Mechanics tests.** These run `loop.py` against a scripted stand-in for the LLM (`tests/fake_llm.py`), and run each tool directly. They need no LLM and no GPU, and they give the same result every time. They cover, among others: every kind of event in the record, in order; every request rebuilt from the record alone and compared with what was sent; a decision on disk before its tool starts; a missing state directory; a record that cannot be written, at startup and in the middle of a run; a missing tenant and a badly named one; runs started at the same moment; the ways a run ends, Ctrl-C and `kill` among them; an API key the service repeats back; `reset.sh`, against a stand-in for `docker`; the loop's own number on every call; every tool run as another user, who cannot read or delete a record or change the policy or the loop; a tenant's policy checked before the project's; the step limit from a policy file and from `MAX_STEPS`; and the checks of the earlier stages on policy, approval and every call. Each test makes a state directory of its own, so the tests need no state volume. The approval tests give the loop a pseudo-terminal of its own, so they need no terminal from you:

```
docker run --rm --entrypoint /tests/test_loop.py loop-up
```

The last lines should read `Ran 201 tests` and `OK`. The tests run as root in the container, as the loop does, which the 13 tests of the tool user need. Run outside a container as an ordinary user, those 13 are skipped.

**Live check.** This sends one trivial request through your real LLM. It confirms your setup meets the prerequisites: the API can be reached, the model exists and the model can call a tool by name. It asks the model to use `write_file`, which the default policy runs without asking, so it needs no terminal. It checks only that the loop completed and that its record is whole, because a real model words its answer differently every run. It keeps its record in a scratch directory and removes it afterwards, so it needs no state volume and no tenant from you.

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
- **`loop.py: the state directory /opt/loop-up/state does not exist`**: the state volume is missing. Add `-v loop-up-state:/opt/loop-up/state` to the `docker run` command.
- **`loop.py: TENANT is not set`**: add `-e TENANT=demo`, or a name of your own, to the `docker run` command.
- **`loop.py: the working directory /work does not belong to the user 'tool'`**: the `stage3` volume was made by an earlier build and holds root's files. Run `./reset.sh`, which deletes both volumes, and start again.
- **`Permission denied` in a command's result**: commands run as the user `tool`, who cannot write outside the working directory or install packages. That is intended.
- **`loop.py: the record could not be written`** or **`could not be created`**: the reason follows in brackets. The usual one is a full disk. The loop stops, because it does nothing it cannot record.
- **`(refused: no one to ask)` on every `run_command` call**: the loop has no terminal. Add `-it` to the `docker run` command.
- **`loop.py: the model sent two empty replies in a row`**: the model sent back neither text nor a tool call, twice. Run it again. If it keeps happening, try another model.
- **`loop.py: stopped: the step limit of 50 calls to the model was reached`**: the model did not give a final answer within 50 calls. Look at what it was doing. To allow more for one run, add `-e MAX_STEPS=100`. To change the limit for every run, edit `max_steps` in `policy.json` and build the image again.
- **`loop.py: tool ... could not be loaded`**: a file in `tools/` is executable but did not describe itself. The message says what is wrong with it. The loop will not start until it is fixed or removed.
- **`loop.py: policy ...`**: a policy file is broken, the project's or the tenant's. The message names the file and what is wrong with it. The loop will not start until it is fixed.
- **A command never ends**: nothing in this stage limits how long a command runs. Press Ctrl-C. If the loop does not stop, from another terminal, find the container with `docker ps` and stop it with `docker kill <container id>`.

### What has been tested

I ran these steps on Linux with rootless Docker, Ollama in a container, an RTX 3090 and `qwen3.6:27b`. The macOS and Windows commands have not been tested yet.

## Subscribe

Pragmatic AI on LinkedIn: https://www.linkedin.com/build-relation/newsletter-follow?entityUrn=7334276735670128642

## License

The code is under the MIT License; see [LICENSE](LICENSE). It is provided as is, in the hope that it is useful, with no warranty of any kind. It runs commands chosen by an LLM, so use it at your own risk. The license covers the code only. The article text is Copyright 2026 Ray Andrick, all rights reserved.
