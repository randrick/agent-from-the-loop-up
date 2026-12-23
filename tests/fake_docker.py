#!/usr/bin/env python3
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""A stand-in for the docker command, for testing loop.py's sandbox with no
Docker.

The tests put it on the loop's PATH under the name docker. It understands
the commands the loop uses and no others:

  docker version --format ...        print the server's version
  docker image inspect ... NAME      succeed if the image exists
  docker volume inspect ... NAME     succeed if the volume exists
  docker info --format ...           print what the server can enforce
  docker create [options] IMAGE ...  note a container, and what it was given
  docker start -ai NAME              run its program, and wait for it
  docker container inspect ... NAME  print how the container ended
  docker rm -f NAME...               end a container's program and forget it
  docker ps -a --filter label=...    list the containers with a label

It keeps everything in the directory FAKE_DOCKER names:

  config.json    what this Docker is like. A test writes it. See DEFAULTS.
  log.jsonl      one line for every command line it was given, in order,
                 so a test can check exactly what the loop asked Docker for
  containers/    one file for each container

What it does not do is isolate anything. A "container" here is an ordinary
process, started in the directory its mounts lead to. So these tests check
the loop's side of the sandbox: what it asks for, in what order, and what it
does with the answers. Whether Docker then keeps a tool in is checked by the
tests that run against a real Docker.

A "volume" is a directory. config.json maps each volume's name to one. A
mount of one directory of a volume, volume-subpath, leads to that directory
inside it. A path in a container's command or environment that lies under a
mount's destination is rewritten to where the mount leads, so a program
that is told /work finds the directory the test gave the volume.
"""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

# New to Python? docs/READING-PYTHON.md explains the syntax this file uses.

# What config.json may hold, and the value of each when it is left out.
DEFAULTS = {
    # The server's version. None means Docker does not answer at all.
    "version": "28.1.1",
    "images": ["loop-up"],
    # {volume name: directory}.
    "volumes": {},
    # What the server says it can enforce, as "docker info" reports it.
    "info": {"MemoryLimit": True, "SwapLimit": True, "CpuCfsQuota": True, "PidsLimit": True},
    # How many containers may be created before "docker create" starts to
    # fail. None means it never fails.
    "creates_allowed": None,
    # If set, a started container ends this way, as Docker reports a
    # container it could not start: {"Status": "created", "Error": "..."}.
    "start_fails": None,
    # How many containers may be started before "start_fails" applies.
    "starts_allowed": 0,
}

# The options of "docker create" that take a value. Every other option the
# loop passes stands alone.
WITH_VALUE = ("--name", "--label", "--network", "--tmpfs", "--user", "--cap-drop", "--security-opt",
              "--workdir", "--entrypoint", "--mount", "--memory", "--memory-swap", "--cpus", "--pids-limit")

HOME = Path(os.environ["FAKE_DOCKER"])
CONTAINERS = HOME / "containers"


def fail(message, code=1):
    print(message, file=sys.stderr)
    sys.exit(code)


def config():
    try:
        given = json.loads((HOME / "config.json").read_text())
    except FileNotFoundError:
        given = {}
    return {**DEFAULTS, **given}


def load(name):
    try:
        return json.loads((CONTAINERS / f"{name}.json").read_text())
    except FileNotFoundError:
        fail(f"Error response from daemon: No such container: {name}")


def store(name, container):
    # Write a new file and move it into place, so a reader never finds half
    # a file.
    temp = CONTAINERS / f".{name}.{os.getpid()}"
    temp.write_text(json.dumps(container))
    os.replace(temp, CONTAINERS / f"{name}.json")


def create(arguments, settings):
    options, n = {}, 0
    flags = []
    while n < len(arguments) and arguments[n].startswith("-"):
        if arguments[n] in WITH_VALUE:
            # --mount and --label may be given more than once.
            options.setdefault(arguments[n], []).append(arguments[n + 1])
            n += 2
        else:
            flags.append(arguments[n])
            n += 1
    image, command = arguments[n], arguments[n + 1:]
    name = options["--name"][0]
    # Count the creates, for "creates_allowed".
    count = HOME / "created"
    made = int(count.read_text()) if count.exists() else 0
    count.write_text(str(made + 1))
    if settings["creates_allowed"] is not None and made >= settings["creates_allowed"]:
        fail("Error response from daemon: the fake was told to fail this create")
    if image not in settings["images"]:
        fail(f"Unable to find image '{image}:latest' locally")
    if (CONTAINERS / f"{name}.json").exists():
        fail(f'Error response from daemon: Conflict. The container name "/{name}" is already in use')
    mounts = []
    for text in options.get("--mount", []):
        # type=volume,src=NAME,dst=/work,volume-subpath=tenants/demo,readonly
        parts = dict(part.split("=", 1) if "=" in part else (part, True) for part in text.split(","))
        if parts["src"] not in settings["volumes"]:
            fail(f"Error response from daemon: no such volume: {parts['src']}")
        mounts.append(parts)
    store(name, {"name": name, "labels": options.get("--label", []), "flags": flags, "options": options,
                 "image": image, "command": command, "mounts": mounts,
                 "State": {"Status": "created", "ExitCode": 0, "Error": ""}})
    print("f" * 64)


def start(name, settings):
    container = load(name)
    count = HOME / "started"
    begun = int(count.read_text()) if count.exists() else 0
    count.write_text(str(begun + 1))
    if settings["start_fails"] and begun >= settings["starts_allowed"]:
        container["State"] = {"Status": "created", "ExitCode": 128, "Error": settings["start_fails"]}
        store(name, container)
        fail(f"Error response from daemon: {settings['start_fails']}")
    # Where each mount leads: the volume's directory, then the subpath.
    leads = {}
    for mount in container["mounts"]:
        host = os.path.join(settings["volumes"][mount["src"]], mount.get("volume-subpath", ""))
        if not os.path.isdir(host):
            error = f"cannot access path {host}: subpath not found"
            container["State"] = {"Status": "created", "ExitCode": 128, "Error": error}
            store(name, container)
            fail(f"Error response from daemon: {error}")
        leads[mount["dst"]] = host.rstrip("/")

    def on_the_host(text):
        """A path under a mount's destination, as the path it leads to. Also
        for NAME=/path, as an environment value is written."""
        before, eq, value = text.partition("=")
        if eq and not before.startswith("/"):
            return f"{before}={on_the_host(value)}"
        for inside, host in leads.items():
            if text == inside or text.startswith(inside + "/"):
                return host + text[len(inside):]
        return text

    workdir = container["options"].get("--workdir", ["/"])[0]
    where = on_the_host(workdir)
    program = container["options"]["--entrypoint"] + [on_the_host(a) for a in container["command"]]
    # A session of its own, so that "docker rm -f" can end everything the
    # program started, as removing a real container does.
    proc = subprocess.Popen(program, cwd=where if os.path.isdir(where) else "/", start_new_session=True)
    container["State"] = {"Status": "running", "ExitCode": 0, "Error": "", "Pid": proc.pid}
    store(name, container)
    code = proc.wait()
    # A container ends when its first program does, and everything the
    # program started ends with it.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    if code < 0:
        code = 128 - code  # ended by a signal: 128 plus its number
    try:
        container = json.loads((CONTAINERS / f"{name}.json").read_text())
    except FileNotFoundError:
        sys.exit(code)  # removed while it ran
    container["State"] = {"Status": "exited", "ExitCode": code, "Error": ""}
    store(name, container)
    sys.exit(code)


def remove(names):
    code = 0
    for name in names:
        path = CONTAINERS / f"{name}.json"
        try:
            container = json.loads(path.read_text())
        except FileNotFoundError:
            print(f"Error response from daemon: No such container: {name}", file=sys.stderr)
            code = 1
            continue
        pid = container["State"].get("Pid")
        if container["State"]["Status"] == "running" and pid:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
        path.unlink()
        print(name)
    sys.exit(code)


def main():
    arguments = sys.argv[1:]
    CONTAINERS.mkdir(exist_ok=True)
    # One write for the whole line, to a file opened for appending, so two
    # commands at once cannot mix their lines.
    with open(HOME / "log.jsonl", "a") as log:
        log.write(json.dumps(arguments) + "\n")
    settings = config()
    if settings["version"] is None:
        fail("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?")
    command = arguments[0]
    if command == "version":
        print(settings["version"])
    elif arguments[:2] == ["image", "inspect"]:
        if arguments[-1] not in settings["images"]:
            fail(f"Error response from daemon: No such image: {arguments[-1]}")
        print("sha256:" + "0" * 64)
    elif arguments[:2] == ["volume", "inspect"]:
        if arguments[-1] not in settings["volumes"]:
            fail(f"Error response from daemon: get {arguments[-1]}: no such volume")
        print(arguments[-1])
    elif command == "info":
        print(json.dumps(settings["info"]))
    elif command == "create":
        create(arguments[1:], settings)
    elif command == "start":
        start(arguments[-1], settings)
    elif arguments[:2] == ["container", "inspect"]:
        print(json.dumps(load(arguments[-1])["State"]))
    elif command == "rm":
        remove([a for a in arguments[1:] if not a.startswith("-")])
    elif command == "ps":
        label = arguments[arguments.index("--filter") + 1].removeprefix("label=")
        for path in sorted(CONTAINERS.glob("*.json")):
            container = json.loads(path.read_text())
            if label in container["labels"]:
                print(container["name"])
    else:
        fail(f"fake_docker: no stand-in for: docker {' '.join(arguments)}", 64)


if __name__ == "__main__":
    main()
