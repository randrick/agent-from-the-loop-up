# Reading the Python

A short guide to the Python used in this repo, for readers who are new to it. It covers what the code here uses and nothing more.

The Python files are `loop.py` and the nine files beside it that it uses (`config.py`, `state.py`, `shutdown.py`, `record.py`, `model.py`, `context.py`, `sandbox.py`, `tool_schema.py` and `policy.py`), `tools/edit_file`, `tests/test_loop.py`, `tests/fake_llm.py` and `tests/fake_docker.py`.

## Values

| You see | It means |
|---|---|
| `name = value` | Keep a value under a name. |
| `"text"` or `'text'` | A piece of text, called a string. |
| `f"exit {code}"` | Text with the value of `code` put in. `{name!r}` puts it in with quotes, as Python would write it. |
| `{"key": value}` | A dictionary: values looked up by key. A JSON object becomes a dictionary. |
| `[a, b, c]` | A list. A JSON array becomes a list. |
| `(a, b)` | A fixed group of values, called a tuple. |
| `None`, `True`, `False` | Nothing, yes and no. |
| `a, b = x, y` | Two assignments at once. |

## Looking inside values

| You see | It means |
|---|---|
| `d["key"]` | The value for that key. It is an error if the key is missing. |
| `d.get("key")` | The value for that key, or `None` if it is missing. `d.get("key", x)` gives `x` when it is missing. |
| `items[0]` | The first item of a list. `items[-1]` is the last. |
| `text[-500:]` | The last 500 characters. `text[:500]` is the first 500, and `items[1:]` is every item but the first. |
| `x in items` | True if `x` is one of the items, or one of a dictionary's keys. |
| `d.items()` | The dictionary's keys and values, in pairs. |
| `isinstance(v, str)` | True if `v` is text. `dict`, `list`, `int` and `bool` are tested the same way. |
| `{**d, "key": value}` | A copy of dictionary `d` with one value replaced or added. `{**a, **b}` is `a` with everything in `b` laid over it. |
| `dict(a=1, b=2)` | Another way to write `{"a": 1, "b": 2}`. `d.update(a=1)` sets values in a dictionary that is already there. |
| `["docker", *arguments]` | A new list: `"docker"`, then every item of the list `arguments`. |
| `b"text"`, `bytearray()` | Bytes: what a file or a pipe really holds. `text.encode()` turns text into bytes and `data.decode()` turns bytes into text. A `bytearray` is bytes that can be added to. |
| `min(a, b)`, `max(a, b)`, `sum(...)`, `len(x)` | The smaller, the larger, the total, and how many. |
| `set(d)` | A dictionary's keys, as a set, which can be compared with another set such as `{"rules"}`. |
| `text.strip().lower()` | The text with spaces removed from both ends, in small letters. `startswith` and `isdigit` test text the same way. |

## Doing things

| You see | It means |
|---|---|
| `def name(a, b):` | A function. The indented lines under it are what it does. |
| `"""text"""` | Under a `def`, a description of what the function does. |
| `return value` | End the function and hand back a value. `return a, b` hands back two. |
| `if ...:` / `elif ...:` / `else:` | Do the first indented block whose condition is true. |
| `not`, `and`, `or` | Combine conditions. `a or b` also gives `b` when `a` is empty. |
| `for x in items:` | Do the indented block once for each item. |
| `while True:` | Do the indented block again and again, until a `return` or `break`. |
| `continue` | Go straight to the next pass of the loop. `break` leaves the loop. |
| `for ...:` then `else:` | The `else` block runs when the loop ended without a `break`. |
| `[f(x) for x in items]` | A new list holding `f(x)` for each item. |
| `any(test(x) for x in items)` | True if the test is true for at least one item. |
| `for n, x in enumerate(items, 1):` | Go through the items, with `n` counting them from 1. |
| `lambda: f(x)` | A small function with no name, written where it is used. |
| a `def` inside a `def` | A function that exists only inside the outer one, and can use the outer one's names. |
| `def name(a, **fields):` | A function that also takes any named arguments. They arrive together as the dictionary `fields`, so `name(1, iteration=2)` gives `fields` as `{"iteration": 2}`. |
| `while not f(x):` | Do the indented block again and again, until `f(x)` is true. |
| `a \| b` | Between numbers, combine their bits. The loop uses it to join the options for opening a file, such as `os.O_WRONLY \| os.O_APPEND`. |
| `0o700` | A number written in base 8, the way file permissions are written. `0xC0` is a number written in base 16. |
| `a & b` | Between numbers, keep only the bits both have. The loop uses it to look at part of a byte, or at one bit of a file's mode. |
| `x if test else y` | `x` when the test is true, otherwise `y`. |
| `{f(x) for x in items}` | A new set holding `f(x)` for each item. With `key: value` inside the braces it builds a dictionary. |

## When things go wrong

| You see | It means |
|---|---|
| `try:` / `except E:` | Do the first block. If it fails with error `E`, do the second block and carry on. |
| `finally:` | Do this block afterwards, whether or not anything failed. |
| `raise` | Report an error to whoever called this code. |
| `with open(path) as f:` | Open a file, use it as `f`, and close it when the block ends, even if something fails. |
| `sys.exit(1)` | Stop the program with that exit code. |

## Classes

The tests and the fake LLM use classes. A class groups functions that share data.

| You see | It means |
|---|---|
| `class Name(Base):` | A class built on another one, which it extends. |
| `def method(self):` | A function that belongs to the class. `self` is the object it is working on. |
| `self.work` | A value kept on that object. |

## Using another file

| You see | It means |
|---|---|
| `import json` | Make a part of Python's standard library usable in this file, as `json.loads(...)`. |
| `from config import TENANT` | Take the name `TENANT` from the file `config.py` beside this one, to use here as if it were written here. Python runs `config.py` once, the first time any file asks for it, and every file that asks gets the same `TENANT`. |
| `from record import (end_run, record)` | The same, for several names. The brackets let the list run over more than one line. |

## The last two lines of a program

```
if __name__ == "__main__":
    main()
```

Run `main()` when the file is run as a program. The lines are skipped when another file loads this one to use its functions.

## Parts of the standard library

These come with Python. Nothing is installed.

| Module | What it does here |
|---|---|
| `json` | `json.loads` turns JSON text into dictionaries and lists. `json.dumps` turns them back into text. |
| `subprocess` | Asks the operating system to start a program, and collects its output and exit code. |
| `urllib` | Sends a request to a web address and reads the response. |
| `os`, `sys` | The environment, files and paths, the program's arguments and its three streams. |
| `pathlib` | File paths as objects, such as `Path(__file__).parent`. |
| `os.open`, `os.write`, `os.close` | Open a file and get its file descriptor, a number the operating system uses for an open file; write bytes to it; close it. The loop uses them for the terminal and for the record. |
| `os.mkdir`, `os.fsync` | Create one directory. Ask the operating system to put a file on disk, and wait until it has. |
| `time`, `datetime` | The time now, and how long something took. |
| `traceback` | The text Python prints when a program fails. |
| `resource`, `signal` | Limits on a process, and signals sent to one. The tests use them to cut a write short and to send the loop Ctrl-C. |
| `fcntl`, `termios` | Control a terminal. The tests use them to give the loop a pseudo-terminal of its own. `fcntl.flock` is a lock on an open file: the loop holds one on the record of the run it is making. |
| `tempfile` | Creates temporary files and directories. `TemporaryFile()` is a file with no name that is gone when it is closed. |
| `os.chmod`, `os.fchmod`, `os.stat` | Set a file's mode, by path or by file descriptor. Read its mode, owner and size. |
| `re`, `shutil` | Find text with a regular expression. Copy and remove files and directories. The loop uses `re` to check the form of a run id and of a version number. |
| `select` | Waits until a pipe has something to read, or until a given time has passed. The loop uses it to hold a tool to its time limit. |
| `stat`, `pwd` | Tell a directory from a link or a file. Look a user up by name. |
| `unittest` | Runs the tests. |
| `http.server`, `threading` | A small web server and a way to run it in the background, used by the fake LLM. |
