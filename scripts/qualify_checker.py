"""Run a clean simulation pair for one reviewed RTL edit and one RAT check point."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import sys

from eda_runner import execute
from verify_evidence import CHECK_POINT, atomic_json, classify, digest


def read_points(log):
    """Return (completed, failures) per ID up to the first invalid line, and that line."""
    records = {}
    for line in log.splitlines():
        line = line.strip().removeprefix("# ")
        if not line.startswith("RAT_CHECK_POINT"):
            continue
        match = CHECK_POINT.fullmatch(line)
        if not match or match[1] in records or int(match[3]) > int(match[2]):
            return records, line
        records[match[1]] = int(match[2]), int(match[3])
    return records, None


def point_status(log, code, point):
    records, bad = read_points(log)
    if bad:
        return "invalid"
    completed, failures = records.get(point, (0, 0))
    outcome = classify(code, log)
    if not completed or code >= 124 or outcome in ("TIMEOUT", "STALL", "HANG"):
        return "invalid"
    if failures:
        return "detected"
    return "passed" if outcome == "PASS" else "invalid"


def why_inconclusive(log, name, point):
    """Name what a run lacks; it never changes the verdict."""
    records, bad = read_points(log)
    if bad:
        return (f"{name}: bad or repeated line {bad[:200]!r} in {name}.log; print 'RAT_CHECK_POINT <id> <completed> "
                "<failures>' once per ID, with no more failures than completed checks")
    completed, failures = records.get(point, (0, 0))
    if not completed:
        return (f"{name}: no completed 'RAT_CHECK_POINT {point} <completed> <failures>' line in {name}.log; "
                "the bench must print it with completed above 0")
    if name == "baseline" and failures:
        return f"baseline: RAT_CHECK_POINT {point} already reports failures before the edit"
    return f"{name}: RAT_CHECK_POINT {point} is present, but the run did not end in a valid result; read {name}.log"


def mode():
    config = Path("rat_config.json")
    data = json.loads(config.read_text()) if config.exists() else {}
    if not isinstance(data, dict) or not isinstance(data.get("verification", {}), dict):
        raise ValueError("invalid verification configuration")
    value = data.get("verification", {}).get("qualification", "targeted")
    if value not in ("off", "targeted", "full"):
        raise ValueError("verification.qualification must be off, targeted or full")
    return value


def run_case(args, report, work, name):
    """Cache measurements, never verdicts. Re-evaluate the requested ID on every hit."""
    log = args.out / (name + ".log")
    cache = None
    if args.cache:
        # The same clean run may exercise multiple points. The mutated file
        # contents, not the requested point, distinguish different experiments.
        identity = dict(inputs=report["inputs"], executable=sorted({str(p) for p in args.inputs if os.access(work / p, os.X_OK)}),
                        command=args.command, context=args.context,
                        timeout=args.timeout, kind=name, rtl=args.rtl,
                        source=digest(work / args.rtl), version=2)
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        cache = args.cache / key
        saved = cache / "output.log"
        metadata = cache / "record.json"
        try:
            entry = json.loads(metadata.read_text())
            if (isinstance(entry, dict) and entry.get("identity") == identity
                    and type(entry.get("exit")) is int and saved.is_file()):
                shutil.copyfile(saved, log)
                if digest(log) == entry.get("digest"):
                    status = point_status(log.read_text(errors="replace"), entry["exit"], args.point)
                    if status != "invalid" and (name != "baseline" or status == "passed"):
                        report["reused"].append(name)
                        return status
        except (OSError, ValueError):
            pass  # Missing, damaged or incomplete evidence: measure again.

    # A Makefile that names its files by $(PWD) must find the copy, not the project.
    code = execute(args.command, work, log, args.timeout, cwd=work, env={**os.environ, "PWD": str(work)})
    status = point_status(log.read_text(errors="replace"), code, args.point)
    if cache and (status == "passed" or (name == "mutant" and status == "detected")):
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
            with log.open("rb") as src:
                shutil.copyfileobj(src, stream)
        Path(stream.name).replace(saved)
        atomic_json(metadata, dict(identity=identity, exit=code, digest=digest(log)))
    return status


def run(args):
    selected = mode()
    if selected == "off" or (selected == "targeted" and args.reason == "routine"):
        return "skipped"
    if args.cache and not (args.context or "").strip():
        raise ValueError("--cache requires --context with toolchain, seed and external inputs")
    target = Path(args.rtl)
    if target not in args.inputs or target.suffix not in (".v", ".sv"):
        raise ValueError("include the target RTL file in --input")
    for path in args.inputs:
        if path.is_absolute() or ".." in path.parts or not path.is_file():
            raise ValueError(f"expected a relative input file: {path}")
    old, new = args.old.encode(), args.new.encode()
    if not old or old == new or target.read_bytes().count(old) != 1:
        raise ValueError("edit must change exactly one unique fragment")
    if not args.command or args.timeout <= 0:
        raise ValueError("provide a simulation command and positive timeout")
    args.out.mkdir(parents=True, exist_ok=False)
    report = dict(mode=selected, reason=args.reason, reused=[], context=args.context,
                  point=args.point, rtl=str(target), old=args.old, new=args.new,
                  command=args.command, inputs={str(p): digest(p) for p in args.inputs})
    with tempfile.TemporaryDirectory() as temp:
        for name in ("baseline", "mutant"):
            work = Path(temp) / name
            for path in args.inputs:
                dest = work / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
                # Keep scripts executable. The copy must be writable, also if the original is not.
                dest.chmod(path.stat().st_mode & 0o777 | 0o600)
                if digest(dest) != report["inputs"][str(path)]:
                    raise ValueError(f"input changed: {path}")
            if name == "mutant":
                rtl = work / target
                source = rtl.read_bytes()
                if source.count(old) != 1:
                    raise ValueError("target changed before mutation")
                rtl.write_bytes(source.replace(old, new))
            try:
                status = run_case(args, report, work, name)
            except OSError as exc:
                status = "invalid"
                report["error"] = str(exc)
            report[name] = status
            if "error" not in report and (status == "invalid" or (name, status) == ("baseline", "detected")):
                log = (args.out / (name + ".log")).read_text(errors="replace")
                report["error"] = why_inconclusive(log, name, args.point)
            if name == "baseline" and status != "passed":
                break
    report["verdict"] = {"passed": "survived", "detected": "killed"}.get(
        report.get("mutant"), "inconclusive")
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    if report["verdict"] == "inconclusive":
        print("inconclusive:", report["error"], file=sys.stderr)
    return report["verdict"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--context", help="Toolchain revision, seed and external dependency identity")
    parser.add_argument("--reason", choices=("changed", "risk", "bug", "explicit", "routine"),
                        default="explicit")
    parser.add_argument("--input", dest="inputs", type=Path, action="append", required=True)
    for flag in ("rtl", "point", "old", "new"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("command", nargs="+")
    if sys.argv[1:] == ["--mode"]:
        try:
            print(mode())
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
        raise SystemExit(0)
    args = parser.parse_args()
    try:
        verdict = run(args)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except Exception as exc:  # exit 1 would mean survived
        parser.error(f"{type(exc).__name__}: {exc}")
    try:
        print(verdict, flush=True)
    except OSError:  # the reader left; the exit code still tells the verdict
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    raise SystemExit({"killed": 0, "survived": 1, "inconclusive": 2, "skipped": 3}[verdict])
