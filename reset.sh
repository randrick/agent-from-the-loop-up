#!/usr/bin/env bash
# Pragmatic AI: An AI Agent From the Loop Up
# https://github.com/randrick/agent-from-the-loop-up
# Copyright (c) 2026 Ray Andrick
# SPDX-License-Identifier: MIT
# Provided as is, in the hope that it is useful, with no warranty. See LICENSE.
#
# Put things back to a clean start. This deletes the two Docker volumes that
# the README's commands use:
#
#   stage5          the working directory: every tenant's files
#   loop-up-state   the loop's state directory: every tenant's records
#
# After it, the next run starts the way the first one did, with an empty
# working directory and no tenants.
#
# If you mount volumes under other names (WORK_VOLUME, STATE_VOLUME), this
# script does not know them. Delete them yourself with "docker volume rm".
#
# This is a helper for trying the examples again from the beginning. It
# deletes everything in both volumes or nothing at all. It cannot pick out
# old runs and keep new ones.
#
# It leaves alone the loop-up image, the Ollama container and its models, and
# the volumes of other articles.
#
# Run it on your own machine, in the directory of this repo. It is not run
# inside the container.
#
# Usage:  ./reset.sh       show what would be deleted, and ask first
#         ./reset.sh -y    delete without asking
# Exit:   0 the volumes are gone, or there was nothing to delete, or you
#           answered no
#         1 docker was not found, or a volume could not be deleted (docker's
#           own message says why)
#         2 an argument this script does not know

# New to bash? docs/READING-BASH.md explains the syntax this file uses.

# -u: an unset variable is an error.
set -u

# The one option. ${1:-} is the first argument, or nothing if there is none.
ask=yes
if [[ ${1:-} == -y ]]; then
    ask=no
elif [[ -n ${1:-} ]]; then
    echo "usage: reset.sh [-y]" >&2
    exit 2
fi

# "command -v" finds a program by name. It fails if there is none.
if ! command -v docker >/dev/null 2>&1; then
    echo "reset.sh: docker was not found" >&2
    exit 1
fi

# What a volume holds, in words, for the list shown before deleting.
describe() {
    if [[ $1 == stage5 ]]; then
        echo "the working directory: every tenant's files"
    else
        echo "the loop's state: every tenant's records"
    fi
}

# Which of the two volumes exist. "docker volume inspect" fails for a volume
# that does not exist, and its output is not needed.
found=""
for volume in stage5 loop-up-state; do
    if docker volume inspect "$volume" >/dev/null 2>&1; then
        found="$found $volume"
    fi
done
if [[ -z $found ]]; then
    echo "Nothing to reset: neither volume exists."
    exit 0
fi

# Show what is about to go. $found is left without quotes on purpose, so the
# shell splits it back into one name for each turn of the loop.
echo "This deletes:"
for volume in $found; do
    echo "  $volume   $(describe "$volume")"
done

# Ask, unless -y was given. Only y or Y goes ahead.
if [[ $ask == yes ]]; then
    # "read -p" prints the question, then reads one line into "answer". With
    # no one to answer, answer stays empty, which counts as no.
    answer=""
    read -r -p "Delete? [y/N] " answer
    if [[ $answer != y && $answer != Y ]]; then
        echo "Nothing was deleted."
        exit 0
    fi
fi

# Delete each one. A volume that a container is still using cannot be
# deleted; docker says so, and the script goes on to the next and ends with
# exit code 1.
failed=no
for volume in $found; do
    if docker volume rm "$volume" >/dev/null; then
        echo "deleted $volume"
    else
        failed=yes
    fi
done
if [[ $failed == yes ]]; then
    echo "reset.sh: not everything was deleted. Stop any running loop, remove any container named loop-up-... that \"docker ps -a\" still lists, and try again." >&2
    exit 1
fi
