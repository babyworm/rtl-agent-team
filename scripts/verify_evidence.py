#!/usr/bin/env python3
# rat-version: 1.0.10
"""Content-bound simulation evidence; a zero exit alone is not a functional PASS."""

from __future__ import annotations

import argparse
import fcntl
from fractions import Fraction
import hashlib
import functools
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import sys
import tempfile
import time
import uuid


PASS_PATTERN = r"(?im)^[^\S\n]*(?:RAT_SIM_PASS|ALL TESTS PASSED|TESTS? PASSED|PASS)(?:\b|:)"
FAIL_PATTERN = r"(?im)(?:^[^\S\n]*(?:#\s*)?\[?(?:FATAL|FAIL(?:ED|URE|URES)?)\b|%Error(?=[:-])|\bERROR\s*:|\*[EF],|assertion[^\n]*failed|\bFAIL(?:ED|URES?)?\s*[=:]\s*[1-9]\d*)"
# An explicit failed test that FAIL_PATTERN does not see: "[TB] FAIL: o_c", "*** 2 TEST(S) FAILED ***", "seed 3: TEST FAILED".
# A line is read at its start, after a leading time, after each colon and after each bracket tag; see failed_test().
BRACKET_TAG = re.compile(r"\[[^\[\]]*\]")
LINE_PART = re.compile(r"(?:^(?:[\W_]*\d+(?:\.\d+)? ?[fpnum]?s\b)?|:)[\W_]*")
FAILED_TEST = re.compile(r"""
    (?: (?: some | all | [1-9]\d* (?: \ ?(?:of|/)\ ?\d+ )? ) \  )?          # how many
    (?: tests? (?: \(s\) | \ cases? )? | result | simulation | regression ) (?: \ result )?
    (?: (?<!s) [ ]\#?\d+ | :?\ [1-9]\d* )?  [\W_]{0,40} (?: (?:has|have)\  )? (?: failed | (?-i:FAIL) ) \b""", re.I | re.X)
FAILED_WORD = re.compile(r"(?:fail(?:ed)?|fatal)\b", re.I)
# "Test reset: FAILED", "fifo_test .... FAIL", but not "expected: FAIL" and not a quoted source line.
CLOSING_FAIL = re.compile(r"[:.=-] ?FAIL(?:ED)?[ *!.#=<>:-]*$")
EXPECTED_FAIL = re.compile(r"\b(?:exp|expect\w*(?: \w+)?|resp(?:onse)?) ?[:=]? ?FAIL|state ?= ?FAIL", re.I)
# "9 passed, 3 failed"
SOME_PASSED = re.compile(r"\b\d+ (?:(?:tests?|checks?|cases?|vectors?) )?passed\b", re.I)
SOME_FAILED = re.compile(r"\b0*[1-9]\d* (?:(?:tests?|checks?|cases?|vectors?) )?failed\b(?! \(?(?:as )?expected\b(?! \d)| ?[:=] ?\d| 0(?:$| ?[^\w\s]| \w+ ?[:=]? ?\d))", re.I)
# What may follow in a line that reports no failure: the tested path, or a zero count and nothing but other counts.
TESTED_PATH = re.compile(r"-[a-z]|\W{0,3}as expected(?! \w| ?=| ?: ?[\d'])| path\W{0,9}(?:ok|passed)\b", re.I)
ZERO_FAILED = re.compile(r"(?: (?:tests|checks|(?:(?:test|check) )?count|total|list)){0,2}\W{0,40}(?:0|none|empty)\b(?: ?(?:(?:out )?of|/) ?\d+\b)?"
                         r"(?: ?\(?0(?:\.0+)? ?%)?", re.I)
OTHER_COUNT = re.compile(r"\b(?:(?:total|tests|checks) )?(?:(?:pass(?:ed)?|skip(?:ped)?|total|tests|checks|warnings?) ?[:=] ?\d+"
                         r"|(?:fail(?:ed|ures)?|errors?) ?[:=] ?0|\d+ (?:passed|skipped|total))\b", re.I)
# What may follow the zero of a counter such as "Failed: 0" or "Tests failed: 0". "TEST FAILED: 0 ..." is a headline, not a counter.
COUNTER_END = re.compile(r"(?: (?:tests?|checks?|vectors?|cases?))?(?:$| ?[^\w\s]| (?:at|in|after|with)\b| \w+ ?[:=])"
                         r"| (?:ok|pass(?:ed)?)\W*$| passed \d| (?:\d+ tests|all) passed\b", re.I)
NOT_ZERO = re.compile(r"\b(?:expected|exp|got|actual|received|should|want(?:ed)?|(?:ref|golden|dut|rtl)(?= ?[:=]? ?[\d']))\b|!=|<>"
                      r"|(?<![a-z])(?:mismatch\w*|err(?:ors?)?|error_?(?:count|cnt)|fatal|timeouts|fail\w*) ?[:=] ?0*[1-9]"
                      r"|\b0*[1-9]\d* (?:\w+ )?(?:mismatch\w*|errors?|fail\w*)\b|\b(?-i:FAIL(?:ED)?)\b(?! ?[:=]? ?0\b)", re.I)
# "MISMATCH o_c: expected 8'h05, got 6"
VALUE = r"(?:_\w+| value)?[\s:=\[(]{1,3}(-?(?:\d*'s?[hdbo])?[0-9a-fxz_.]+)\b"
EXPECTED = re.compile(r"\b(?:expected|expect|exp|golden|ref)" + VALUE, re.I)
ACTUAL = re.compile(r"\b(?:actual|act|got|received|rtl|dut)" + VALUE, re.I)
RADIX = re.compile(r"(?:\d*'s?([hdbo])|(0x))?0*")
BASES = {"h": 16, "d": 10, "b": 2, "o": 8}
# Text that a tool or make echoes: $display("..."), `uvm_error("SB", "..."), echo "...", or a compiler excerpt "  5 | ...".
SOURCE_LINE = re.compile(r"""\(\s*(?:\w+\s*,\s*)?[fr]?"|\b(?:echo|printf|grep)(?:\ +-\w+)?\ +["']|^\s*\d+\ \|""", re.X)
STRING = re.compile(r'(?<!\\)"(?:\\.|[^"\\])*"' r"|(?<!\w)'[^']*'")
INTENDED = re.compile(r"inject\w* mismatch|(?<![a-z])mismatch[a-z]* inject|(?<![a-z])mismatch[a-z]* (?:detected |found |seen )?as expected", re.I)
# A completion line must cover the whole run: "PASS: 12 checks", not "PASS: reset" and not "RAT_SIM_PASS checks=0".
COUNTED = r"(?:tests?|checks?|vectors?|cases?|comparisons?|transactions?|samples?)"
DONE = r"(?: (?:run|done|executed|performed|completed|passed))?"
# Counts of something other than finished checks: "0 checks failed", "outstanding transactions=0", "0 samples dropped".
NOT_CHECKS = r"(?:(?:fail|mismatch|differ)[a-z]*|errors?|skipped|dropped|lost|outstanding|pending)"
NO_FAILURES = re.compile(rf"\b{NOT_CHECKS}[ _]\w+ ?[:=] ?0\b|\b0(?: ?(?:of|/) ?\d+)? (?:\w+ )?{NOT_CHECKS}\b(?! ?[:=])", re.I)
CHECK_COUNT = re.compile(rf"^\W{{0,5}}(\d+)(?:/\d+)?(?= ?(?:$|[^\w\s./]| \w+ ?[:=]))"  # PASS=0 FAIL=0
                         rf"|(?:\b|_){COUNTED}{DONE} ?[:=] ?(\w+)|(?<!test )\b(\d+)(?: ?(?:of|/) ?\d+)? {COUNTED}\b(?! ?[:=])", re.I)
CHECK_TOTAL = re.compile(rf"(?im)^[^\w\n]{{0,9}}(?:total )?(?:tests|checks|comparisons){DONE}\s*[:=]\s*(\d+)[^\w\n]*$")
PASS_SUMMARY = re.compile(r"rate ?[:=] ?100(?:\.0+)? ?%$|\W*(?:$|\d|tb_|\w+_tb\b|(?:all|total|simulation|testbench)\b)"
                          r"|.*\b(?:(?:no|0) (?:errors?|mismatch\w*|failures?)|errors?\s*[:=]\s*0)\b", re.I)
CHECK_POINT = re.compile(r"RAT_CHECK_POINT ([A-Za-z0-9_.:\[\]-]+) ([0-9]+) ([0-9]+)")


def check_point_error(line: str) -> str:
    if not line.startswith("RAT_CHECK_POINT"):
        return ""
    record = CHECK_POINT.fullmatch(line)
    if not record:
        return f"malformed check record: {line}"
    if record[3].strip("0"):
        return f"{record[1]}: {record[3]} failed checks"
    return ""


def log_has_failed_point(lines) -> bool:
    return any(check_point_error(line.strip().removeprefix("# ")) for line in lines)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


HDL_SUFFIXES = (".sv", ".svh", ".v", ".vh")
# Escaped identifiers (\name ending at whitespace) may contain // or /*; keep them opaque.
HDL_SPLIT = re.compile(r'(\\\S+|"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/|\s+)', re.S)
# Tool directives live in comments, so a pragma edit is still a source change. Underscores
# count as boundaries so prefixed directives such as rtl_synthesis stay significant.
PRAGMA = re.compile(r"(?i)(?<![a-z0-9])(?:synopsys|synthesis|pragma|translate_o(?:n|ff)|verilator|cadence|ambit|"
                    r"spyglass|lint_o(?:n|ff)|coverage|full_case|parallel_case)(?![a-z0-9])")


def hdl_text(text: str) -> str:
    """HDL without ordinary comments or indentation; string literals and line breaks stay."""
    pieces: list[str] = []
    gap = ""
    for index, part in enumerate(HDL_SPLIT.split(text)):
        if not part:
            continue
        if index % 2 and (part[0].isspace() or part[:2] in ("//", "/*")) and not PRAGMA.search(part):
            gap = "\n" if "\n" in part or gap == "\n" else " "
            continue
        if pieces and gap:
            pieces.append(gap)
        pieces.append(part)
        gap = ""
    return "".join(pieces)


HDL_IDENTITY_LIMIT = 2_000_000  # larger HDL is generated; its raw hash is its identity


def source_digest(path: Path) -> str:
    """Behavioral identity of a source; comment-only HDL edits keep it. Slower than digest()."""
    if path.suffix not in HDL_SUFFIXES or path.stat().st_size > HDL_IDENTITY_LIMIT:
        return digest(path)
    text = hdl_text(path.read_bytes().decode("utf-8", "surrogateescape"))
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def source_identity(sources) -> dict[str, str]:
    return {name: source_digest(Path(name)) for name in sources if Path(name).suffix in HDL_SUFFIXES}


def source_matches(path: Path, expected: str, identity: str | None = None) -> bool:
    # The raw hash is the fast path; an HDL file whose comments or indentation
    # changed still matches its recorded behavioral identity.
    if not path.is_file():
        return False
    return digest(path) == expected or (bool(identity) and path.suffix in HDL_SUFFIXES
                                        and source_digest(path) == identity)


# Which files the simulated top can use, judged by the names in them and not by elaboration.
# A wrong "not used" stops an engineer with correct evidence. So a name counts as used wherever it
# appears, and a macro, include or option that cannot be read makes the whole answer undecidable.
HDL_NOISE = re.compile(  # string literals name nothing, and a comment keeps the \ that continues a macro
    r'\\([^\s`]+)|`include\s+"([^"\n]+)"|("""(?:\\.|[^\\])*?"""|"(?:`\\`"|\\.|[^"\\\n])*")|'
    r"//(?:(?!\\\r?\n)[^\n])*|/\*.*?(?:\*/|\Z)", re.S)
HDL_DIRECTIVE = re.compile(
    r"`(?:(?:ifn?def|elsif|undef|default_nettype|unconnected_drive)\s+\w+|timescale\s+\d+\s*\w+\s*/\s*\d+\s*\w+|"
    r'begin_keywords\s*""|(?:pragma|line)\b[^\n]*|(?:else|endif|(?:end)?celldefine|resetall|undefineall|'
    r"end_keywords|nounconnected_drive|__FILE__|__LINE__|delay_mode_\w+|(?:no)?suppress_faults|"
    r"(?:en|dis)able_portfaults)\b)")
UVM_MACRO = re.compile(r"`(?:(?:m_)?uvm|UVM)_")
HDL_DEFINE = re.compile(r"`define\s+(\w+)(\((?:[^()]|\([^()]*\))*\))?((?:\\\r?\n|[^\n])*)")
HDL_ENCRYPTED = re.compile(r"\bpragma\s+protect\b|\0")  # also as //pragma
UNIT_START = r"\b(?:module|macromodule|interface(?!\s+class\b)|program|primitive)\b"
UNIT_END = r"\bend(?:module|interface|program|primitive)\b"
UNIT_NAME = re.compile(UNIT_START + r"\s+(?:(?:automatic|static)\s+)?([\w$]+)\s*(?=[;#(]|import\b)")
HDL_UNIT = re.compile(UNIT_START + rf".*?(?:{UNIT_END}(?:\s*:\s*[\w$]+)?|\Z)", re.S)
# Text that a macro or `` joins into one name, such as sp``n, sp`N, `A`B and `P(sp)are.
JOINED = re.compile(r"[)']?(?:``|`?[\w$]+)+")
# Simulator options that add tops, macro values, or sources outside the recorded list.
OPTION_NAME = re.compile(r"""(?:=|[\s|'"]-(?:s|-?top(?:-module)?)[\s=]*)\s*[\\'"]*(\w+)""")
OPTION_VALUE = re.compile(r"(?:-D)?([A-Za-z_]\w*)\s*[:?+]?=\s*(?=([^\s|]*))")
# One word, number, path or closed string; anything else (a make variable, several words) is unknown.
PLAIN_VALUE = re.compile(r"""(?=[\\'"]*\w)(?![\\'"].*[^\\'"]$)[\w.:/+\\'"-]+""")
EXTRA_SOURCES = re.compile(r"""(?<!awk)[\s=|'"]-(?:[yvfFLcl](?![\w-])|y)|\+libext\+""")
OPTION_WORD_BREAK = re.compile(r"""[\s|'"+,()=:]+(?:-I)?""")
# The template passes include directories as $(addprefix +incdir+,$(VERILOG_INCLUDE_DIRS)).
MAKE_INCLUDES = r"\$\(addprefix\s+(?:-I|\+incdir\+)\s*,\s*\$\(VERILOG_INCLUDE_DIRS\)\)"


def hdl_names(text: str, parameters=()) -> tuple[set, set, set]:
    """Names in the text, macros it expands, and the fixed (start, end) of names it joins."""
    uses = {"`" + name for name in re.findall(r"`(?:ifn?def|elsif)\s+(\w+)", text)}
    text = re.sub(r"\\?\s+", " ", HDL_DIRECTIVE.sub(" ", text))
    text = re.sub(r"\bbind [\w$]+", " ", text)  # a bind does not instantiate its target
    expands, joins = set(), set()
    for run in JOINED.findall(re.sub(r" ?`` ?", "``", text)):
        parts = re.findall(r"`?[\w$]+", run.replace("``", " "))
        prefix = len(parts) > 1 and run.startswith(parts[0] + "``")  # `log_``level can name one of the log macros
        uses.update(parts)
        expands.update(part for part in parts[prefix:] if part[0] == "`")
        if parts and run[0] != "'" and (len(parts) > 1 or run[0] == ")"):  # not 8'h`VALUE
            start, end = (part if part[0] != "`" and part not in parameters else "" for part in (parts[0], parts[-1]))
            if run[0] == ")":
                start = ""
            elif prefix and parts[0][0] == "`":
                start = "`" if parts[0][1:] in parameters else parts[0]
            joins.add((start, end))
    return uses, expands, joins


def scan_hdl(path: Path) -> dict:
    includes = set()
    macros: dict[str, list] = {}

    def clean(match):
        if match[1]:  # an escaped name without its backslash, spelled as one word
            return re.sub(r"[^\w$]", lambda char: f"${ord(char[0])}$", match[1])
        if match[2]:
            includes.add(Path(match[2]).name)
        return '""' if match[3] else " "

    def define(match):
        text = (match[2] or "") + " " + match[3]  # a default value can name a module
        # A list too deeply nested to read leaves every word of the body a possible parameter.
        parameters = match[2] or (match[3] if match[3].startswith("(") else "")
        macros.setdefault("`" + match[1], []).append(hdl_names(text, set(re.findall(r"[\w$]+", parameters))))
        return " "

    raw = path.read_text(encoding="utf-8", errors="replace")
    code = HDL_NOISE.sub(clean, raw)
    unreadable = HDL_ENCRYPTED.search(raw) or re.search(r"\\[ \t]+\r?\n", code)  # tools differ on a \ before a blank
    code = HDL_DEFINE.sub(define, code)
    bare = HDL_DIRECTIVE.sub(" ", code)
    units = UNIT_NAME.findall(bare)
    # Anything beside the design units (package, class, bind, config, typedef, macro call) can act without an instance.
    rest = re.sub(r'\(\*.*?(?:\*\)|\Z)|\bimport\b[^;"]*;?|;', " ", HDL_UNIT.sub(" ", bare), flags=re.S)
    paired = 0 < len(units) == len(re.findall(UNIT_START, bare)) == len(re.findall(UNIT_END, bare))
    names = hdl_names(code)
    if unreadable:
        names[1].add("unreadable")  # no such macro, so it is undecidable
    return {"units": units, "macros": macros, "includes": includes, "names": names,
            "always": bool(not paired or rest.strip() or re.search(r"\bbind\b", bare))}


# Macros that each simulator defines by itself. --trace also defines TRACE_EN for Icarus.
PREDEFINED = {
    "iverilog": r"TRACE_EN", "verilator": r"(?i:verilator)\w*|coverage_block_off", "vcs": r"(?:VCS|SYNOPSYS)\w*",
    "xrun": r"(?:XCELIUM|XRUN|INCA|IUS|NC|CDS|CADENCE)\w*",
    "questa": r"(?:QUESTA|MODEL_TECH|MODELSIM|MTI|MENTOR)\w*"}
PREDEFINED_ANY = r"__\w*|SV_COV_\w*|SYSTEMVERILOG"
CONDITION = r"`(?:(?P<test>ifn?def|elsif)\b\s*(?P<macro>\w*)|(?P<end>else|endif)\b)"
INCLUDE = r'(?P<start>^[ \t]*)?`include\b(?:\s*"(?P<name>[^"\n]+)")?'


def hdl_code(path: Path) -> str:
    """HDL without comments and string literals; include directives and encryption pragmas stay."""
    text = path.read_text(encoding="utf-8", errors="replace")
    return HDL_NOISE.sub(lambda match: match[0] if match[2] or HDL_ENCRYPTED.search(match[0])
                         else '""' if match[3] else " ", text)


def live(code: str, pattern: str, absent) -> list:
    """Matches of pattern, except those that the absence of a macro certainly compiles out."""
    found, every, branches = [], [], []
    for match in re.finditer(CONDITION + "|" + pattern, code, re.M):
        if match["test"] in ("ifdef", "ifndef"):
            missing = absent(match["macro"])
            # [an earlier branch was certainly taken, this branch is certainly not]
            branches.append([missing and match["test"] == "ifndef", missing and match["test"] == "ifdef"])
        elif match["test"] or match["end"]:
            if not branches:
                return list(re.finditer(pattern, code, re.M))
            if match["end"] == "endif":
                branches.pop()
            else:
                branches[-1][1] = branches[-1][0] or (match["test"] == "elsif" and absent(match["macro"]))
        else:
            every.append(match)
            if not any(skipped for _, skipped in branches):
                found.append(match)
    return every if branches else found


def more_inputs(options: str) -> bool:
    """Whether tool arguments can add files or include directories to those of the filelist."""
    return bool(EXTRA_SOURCES.search(options)
                or re.search(r"[$`~*?{]|\.s?v[hp]?\b|-file\b|\+incdir\+|[\s|'\"]-I", options))


def absent_macros(codes, tool: str, options: str, filelist_defines) -> tuple:
    """A test for macros that nothing in this run defines, and whether its answer is certain."""
    defined = {value.partition("=")[0] for value in filelist_defines}
    certain = tool in PREDEFINED and not any("$" in value for value in filelist_defines) and not (
        more_inputs(options)
        or (tool == "iverilog" and re.search(r"[\s|'\"]-[cfly]\S", options)))
    for code in codes:
        definitions = HDL_DEFINE.findall(code)
        defined.update(name for name, _, _ in definitions)
        # A macro body can define another macro, and an encrypted file can define any.
        certain = certain and not HDL_ENCRYPTED.search(code) and len(re.findall(r"`define\b", code)) == len(definitions)
    predefined = re.compile(PREDEFINED_ANY + "|" + PREDEFINED.get(tool, ""))
    options = re.sub(r"[\\'\"]", "", options)

    def absent(macro: str) -> bool:
        return bool(macro) and macro not in defined and not predefined.fullmatch(macro) and not re.search(
            rf"(?:(?<!\w)|(?<=-D)){macro}(?!\w)", options)

    return absent, certain


def not_exercised(root: Path, tops: str, compiled, sources, options: str, loadable=(), skipped=()) -> list[str] | None:
    """Project HDL files that no name reaches from the tops; None when that cannot be decided.

    loadable holds the names of modules that the simulator can load from files outside sources,
    skipped the names of missing include files that no simulator option can reach.
    """
    by_name: dict[str, list[Path]] = {}
    for path in sources:
        by_name.setdefault(path.name, []).append(path)
    scans: dict[Path, dict] = {}
    files: dict[str, set[Path]] = {name: set() for name in loadable}
    macros: dict[str, list] = {}
    # The UVM library cannot name a project module, and its macros are the ones left undefined here.
    # Its other files are included by these two. Project files can sit in the same directory.
    library = {path.with_name(name) for path in sources for name in ("uvm_macros.svh", "uvm_pkg.sv")
               if path.name == "uvm_macros.svh" and path.with_name("uvm_pkg.sv").is_file()}
    unread = list(compiled)
    while unread:
        path = unread.pop()
        if path in scans or path in library:
            continue
        if path.stat().st_size > HDL_IDENTITY_LIMIT:
            return None
        scan = scans[path] = scan_hdl(path)
        if not scan["includes"] <= by_name.keys() | skipped:
            return None
        unread.extend(found for name in scan["includes"] for found in by_name.get(name, ()))
        for name in [*scan["units"], *scan["macros"]]:
            files.setdefault(name, set()).add(path)
        for name, bodies in scan["macros"].items():
            macros.setdefault(name, []).extend(bodies)
    names = set(re.split(r"[\s,]+", tops.strip()))
    if not names <= files.keys():
        return None
    by_end: dict[str, list[str]] = {}
    for name in files:
        for at in range(len(name) + 1):
            by_end.setdefault(name[at:], []).append(name)
    values = OPTION_VALUE.findall(options)
    known = (macros.keys() | {"`" + name for name, _ in values}) - {
        "`" + name for name, value in values if not PLAIN_VALUE.fullmatch(value)}
    reached = {path for path, scan in scans.items() if scan["always"]}
    pending = [(names | set(OPTION_NAME.findall(options)), set(), set()), *(scans[path]["names"] for path in reached)]
    seen: set = set()
    while pending:
        uses, expands, joins = pending.pop()
        joins = {("" if start in known else start, end) for start, end in joins} - seen
        if any(not UVM_MACRO.match(name) for name in expands - known) or ("", "") in joins:
            return None
        matched: set = set()
        for start, end in joins:
            found = {name for name in by_end.get(end, ()) if name.startswith(start)
                     and (name[0] == "`") == (start[:1] == "`")}
            if start[:1] == "`" and not found and not UVM_MACRO.match(start):
                return None
            matched |= found
        for name in (uses & files.keys() | matched) - seen:
            if not files[name]:  # loadable
                return None
            pending.extend(macros.get(name, ()))
            pending.extend(scans[path]["names"] for path in files[name] - reached)
            reached |= files[name]
        seen |= uses | matched | joins
    return sorted(str(path.relative_to(root)) for path in scans.keys() - reached if path.is_relative_to(root))


def record_not_exercised(root: Path, args, paths, details: dict) -> list[str] | None:
    options = " ".join([args.context, *details["defines"]])
    compiled = {path for path in details["sources"] if not re.fullmatch(MODEL_SUFFIX, path.suffix[1:], re.I)}
    if ("-y" in details["filelist_args"] or any(path.suffix not in HDL_SUFFIXES for path in compiled)
            or re.search(r"[$`~*?{]", args.context) or "$" in options  # the shell or the simulator expands these
            # The UVM runner names no top to VCS, which then runs every module that nothing instantiates.
            or (args.tool == "vcs" and args.context.startswith("uvm:"))):
        return None
    verilator = args.tool == "verilator"  # it loads a missing module from an include or its working directory
    makefiles = [(root / name).resolve() for name in args.dependency
                 if Path(name).name == "Makefile" or Path(name).suffix == ".mk"]
    for path in makefiles:  # a cocotb Makefile holds the simulator options, and cocotb reads some from the environment
        text = re.sub(r"\\\r?\n", " ", path.read_text(errors="replace"))
        for name in re.findall(r"(?m)^\s*(?:-|s)?include\s+(.+)", text):
            if "Makefile.sim" not in name and (path.parent / name.strip()).resolve() not in makefiles:
                return None
        text += "".join(f"\n{name}={os.environ[name]}" for name in
                        ("COMPILE_ARGS", "EXTRA_ARGS", "VERILOG_INCLUDE_DIRS") if name in os.environ)
        # A variable or function in the options can hold anything; one that is a directory matters to Verilator only.
        readable = re.sub(MAKE_INCLUDES + ("" if verilator else r"|(?:-I|\+incdir\+)\S*"), " ", text)
        if re.search(r"(?m)^.*(?:_ARGS" + (r"|VERILOG_INCLUDE_DIRS" if verilator else "") + r")\b.*\$", readable):
            return None
        options += "\n" + text
    if EXTRA_SOURCES.search(options) or re.search(r"\.s?v[hp]?\b", args.context):
        return None
    loadable = set()
    if verilator:
        recorded = set(paths)
        directories = {*details["includes"], *(
            Path(base, word) for base in (root, args.outdir, *(path.parent for path in makefiles))
            for word in {"", *OPTION_WORD_BREAK.split(options)} if os.path.isdir(os.path.join(base, word)))}
        loadable = {path.stem for directory in directories for path in directory.glob("*")
                    if path.suffix in ("", ".v", ".sv") and path.is_file() and path.resolve() not in recorded}
    return not_exercised(root, args.top, compiled, paths, options, loadable, details["skipped"])


def seed_log_sizes(paths: list[str], runtime_digest: str) -> list[int]:
    combined = hashlib.sha256()
    sizes = []
    seen = set()
    for name in paths:
        with Path(name).open("rb") as stream:
            stat = os.fstat(stream.fileno())
            identity = (stat.st_dev, stat.st_ino)
            if identity in seen:
                raise ValueError(f"duplicate seed log: {name}")
            seen.add(identity)
            size = 0
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                combined.update(chunk)
                size += len(chunk)
            if not size:
                raise ValueError(f"empty seed log: {name}")
            sizes.append(size)
    if combined.hexdigest() != runtime_digest:
        raise ValueError("seed logs must concatenate to the runtime log in the supplied order")
    return sizes


POINT_PLAN = Path("sim/verification-points.json")
MODEL_SUFFIX = r"(?:c(?:pp|xx|c)?|h(?:pp|xx|h)?)"
MODEL_CITATION = re.compile(
    rf"`([^`\n]+?\.{MODEL_SUFFIX})(?:[#:][^`\n]*)?`|"
    rf"(?<![\w./-])([\w./-]+\.{MODEL_SUFFIX})(?=$|[\s#:`,;)\]]|\.(?:\s|$))", re.I)
MODEL_MENTION = re.compile(r"\b(?:ref[- ]?c|reference c model|c (?:reference )?model)\b", re.I)
MODEL_REVISION = re.compile(r"\b(?:[0-9a-f]{40}|[0-9a-f]{64})\b", re.I)
CITED_MODEL_REVISION = re.compile(
    MODEL_MENTION.pattern + r"\s*(?:at\s+|@\s*|(?:commit|revision|sha256)\s*[:=]?\s*)" + MODEL_REVISION.pattern,
    re.I)


def point_fingerprint(root: Path, point: dict, input_hashes: dict[Path, str] | None = None) -> str:
    """Bind a measurement to what was observed and the oracle used for that point."""
    contract = {key: point[key] for key in ("id", "kind", "requirement", "source", "trigger", "expected_result")}
    inputs = point.get("inputs", [])
    if not isinstance(inputs, list):
        raise ValueError("inputs must be a list of project-relative files")
    source = point["source"]
    revision = point.get("oracle_revision")
    if revision is not None:
        if not isinstance(revision, str) or not MODEL_REVISION.fullmatch(revision):
            raise ValueError(f"{point['id']}: oracle_revision needs the full commit ID or SHA-256")
        contract["oracle_revision"] = revision.lower()
    pinned = revision or CITED_MODEL_REVISION.search(source)
    url = r"\b[\w+.-]+://[^\s`]+"
    local_source = re.sub(url, "", source)
    cites_model = bool(MODEL_MENTION.search(source) or
                       any(MODEL_CITATION.search(uri) for uri in re.findall(url, source)))
    local_inputs = list(inputs)
    for match in MODEL_CITATION.finditer(local_source):
        quoted, plain = match.groups()
        name = quoted or plain
        # A bare token such as Table A.1.c is also a legal C filename.
        if not (quoted or "/" in name or re.match(r"#\w|:\d", local_source[match.end():])
                or (root / name).is_file()):
            continue
        cites_model = True
        path = (root / name).resolve()
        if path.is_relative_to(root):
            local_inputs.append(str(path.relative_to(root)) if Path(name).is_absolute() else name)
        elif not pinned:
            raise ValueError(f"{point['id']}: pin the external refC source with oracle_revision")
    files = {}
    if input_hashes is None:
        input_hashes = {}
    for name in local_inputs:
        if not isinstance(name, str) or not name.strip() or Path(name).is_absolute():
            raise ValueError("inputs must name project-relative files")
        path = (root / name).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"invalid point input: {name}")
        if path not in input_hashes:
            input_hashes[path] = digest(path)
        files[name] = input_hashes[path]
    has_model = any(re.fullmatch(MODEL_SUFFIX, Path(name).suffix[1:], re.I) for name in files)
    if cites_model and not (has_model or pinned):
        raise ValueError(f"{point['id']}: cite the local refC source in inputs or pin the external oracle_revision")
    contract["inputs"] = files
    return hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()


def planned_fingerprints(root: Path) -> dict:
    # An unfinished plan can still run simulations. Closure validates the plan.
    try:
        points = json.loads((root / POINT_PLAN).read_text())["points"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(points, list):
        return {}
    fingerprints = {}
    input_hashes: dict[Path, str] = {}
    for point in points:
        try:
            fingerprints[point["id"]] = point_fingerprint(root, point, input_hashes)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            continue
    return fingerprints


def atomic_json(path: Path, value: dict) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing symlink evidence target: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


# In a macro value, two apostrophes are a quote as in '1 << 4', unless another macro starts between
# them or text follows the second one. Then they belong to literals: '1 +define+B='0.
VALUE_QUOTE = r"""'(?:(?!\+\w+[+=])[^'\n])*'(?=[\s+"'\\]|\Z)"""
FILELIST_TEXT = re.compile(r'''
    (?P<define>(?:(?<!\S)|(?<=\*/))\+define\+(?:"(?:\\.|[^"\\])*"|\\.|''' + VALUE_QUOTE + r'''|[^\s"\\])*)
  | (?P<quoted>"(?:\\.|[^"\\])*"|'[^']*'|\\.)
  | (?:(?<!\S)|(?<=\*/))(?:(?://|\#)[^\n]*|/\*.*?\*/)''', re.S | re.X)
SV_LITERAL = re.compile(r"""("(?:\\.|[^"\\])*"|\\.|""" + VALUE_QUOTE + r""")|'(?=[01xXzZ](?![\w'])|\{
    |[sS]?(?:[bB][01xXzZ?_]|[oO][0-7xXzZ?_]|[dD][0-9xXzZ?_]|[hH][0-9a-fA-FxXzZ?_]))""", re.S | re.X)


def filelist_tokens(path: Path) -> list[str]:
    """Entries of a filelist. A comment starts only where an entry could: DLY=#5 and .//cnt.sv have none."""
    def entry(match) -> str:
        if match["define"]:  # the apostrophe of 8'h3c or '1 is no quote
            return SV_LITERAL.sub(lambda part: part[1] or "\\'", match["define"])
        return match["quoted"] or " "
    text = "\n".join(os.fsdecode(path.read_bytes()).splitlines())  # also at a form feed
    return shlex.split(FILELIST_TEXT.sub(entry, text))


def check_define(definition: str, path: Path) -> None:
    """A comment without a space before it would rename the macro or comment out code that uses it."""
    name, _, value = definition.partition("=")
    if re.search("[#/]", name) or re.search("/[/*]", re.sub(r'"(?:\\.|[^"\\])*"', "", value)):
        raise ValueError(f"{path}: macro {definition!r} contains a comment; put a space before the comment")


def last_definitions(definitions) -> list[str]:
    """One definition of each macro, the last. slang takes the first of several, other tools the last."""
    return list({definition.partition("=")[0]: definition for definition in definitions}.values())


def find_input(root: Path, value: str, base: Path) -> Path:
    """The path that an entry names: from the directory of its filelist, else from the project root."""
    value = os.path.expandvars(value)
    if any(character in value for character in ("$", "`", ";", "|", "&", ">", "<", "\n", "\r")):
        raise ValueError(f"shell-unsafe source or filelist path: {value!r}")
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = base / candidate
        if not candidate.exists() and (root / value).exists():
            candidate = root / value
    return candidate


def filelist_entries(path: Path, resolve, joined: bool = False, active: tuple = ()):
    """Yield (kind, values, words) of every entry, with a nested list in place. resolve(value, directory) gives
    a path. joined also takes -fnested.f, which simulators do not."""
    if path.resolve() in active:
        raise ValueError(f"recursive filelist: {path}")
    active += (path.resolve(),)
    yield "-f", [path], []
    tokens = iter(filelist_tokens(path))
    for token in tokens:
        def operand() -> Path:
            value = next(tokens, "")
            if not value:
                raise ValueError(f"{path}: {token} needs a path")
            return resolve(value, path.parent)
        if token in ("-f", "-F"):
            yield from filelist_entries(operand(), resolve, joined, active)
        elif joined and token.startswith("-f"):
            yield from filelist_entries(resolve(token[2:], path.parent), resolve, joined, active)
        elif token.startswith("+incdir+"):
            directories = [resolve(part, path.parent) for part in token[8:].split("+") if part]
            yield "+incdir+", directories, ["+incdir+" + "+".join(map(str, directories))]
        elif token.startswith("+define+"):
            definitions = [part for part in token[8:].split("+") if part]
            for definition in definitions:
                check_define(definition, path)
            yield "+define+", definitions, [token]
        elif token in ("-I", "-y", "-v"):
            value = operand()
            yield token, [value], [token, str(value)]
        elif token.startswith("-I"):
            directory = resolve(token[2:], path.parent)
            yield "-I", [directory], ["-I" + str(directory)]
        elif token.startswith(("-", "+")):
            raise ValueError(f"unsupported filelist directive in {path}: {token}")
        else:
            source = resolve(token, path.parent)
            yield "", [source], [str(source)]


@functools.lru_cache(maxsize=None)
def readable_file(file: str) -> Path | None:
    return Path(file).resolve() if os.path.isfile(file) and os.access(file, os.R_OK) else None


def readable(name: str, folders):
    """Yield the files that an include of name can mean, in the order of folders."""
    return filter(None, (readable_file(os.path.join(folder, name)) for folder in folders if folder))


def include_copies(name: str, path: Path, directories, cwd: Path | None = None, passed=None) -> dict[str, Path | None]:
    """The file that each group of tools reads by default for an include in path, as measured with those tools.
    Icarus and Verilator do not look beside path. passed holds the directories that they get, if not all."""
    def first(folders) -> Path | None:
        return next(readable(name, folders), None)
    beside, searched, here = first([path.parent]), first(directories), first([cwd])
    given = searched if passed is None else first(passed)
    return {"Icarus": here or given, "Verilator": given or here, BESIDE_FIRST: beside or searched}


BESIDE_FIRST = "slang, sv2v, Yosys and svlens"


def include_sites(path: Path, *search) -> list[tuple]:
    """(match, copies) of every include in path. Its name is None if a macro forms it."""
    if "`include" not in path.read_text(errors="replace"):
        return []
    return [(match, include_copies(match["name"], path, *search) if match["name"] else {})
            for match in re.finditer(INCLUDE, hdl_code(path), re.M)]


def different(files, texts: dict[Path, str]) -> bool:
    """Whether the text of files differs; texts keeps what was read."""
    if len(files) > 1:
        texts.update((file, source_digest(file)) for file in files if file not in texts)
    return len({texts[file] for file in files}) > 1 if len(files) > 1 else False


def header_conflicts(root: Path, sites: dict[Path, list], texts: dict[Path, str]) -> list[str]:
    """One note for each include for which the tools read files with different contents."""
    def show(path: Path) -> str:
        return str(path.relative_to(root) if path.is_relative_to(root) else path)
    found: dict[tuple, list[Path]] = {}
    for path, includes in sites.items():
        for match, copies in includes:
            if len(set(copies.values()) - {None}) > 1:
                users = found.setdefault((match["name"], *copies.items()), [])
                if path not in users:
                    users.append(path)
    notes = []
    for (name, *copies), users in found.items():
        if not different({file for _, file in copies if file}, texts):
            continue
        readers: dict[Path, list[str]] = {}
        for reader, file in copies:
            if file:
                readers.setdefault(file, []).append(reader)
        notes.append(f'by default, `include "{name}" in {name_list(list(map(show, users)))} is a different file for '
                     "different tools: " + "; ".join(f"{show(file)} for {', '.join(names)}" for file, names in readers.items())
                     + ". Rename one, with its include guard and macros, so that simulation, lint and synthesis use the "
                     "same file")
    return notes[:10] + ([f"{len(notes) - 10} more includes are different files for different tools"] if notes[10:] else [])


def declared_includes(root: Path) -> list[str]:
    config = root / "rat_config.json"
    declared = json.loads(config.read_text()).get("verification", {}).get("include_dirs", []) if config.is_file() else []
    if not isinstance(declared, list) or not all(isinstance(value, str) for value in declared):
        raise ValueError("verification.include_dirs must be a list of paths")
    return declared


def header_use(root: Path, sources, search: tuple, fallback, options: str, defines, filelist_args, files) -> tuple:
    """(notes on includes that tools resolve differently, {header that the simulator did not read: the one that it did}).

    This only reports and takes away: the inputs of a run do not depend on it, and a doubt leaves the second empty.
    """
    directories, cwd, listed = search
    tool, _, arguments = options.partition("|")
    # The simulator whose include files are known: run_sim.sh names no directory but those of the filelist. Verilator
    # can load a module, with its includes, from a -y directory; Icarus gets such a directory as -I.
    reader = {"iverilog": "Icarus", "verilator": "Verilator"}.get(tool)
    if more_inputs(options) or "relative-include" in arguments or reader == "Verilator" and "-y" in filelist_args:
        reader = None
    where = directories, cwd, [] if reader and not listed else None
    sites: dict[Path, list] = {}

    def every(name: str, path: Path, copies: dict) -> list[Path]:
        return list(dict.fromkeys(filter(None, (fallback(name, path), *copies.values()))))

    def simulated(name: str, path: Path, copies: dict) -> list[Path]:
        return [copies[reader]] if reader and copies[reader] else every(name, path, copies)

    def reach(choose, alive=None) -> dict[Path, None]:
        """The compiled files and all that choose follows from there, by the includes in alive if given."""
        found = dict.fromkeys(path for path in sources if path.suffix.lower() not in (".c", ".cc", ".cpp", ".cxx"))
        queue = list(found)
        for path in queue:  # grows by the includes
            if path not in sites:
                sites[path] = include_sites(path, *where)
            for match, copies in sites[path]:
                if match["name"] and (alive is None or match.start() in alive[path]):
                    new = [file for file in choose(match["name"], path, copies) if file not in found]
                    found.update(dict.fromkeys(new))
                    queue.extend(new)
        return found

    try:
        reachable, read = reach(every), reach(simulated)
        by_name = {name: list(readable(name, [*directories, cwd])) for name in {
            match["name"] for path in reachable for match, _ in sites[path] if match["name"]}}
        rivals = {(path, match.start()): {*readable(match["name"], [path.parent]), *by_name[match["name"]]}
                  for path in reachable for match, _ in sites[path] if match["name"]}
        texts: dict[Path, str] = {}
        if not any(different(files, texts) for files in rivals.values()):
            return [], {}
        unknown = {path for path in sites for match, copies in sites[path]
                   if not match["name"] or match["start"] is None and not every(match["name"], path, copies)}
        alive = None
        if options and not unknown:
            absent, certain = absent_macros([hdl_code(path) for path in sorted({*files, *sites})],
                                            tool, options, defines)
            if not certain or "-y" in filelist_args:
                absent = lambda macro: False  # noqa: E731
            alive = {path: {match.start() for match in live(hdl_code(path), INCLUDE, absent)} if sites[path] else set()
                     for path in sites}
        active = reach(every, alive)
        used = {path: [site for site in sites[path] if alive is None or site[0].start() in alive[path]] for path in active}
        shadowed = {}
        if reader and not unknown & read.keys():
            # On a file system that ignores case, one file can have two names.
            same = {(info.st_dev, info.st_ino) for info in map(os.stat, read)}
            # Files that the simulator did not read, because it found another one of the same name first.
            shadowed = {file: copies[reader] for path in active for match, copies in used[path]
                        if match["name"] and copies[reader] in read for file in rivals[path, match.start()]
                        if file not in read and different({file, copies[reader]}, texts)
                        and (os.stat(file).st_dev, os.stat(file).st_ino) not in same}
        return header_conflicts(root, used, texts), shadowed
    except OSError:  # a copy that cannot be read
        return [], {}


def source_paths(root: Path, sources: list[str], filelist: str = "", details: dict | None = None,
                 extra_includes: list[str] | None = None, options: str | None = None,
                 cwd: Path | None = None, joined: bool = False) -> list[Path]:
    """Every input of a run. options holds all defines and tool arguments as "<tool>|..."; None if unknown.
    cwd is the directory that the simulator runs in. joined is as in filelist_entries."""
    paths: set[Path] = set()
    include_dirs: list[Path] = []
    ordered_sources: list[Path] = []

    def add_source(path):
        paths.add(path)
        if path not in ordered_sources: ordered_sources.append(path)

    def add_include(path):
        if path not in include_dirs: include_dirs.append(path)
    filelists: set[Path] = set()
    defines: list[str] = []
    filelist_args: list[str] = []

    def resolve(value: str, base: Path) -> Path:
        return find_input(root, value, base).resolve(strict=True)

    def read_list(path: Path) -> None:
        for kind, values, words in filelist_entries(path, resolve, joined):
            filelist_args.extend(words)
            if kind == "-f":
                paths.update(values)
                filelists.update(values)
            elif kind == "+define+":
                defines.extend(values)
            elif kind in ("", "-v"):
                add_source(values[0])
            else:
                [add_include(directory) for directory in values]

    declared = declared_includes(root)
    uvm=os.environ.get("UVM_HOME")
    if uvm and (Path(uvm)/"src").is_dir(): declared.append(str(Path(uvm)/"src"))
    [add_include(resolve(path, root)) for path in [*(extra_includes or []),*declared]]
    filelist_args.extend("+incdir+" + str(directory) for directory in include_dirs)
    if filelist:  # first, as on the command line
        read_list(resolve(filelist, root))
    [add_source(resolve(path, root)) for path in sources]
    if details is not None:
        details.update(sources=ordered_sources, includes=include_dirs.copy(),
                       defines=defines, filelists=sorted(filelists), filelist_args=filelist_args)
    search = include_dirs.copy()
    # Include files can themselves include another file. Hash their complete
    # search directories conservatively rather than attesting only to the DUT.
    [add_include(path.parent) for path in ordered_sources if path.suffix in (".sv", ".v")]
    for directory in include_dirs:
        for pattern in ("*.svh", "*.vh"):
            paths.update(path.resolve() for path in directory.rglob(pattern) if os.path.isfile(path))
    def find_include(name: str, path: Path) -> Path | None:
        candidates = [path.parent / name] + [directory / name for directory in include_dirs]
        return next((candidate.resolve() for candidate in candidates if candidate.is_file()), None)

    # In the order of the command line, where the filelist comes first.
    compiled = [path for path in ordered_sources
                if path.suffix.lower() not in (".c", ".cc", ".cpp", ".cxx")]
    pending = [*compiled, *(path for path in paths if path.suffix in HDL_SUFFIXES)]
    includes: dict[Path, list[Path]] = {}  # of every file that the simulator can read as HDL, whatever its suffix
    unresolved: list[tuple[str, Path]] = []
    unknown: set[Path] = set()  # files with an include that cannot be followed
    while pending:
        path = pending.pop()
        if path in includes:
            continue
        includes[path] = []
        if "`include" not in path.read_text(errors="replace"):
            continue
        for match in re.finditer(INCLUDE, hdl_code(path), re.M):
            included = find_include(match["name"], path) if match["name"] else None
            if included is not None:
                paths.add(included)
                includes[path].append(included)
                pending.append(included)
            elif match["name"] and match["start"] is not None:
                unresolved.append((match["name"], path))
            else:
                unknown.add(path)
    skipped: set[str] = set()
    if unresolved:
        unresolved.sort()
        codes = {path: hdl_code(path) for path in sorted(includes)}
        absent, certain = absent_macros(codes.values(), (options or "").partition("|")[0], options or "", defines)
        if not certain or "-y" in filelist_args:
            absent = lambda macro: False  # noqa: E731
        skipped = included_names(codes.values())
        # One include that may be compiled and is not recorded can define any macro.
        for path, code in codes.items():
            for match in live(code, INCLUDE, absent):
                if not match["name"] or find_include(match["name"], path) is None:
                    name, path = (match["name"], path) if (match["name"], path) in unresolved else unresolved[0]
                    raise ValueError(f"unresolved include {name!r} in {path}; name its directory with +incdir+ in the "
                                     "filelist or in verification.include_dirs of rat_config.json")
    if details is not None:
        details["skipped"] = skipped
        hdl: dict[Path, None] = {}
        for path in compiled:  # grows by the includes
            if path not in hdl:
                hdl[path] = None
                compiled.extend(includes[path])
        details["hdl_files"] = None if unknown & hdl.keys() else list(hdl)
        details["header_conflicts"], details["shadowed"] = header_use(
            root, ordered_sources, (search, cwd, bool(filelist)), find_include, options or "", defines, filelist_args, includes)
        details["shadowed"] = {path: read for path, read in details["shadowed"].items() if path in paths}
    return sorted(paths)


def inputs(args) -> int:
    root = Path(args.root).resolve()
    details: dict = {}
    source_paths(root, args.source, args.filelist, details, options=args.options)
    details["defines"] = last_definitions(details["defines"])
    if args.relocate_filelist:
        # Keep library search (-y), library file (-v) and macro ordering intact.
        lines = [json.dumps(arg, ensure_ascii=False) if any(c.isspace() for c in arg) else arg for arg in details["filelist_args"]]
        Path(args.relocate_filelist).write_bytes(os.fsencode("\n".join(lines) + "\n"))
    if args.svlens_filelist:
        # svlens takes a whole line as one entry: one macro each, no quoting, "-y dir" on one line. It compiles
        # -v files like sources and keeps the last module of a name, so libraries come first, in reverse.
        for value in details["defines"]:
            if not re.match(r"[A-Za-z_]\w*(=|\Z)", value):
                raise ValueError(f"invalid macro in +define+: {value!r} (a value cannot contain +)")
            if "//" in value:
                raise ValueError(f"svlens cannot read the macro {value!r}: it ends a line at //")
        words = iter(details["filelist_args"])
        folders, libraries, sources = [], [], []
        for word in words:
            if word in ("-I", "-y", "-v"):
                {"-I": [], "-y": folders, "-v": libraries}[word].append(next(words))
            elif not word.startswith(("+", "-")):
                sources.append(word)
        lines = ["+define+" + value for value in details["defines"]]
        lines += ["+incdir+" + str(path) for path in details["includes"]] + ["-y " + folder for folder in folders]
        lines += [library for library in reversed(libraries) if library not in sources] + sources
        Path(args.svlens_filelist).write_bytes(os.fsencode("\n".join(lines) + "\n"))
    if args.write_filelist:
        lines = ["+incdir+" + str(path) for path in details["includes"]]
        lines += ["+define+" + value for value in details["defines"]]
        lines += [str(path) for path in details["sources"]]
        for line in lines:
            if any(character in line for character in ("\n", "\r", "\t")):
                raise ValueError("filelist inputs cannot contain control characters")
        Path(args.write_filelist).write_bytes(os.fsencode("\n".join(lines) + "\n"))
    for key in ("sources", "includes", "defines", "filelists"):
        for value in details[key]:
            if any(character in str(value) for character in ("\n", "\r", "\t")):
                raise ValueError("input paths cannot contain control characters")
            print(key + "\t" + str(value))
    warn(details["header_conflicts"])
    return 0


def warn(notes) -> None:
    for note in notes:
        print("WARNING: " + note, file=sys.stderr)


def flatten(args) -> int:
    """The macros, include directories and sources of a filelist, for tools that do not read one."""
    root = Path(args.root).resolve()

    def resolve(value: str, base: Path) -> Path:
        if any(character in value for character in "*?"):
            raise ValueError(f"a filelist takes no wildcard: {value}")
        return find_input(root, value, base).resolve(strict=True)
    defines, includes, sources = [], {}, {}  # dicts keep the order and drop repeats
    for kind, values, _ in filelist_entries((root / args.filelist).resolve(strict=True), resolve, joined=True):
        if kind in ("-y", "-v"):
            raise ValueError(f"synthesis and equivalence filelists take no library search ({kind} {values[0]}); "
                             "name the source files")
        if kind == "+define+":
            defines.extend(values)
        elif kind == "":
            if not values[0].is_file():
                raise ValueError(f"not a source file: {values[0]}")
            sources[values[0]] = None
        elif kind != "-f":
            includes.update(dict.fromkeys(values))
    sites: dict[Path, list] = {}
    # The directories in the project settings go to simulation and lint only, but there they decide.
    try:
        settings = [path for path in (root / name for name in declared_includes(root)) if os.path.isdir(path)]
    except (AttributeError, OSError, ValueError):  # synthesis does not need them
        settings = []
    try:
        pending = [*sources, *(path.resolve() for path in map(Path, args.source) if path.is_file())]
        for path in pending:  # grows by the includes
            if path not in sites:
                sites[path] = include_sites(path, [*settings, *includes])
                pending.extend(file for _, copies in sites[path] for file in copies.values() if file)
        warn(header_conflicts(root, sites, {}))
    except OSError:  # the tool itself reports a file that cannot be read
        pass
    for name, values in (("defines", last_definitions(defines)), ("includes", includes), ("sources", sources)):
        for value in map(str, values):
            if any(character in value for character in "\0\n\r\t"):
                raise ValueError(f"control character in filelist entry {value!r}")
            print(name, value, sep="\t")
    return 0


def failed_test(line: str) -> bool:
    """The line says that a test failed. Only a zero count or a clearly tested failure is excused."""
    if SOURCE_LINE.search(line):  # its strings are not output of the run
        line = STRING.sub('""', line)
    line = " ".join(BRACKET_TAG.sub(" : ", line).split())
    if CLOSING_FAIL.search(line) and not EXPECTED_FAIL.search(line) or SOME_PASSED.search(line) and SOME_FAILED.search(line):
        return True
    for part in LINE_PART.finditer(line):
        found = FAILED_TEST.match(line, part.end()) or (not part.start() and FAILED_WORD.match(line, part.end()))
        if found and not TESTED_PATH.match(line, found.end()):
            zero = ZERO_FAILED.match(line, found.end())
            if not zero:
                return True
            rest = line[zero.end():]
            if not re.match(r"\W*(?:test(?! ?\(s\)|s)|result|simulation|regression)", found[0], re.I) \
                    and COUNTER_END.match(rest) and not NOT_ZERO.search(rest) \
                    and not (re.search(r"(?:of|/) ?\d+$", zero[0]) and re.match(" passed", rest, re.I)):  # "FAILED: 0/12 passed"
                return False
            return bool(re.search(r"\w", OTHER_COUNT.sub("", rest)))
    return False


def readings(value: str) -> dict:
    """The numbers that a printed value can mean, by base. Without a prefix it is decimal or hexadecimal."""
    value = value.lower().replace("_", "")
    sign, value = (-1, value[1:]) if value.startswith("-") else (1, value)
    radix = RADIX.match(value)
    base = 16 if radix[2] else BASES.get(radix[1])
    digits = value[radix.end():] or "0"
    if digits[0] == ".":  # "0.5" without its zero
        digits = "0" + digits
    numbers = {}
    for read in ([base] if base else [10, 16]):
        try:
            if read == 10 and not re.fullmatch(r"\d+(?:\.\d+)?", digits):
                raise ValueError
            numbers[read] = sign * (Fraction(digits) if read == 10 else int(digits, read))
        except ValueError:  # x and z digits, or a letter in a decimal reading
            numbers[read] = digits
    return numbers


def same_value(first: str, second: str) -> bool:
    """"0x10" is 16. Two values without a prefix are printed in the same base, so "10" is not "16"."""
    one, two = readings(first), readings(second)
    if len(one) == len(two) == 2:
        return any(one[base] == two[base] for base in one)
    return bool(set(one.values()) & set(two.values()))


def reports_failure(line: str) -> bool:
    """An explicit failed test, or a mismatch that shows two different values."""
    if failed_test(line):
        return True
    if "mismatch" not in line.lower() or INTENDED.search(line):
        return False
    expected, actual = EXPECTED.search(line), ACTUAL.search(line)
    return bool(expected and actual) and not same_value(expected[1], actual[1])


def completion(text: str, pass_pattern: str = PASS_PATTERN) -> str:
    """"complete" when a completion line covers the run, "zero" when the log counts no check, "" otherwise."""
    totals = CHECK_TOTAL.findall(text)
    zero = bool(totals) and not totals[-1].strip("0")
    found = ""
    for line in text.split("\n"):
        marker = re.match(pass_pattern, line)
        if not marker:
            continue
        rest = " ".join(line[marker.end():].split())
        counts = ["".join(groups) for groups in CHECK_COUNT.findall(NO_FAILURES.sub("", rest))]
        if any(not re.fullmatch(r"(?:0x)?0+", count) for count in counts):
            return "complete"
        if marker[0].strip().upper() != "PASS" or counts or PASS_SUMMARY.match(rest):
            if not counts and not zero:
                return "complete"
            found = "zero"
    return found


def classify(exit_code: int, text: str, pass_pattern: str = PASS_PATTERN, *, check_points: bool = True) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)  # colour
    if exit_code == 124 or "RAT_TIMEOUT" in text:
        return "TIMEOUT"
    if "RAT_STALL" in text:
        return "STALL"
    if "RAT_HANG" in text:
        return "HANG"
    if check_points and "RAT_CHECK_POINT" in text and log_has_failed_point(text.splitlines()):
        return "FAIL"
    for message in re.findall(r"(?im)^[^\S\n]*(?:#\s*)?UVM_(?:ERROR|FATAL)\b(.*)$", text):
        if not re.fullmatch(r"\s*:\s*0\s*",message): return "FAIL"
    uvm_failures = re.findall(r"(?im)^[^\S\n]*UVM_(?:ERROR|FATAL)\s*:\s*(\d+)", text)
    if any(int(value) for value in uvm_failures):
        return "FAIL"
    cleaned = re.sub(r"(?i)\b(?:FAIL(?:ED|URES?)?|ERRORS?|FATALS?)\s*[=:]\s*0\b|\b0\s+(?:failed|failures|errors)\b"
                     r"|\bFAIL(?:ED)? (?:tests|checks|count)\s*[=:]\s*0\b", "", text)
    if exit_code != 0 or re.search(FAIL_PATTERN, cleaned) or any(map(reports_failure, text.split("\n"))):
        return "FAIL"
    cocotb = re.search(r"TESTS\s*=\s*(\d+)\s+PASS\s*=\s*(\d+)\s+FAIL\s*=\s*0\b", text)
    if completion(text, pass_pattern) == "complete" or (cocotb and int(cocotb[1]) > 0 and cocotb[1] == cocotb[2]):
        return "PASS"
    return "INCONCLUSIVE"


def unchanged(sources: dict[str, str], identity: dict[str, str] | None = None) -> bool:
    identity = identity if isinstance(identity, dict) else {}
    return bool(sources) and all(source_matches(Path(path), expected, identity.get(path))
                                 for path, expected in sources.items())


def process_identity(pid: int) -> str:
    try:
        stat=Path(f"/proc/{pid}/stat").read_text().rsplit(") ",1)[1].split()
        return "proc:"+stat[19]
    except (OSError,IndexError):
        import subprocess
        try:
            result=subprocess.run(["ps","-p",str(pid),"-o","lstart="],capture_output=True,text=True)
            return result.stdout.strip() if result.returncode==0 else ""
        except (OSError, subprocess.SubprocessError):
            # Sandboxed macOS (Seatbelt) may block setuid /bin/ps with EPERM.
            # Fall back to checking process liveness via signal 0.
            try:
                os.kill(pid, 0)
                return f"pid:{pid}"
            except OSError:
                return ""


def pre_init_state_root(root: Path) -> Path | None:
    # Hooks treat any .rat/ as a RAT project. Before rat-init-project, keep run records
    # in the plugin data folder so that running a tool does not initialize the folder.
    root = root.resolve()
    folder = os.environ.get("RAT_DATA_DIR") or os.environ.get("CLAUDE_PLUGIN_DATA")
    if not folder or (root / ".rat").exists() or (root / ".rtl-agent-team").exists():
        return None
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", root.name) or "root"
    return Path(folder) / "projects" / (name + "-" + hashlib.sha256(str(root).encode()).hexdigest()[:12])


def runtime_state_root(root: Path) -> Path:
    legacy = root / ".rtl-agent-team"
    if legacy.is_dir() and not (root / ".rat").exists():
        return legacy
    return pre_init_state_root(root) or root / ".rat"


def state_within_bounds(root: Path, path: Path) -> bool:
    outside = pre_init_state_root(root)
    path = path.resolve()
    return path.is_relative_to(root.resolve()) or (outside is not None and path.is_relative_to(outside.resolve()))


def begin(args) -> int:
    print(begin_record(args))
    return 0


def begin_record(args) -> Path:
    root = Path(args.root).resolve()
    outdir = Path(args.outdir).resolve()
    state = runtime_state_root(root) / "state"
    if not state_within_bounds(root, state):
        raise ValueError("evidence state directory escapes the project")
    if args.run_only:
        build = json.loads((outdir / ".rat-build.json").read_text())
        if (build["tool"] != args.tool or build["top"] != args.top
                or build.get("context", "") != args.context
                or not unchanged(build["sources"], build.get("source_identity"))):
            raise ValueError("compiled sources changed; compile again before running")
        if not build.get("artifacts") or not unchanged(build["artifacts"]):
            raise ValueError("compiled artifacts changed or are missing; compile again before running")
        sources = build["sources"]
        identity = build.get("source_identity", {})
        unreached = build.get("not_exercised")
        settings = {key: build[key] for key in ("filelist_defines", "search", "hdl_files", "header_conflicts", "shadowed") if key in build}
    else:
        details: dict = {}
        options = getattr(args, "options", None)
        paths = source_paths(root, args.source, args.filelist, details, extra_includes=args.include_dir,
                             options=options, cwd=outdir if options else None)  # run_sim.sh compiles in outdir
        arguments = details["filelist_args"]
        settings = {"filelist_defines": details["defines"],
                    "search": [*map(str, details["includes"]), *(option + " " + value for option, value in
                               zip(arguments, arguments[1:]) if option in ("-v", "-y"))]}
        if details["hdl_files"] is not None:
            settings["hdl_files"] = list(map(str, details["hdl_files"]))  # what the simulator can read, in its order
        sources = {str(path): digest(path) for path in paths}
        for name in args.dependency:
            dependency = (root / name).resolve(strict=True)
            sources[str(dependency)] = digest(dependency)
        identity = source_identity(sources)
        unreached = record_not_exercised(root, args, paths, details)
        def show(path: Path) -> str:
            return str(path.relative_to(root) if path.is_relative_to(root) else path)
        if details["header_conflicts"]:
            settings["header_conflicts"] = details["header_conflicts"]
        # Verilator may have loaded a module, with its includes, that is in no list.
        if args.tool != "verilator" or unreached is not None:
            settings["shadowed"] = {show(path): show(read) for path, read in details["shadowed"].items()}
    if not sources:
        raise ValueError("simulation evidence requires identifiable source inputs")
    record = {"schema_version": 1, "run_id": uuid.uuid4().hex, "root": str(root),
              "outdir": str(outdir), "state_dir": str(state), "tool": args.tool, "top": args.top,
              "sources": sources, "source_identity": identity, "context": args.context, "verdict": "RUNNING", "started_at": time.time(),
              "runner_pid": args.runner_pid or os.getppid(),
              "runner_identity": process_identity(args.runner_pid or os.getppid()), "host": socket.gethostname(),
              "compile_only": args.compile_only, "artifact_paths": args.artifact, **settings}
    if unreached is not None:
        record["not_exercised"] = unreached  # relative to root, so evidence from an execution host still names them
    if getattr(args, "seeds", None) is not None:
        record["seeds"] = args.seeds.split()
        record["runtime_args"] = getattr(args, "runtime_args", "")
    if os.environ.get("RAT_EXPERIMENT_ID"):
        record["experiment_id"] = os.environ["RAT_EXPERIMENT_ID"]
    if not args.compile_only and (root / POINT_PLAN).is_file():
        record["point_fingerprints"] = planned_fingerprints(root)
    target = state / "verify-runs" / (record["run_id"] + ".json")
    atomic_json(target, record)
    return target


def text_names(code: str) -> set[str]:
    return set(re.findall(r"[\w$]+", code)) | included_names([code])


def included_names(codes) -> set[str]:
    return {Path(match["name"]).name for code in codes for match in re.finditer(INCLUDE, code, re.M) if match["name"]}


def design_codes(record: dict) -> list[str]:
    """Code of the HDL files that the top can use."""
    return [hdl_code(Path(name)) for name in sorted(exercised(record, record["hdl_files"]))]


def missing_top(record: dict) -> str:
    """Why a failed compilation could not find its top; empty unless no source can define it."""
    top, options = record["top"], record["context"]
    if EXTRA_SOURCES.search(options) or re.search(r"[$`~*?{]|\.s?v[hp]?\b|-file\b", options):
        return ""
    if not re.fullmatch(r"[A-Za-z_][\w$]*", top):  # library.cell:view is not text of a source
        return ""
    if "hdl_files" not in record or any(value.startswith("-y ") for value in record["search"]):
        return ""  # an include that cannot be followed, or a library directory
    word = re.compile(rf"(?<![\w$]){re.escape(top)}(?![\w$])|" + HDL_ENCRYPTED.pattern
                      + "|" + UNIT_START + r"\s+(?:(?:automatic|static)\s+)?[\w$]*`")  # a macro forms the name
    if any(word.search(path.read_text(encoding="utf-8", errors="replace")) for path in map(Path, record["hdl_files"])):
        return ""
    return f"no compiled source contains {top}. Add its file to the filelist, or pass the testbench module with --top"


# Options and files that can drive a top from outside its HDL.
DRIVER = re.compile(r"\.(?:c|cc|cpp|cxx|tcl|do)\b|--exe\b|vpi|pli|[\s|]-(?:m|load|do|input|ucli)\b", re.I)
# HDL that drives itself, ends the run or reports something. A # before a parameter list, in <= #1 or in ## is no delay.
STIMULUS = re.compile(r"\$(?:finish|stop|f?(?:display|write|strobe|monitor)|info|warning|fopen)|#")
NO_DELAY = re.compile(r"##|<=\s*#|#\s*\(\s*(?:parameter\b|\.|\))|(?<!:)(?<!:\s)\b(?!(?:always|initial|final|begin|end|"
                      r"forever|do|else|fork|join|join_any|join_none|assign|wire)\b)[\w$]+\s*#\s*\(")


def undriven_top(record: dict) -> str:
    """Why a run without a summary tested nothing; empty unless nothing in the design or outside it drives the top."""
    if (DRIVER.search(record["context"] + " " + record.get("runtime_args", "")) or "hdl_files" not in record
            or any(re.fullmatch(MODEL_SUFFIX, Path(name).suffix[1:], re.I)
                   for name in record["sources"].keys() - set(record["hdl_files"]))):
        return ""
    codes = design_codes(record)
    # An imported C function can check and report by itself; hdl_code() leaves "" of "DPI-C".
    if any(STIMULUS.search(NO_DELAY.sub(" ", code)) or re.search(r'\bimport\s*""', code) for code in codes):
        return ""
    unit = re.compile(UNIT_START + rf"\s+(?:(?:automatic|static)\s+)?{re.escape(record['top'])}(?![\w$])(.*?)"
                      + UNIT_END, re.S)
    units = [re.sub(r"\bimport\b[^;]*;", " ", text) for code in codes for text in unit.findall(code)]
    for text in units:
        found = 1
        while found:  # an input inside a condition may not exist
            text, found = re.subn(r"`ifn?def\b(?:(?!`ifn?def\b|`endif\b).)*`endif\b", " ", text, flags=re.S)
        header, _, body = text.partition(";")
        body = re.sub(r"\b(function|task|clocking)\b.*?\bend\1\b", " ", body, flags=re.S)
        declared = re.search(r"\binput\b", header) or any(
            re.search(rf"\binput\b[^;()]*\b{name}\b", body) for name in re.findall(r"\w+", header))
        if not declared or re.search(r"\binput\b[^,)]*=", header):  # a bench can have an input with a default
            return ""
    return (f"{record['top']} has input ports and nothing drives them. Pass the testbench module with --top"
            if units else "")


def undriven(args) -> int:
    print(undriven_top(json.loads(Path(args.snapshot).read_text())))
    return 0


def finish(args) -> int:
    target = Path(args.snapshot)
    record = json.loads(target.read_text())
    log = Path(args.log)
    text = log.read_text(errors="replace") if log.is_file() else ""
    runtime_log=Path(args.runtime_log) if args.runtime_log else None
    runtime_text=runtime_log.read_text(errors="replace") if runtime_log and runtime_log.is_file() else "" if runtime_log else text
    pass_pattern = getattr(args, "pass_pattern", PASS_PATTERN)
    verdict = classify(args.exit_code, runtime_text, pass_pattern)
    all_logs=classify(args.exit_code,text,check_points=False)
    if all_logs in ("FAIL","TIMEOUT","STALL","HANG"): verdict=all_logs
    no_summary = verdict == "INCONCLUSIVE"
    if args.compile_only and args.exit_code == 0 and verdict not in ("FAIL","TIMEOUT","STALL","HANG"):
        verdict = "COMPILED"
    artifacts={}
    for name in record.get("artifact_paths",[]):
        artifact=Path(name)
        files=[artifact] if artifact.is_file() else list(artifact.rglob("*")) if artifact.is_dir() else []
        files=[path for path in files if path.is_file()]
        if not files and verdict in ("PASS","COMPILED"): verdict="INCONCLUSIVE"
        artifacts.update({str(path.resolve()):digest(path) for path in files})
    record["artifacts"]=artifacts
    record["sources_fresh"]=unchanged(record["sources"], record.get("source_identity"))
    if not record["sources_fresh"] and verdict in ("PASS","COMPILED"):
        verdict = "INCONCLUSIVE"
    # Wrapped runners (eda_runner.py verify-run) name a binding they could not establish.
    unbound = getattr(args, "unbound", "")
    if unbound:
        record["unbound_reason"] = unbound
        if verdict in ("PASS", "COMPILED"):
            verdict = "INCONCLUSIVE"
    # Only run_sim.sh knows which phase ended the run.
    phase = getattr(args, "phase", "")
    not_run = getattr(args, "not_run", "") if verdict == "FAIL" else ""
    if record["sources_fresh"] and not not_run:
        if phase == "compile" and verdict == "FAIL" and args.exit_code:
            not_run = missing_top(record)
        elif phase == "run" and (no_summary or verdict in ("TIMEOUT", "STALL")):
            not_run = undriven_top(record)
    if not_run:
        verdict = "NOT_RUN"
        record["not_run_reason"] = not_run
        print(f"[run_sim] nothing was simulated: {not_run}.")
    elif phase == "compile" and verdict in ("FAIL", "TIMEOUT", "STALL"):
        record["failed_before_simulation"] = True
    if os.environ.get("RAT_RERUN_COMMAND"):  # only text for the Stop message, no part of the case
        record["command"] = os.environ["RAT_RERUN_COMMAND"]
    record.update(getattr(args, "extra", None) or {})
    record.update(verdict=verdict, completed_at=time.time(), exit_code=args.exit_code,
                  log=str(log.resolve()), log_sha256=digest(log) if log.is_file() else None)
    failed_seeds = getattr(args, "failed_seeds", "").split()
    if failed_seeds and set(failed_seeds) <= set(record.get("seeds", [])):
        record["failed_seeds"] = failed_seeds
    if runtime_log:
        record["runtime_log"]={"path":str(runtime_log.resolve()),"sha256":digest(runtime_log) if runtime_log.is_file() else None}
    record["check_points_classified"] = True
    if args.seed_log:
        try:
            expected = record["runtime_log"]["sha256"] if runtime_log else record["log_sha256"]
            record["seed_log_sizes"] = seed_log_sizes(args.seed_log, expected)
        except (OSError, ValueError) as exc:
            record["seed_log_error"] = str(exc)
            print(f"[run_sim] {exc}", file=sys.stderr)
            if verdict in ("PASS", "COMPILED"):
                record["verdict"] = verdict = "INCONCLUSIVE"
    atomic_json(target, record)
    if no_summary and verdict == "INCONCLUSIVE":
        reason = ("the summary reports zero checks." if completion(runtime_text, pass_pattern) == "zero" else
                  "no line says that the whole run passed. The testbench must print RAT_SIM_PASS after all checks pass.")
        print(f"[{getattr(args, 'label', 'run_sim')}] {reason}")
    if verdict in ("PASS", "COMPILED"):
        atomic_json(Path(record["outdir"]) / ".rat-build.json", record)
    index = Path(record["state_dir"]) / "verify-evidence.json"
    lock = index.with_suffix(".lock")
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "w") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        data: dict = json.loads(index.read_text()) if index.is_file() else {"schema_version": 1, "runs": []}
        data["runs"].append(record)
        atomic_json(index, data)
    if verdict == "PASS" and record.get("not_exercised"):
        print(f"[{getattr(args, 'label', 'run_sim')}] not verified by this run, because {record['top']} never "
              f"instantiates {name_list(record['not_exercised'])}")
    encoding = sys.stdout.encoding or "utf-8"
    for note in record.get("header_conflicts", ()):  # a name that the locale cannot print must not end a passing run
        note = note.encode(encoding, "backslashreplace").decode(encoding)
        print(f"[{getattr(args, 'label', 'run_sim')}] WARNING: {note}")
    print(f"[{getattr(args, 'label', 'run_sim')}] verdict={verdict}; evidence={target}")
    return args.exit_code if args.exit_code else (0 if verdict in ("PASS", "COMPILED") else 3)


def tracked_paths(root: Path, lines) -> set[str]:
    # A deleted or renamed file has no behavior left to verify; legacy entries that
    # were parsed from command text name no file at all.
    paths = {(root / line.strip()).resolve() for line in lines if line.strip()}
    results = (root / "experiment").resolve()  # run results, also in tracking files written before this rule
    return {str(path) for path in paths if path.is_file() and not path.is_relative_to(results)}


def tracked_files(root: Path, track: Path) -> set[str]:
    return tracked_paths(root, track.read_text().splitlines())


def logged_verdict(record: dict) -> str:
    """A PASS needs intact logs; a recorded failure survives log rotation."""
    if record["verdict"] != "PASS":
        return record["verdict"]
    log = Path(record["log"])
    if not log.is_file() or digest(log) != record["log_sha256"]:
        return "INVALID"
    runtime = record.get("runtime_log")
    if runtime:
        log = Path(runtime["path"])
        if not log.is_file() or digest(log) != runtime["sha256"]:
            return "INVALID"
    if record.get("check_points_classified") is not True:
        with log.open(encoding="utf-8", errors="replace") as stream:
            if log_has_failed_point(stream):
                return "FAIL"
    return "PASS"


# Commands that print text but run nothing; a runner that only echoes a token proves nothing.
NOT_RUNNERS = {"echo", "printf", "true", "false", ":", "cat", "yes", "test", "["}
INTERPRETERS = {"sh", "bash", "dash", "ksh", "zsh", "csh", "tcsh", "python", "python3", "perl", "tclsh"}
RUNNER_HINT = "pass the project runner script directly, or invoke it with an interpreter"


def project_runner_file(root: Path, name: Path) -> str:
    path = root / name
    resolved = path.resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError(f"cannot bind project runner file {name}; {RUNNER_HINT}")
    return str(path if path.is_relative_to(root) else resolved)


def interpreter_script(name: str, arguments: list[str]) -> Path:
    options = iter(arguments)
    for token in options:
        if token == "--":
            token = next(options, "")
        elif token.startswith("-"):
            if name.startswith("python") and token in {"-B", "-E", "-I", "-O", "-OO", "-S", "-s", "-u", "-q"}:
                continue
            if name in {"sh", "bash", "dash", "ksh", "zsh"}:
                if re.fullmatch(r"-[efuvx]+", token):
                    continue
                if token == "-o" and next(options, "") in {"pipefail", "errexit", "nounset"}:
                    continue
            if (name == "perl" and token == "-w") or (name in {"csh", "tcsh"} and token == "-f"):
                continue
            break
        if token and token != "-":
            return Path(token)
        break
    raise ValueError(f"{name} must run an identifiable project script; {RUNNER_HINT}")


DEFAULT_MAKEFILES = ("GNUmakefile", "makefile", "Makefile")


def makefile_spelling(path: Path) -> Path:
    """Use the stored spelling of a default makefile on case-insensitive volumes."""
    if path.name in DEFAULT_MAKEFILES and path.is_file():
        try:
            names = os.listdir(path.parent)
        except PermissionError:  # A known file can be readable inside a search-only directory.
            return path
        if path.name not in names:
            for name in names:
                if name.lower() == path.name.lower() and path.samefile(path.with_name(name)):
                    return path.with_name(name)
    return path


def make_runner_files(root: Path, arguments: list[str]) -> list[str]:
    directory = root
    makefiles = []
    parse_flags = True
    options = iter(arguments)
    for token in options:
        if parse_flags and token == "--":
            parse_flags = False
            continue
        match = re.fullmatch(r"(-C|-f)(.*)|(--directory|--file|--makefile)(?:=(.*))?", token) if parse_flags else None
        if match:
            flag = match[1] or match[3]
            value = match[4] if match[4] is not None else match[2] or next(options, "")
            if not value or value == "-":
                raise ValueError(f"{flag} needs a project path; {RUNNER_HINT}")
            if flag in {"-C", "--directory"}:
                directory = (directory / value).resolve()
            else:
                makefiles.append(value)
        elif parse_flags and (token in {"-s", "--silent", "--no-print-directory", "-B", "--always-make"}
                             or re.fullmatch(r"-j[0-9]*|--jobs=[0-9]+", token)):
            continue
        elif ("=" in token and token.partition("=")[0] in {"MAKEFLAGS", "GNUMAKEFLAGS", "MAKEFILES"}
              or not re.fullmatch(r"[A-Za-z0-9_./][A-Za-z0-9_./:+-]*|[A-Za-z_][A-Za-z0-9_]*=[ A-Za-z0-9_./=:+,-]*", token)):
            raise ValueError(f"cannot bind this make invocation; {RUNNER_HINT}")
    if not directory.is_relative_to(root):
        raise ValueError(f"make must run inside the project; {RUNNER_HINT}")
    if not makefiles:
        makefiles = [next((name for name in DEFAULT_MAKEFILES
                           if (directory / name).is_file()), "Makefile")]
    return [project_runner_file(root, makefile_spelling(directory / name)) for name in makefiles]


def runner_files(root: Path, argv: list[str], remote_host: str | None, remote_root: str | None,
                 *, legacy: bool = False) -> list[str]:
    """Bind verification to the file selected by the actual invocation."""
    command = argv[0]
    executable = root / command if "/" in command else None
    if not legacy:
        search_path = os.pathsep.join(str(root / entry) for entry in os.get_exec_path())
        executable = executable or shutil.which(command, path=search_path)
        if not executable or not Path(executable).is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f"runner not found or not executable: {command}")
    name = Path(command).name
    if name in NOT_RUNNERS:
        raise ValueError(f"{command} runs no simulation; {RUNNER_HINT}")
    if name in INTERPRETERS or re.fullmatch(r"python[0-9]+(?:\.[0-9]+)?", name):
        return [project_runner_file(root, interpreter_script(name, argv[1:]))]
    if name in {"make", "gmake"}:
        return make_runner_files(root, argv[1:])
    if name == "ssh":
        # ssh sends one command string to the login shell. Bind only a literal invocation.
        if legacy:
            raise ValueError("older direct SSH evidence did not bind a remote runner")
        remote_command = " ".join(argv[2:])
        if not remote_root or not remote_host or argv[1:2] != [remote_host] or not re.fullmatch(
                r"""(?:[a-zA-Z0-9_:@%+=,./ -]|'[^'\r\n]*'|"[^"\\`$\r\n]*")+""", remote_command):
            raise ValueError(f"direct ssh needs a matching --remote-host and a literal runner path; {RUNNER_HINT}")
        words = shlex.split(remote_command)
        script = Path(words[0]) if words else Path()
        if not script.is_absolute() or not script.is_relative_to(remote_root) or ".." in script.parts:
            raise ValueError(f"ssh must run an absolute script under --remote-root; {RUNNER_HINT}")
        return [project_runner_file(root, script.relative_to(remote_root))]
    if executable is None:
        raise ValueError("older verification evidence did not resolve the runner on PATH")
    return [project_runner_file(root, Path(executable))]


def case_source_names(record: dict, paths) -> frozenset[str]:
    # Older make records can hold a filesystem alias. Compare their current
    # spelling only after checking the original paths and content hashes.
    argv = record.get("argv")
    if record.get("origin") == "verify-run" and argv and Path(argv[0]).name in {"gmake", "make"}:
        return frozenset(str(makefile_spelling(Path(name))) for name in paths)
    return frozenset(paths)


def bound_runner(record: dict, sources: frozenset[str]) -> bool:
    if record.get("origin") != "verify-run":
        return True
    root = Path(record["root"]).resolve()
    if "runner_files" in record:
        files = record["runner_files"]
        if not isinstance(files, list) or not files:
            return False
        paths = [project_runner_file(root, Path(name)) for name in files]
    else:
        # Legacy evidence identified explicit project scripts, but guessed PATH
        # commands. Only reuse a PASS when its selected file was actually hashed.
        argv = record.get("argv")
        if not isinstance(argv, list) or not argv:
            return False
        paths = runner_files(root, argv, record.get("remote_host"), record.get("remote_root"), legacy=True)
    return case_source_names(record, (str(Path(path).resolve()) for path in paths)) <= sources


def has_implicit_top(record: dict) -> bool:
    """Identify old run_sim records that compiled without selecting the stated top."""
    tool, top, context = (record.get(field, "") for field in ("tool", "top", "context"))
    flag = {"iverilog": "-s", "vcs": "-top"}.get(tool)
    return bool(flag and context.startswith(tool + "|") and not context.endswith(f"|{flag} {top}"))


def name_list(names: list) -> str:
    return ", ".join(names[:10]) + (f", and {len(names) - 10} more" if len(names) > 10 else "")


def exercised(record: dict, files) -> set[str]:
    """Files the simulated top uses; a record without not_exercised speaks for every source."""
    return set(files) - {str(Path(record["root"]) / name) for name in record.get("not_exercised") or ()}


# Tool arguments that change no define, parameter or source.
HARMLESS_ARGUMENT = re.compile(r"-W[\w-]*|--?trace[\w-]*|--?coverage[\w-]*|--?assert|--?timing|-O\w*|-j|\d+|"
                               r"-g20\d\d(?:-\w+)?|-full64")


NATIVE = re.compile(r"\.(?:c|cc|cpp|cxx|o|a|dylib|dll|sl|so[.\d]*)$", re.I)


def run_settings(record: dict) -> tuple:
    """(what the HDL of a run_sim.sh record compiled with, its C inputs, its tool arguments); raises for any other record."""
    tool, top, defines, parameters, trace, library, arguments = record["context"].split("|", 6)
    if (tool, top) != (record["tool"], record["top"]):
        raise ValueError("not a run_sim.sh record")
    flag = {"iverilog": f"|-s {top}", "vcs": f"|-top {top}"}.get(tool, "")
    # --trace defines TRACE_EN for Icarus.
    settings = (top, defines, tool == "iverilog" and trace == "1", record["filelist_defines"], parameters, record["search"])
    # A library is a source too, under a path that an import from an execution host has adapted.
    native = {name for name in record["sources"] if NATIVE.search(name)}
    if library and not any(re.search(r"\.(?:a|dylib|dll|sl|so[.\d]*)$", name, re.I) for name in native):
        raise ValueError("unrecognized DPI library name")
    return settings, native, arguments[:len(arguments) - len(flag)]


def only_own_guards(needed: list, built: list, codes: list) -> bool:
    """True when every macro is the include guard of one file, so the added files change no needed file."""
    added = [code for name, code in zip(built, codes) if name not in needed]
    if ([name for name in built if name in needed] != needed
            or any(re.search(r"`include\b(?!\s*\")", code) for code in added)
            # The later include of a guarded header that an added file reads first is empty.
            or included_names(added) & {Path(name).name for name in needed}):
        return False
    for number, code in enumerate(codes):
        if "`undef" in code or HDL_ENCRYPTED.search(code):
            return False
        if "`define" in code:
            guard = re.match(r"\s*`ifndef\s+(\w+)\s+`define\s+\1[ \t]*\r?\n", code)
            if not guard or code.count("`define") > 1 or any(
                    re.search(rf"\b{guard[1]}\b", other) for other in codes[:number] + codes[number + 1:]):
                return False
    return True


def built_later(failure: dict, record: dict) -> bool:
    """True when a PASS built and simulated all that a failure before its simulation would have.

    The same top over the same files and settings then compiles, so the cause was the tool, its options or a
    file missing from the list. Another top proves nothing: names cannot show that it elaborates the failed one.
    """
    try:
        (settings, native, arguments), (used, linked, passed) = run_settings(failure), run_settings(record)
        needed, built = failure["hdl_files"], record["hdl_files"]
        if (record["started_at"] < failure["completed_at"] or settings != used
                # Other plusargs, seeds, C++ harnesses or DPI libraries are another test.
                or failure.get("runtime_args", "") != record.get("runtime_args", "")
                or not set(failure.get("seeds") or [None]) <= set(record.get("seeds") or [None])
                or not native <= linked
                # The other simulator can read other headers.
                or record["tool"] != failure["tool"] and "shadowed" in failure and "shadowed" in record
                and failure["shadowed"].keys() != record["shadowed"].keys()
                # A forgotten C++ main drives the DUT; one added to a bench replaces that bench.
                or not undriven_top(failure) and any(
                    re.search(r"\bmain\s*\(", Path(name).read_text(errors="replace")) for name in linked - native)
                or "$" in str(settings) + arguments + failure.get("runtime_args", "")  # the environment can have changed since
                or not exercised(failure, needed) <= exercised(record, built)
                or not ((record["tool"] == failure["tool"] and arguments == passed)
                        or all(map(HARMLESS_ARGUMENT.fullmatch, (arguments + " " + passed).split())))):
            return False
        codes = [hdl_code(Path(name)) for name in built]
        if (needed != built and any(re.search(r"`(?:define|undef)", code) for code in codes)
                and not only_own_guards(needed, built, codes)):
            return False  # a macro of another file, or another order, changes what the same text means
        if record["tool"] != failure["tool"]:
            named = "|".join([PREDEFINED[record["tool"]], PREDEFINED[failure["tool"]], "ICARUS", "SYSTEMVERILOG", "SV_COV_"])
            predefined = re.compile(PREDEFINED_ANY + "|" + named)
            tested = {match["macro"] for code in codes for match in re.finditer(CONDITION, code)}
            tested |= {name for code in codes for name in re.findall(r"`(\w+)", code)} - {"__FILE__", "__LINE__"}
            # An include guard can look like __NAME__, but __VERILATOR... is then a default for that simulator's macro.
            guards = {name for code in codes for name, _, _ in HDL_DEFINE.findall(code)
                      if not re.match(f"_*(?:{named})", name)}
            return not any(predefined.fullmatch(macro) for macro in tested - guards - {None})
        return True
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return False


def assess_records(tracked: set[str], records: list, unused: dict | None = None) -> tuple[set[str], list, list]:
    """Clear current files with an intact PASS and no unresolved failed case.

    unused collects files that a current PASS did not exercise: that run's top and, if the simulator
    read another file of the same name, that file.
    """
    remaining = set(tracked)
    used = []
    passed_at: dict[tuple, float] = {}
    legacy_passed_at: dict[tuple, float] = {}
    failed = []
    passed = []
    unresolved = []
    for record in records if isinstance(records, list) else ():
        try:
            sources = record["sources"]
            hit = tracked.intersection(sources)
            if not hit or record.get("compile_only") or has_implicit_top(record):
                continue
            if not unchanged(sources, record.get("source_identity")):
                continue
            verdict = logged_verdict(record)
            if verdict not in ("PASS", "FAIL", "TIMEOUT", "STALL", "HANG", "INCONCLUSIVE"):
                continue
            invocation = (record.get("tool"), record.get("top"), record.get("context"),
                          record.get("runtime_args", ""), tuple(record.get("argv", [])),
                          record.get("remote_host"), record.get("remote_root"))
            case_sources = case_source_names(record, sources)
            case = (invocation, case_sources)
            seeds = record.get("seeds") or [None]
            if verdict == "PASS":
                if not bound_runner(record, case_sources):
                    continue
                passed.append(record)
                legacy_case = None
                if record.get("origin") == "verify-run" and record.get("runner_files"):
                    # The old source set may lack the newly bound runner. A matching
                    # rerun can resolve that failure once this runner also passes.
                    root = Path(record["root"])
                    newly_bound = {str((root / name).resolve()) for name in record["runner_files"]}
                    legacy_case = (invocation, case_sources - case_source_names(record, newly_bound))
                for seed in seeds:
                    key = (case, seed)
                    passed_at[key] = max(passed_at.get(key, 0), record.get("started_at", 0))
                    if legacy_case:
                        legacy_key = (legacy_case, seed)
                        legacy_passed_at[legacy_key] = max(legacy_passed_at.get(legacy_key, 0), record.get("started_at", 0))
                # A rerun resolves its failed case above even when it exercises none of the tracked files.
                unread = {str(Path(record["root"]) / name): read for name, read in record.get("shadowed", {}).items()}
                used_here = exercised(record, hit) - unread.keys()
                if unused is not None:
                    unused.update({path: (record.get("top"), unread.get(path, "")) for path in hit - used_here})
                hit = used_here
                if remaining & hit:
                    used.append((record, remaining & hit))
                    remaining -= hit
            elif hit := exercised(record, hit):
                for seed in record.get("failed_seeds") or seeds:
                    # Older bundled records omitted seed identity, so a new passing seed
                    # cannot certify the old failing seed. verify-run already stored argv.
                    known = "seeds" in record or record.get("origin") == "verify-run"
                    failed.append(((case, seed), record, hit, known))
        except (AttributeError, OSError, ValueError, KeyError, TypeError):
            continue
    for key, record, hit, known in failed:
        # An overlapping PASS that started before the failure finished is not a rerun.
        finished = record.get("completed_at")
        rerun = passed_at.get(key, -1)
        if record.get("origin") == "verify-run" and "runner_files" not in record:
            rerun = max(rerun, legacy_passed_at.get(key, -1))
        if known and isinstance(finished, (int, float)) and rerun >= finished:
            continue
        if record.get("failed_before_simulation") is True and any(built_later(record, later) for later in passed):
            continue
        remaining.update(hit)
        unresolved.append((record, key[1]))
    return remaining, used, unresolved


def recorded_runs(index: Path) -> list:
    try:
        records = json.loads(index.read_text())["runs"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return records if isinstance(records, list) else []


def clearing(root: Path, tracked: set[str], index: Path, failures=None, unused=None) -> tuple[set[str], list]:
    remaining, used, unresolved = assess_records(tracked, recorded_runs(index), unused)
    if failures is not None:
        failures.extend(unresolved)
    return remaining, used


# An absolute or ~ path in a command line, also after an option, as in --ws=/a, -I/a and host:/a.
LONE_PATH = re.compile(r"""(?:(?<![\w.)}*?-])|(?<=[\s='"]-[A-Za-z]))(?:~\w*)?/[^\s'":,;=]*""")


def names_host_path(record: dict, text: str) -> bool:
    """The text may name a directory of a remote host: a path outside the project and the plugin."""
    bases = [str(base) for base in (record.get("root"), Path(__file__).resolve().parents[1]) if base]
    return any(".." in found[0].split("/") or not any(
        re.match(re.escape(base) + r"""(?:$|[/\s'":,;=])""", text[found.start():]) for base in bases)
        for found in LONE_PATH.finditer(text))


def failed_case_labels(failures) -> str:
    labels = []
    for record, seed in failures:
        argv = " ".join(record.get("argv", []))
        if argv and names_host_path(record, argv):
            argv = f"verify-run {record.get('run_id')} ({Path(record['argv'][0]).name})"
        case = record.get("top") or argv or record.get("tool", "simulation")
        if seed is not None:
            case += f" seed {seed}"
        elif "seeds" not in record and record.get("origin") != "verify-run":
            case += " (legacy run with unknown seed)"
        if record.get("runtime_args"):
            case += " " + record["runtime_args"]
        labels.append(case)
    return ", ".join(dict.fromkeys(labels))[:400]


def rerun_commands(remaining: set[str], index: Path, failures, limit: int = 3, length: int = 1000) -> list[str]:
    """Commands that repeat the runs of the remaining files: unresolved failures first, then failed runs, then passed ones."""
    unresolved = {record.get("run_id") for record, _ in failures}
    last: dict[str, tuple] = {}
    for record in recorded_runs(index):
        try:
            command, files = record["command"], remaining & exercised(record, record["sources"])
            if files and isinstance(command, str) and not record.get("compile_only") and record["verdict"] != "NOT_RUN":
                rank = 0 if record["run_id"] in unresolved else 1 if record["verdict"] != "PASS" else 2
                last.pop(command, None)  # the newest run of a command counts
                last[command] = rank, files, record
        except (AttributeError, KeyError, TypeError):
            continue
    shown: list[str] = []
    for command, (rank, files, record) in sorted(reversed(list(last.items())), key=lambda item: item[1][0]):
        if len(shown) == limit or (rank and not files & remaining):
            continue
        remaining = remaining - files
        # A directory of an execution host, a control character or a broken character stays out of the message.
        if (len(command) > length or not command.isprintable() or record.get("remote_root")
                or record.get("origin") == "verify-run" and names_host_path(record, command.partition(" verify-run ")[2])):
            command = f"<the command of run {record['run_id']} in {index}>"
        length -= len(command)
        shown.append(command)
    return shown


def unverified(args) -> int:
    root = Path(args.root).resolve()
    remaining, _ = clearing(root, tracked_files(root, Path(args.track)), Path(args.track).parent / "verify-evidence.json")
    for path in sorted(remaining):
        candidate = Path(path)
        print(candidate.relative_to(root) if candidate.is_relative_to(root) else candidate)
    return bool(remaining)


def running_cover(root: Path, tracked: set[str], runs: Path) -> bool:
    """True when live runs on this host, over unchanged inputs, cover every tracked file."""
    covered = set()
    for path in runs.glob("*.json"):
        try:
            record = json.loads(path.read_text())
            if (record["verdict"] != "RUNNING" or record.get("compile_only")
                    or record.get("host") != socket.gethostname()
                    or not record.get("runner_identity")
                    or process_identity(record["runner_pid"]) != record["runner_identity"]
                    or not unchanged(record["sources"], record.get("source_identity"))):
                continue
            os.kill(record["runner_pid"], 0)
            covered.update(exercised(record, record["sources"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return bool(tracked) and tracked <= covered


def pending_run(args) -> int:
    root = Path(args.root).resolve()
    track = Path(args.track)
    return 0 if running_cover(root, tracked_files(root, track), track.parent / "verify-runs") else 1


def waveform(args) -> int:
    """Write a module that dumps the top, unless the bench does so itself, and print its path."""
    record = json.loads(Path(args.snapshot).read_text())
    outdir, tool, top = Path(record["outdir"]), record["tool"], record["top"]
    codes = {name: hdl_code(Path(name)) for name in record.get("hdl_files") or
             [name for name in record["sources"] if Path(name).suffix in HDL_SUFFIXES]}
    absent, _ = absent_macros(codes.values(), tool, record["context"], record["filelist_defines"])
    # Follow the names from the top. not_exercised is wider: there a header counts even if only an unused bench reads it.
    units = {name: set(UNIT_NAME.findall(code)) for name, code in codes.items()}
    included = included_names(codes.values())
    words = set(re.findall(r"\w+", record["context"]))
    used = {name for name in codes if Path(name).name not in included and scan_hdl(Path(name))["always"]}
    if not any(top in names for names in units.values()):
        used = set(codes)
    words = words.union(*(text_names(codes[name]) for name in used))
    while found := {name for name in codes.keys() - used if units[name] & words or Path(name).name in words}:
        used |= found
        words = words.union(*(text_names(codes[name]) for name in found))
    calls = set()
    for name in used:
        calls.update(match[0] for match in live(codes[name], r"\$dump(?:vars|file)\b", absent))
        # Neither simulator creates the directory of a dump file.
        for folder in re.findall(r'\$dumpfile\s*\((?:\s*\$sformatf\s*\()?\s*"([^"%\n]*)/',
                                 Path(name).read_text(errors="replace")):
            folder = (outdir / folder).resolve()
            if folder.is_relative_to(outdir):
                folder.mkdir(parents=True, exist_ok=True)
    # Icarus writes dump.vcd for a $dumpvars without a $dumpfile; Verilator ignores it.
    if "$dumpvars" in calls and (tool == "iverilog" or "$dumpfile" in calls) or not re.fullmatch(r"[A-Za-z_]\w*", top):
        return 0
    name = f'$dumpfile("{top}.{args.format}");'
    if tool == "verilator":  # one top only, and the file must have its name before any $dumpvars runs
        text = ("/* verilator lint_off DECLFILENAME */\n/* verilator lint_off UNUSEDSIGNAL */\nmodule rat_wave_dump;\n"
                f"  function automatic bit named(); {name} return 1'b1; endfunction\n  bit file_named = named();\n"
                f"  initial $dumpvars(0, {top});\nendmodule\nbind {top} rat_wave_dump u_rat_wave_dump ();\n")
    else:
        text = f"module rat_wave_dump;\n  initial begin {name} $dumpvars(0, {top}); end\nendmodule\n"
    helper = outdir / f"rat_wave_dump_{top}.inc"  # not .sv: the output directory can hold benches that a glob compiles
    helper.write_text(text)
    print(helper)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("begin")
    for name in ("root", "outdir", "tool", "top"):
        start.add_argument("--" + name, required=True)
    start.add_argument("--context", default="")
    start.add_argument("--options", help="every define and tool argument of the run, as <tool>|...")
    start.add_argument("--seeds", default="")
    start.add_argument("--runtime-args", default="")
    start.add_argument("--source", action="append", default=[])
    start.add_argument("--artifact", action="append", default=[])
    start.add_argument("--include-dir", action="append", default=[])
    start.add_argument("--dependency", action="append", default=[])
    start.add_argument("--filelist", default="")
    start.add_argument("--run-only", action="store_true")
    start.add_argument("--compile-only", action="store_true")
    start.add_argument("--runner-pid", type=int, default=0)
    end = sub.add_parser("finish")
    for name in ("snapshot", "log"):
        end.add_argument("--" + name, required=True)
    end.add_argument("--exit-code", type=int, required=True)
    end.add_argument("--runtime-log", default="")
    end.add_argument("--seed-log", action="append", default=[])
    end.add_argument("--failed-seeds", default="")
    end.add_argument("--compile-only", action="store_true")
    end.add_argument("--phase", choices=["", "compile", "run"], default="")
    end.add_argument("--not-run", default="", help="why the tool could not start")
    check = sub.add_parser("unverified")
    check.add_argument("--root", required=True)
    check.add_argument("--track", required=True)
    waiting = sub.add_parser("pending")
    waiting.add_argument("--root", required=True)
    waiting.add_argument("--track", required=True)
    classification = sub.add_parser("classify")
    classification.add_argument("--log", required=True)
    classification.add_argument("--exit-code", type=int, required=True)
    listing = sub.add_parser("inputs")
    listing.add_argument("--root", required=True)
    listing.add_argument("--filelist", default="")
    listing.add_argument("--source", action="append", default=[])
    listing.add_argument("--options", help="every define and tool argument of the run, as <tool>|...")
    listing.add_argument("--write-filelist")
    listing.add_argument("--relocate-filelist")
    listing.add_argument("--svlens-filelist")
    entries = sub.add_parser("flatten")
    entries.add_argument("--root", required=True)
    entries.add_argument("--filelist", required=True)
    entries.add_argument("--source", action="append", default=[],
                         help="a file that the tool reads besides the filelist; only its includes are checked")
    alone = sub.add_parser("undriven")
    alone.add_argument("--snapshot", required=True)
    dump = sub.add_parser("waveform")
    dump.add_argument("--snapshot", required=True)
    dump.add_argument("--format", choices=["vcd", "fst"], default="vcd")
    args = parser.parse_args()
    if args.command in ("inputs", "flatten"):  # paths as the filelist spells them, in any locale
        sys.stdout.reconfigure(encoding=sys.getfilesystemencoding(), errors="surrogateescape")
    try:
        return {"begin": begin, "waveform": waveform, "undriven": undriven, "finish": finish, "unverified": unverified,
                "pending": pending_run, "inputs": inputs, "flatten": flatten,
                "classify": lambda a: print(classify(a.exit_code, Path(a.log).read_text(errors="replace"))) or 0}[args.command](args)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        print("ERROR" if args.command == "flatten" else "verification evidence error", exc, sep=": ", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
