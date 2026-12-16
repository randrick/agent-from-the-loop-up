# Reading the bash

A short guide to the bash used in this repo, for readers who are new to it. It covers what the code here uses and nothing more.

The bash files are `tools/run_command`, `tools/read_file`, `tools/search`, `tools/write_file`, `tools/ask_human` and `tests/live.sh`.

## Values

| You see | It means |
|---|---|
| `name=value` | Keep a value under a name. No spaces around the `=`. |
| `"$name"` | The value kept under `name`. The quotes keep it in one piece if it holds spaces. |
| `$1` | The first argument given to the script. `${1:-}` is the same, or nothing if there is none. |
| `"$@"` | All the arguments, each kept in one piece. |
| `$?` | The exit code of the last command. 0 means it worked. Anything else means it failed. |
| `${text//[[:space:]]/}` | The value of `text` with every space and tab removed. `//` replaces every match of the pattern with what follows the last `/`, here nothing. |
| `$(( 2 + 3 ))` | Arithmetic. The result takes the place of the expression. `$(( a > b ? a : b ))` gives `a` if it is the larger, else `b`. |
| `${NAME:-0}` | The value kept under `NAME`, or `0` if it is not set or is empty. |
| `${target#"$root"/}` | The value of `target` with the value of `root` and a slash removed from its front, if it starts with them. |
| `options=(-type f)` | A list, called an array: several values under one name. `options+=(-name "$name")` adds to it. `"${options[@]}"` is all of its values, each kept in one piece. |

## Running programs

| You see | It means |
|---|---|
| `name=$(command)` | Run the command and keep what it prints under `name`. |
| `a \| b` | Run `a` and give what it prints to `b` as input. |
| `a && b` | Run `b` only if `a` worked. |
| `a \|\| b` | Run `b` only if `a` failed. |
| `{ a; b; }` | Treat several commands as one. Often seen after `\|\|`. |
| `( a; b )` | Run the commands apart from the rest of the script. A `cd` inside does not change directory outside. |
| `exit 1` | Stop the script with that exit code. |
| `exit` | Stop the script with the exit code of the last command it ran. |
| `--` | Marks the end of a command's options, so a file name that starts with `-` is not taken for an option. |
| `read -r -p "Question? " answer` | Print the question, then read one line of input into `answer`. |
| `IFS= read -r line` | Read one line of input into `line`, exactly as typed. `-r` keeps backslashes, and `IFS=` keeps spaces at its start and end. `read` fails at the end of the input. |

## Input and output

Every program has three streams: standard input, standard output and standard error.

| You see | It means |
|---|---|
| `command <file` | Give the command that file as its input. |
| `command >file` | Send what the command prints to that file, replacing what was there. |
| `command 2>file` | Send its error output to that file. |
| `command 2>&1` | Send its error output to the same place as its ordinary output. |
| `echo text >&2` | Print on standard error, so the text stays apart from the ordinary output. |
| `</dev/null` | Give the command no input at all. `>/dev/null` throws its output away. |
| `command <<<"$text"` | Give the command that text as its input. |
| `cat <<'EOF'` ... `EOF` | Print the lines between the two markers exactly as they are. Any word can be the marker. |
| `/dev/tty` | The terminal the program was started from, whatever its input and output are. It cannot be opened when there is no terminal. |

## Tests

`if` runs a command and looks at whether it worked. `[[ ... ]]` is a command made for testing things.

```
if [[ -z $path ]]; then
    echo "path is empty"
fi
```

| You see | True when |
|---|---|
| `[[ -z $text ]]` | The text is empty. `[[ -n $text ]]` is the opposite: it is not empty. |
| `[[ $a != y && $a != Y ]]` | Both tests are true. |
| `[[ $a == $b ]]` | The two are the same text. `!=` is the opposite. |
| `[[ $text != "$root"/* ]]` | The text does not start with the value of `root` and a slash. On the right-hand side, `*` matches anything. |
| `[[ -e path ]]` | Something exists at that path. |
| `[[ -f path ]]` | It is an ordinary file. |
| `[[ -d path ]]` | It is a directory. |
| `[[ -x path ]]` | It exists and can be run. |
| `[[ ! ... ]]` | The test inside is false. |
| `[[ $n -eq 0 ]]` | The two numbers are equal. |
| `(( n > 1 ))` | The arithmetic inside is true. Names need no `$` here. `==`, `<`, `<=` and `\|\|` (or) work as in arithmetic. |
| `[[ $n =~ ^[0-9]+$ ]]` | The text matches the pattern on the right, a regular expression. This one is: digits and nothing else. |
| `if ! command; then` | The command failed. |

## Functions and housekeeping

| You see | It means |
|---|---|
| `name() { ... }` | A function: a named group of commands. It is run by writing `name`. |
| `local x=1` | Inside a function, a name that exists only there. |
| `for name in a b; do ... done` | Run the commands once for each word, with `name` set to that word. |
| `command -v docker` | Find a program by name. It fails if there is none. |
| `shift` | Drop the first argument. The second becomes `$1`. |
| `trap 'command' EXIT` | Run that command when the script ends, however it ends. |
| `set -u` | Treat the use of a name that was never set as an error. |
| `set -o pipefail` | A pipeline fails if any command in it fails. |

## Programs the scripts call

These are separate programs that the scripts start.

| Program | What it does here |
|---|---|
| `jq` | Reads and builds JSON. `jq -r '.path // empty'` prints the value of `path` as plain text, or nothing if there is none. |
| `realpath` | Turns a path into a full one, with every `..` and link followed. |
| `wc -c` | Counts bytes. |
| `mktemp` | Creates an empty file, or with `-d` a directory, under a name nothing else is using. |
| `mv`, `rm`, `mkdir -p`, `chmod`, `dirname` | Move, remove, create a directory, set permissions, and give the directory part of a path. |
| `cat` | Prints a file, or copies its input to its output. |
| `printf` | Prints text built from a pattern. `%s` is replaced by text and `%o` by a number in octal. `\n` starts a new line. |
| `sed`, `grep` | `sed` edits each line of text as it passes through. `grep` looks for lines that match. `grep -E` reads the pattern as an extended regular expression. |
| `awk` | Reads text a line at a time and runs a small program on each line. In that program `NR` is the number of the line, `$0` is the line, `length($0)` is how long it is and `substr($0, 1, n)` is its first `n` characters. A block that starts with `END` runs after the last line. `-v name=value` hands the program a value. |
| `find` | Lists the files under a directory. `-type f` keeps ordinary files, and `-name` keeps those whose name matches a pattern. `-print0` ends each name with a NUL character, which no file name can contain. |
| `sort`, `xargs`, `tr` | `sort` puts lines in order. `xargs` runs a command with the names it reads added to the end. `tr` swaps one character for another. With `-z` or `-0` the first two read names that end with NUL. |
| `test` | The same tests as `[[ ... ]]`, as a program. |
