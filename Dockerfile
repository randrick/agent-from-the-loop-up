# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
#
# A throwaway place to run loop.py. The model's tool calls run inside this
# container, so the only files they can touch are the container's and the one
# volume mounted at /work. The network is not restricted. The model runs
# outside, behind an OpenAI-style API.
#
# On a Linux machine, loop.py could run directly on the host. It runs in a
# container here for two reasons:
# - Readers can try the examples without a Linux machine.
# - The container is still the only thing that limits what a call can do once
#   it runs. The policy asks you before every run_command call, but a call you
#   approve runs with the rights of whoever started the loop. Asked to "clean
#   up my home directory", a model could ask for rm -rf ~ by mistake, and a
#   tired yes would run it. On the host, that deletes your files. In here, it
#   deletes the container's.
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
# requests with its own HTTP client. bash and jq run the other tools.
# ca-certificates lets the loop reach an LLM service over HTTPS.
# "&&" runs the next command only if the one before it worked.
# --no-install-recommends leaves out optional extras. Removing the package
# lists at the end keeps the image small.
RUN apt-get update \
 && apt-get install -y --no-install-recommends bash ca-certificates jq python3 \
 && rm -rf /var/lib/apt/lists/*

# The loop, its tools and its policies, side by side, as in the repo. The
# loop finds its tools and policy.json beside it, through the link below.
# --chmod=755 makes the copied files executable. "ln -s" makes
# /usr/local/bin/loop.py a link to the real file, so loop.py can be run by
# name from anywhere.
COPY --chmod=755 loop.py /opt/loop-up/loop.py
COPY --chmod=755 tools /opt/loop-up/tools
COPY --chmod=644 policy.json policy-example.json /opt/loop-up/
RUN ln -s /opt/loop-up/loop.py /usr/local/bin/loop.py

# The tests, so they can run in the same container as the loop (see the README).
COPY --chmod=755 tests /tests

# The default address of the LLM. Docker Desktop (macOS, Windows) makes the
# name host.docker.internal point at your own machine, where Ollama listens.
# Linux has no such name. On Linux, follow the README: its "docker run"
# command passes LLM_BASE_URL, which replaces this default.
ENV LLM_BASE_URL=http://host.docker.internal:11434/v1

# A container starts in /work, where the README mounts a volume, and runs
# loop.py. Whatever follows the image name on the "docker run" line is passed
# to loop.py as its request.
WORKDIR /work
ENTRYPOINT ["loop.py"]
