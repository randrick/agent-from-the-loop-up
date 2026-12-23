# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""The sandbox, and running a tool.

For every call of a tool the loop builds a container, runs the tool in it,
reads what it prints and removes it. A tool that says it runs beside the
loop is started as a process, as every tool is when TOOL_RUNNER is not set.
This file also checks at startup that Docker can do all of that, and
settles who a tool runs as and where it works.

loop.py is the program. Start there.
"""
import json
import os
import pwd
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from config import (
    CONTAINER_WORK, STATE_VOLUME, STOP_SIGNALS, TENANT, TOOL_IMAGE,
    TOOL_PATH, TOOL_USER, WORK_VOLUME)
from state import (
    AS_TOOL_USER, CONTEXT, RESULTS, RUN, RUNNING, SANDBOX, TOOL_ENV)
from shutdown import (
    die, docker, remove_container, remove_markers, stop_running_call)
from record import end_run
from context import (
    close_saved, loop_result, open_saved, shown_result, write_saved)


# ---------------------------------------------------------------- the sandbox

# What the sandbox is
#
# Policy decides whether a call runs. The sandbox decides what a call can
# reach once it runs. For every call of a tool the loop builds a container
# with the docker client, the same program a person types at a terminal:
#
#   docker create --name loop-up-demo-20261219T153045Z-0-call_00007 \
#     --label loop-up.run=demo/20261219T153045Z-0 \
#     --network none --read-only --tmpfs /tmp:size=64m -i \
#     --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges \
#     --workdir /work --entrypoint /usr/bin/env \
#     --mount type=volume,src=stage5,dst=/work,volume-subpath=tenants/demo,volume-nocopy \
#     --mount type=volume,src=loop-up-state,dst=<the output directory>,\
#             volume-subpath=tenants/demo/runs/<run id>/output,volume-nocopy,readonly \
#     --memory 512m --memory-swap 512m --cpus 1 --pids-limit 256 \
#     loop-up -i PATH=... HOME=/work USER=tool LOGNAME=tool \
#     LOOP_OUTPUT_DIR=... LOOP_RESULT_BYTES=... \
#     timeout -k 5 125 /opt/loop-up/tools/run_command
#
# Everything a tool can reach is on that line. What is not mounted is not
# there: no record, no other tenant's files, no Docker socket.
#
#   --network none       no network
#   --read-only          the image's own files cannot be changed
#   --tmpfs /tmp         64 MB for temporary files, held in memory
#   -i, and no -t        its input is the call's arguments, and it has no
#                        terminal
#   --user               the tool user, by number
#   --cap-drop ALL       none of root's special rights, and
#   no-new-privileges    no way to gain one
#   --mount              one directory of a volume (volume-subpath), read-only
#                        where the tool asked only to read. volume-nocopy
#                        tells Docker to leave the directory as it is. Without
#                        it Docker treats an empty directory as a new volume:
#                        it copies in whatever the image has at that path and
#                        gives the directory that path's owner, and a tenant's
#                        new working directory would stop being the tool
#                        user's.
#   --entrypoint env     the program is "env -i ...": it clears every setting
#                        the image has, sets the short list given and runs
#                        the rest of the line
#   timeout -k 5 125     the container ends itself a little after the call's
#                        time limit, should the loop no longer be there to
#                        remove it
#
# Then: docker start -ai runs it with the call's arguments as its input and
# its output as a pipe the loop reads, docker inspect says how it ended, and
# docker rm removes it. A failure of Docker's is read from what Docker
# reports about the container, never from an exit code, since a tool may
# exit with any code.

def tool_environment():
    """The environment of a tool where the loop chooses it: a short fixed
    list. None of the loop's own settings is in it, so the API key is not
    there to read."""
    environment = {"PATH": TOOL_PATH, "HOME": SANDBOX["seen_as"]}
    if TOOL_USER:
        environment.update(USER=TOOL_USER, LOGNAME=TOOL_USER)
    environment.update(TOOL_ENV)
    return environment


def container_name(what):
    """The name of this run's container for one call: the tenant, the run
    and the call, so "docker ps" says whose it is."""
    return f"loop-up-{TENANT}-{RUN['id']}-{what}"


def create_arguments(name, runs, program, seconds):
    """The arguments of "docker create" for one container. runs is what the
    tool said about where it runs, program is what to run in the container,
    as a list, and seconds is the call's time limit. The comment at the top
    of this section explains the main flags."""
    limits, applied = SANDBOX["limits"], SANDBOX["applied"]
    arguments = ["create", "--name", name, "--label", SANDBOX["label"],
                 "--network", "none", "--read-only", "--tmpfs", "/tmp:size=64m", "-i",
                 "--user", f"{AS_TOOL_USER['user']}:{AS_TOOL_USER['group']}",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                 "--workdir", CONTAINER_WORK, "--entrypoint", "/usr/bin/env"]
    if runs["work"] != "none":
        mount = (f"type=volume,src={WORK_VOLUME},dst={CONTAINER_WORK},volume-subpath={SANDBOX['subpath']},"
                 f"volume-nocopy")
        arguments += ["--mount", mount + (",readonly" if runs["work"] == "read" else "")]
    if runs["output"] == "read":
        # At the path the loop has it, so the path the model is told is the
        # path the tool finds.
        arguments += ["--mount", f"type=volume,src={STATE_VOLUME},dst={RUN['output_dir']},"
                                 f"volume-subpath={SANDBOX['output_sub']},volume-nocopy,readonly"]
    # A limit Docker cannot apply here is left off. try_sandbox() has said
    # so.
    if applied["tool_memory_mb"]:
        arguments += ["--memory", f"{limits['tool_memory_mb']}m"]
        # Memory and swap together may be no more than the memory limit:
        # no swap beyond it.
        if SANDBOX["swap"]:
            arguments += ["--memory-swap", f"{limits['tool_memory_mb']}m"]
    if applied["tool_cpus"]:
        arguments += ["--cpus", str(limits["tool_cpus"])]
    if applied["tool_processes"]:
        arguments += ["--pids-limit", str(limits["tool_processes"])]
    arguments += [TOOL_IMAGE, "-i"] + [f"{name}={value}" for name, value in tool_environment().items()]
    return arguments + ["timeout", "-k", "5", str(seconds + 5)] + program


def create_container(name, runs, program, seconds):
    """Create one container. Returns "" if Docker made it, or what went
    wrong. The stop signals are held back meanwhile: the container's name is
    noted first, so a signal that arrives during the create is acted on
    once the container exists, and it is then removed."""
    held_before = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        RUNNING["container"] = name
        code, out, err = docker(create_arguments(name, runs, program, seconds))
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held_before)
    return "" if code == 0 else (err or out or f"docker create exited with {code}")


def container_ending(name):
    """Ask Docker how a container ended. Returns (exit code, problem): the
    exit code of the program in it, and "" if the container ran and ended,
    or what Docker reports went wrong.

    This is where a failure of Docker's is told from a failure of the
    tool's. A tool may exit with any code, 125 and 127 included. A container
    that could not be started says so here, whatever codes went by.
    """
    code, out, err = docker(["container", "inspect", "--format", "{{json .State}}", name])
    if code != 0:
        return None, err or out or "docker container inspect failed"
    try:
        state = json.loads(out)
        status, error, exit_code = state["Status"], state.get("Error"), state["ExitCode"]
    except (ValueError, KeyError, TypeError):
        return None, f"docker container inspect gave no state for {name}"
    if error:
        return None, str(error)
    if status != "exited":
        return None, f'the container is "{status}", not exited'
    return exit_code, ""


def sandbox_failed(message):
    """Docker failed in the middle of a run. The run ends (exit 7). A tool
    that cannot be given its container does not run, and the loop never
    runs it beside itself in the container's place."""
    end_run("sandbox failed", 7, f"the sandbox failed: {message}")


def no_sandbox(message):
    """The sandbox cannot be provided. Stop (exit 7)."""
    die(7, f"the sandbox could not be provided: {message}")


def try_sandbox():
    """Check, once, at startup, that the sandbox can be provided, and fill in
    what Docker can enforce. Stops the loop (exit 7) if it cannot.

    If the check fails for a new run, die() removes the run's directory
    again, so a run that never started leaves nothing behind.
    """
    ask_docker()
    prove_volumes()


def ask_docker():
    """Ask Docker for its version, the image, the two volumes and what it
    can enforce. Fills in SANDBOX's version, applied and swap, and says on
    standard error which limits are not in force."""
    code, version, err = docker(["version", "--format", "{{.Server.Version}}"])
    if code != 0:
        no_sandbox(f"Docker did not answer ({err or 'no reason given'}). The loop starts each tool's container "
                  f"through Docker's socket: give the loop's own container the socket with "
                  f"-v /var/run/docker.sock:/var/run/docker.sock")
    # volume-subpath, which mounts one directory of a volume, came with
    # Docker Engine 26.0. The version reads like 28.1.1.
    numbers = re.match(r"(\d+)\.(\d+)", version)
    if not numbers or (int(numbers[1]), int(numbers[2])) < (26, 0):
        no_sandbox(f"Docker Engine {version or '(no version)'} is too old. Giving a tool one directory of a "
                  f"volume needs 26.0 or newer")
    code, out, err = docker(["image", "inspect", "--format", "{{.Id}}", TOOL_IMAGE])
    if code != 0:
        no_sandbox(f"Docker has no image named {TOOL_IMAGE!r} (TOOL_IMAGE). Build it: docker build -t {TOOL_IMAGE} .")
    for setting, volume in (("WORK_VOLUME", WORK_VOLUME), ("STATE_VOLUME", STATE_VOLUME)):
        code, out, err = docker(["volume", "inspect", "--format", "{{.Name}}", volume])
        if code != 0:
            no_sandbox(f"Docker has no volume named {volume!r} ({setting}). Set {setting} to the name of the "
                      f"volume on the loop's own docker run command")
    # What this Docker can enforce. Rootless Docker on an older setup takes
    # the flags for memory, CPU and processes and ignores them.
    code, out, err = docker(["info", "--format", "{{json .}}"])
    try:
        info = json.loads(out) if code == 0 else None
    except ValueError:
        info = None
    if not isinstance(info, dict):
        no_sandbox(f"Docker did not say what it can enforce ({err or 'docker info gave no answer'})")
    limits = SANDBOX["limits"]
    can = {"tool_memory_mb": ("MemoryLimit", "memory"), "tool_cpus": ("CpuCfsQuota", "CPU"),
           "tool_processes": ("PidsLimit", "the number of processes")}
    applied = {}
    for name, (field, word) in can.items():
        # A limit the policy turned off (null) is not applied, by choice.
        applied[name] = limits[name] is not None and info.get(field) is True
        if limits[name] is not None and not applied[name]:
            print(f"loop.py: limit not in force: this Docker cannot limit {word}. {name} ({limits[name]}) "
                  f"is not applied.", file=sys.stderr, flush=True)
    SANDBOX.update(version=version, applied=applied, swap=info.get("SwapLimit") is True)
    if applied["tool_memory_mb"] and not SANDBOX["swap"]:
        # The memory limit holds. Swap beyond it cannot be ruled out.
        print(f"loop.py: limit not in force: this Docker cannot limit swap. A tool may use swap beyond "
              f"tool_memory_mb ({limits['tool_memory_mb']}).", file=sys.stderr, flush=True)


def prove_volumes():
    """Start one container the way a tool's will be, with the tenant's
    working directory and this run's output directory. That one start checks
    the socket, the image, both volume names and both directories together.

    It also proves the volumes are the loop's own. Docker mounts a volume by
    its name, and the loop has the names only as settings. So the loop
    writes a file with a random name, a marker, into each of the two
    directories, and the container looks for both. A container that does
    not see a marker was given some other volume.
    """
    markers = RUN["markers"]
    # The one container. Its program reads its input to the end, as a tool
    # reads its arguments, then prints the setting behind each marker it can
    # see.
    name = container_name("check")
    remove_container(name)  # one left by a start that was killed here
    token = os.urandom(8).hex()
    places = {"WORK_VOLUME": (SANDBOX["work_dir"], CONTAINER_WORK), "STATE_VOLUME": (str(RUN["output_dir"]),) * 2}
    try:
        for setting, (ours, theirs) in places.items():
            marker = os.path.join(ours, f".loop-up-check-{token}")
            # Noted first, so that every way out removes it. "x" creates the
            # file and fails if it is already there.
            markers.append(marker)
            with open(marker, "x"):
                pass
    except OSError as e:
        no_sandbox(f"a marker file could not be written ({e.strerror or e}: {e.filename})")
    looks = [os.path.join(theirs, f".loop-up-check-{token}") for ours, theirs in places.values()]
    # In the script, $1 and $2 are the two paths that follow it.
    program = ["sh", "-c", 'cat >/dev/null; if [ -e "$1" ]; then echo WORK_VOLUME; fi; '
                           'if [ -e "$2" ]; then echo STATE_VOLUME; fi', "sh"] + looks
    problem = create_container(name, {"in": "container", "work": "read", "output": "read"}, program, 20)
    if problem:
        remove_container(name)
        RUNNING["container"] = None
        no_sandbox(f"Docker could not create a tool's container: {problem}")
    try:
        with tempfile.TemporaryFile() as given:
            given.write(b"{}")
            given.seek(0)
            proc = subprocess.run(["docker", "start", "-ai", name], stdin=given, capture_output=True,
                                  timeout=60, start_new_session=True)
        seen = proc.stdout.decode("utf-8", "replace").split("\n")
        said = proc.stderr.decode("utf-8", "replace").strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        seen, said = [], f"the container did not finish ({e})"
    exit_code, problem = container_ending(name)
    remove_container(name)
    RUNNING["container"] = None
    remove_markers()
    if problem or exit_code != 0:
        no_sandbox(f"Docker could not start a tool's container: {problem or said or f'it exited with {exit_code}'}. "
                  f"WORK_VOLUME is {WORK_VOLUME!r} and STATE_VOLUME is {STATE_VOLUME!r}: each must be the name "
                  f"of the volume on the loop's own docker run command")
    for setting in places:
        if setting not in seen:
            volume = WORK_VOLUME if setting == "WORK_VOLUME" else STATE_VOLUME
            where = "its working directory" if setting == "WORK_VOLUME" else "its state directory"
            no_sandbox(f"{setting} is {volume!r}, and that is not the volume the loop has as {where}: a tool's "
                      f"container given {volume!r} did not see the file the loop had just written. Set {setting} "
                      f"to the name of the volume on the loop's own docker run command")


def remove_leftovers():
    """Remove every container left over from this run, found by its label,
    and return their names. A loop that was killed outright can leave one.
    After this, a call that was interrupted is certain to be over."""
    code, out, err = docker(["ps", "-a", "--filter", f"label={SANDBOX['label']}", "--format", "{{.Names}}"])
    if code != 0:
        die(7, f"the sandbox could not be provided: Docker could not list this run's containers ({err})")
    names = out.split()
    if names:
        code, out, err = docker(["rm", "-f", *names])
        if code != 0:
            die(7, f"the sandbox could not be provided: a container left over from this run could not be "
                   f"removed ({err})")
    return names


# ---------------------------------------------------------------- running a tool

def beside_the_loop():
    """The arguments subprocess takes to start a program beside the loop:
    as the tool user, if there is one. Where tools have containers, the one
    tool that stays beside the loop gets the same short environment a
    container gets. Otherwise it gets the loop's own, as at stage 4, with
    the loop's two additions."""
    if SANDBOX["runner"] == "docker":
        return {**AS_TOOL_USER, "env": tool_environment()}
    environment = dict(AS_TOOL_USER.get("env", os.environ))
    environment.update(TOOL_ENV)
    return {**AS_TOOL_USER, "env": environment}


def read_output(stream, fd, cap, deadline, ceiling):
    """Copy what a tool prints into its saved file, as it arrives, until the
    tool closes its output or the loop stops waiting. Returns (first, last,
    total, stopped): the first bytes, up to cap, the last bytes, up to half
    of cap, how many bytes there were in all, and why the loop stopped
    reading: None, "time limit" or "output limit".

    The loop keeps only the start and the end in memory, so a tool that
    prints 16 MB costs the loop a few kilobytes.
    """
    half = max(1, cap // 2)
    first = bytearray()  # the first bytes, up to the allocation
    last = bytearray()   # the last bytes, up to half the allocation
    total = 0
    source = stream.fileno()
    while True:
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                return first, last, total, "time limit"
            # select waits until there is something to read, or until the
            # time that is left has passed. It then returns an empty list.
            if not select.select([source], [], [], left)[0]:
                continue
        # os.read returns what has arrived, up to 64 KB, and waits only
        # when nothing has. It returns nothing when the output is closed.
        chunk = os.read(source, 65536)
        if not chunk:
            return first, last, total, None
        write_saved(fd, chunk)
        total += len(chunk)
        if len(first) < cap:
            first += chunk[:cap - len(first)]
        # Keep the newest bytes. [-half:] is the last "half" of them.
        last = (last + chunk)[-half:]
        # The ceiling ends the call. It never cuts the file: everything
        # read so far has been written.
        if total >= ceiling:
            return first, last, total, "output limit"


def first_line_of(stopped, exit_code, seconds, total):
    """The first line of a tool's result, as the model is shown it: "exit N"
    for a call that ran to its end, or why the loop stopped it."""
    if stopped == "time limit":
        return (f"stopped: the call ran longer than the time limit of {seconds} "
                f"second{'' if seconds == 1 else 's'}. What it printed up to then follows.")
    if stopped == "output limit":
        return (f"stopped: the call printed {total} bytes, which reached the ceiling of "
                f"{SANDBOX['limits']['output_bytes']} bytes on one call's saved output. All of it is saved. "
                f"Its start and its end follow.")
    return f"exit {exit_code}"


def run_tool(tool, args, call_id):
    """Run one call of a tool: give it the arguments on standard input and
    return (content, exit code, size, stopped). The content is that of the
    result message: "exit N", then what the tool printed on standard output,
    as far as the results' allocation allows. size is how many bytes it
    printed in all. stopped is None, or why the loop ended the call: "time
    limit" or "output limit". The first line then says so, in place of
    "exit N", and there is no exit code.

    Where tools have containers (TOOL_RUNNER=docker), the tool runs in one
    of its own unless it says it runs beside the loop. See "What the sandbox
    is", above. Otherwise it is started beside the loop as a process, as the
    tool user if TOOL_USER is set.

    What the tool prints goes into the call's .out file as it arrives. The
    tool's standard error is not captured. It goes to the terminal, for the
    person running the loop, and the model never sees it.

    A tool killed by a signal shows 128 plus the signal's number from a
    container, as Docker reports it, and the signal's number as a negative
    code beside the loop. If a tool beside the loop cannot be started at
    all, the content is an error with no exit line. If a container cannot
    be created or started, the run ends.
    """
    path, runs = tool["path"], tool["runs"]
    name = f"{call_id}.out"
    limits = SANDBOX["limits"]
    contained = SANDBOX["runner"] == "docker" and runs["in"] == "container"
    # A tool that says it runs beside the loop waits on a person, who has no
    # time limit. Every other call has one.
    seconds = limits["tool_seconds"] if runs["in"] == "container" else None
    if contained:
        container = container_name(call_id)
        problem = create_container(container, runs, [str(path)], seconds)
        if problem:
            sandbox_failed(f"the container for {call_id} could not be created: {problem}")
        command, how = ["docker", "start", "-ai", container], {"start_new_session": True}
    else:
        command, how = [str(path)], beside_the_loop()
    try:
        # The arguments go into a temporary file with no name, and the tool
        # reads them from it as its standard input. With a file, the loop
        # can read the tool's output without having to feed its input at
        # the same time.
        with tempfile.TemporaryFile() as given:
            given.write(json.dumps(args).encode())
            given.seek(0)  # back to the start, for the tool to read from
            # The operating system starts the tool, or the docker client
            # that starts its container.
            #   stdin=given              the arguments, as JSON text
            #   stdout=subprocess.PIPE   a pipe the loop reads, below
            #   stderr=None              leave its error stream on the terminal
            #   bufsize=0                hand over what arrives as it arrives
            #   **how                    beside the loop: as the tool user, if
            #                            there is one. See "who a tool runs as".
            proc = subprocess.Popen(command, stdin=given, stdout=subprocess.PIPE, stderr=None,
                                    bufsize=0, **how)
    except OSError as e:
        if contained:
            sandbox_failed(f"the docker client could not be run ({e.strerror or e})")
        return loop_result(call_id, f"error: {path.name} could not be started ({e}).")
    if contained:
        RUNNING["client"] = proc
    # The loop writes the file. The tool is handed only the pipe, never the
    # file.
    fd = open_saved(name)
    # time.monotonic() is a clock that only goes forward.
    deadline = time.monotonic() + seconds if seconds else None
    first, last, total, stopped = read_output(proc.stdout, fd, CONTEXT["results_bytes"], deadline,
                                              limits["output_bytes"])
    if not stopped and deadline is not None:
        # The tool has closed its output. It should now exit. One that
        # lingers is stopped at the same time limit.
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            stopped = "time limit"
    if stopped:
        # Removing the container ends every process in it. Beside the loop
        # only the tool itself is ended, as at stage 4.
        if contained:
            stop_running_call()
        else:
            proc.kill()
    proc.stdout.close()
    exit_code = proc.wait()
    # On disk before the result is recorded.
    close_saved(fd)
    if contained and not stopped:
        # The client has ended. Ask Docker how the container ended: the
        # tool's exit code is Docker's to report.
        RUNNING["client"] = None
        exit_code, problem = container_ending(container)
        remove_container(container)
        RUNNING["container"] = None
        if problem:
            sandbox_failed(f"the container for {call_id} did not run: {problem}")
    first_line = first_line_of(stopped, exit_code, seconds, total)
    if stopped:
        exit_code = None
        print(f"loop.py: {call_id} stopped: {stopped}", file=sys.stderr, flush=True)
    # Show what is left of the allocation on this iteration, and take it away.
    shown, used = shown_result(first, last, total, name, RESULTS["left"], exit_code)
    RESULTS["left"] -= used
    return f"{first_line}\n{shown}", exit_code, total, stopped


# ---------------------------------------------------------------- who a tool runs as

# The loop writes the record, and the agent must never be able to change it.
# The same holds for the policy, the tools and the loop's own files.
#
# From this stage a mount keeps a tool from them: a tool has a container of
# its own, and what is not mounted in it is not there. The loop still runs
# as root in its own container and still starts every tool as another user,
# who has no special rights, for two reasons. A tool needs none. And one
# tool, ask_human, stays beside the loop, where file ownership is what keeps
# it out:
#
#   a tenant's working directory   belongs to the tool user
#   the records                    belong to root, closed to everyone else
#                                  (mode 600)
#   the saved output               belongs to root, open for reading
#   the loop, tools, policy files  belong to root
#   the Docker socket              belongs to root
#
# With TOOL_RUNNER not set, every tool runs beside the loop, and this is all
# there is, as at stage 4. It needs TOOL_USER set: without it a tool runs as
# the loop's own user, and nothing keeps it out.

def use_tool_user():
    """Check TOOL_USER and fill in AS_TOOL_USER. Called once, at startup.

    Stops the loop (exit 2) if the user cannot be used. The loop does not
    carry on with less protection than it was asked for.
    """
    if not TOOL_USER:
        return
    try:
        # The system's list of users: name, user id, group id.
        user = pwd.getpwnam(TOOL_USER)
    except KeyError:
        die(2, f"TOOL_USER is {TOOL_USER!r}, and there is no such user")
    # User id 0 is root, whatever the name. Tools run as root would have
    # every right the loop has.
    if user.pw_uid == 0:
        die(2, f"TOOL_USER is {TOOL_USER!r}, which is root. Tools must run as a user with no special rights")
    # Only root may start a program as another user.
    if os.geteuid() != 0:
        die(2, f"TOOL_USER is set, so tools run as {TOOL_USER!r}. Only root can start them "
               f"as another user, and the loop is not running as root")
    # The arguments subprocess.run takes to start a program as that user:
    #   user, group       its user id and its group id
    #   extra_groups=[]   and no other group. Without this the tool would
    #                     keep root's groups.
    # open_work_dir() adds "env", the environment, once the tenant's working
    # directory is known.
    AS_TOOL_USER.update(user=user.pw_uid, group=user.pw_gid, extra_groups=[])


def open_work_dir():
    """Find the tenant's working directory, creating it if this is the
    tenant's first run, and make it the loop's own working directory.
    Returns True if this call created it. Stops the loop (exit 2) if the
    directory cannot be used.

    The loop is started in the working directory that every tenant shares:
    /work in the container, where a volume is mounted. A tenant's own
    directory is tenants/<tenant> inside it. A tool's container is given
    that one directory, as /work, and nothing else of the volume.
    """
    top = Path(os.getcwd())
    tenants = top / "tenants"
    work = tenants / TENANT
    owner = AS_TOOL_USER.get("user", os.geteuid())
    try:
        try:
            os.mkdir(tenants)
            os.chmod(tenants, 0o755)
        except FileExistsError:
            pass
        # os.lstat looks at the name itself and does not follow a link. The
        # loop made tenants/, so it must be a real directory of the loop's
        # own. Anything else was put there by someone else, and the loop,
        # which may be root, would be creating files wherever it led.
        about = os.lstat(tenants)
        if not stat.S_ISDIR(about.st_mode) or about.st_uid != os.geteuid():
            die(2, f"{tenants} is not a directory of the loop's own. In a container, start from a "
                   f"new volume: ./reset.sh")
        try:
            os.mkdir(work)
            created = True
            # Give the new directory to the user who runs the tools.
            os.chown(work, owner, AS_TOOL_USER.get("group", os.getegid()))
            os.chmod(work, 0o755)
        except FileExistsError:
            created = False
        about = os.lstat(work)
        # Tools work in this directory, so it must be theirs. Otherwise
        # every write by a tool would fail in the middle of a run.
        if not stat.S_ISDIR(about.st_mode) or about.st_uid != owner:
            whose = f"the user {TOOL_USER!r}, who runs the tools" if TOOL_USER else "the user who runs the loop"
            die(2, f"the tenant's working directory {work} does not belong to {whose}. In a container, "
                   f"start from a new volume: ./reset.sh")
        os.chdir(work)
    except OSError as e:
        die(2, f"the tenant's working directory {work} could not be used ({e.strerror or e})")
    here = os.path.realpath(os.getcwd())
    # A tool beside the loop sees the directory where the loop does. A tool
    # in a container sees it as /work.
    SANDBOX.update(work_dir=here, seen_as=CONTAINER_WORK if SANDBOX["runner"] == "docker" else here,
                   subpath=f"tenants/{TENANT}")
    if AS_TOOL_USER:
        # The loop's environment, with HOME set to the working directory,
        # so a program that writes to its home directory writes there.
        AS_TOOL_USER["env"] = {**os.environ, "HOME": here, "USER": TOOL_USER, "LOGNAME": TOOL_USER}
    return created
