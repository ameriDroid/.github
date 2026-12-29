#!/usr/bin/env python3
"""Check and export every KiCad board in a repo. Used by the kicad.yml workflow.

  kicad_ci.py check            fail if any board has more errors than the baseline
  kicad_ci.py check --update   write today's error counts as the new baseline
  kicad_ci.py export OUTDIR    schematic PDF, BOM, gerbers, positions, pictures

Set KICAD_CLI if kicad-cli isn't on PATH.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAC_CLI = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"
CLI = os.environ.get("KICAD_CLI") or shutil.which("kicad-cli") or MAC_CLI
BASELINE = Path(".github/kicad-baseline.json")

# KiCad's DRC can report a different number of the same errors from run to run,
# so the baseline is the worst of several runs and a failure has to repeat.
BASELINE_RUNS = 5
RETRIES = 2


def run(*args):
    result = subprocess.run([CLI, *map(str, args)], capture_output=True, text=True)
    if result.returncode:
        sys.exit(f"kicad-cli {' '.join(map(str, args))}\n{result.stdout}{result.stderr}")


def find_boards():
    """Map a short unique name to each .kicad_pcb, skipping hidden and generated ones."""
    boards = {}
    for pcb in sorted(Path(".").rglob("*.kicad_pcb")):
        if pcb.name.startswith("_autosave") or pcb.parts[0] == "panels":
            continue
        if any(part.startswith(".") for part in pcb.parts):
            continue
        folder = pcb.parent.name
        name = pcb.stem if folder in ("", pcb.stem) else f"{folder}-{pcb.stem}"
        if name in boards:
            sys.exit(f"Two boards are both called {name}: {boards[name]} and {pcb}")
        boards[name] = pcb
    if not boards:
        sys.exit("No boards found")
    return boards


def errors(violations):
    return Counter(v["type"] for v in violations if v["severity"] == "error")


def check_board(pcb):
    """Error counts by type, e.g. {"drc clearance": 2, "unconnected": 1}."""
    counts = Counter()
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        run("pcb", "drc", "--format", "json", "--severity-all", "-o", report, pcb)
        drc = json.loads(report.read_text())
        counts.update({f"drc {k}": n for k, n in errors(drc["violations"]).items()})
        if drc["unconnected_items"]:
            counts["unconnected"] = len(drc["unconnected_items"])
        sch = pcb.with_suffix(".kicad_sch")
        if sch.exists():
            run("sch", "erc", "--format", "json", "--severity-all", "-o", report, sch)
            for sheet in json.loads(report.read_text())["sheets"]:
                counts.update({f"erc {k}": n for k, n in errors(sheet["violations"]).items()})
    return dict(sorted(counts.items()))


def merge(runs, pick):
    kinds = sorted(set().union(*runs))
    merged = {kind: pick(run.get(kind, 0) for run in runs) for kind in kinds}
    return {kind: count for kind, count in merged.items() if count}


def worst_of_runs(pcb):
    return merge([check_board(pcb) for _ in range(BASELINE_RUNS)], max)


def check_against(pcb, known):
    counts = check_board(pcb)
    for _ in range(RETRIES):
        if all(count <= known.get(kind, 0) for kind, count in counts.items()):
            break
        counts = merge([counts, check_board(pcb)], min)
    return counts


def check(update):
    boards = find_boards()
    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
    with ThreadPoolExecutor(2) as pool:
        if update:
            results = pool.map(worst_of_runs, boards.values())
        else:
            known = [baseline.get(name, {}) for name in boards]
            results = pool.map(check_against, boards.values(), known)
        found = dict(zip(boards, results))
    if update:
        BASELINE.parent.mkdir(exist_ok=True)
        BASELINE.write_text(json.dumps(found, indent=2) + "\n")
        print(f"Wrote {BASELINE}")
        return 0

    lines, failed = ["| Board | Check | Known | Now |", "|---|---|---|---|"], False
    for name, counts in found.items():
        known = baseline.get(name, {})
        for kind in sorted(counts.keys() | known.keys()):
            before, now = known.get(kind, 0), counts.get(kind, 0)
            mark = ""
            if now > before:
                mark, failed = " **new**", True
            elif now < before:
                mark = " fewer"
            lines.append(f"| {name} | {kind} | {before} | {now}{mark} |")
        if not counts and not known:
            lines.append(f"| {name} | all clean | 0 | 0 |")
    text = "\n".join(lines) + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            summary.write(text)
    if failed:
        print("New errors. Fix them, or if they are fine run: kicad_ci.py check --update")
    return int(failed)


def gerber_layers(pcb):
    with pcb.open() as handle:
        head = handle.read(20000)
    copper = re.findall(r'\(\d+ "([^"]+\.Cu)"', head)
    extra = ["Paste", "SilkS", "Mask"]
    return copper + [f"{side}.{kind}" for kind in extra for side in "FB"] + ["Edge.Cuts"]


def export_board(name, pcb, out):
    target = out / name
    gerbers = target / "gerbers"
    gerbers.mkdir(parents=True)
    run("pcb", "export", "gerbers", "-l", ",".join(gerber_layers(pcb)), "-o", f"{gerbers}/", pcb)
    run("pcb", "export", "drill", "--excellon-separate-th", "-o", f"{gerbers}/", pcb)
    shutil.make_archive(str(target / f"{name}-gerbers"), "zip", gerbers)
    shutil.rmtree(gerbers)
    run("pcb", "export", "pos", "--format", "csv", "--units", "mm",
        "-o", target / f"{name}-positions.csv", pcb)
    for side in ("top", "bottom"):
        run("pcb", "render", "--side", side, "-o", target / f"{name}-{side}.png", pcb)
    sch = pcb.with_suffix(".kicad_sch")
    if sch.exists():
        run("sch", "export", "pdf", "-o", target / f"{name}-schematic.pdf", sch)
        run("sch", "export", "bom", "--group-by", "Value,Footprint",
            "-o", target / f"{name}-bom.csv", sch)
    print(f"exported {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check").add_argument("--update", action="store_true")
    commands.add_parser("export").add_argument("outdir", type=Path)
    args = parser.parse_args()
    if args.command == "check":
        sys.exit(check(args.update))
    for name, pcb in find_boards().items():
        export_board(name, pcb, args.outdir)


if __name__ == "__main__":
    main()
