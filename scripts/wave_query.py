"""Print VCD signal values at numbered clock cycles.

Cycle N is the Nth 0-to-1 change of the clock in the file. Each row holds the values
from just before that edge, which is what flops on this clock sample.
"""
import argparse
import re
import sys


def read_header(stream):
    """Return the timescale and, for each id code, its width and its (scope, name) paths."""
    scope, signals, timescale, item = [], {}, "", []
    for line in stream:
        for token in line.split():
            item.append(token)
            if token != "$end":
                continue
            kind, body = item[0], item[1:-1]
            item = []
            if kind == "$timescale":
                timescale = "".join(body)
            elif kind == "$scope":
                scope.append("".join(body[1:]).replace("\\", ""))
            elif kind == "$upscope":
                scope.pop()
            elif kind == "$var":
                width, code, name = int(body[1]), body[2], "".join(body[3:]).replace("\\", "")
                signals.setdefault(code, (width, []))[1].append([part for part in scope if part] + [name])
            elif kind == "$enddefinitions":
                return timescale, signals
    raise ValueError("no VCD header; convert an FST file with fst2vcd first")


def find(signals, query):
    """Return (id code, full path) for a full path or an unambiguous end of one."""
    wanted = "".join(query.replace("\\", "").split())  # spelled like the names from read_header
    exact, partial = {}, {}
    for code, (_, paths) in signals.items():
        for path in paths:
            for start in range(len(path)):
                name = ".".join(path[start:])
                if wanted in (name, re.sub(r"\[[-:\d]+\]$", "", name)):
                    (partial if start else exact).setdefault(code, ".".join(path))
    found = exact or partial
    if not found:
        raise ValueError(f"{query}: not in the waveform")
    if len(found) > 1:
        raise ValueError(f"{query}: ambiguous: {', '.join(sorted(found.values()))}")
    return next(iter(found.items()))


def changes(stream):
    """Yield (time, None, None) for each time step and (time, id code, value) for each change."""
    time, value, comment = 0, None, False
    for line in stream:
        for token in line.split():
            if comment:
                comment = token != "$end"
            elif value is not None:
                yield time, token, value
                value = None
            elif token[0] == "#":
                if int(token[1:]) != time:
                    time = int(token[1:])
                    yield time, None, None
            elif token[0] in "bBrRsS":
                value = token
            elif token[0] in "01xXzZ":
                yield time, token[1:], token[0]
            elif token == "$comment":
                comment = True
            elif token[0] != "$":
                raise ValueError(f"unexpected text in the waveform: {token[:40]}")


def expand(value, width):
    if value[0] in "rRsS":
        return value[1:] or '""'
    value = value.lstrip("bB").lower()
    return value.rjust(width, value[0] if value[0] in "xz" else "0")


def query(args):
    with open(args.vcd, errors="replace") as stream:
        timescale, signals = read_header(stream)
        clock = find(signals, args.clock)[0]
        if signals[clock][0] != 1:
            raise ValueError(f"{args.clock}: a clock must be one bit")
        chosen = [find(signals, name) for name in args.signals]
        codes = [code for code, _ in chosen]
        print("cycle", f"time[{timescale}]", *(path for _, path in chosen))
        now, before, cycle = {}, {}, 0
        for time, code, value in changes(stream):
            if code is None:
                before = dict(now)
            elif code == clock or code in codes:
                value = expand(value, signals[code][0])
                if code == clock and value == "1" and now.get(clock) == "0":
                    cycle += 1
                    if cycle >= args.first:
                        print(cycle, time, *(before.get(name, "?") for name in codes))
                    if cycle == args.last:
                        return
                now[code] = value
    message = f"the waveform has only {cycle} rising edges of {args.clock}"
    if cycle < args.first:
        raise ValueError(message)
    print(message, file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("vcd")
    parser.add_argument("clock")
    parser.add_argument("first", type=int, help="first cycle, from 1")
    parser.add_argument("last", type=int, help="last cycle")
    parser.add_argument("signals", nargs="+", metavar="signal",
                        help="full path such as tb.u_dut.o_valid, or an end of it that names one signal")
    args = parser.parse_args()
    if not 1 <= args.first <= args.last:
        parser.error("use 1 <= first <= last")
    try:
        query(args)
    except (OSError, ValueError, IndexError) as exc:
        sys.exit(f"wave_query: {exc}")
