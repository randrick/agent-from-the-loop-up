# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
"""Stopping cleanly.

die() is what any file calls when the loop cannot go on: it stops a call
that is running in a container, discards a run that never started, prints
the reason and exits with the given code. The rest of this file is what
die() needs for that. A run whose record is open ends through end_run(),
in record.py, which does the same and records the ending too, unless the
record or a saved file is itself what failed.

loop.py is the program. Start there.
"""
import os
import subprocess
import sys

from state import RECORD, RUN, RUNNING


def die(code, message):
    """Print an error on standard error, where it stays apart from the answer,
    and stop with the given exit code. Used before the record is open, and
    when the record or a saved file itself fails. Otherwise, once the record
    is open, a run ends through end_run(), which records the ending. A call
    that is running in a container is stopped first, so no container
    outlives the loop."""
    stop_running_call()
    discard_new_run()
    print(f"loop.py: {message}", file=sys.stderr)
    sys.exit(code)


def remove_markers():
    """Remove the files the check at startup wrote, if any are left."""
    while RUN["markers"]:
        try:
            os.unlink(RUN["markers"].pop())
        except OSError:
            pass


def discard_new_run():
    """Remove the directory of a new run whose record was never created, so
    a run that never started leaves nothing behind. rmdir removes only an
    empty directory."""
    remove_markers()
    new, RUN["new_dir"] = RUN.get("new_dir"), None
    if new is None or RECORD["fd"] is not None:
        return
    for directory in (new / "output", new):
        try:
            os.rmdir(directory)
        except OSError:
            pass


def docker(arguments, wait=60):
    """Run the docker client with these arguments and wait for it. Returns
    (exit code, what it printed, what it printed on standard error). The
    exit code is None if the client could not be run or did not finish
    within wait seconds, and the third value then says which."""
    try:
        # start_new_session=True puts the client in a session of its own, so
        # a Ctrl-C at the terminal reaches the loop and not the client. The
        # loop then ends things in its own order.
        proc = subprocess.run(["docker", *arguments], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=wait, start_new_session=True)
    except subprocess.TimeoutExpired:
        return None, "", f"docker {arguments[0]} did not finish within {wait} seconds"
    except OSError as e:
        return None, "", f"the docker client could not be run ({e.strerror or e})"
    return (proc.returncode, proc.stdout.decode("utf-8", "replace").strip(),
            proc.stderr.decode("utf-8", "replace").strip())


def remove_container(name):
    """Remove a container, running or not, and with it every process in it.
    -f ends it first if it is running. A container that is already gone
    counts as removed."""
    docker(["rm", "-f", name])


def stop_running_call():
    """Stop the call that is running, if one is: end the docker client the
    loop started for it, wait for it, then remove the container by name.

    The order matters. A removal sent while the client was still starting
    the container could find nothing to remove, and the container would
    then start after the loop had gone.
    """
    client, name = RUNNING["client"], RUNNING["container"]
    RUNNING["client"] = None
    if client is not None:
        try:
            client.kill()
            client.wait()
        except OSError:
            pass
    if name is not None:
        remove_container(name)
        # Forgotten only now. A stop signal that arrives while the removal
        # is under way finds the name still here and removes it again.
        RUNNING["container"] = None
