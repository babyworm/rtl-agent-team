"""Run a clean simulation pair for one reviewed RTL edit and one RAT check point."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile

from eda_runner import execute
from verify_evidence import CHECK_POINT, classify, digest


def point_status(log, code, point):
    lines = [line.strip().removeprefix("# ") for line in log.splitlines()]
    records = {}
    for line in lines:
        if not line.startswith("RAT_CHECK_POINT"):
            continue
        match = CHECK_POINT.fullmatch(line)
        if not match or match[1] in records:
            return "invalid"
        completed, failures = int(match[2]), int(match[3])
        if failures > completed:
            return "invalid"
        records[match[1]] = completed, failures
    completed, failures = records.get(point, (0, 0))
    outcome = classify(code, log)
    if not completed or code >= 124 or outcome in ("TIMEOUT", "STALL", "HANG"):
        return "invalid"
    if failures:
        return "detected"
    return "passed" if outcome == "PASS" else "invalid"


def run(args):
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
    report = dict(point=args.point, rtl=str(target), old=args.old, new=args.new,
                  command=args.command, inputs={str(p): digest(p) for p in args.inputs})
    with tempfile.TemporaryDirectory() as temp:
        for name in ("baseline", "mutant"):
            work = Path(temp) / name
            for path in args.inputs:
                dest = work / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
                if digest(dest) != report["inputs"][str(path)]:
                    raise ValueError(f"input changed: {path}")
            if name == "mutant":
                rtl = work / target
                source = rtl.read_bytes()
                if source.count(old) != 1:
                    raise ValueError("target changed before mutation")
                rtl.write_bytes(source.replace(old, new))
            log = args.out / (name + ".log")
            try:
                code = execute(args.command, work, log, args.timeout, cwd=work)
                status = point_status(log.read_text(errors="replace"), code, args.point)
            except OSError as exc:
                status = "invalid"
                report["error"] = str(exc)
            report[name] = status
            if name == "baseline" and status != "passed":
                break
    report["verdict"] = {"passed": "survived", "detected": "killed"}.get(
        report.get("mutant"), "inconclusive")
    (args.out / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    return report["verdict"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", dest="inputs", type=Path, action="append", required=True)
    for flag in ("rtl", "point", "old", "new"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("command", nargs="+")
    args = parser.parse_args()
    try:
        verdict = run(args)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(verdict)
    raise SystemExit({"killed": 0, "survived": 1, "inconclusive": 2}[verdict])
