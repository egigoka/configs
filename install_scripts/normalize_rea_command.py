#!/usr/bin/env python3
"""Rewrite registered REA commands to the bare `rea` command.

`rea setup` records absolute paths, optionally run through an absolute node.
These config files are shared across hosts, so PATH must resolve the command.
"""
import re
import sys

REA = r'"(?:/[^"\n]*/)?rea"'
NODE = r'"(?:/[^"\n]*/)?node"'


def normalize(text):
    text = re.sub(
        rf'^command = {NODE}\nargs = \[\s*{REA},\s*',
        'command = "rea"\nargs = [',
        text,
        flags=re.MULTILINE,
    )
    text = re.sub(rf'{NODE},(\s*){REA},\s*', r'"rea",\1', text)
    return re.sub(r'"/[^"\n]*/rea"', '"rea"', text)


def main(paths):
    for path in paths:
        try:
            with open(path) as source:
                text = source.read()
        except FileNotFoundError:
            continue
        fixed = normalize(text)
        if fixed != text:
            with open(path, "w") as target:
                target.write(fixed)


if __name__ == "__main__":
    main(sys.argv[1:])
