# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
#
# A throwaway place to run loop.py. The model's tool calls run inside this
# container, so the only files they can touch are the container's and the two
# volumes mounted in it: the working directory at /work and the state
# directory at /opt/loop-up/state, beside the loop. The network is not
# restricted. The model runs outside, behind an OpenAI-style API.
#
# The image does not contain /opt/loop-up/state, on purpose. The loop keeps its
# record there and refuses to start if the directory is missing. So it exists
# only when a volume is mounted there, and a forgotten volume stops the loop
# before a run whose record would vanish with the container.
#
# On a Linux machine, loop.py could run directly on the host. It runs in a
# container here for two reasons:
# - Readers can try the examples without a Linux machine.
# - The container is still the only thing that limits what a call can do once
#   it runs. The policy asks you before every run_command call, but on the
#   host a call you approve runs with your own rights. Asked to "clean
#   up my home directory", a model could ask for rm -rf ~ by mistake, and a
#   tired yes would run it. On the host, that deletes your files. In here, it
#   runs as a user with no special rights and deletes the container's
#   working files.
#
# Reading this file
#
# A Dockerfile is a recipe for a container image. Each instruction adds to it:
#
#   FROM         the image to start from
#   RUN          run a command while the image is being built
#   COPY         copy files from this repo into the image
#   ENV          set an environment variable for everything that runs in it
#   WORKDIR      the directory a container starts in
#   ENTRYPOINT   the program a container runs

FROM debian:13-slim

# python3 runs the loop, edit_file and the tests, and sends the loop's
# requests with its own HTTP client. bash and jq run the other tools, with
# awk, grep and find, which the base image already has.
# ca-certificates lets the loop reach an LLM service over HTTPS.
# "&&" runs the next command only if the one before it worked.
# --no-install-recommends leaves out optional extras. Removing the package
# lists at the end keeps the image small.
RUN apt-get update \
 && apt-get install -y --no-install-recommends bash ca-certificates jq python3 \
 && rm -rf /var/lib/apt/lists/*

# The loop, its tools, its policies and its instruction for a summary, side
# by side, as in the repo. The loop finds its tools and policy.json beside
# it, through the link below, and the instruction beside policy.json.
# --chmod=755 makes the copied files executable. "ln -s" makes
# /usr/local/bin/loop.py a link to the real file, so loop.py can be run by
# name from anywhere.
COPY --chmod=755 loop.py /opt/loop-up/loop.py
COPY --chmod=755 tools /opt/loop-up/tools
COPY --chmod=644 policy.json policy-example.json policy-reports.json summary-instruction.txt /opt/loop-up/
# Each tenant's own policy, if it has one: tenants/<tenant>/policy.json, beside
# the project's policy.json. To give a tenant a policy, add its file and build
# the image again.
COPY tenants /opt/loop-up/tenants
# The folder of reports the README's example works on. The README copies it
# into the working directory before the run.
COPY examples/reports /opt/loop-up/examples/reports
# Any user may read the reports, whatever modes the files had where the image
# was built. X gives the directories their x and leaves the files without it.
RUN chmod -R a+rX /opt/loop-up/examples
# reset.sh is for your own machine, not the container. It is copied in only
# so that the tests can check it, against a stand-in for docker.
COPY --chmod=755 reset.sh /opt/loop-up/reset.sh
RUN ln -s /opt/loop-up/loop.py /usr/local/bin/loop.py

# The tests, so they can run in the same container as the loop (see the README).
COPY --chmod=755 tests /tests

# The default address of the LLM. Docker Desktop (macOS, Windows) makes the
# name host.docker.internal point at your own machine, where Ollama listens.
# Linux has no such name. On Linux, follow the README: its "docker run"
# command passes LLM_BASE_URL, which replaces this default.
ENV LLM_BASE_URL=http://host.docker.internal:11434/v1

# The user the tools run as. The loop itself runs as root and starts every
# tool as this user, who has no special rights. Everything copied in above
# belongs to root, so a tool can read the loop, the tools and the policies
# and cannot change them. In the state directory this user can read the
# saved output of each run's calls. The records are closed to it, and it can
# change nothing there.
#   useradd            add a user to the image
#   --no-create-home   make no home directory for it
#   --home-dir /work   its home is the working directory
# /work is made here and given to that user ("chown"). A new volume mounted
# at /work takes over that ownership, so the tools can write there.
RUN useradd --no-create-home --home-dir /work --shell /bin/bash tool \
 && mkdir /work \
 && chown tool:tool /work
ENV TOOL_USER=tool

# A container starts in /work, where the README mounts a volume, and runs
# loop.py. Whatever follows the image name on the "docker run" line is passed
# to loop.py as its request.
WORKDIR /work
ENTRYPOINT ["loop.py"]
