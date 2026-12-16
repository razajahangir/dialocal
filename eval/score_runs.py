"""Score golden-set runs from a shared answer-grades file, and summarise them per setting.

Grading is done by reading: every distinct (question id, answer text) gets one grade in
<grades>.csv (columns id, answer, grade, reason; grade = correct | partial | wrong), so the same
answer always gets the same grade whichever run produced it.

    python3 eval/score_runs.py todo  eval/results/v1-answer-grades.csv RUN...   # answers still to grade
    python3 eval/score_runs.py score eval/results/v1-answer-grades.csv GROUP=RUN,RUN,RUN ...

RUN is a results name without extension (eval/results/<name>.jsonl). `score` prints per-run
scores, then per group (e.g. one temperature): mean, min and max correct, and correct by case type.
"""

from __future__ import annotations

import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

RESULTS = Path(__file__).parent / "results"


def load_run(name: str) -> list[dict]:
    return [json.loads(line) for line in (RESULTS / f"{name}.jsonl").open(encoding="utf-8")]


def load_grades(path: Path) -> dict[tuple[str, str], dict]:
    if not path.exists():
        return {}
    return {(r["id"], r["answer"]): r for r in csv.DictReader(path.open(encoding="utf-8"))}


def case_group(row: dict) -> str:
    return "no answer" if row["answerable"].strip().lower() != "yes" else row["case"].split(" (")[0]


def todo(grades_path: Path, runs: list[str]) -> None:
    grades = load_grades(grades_path)
    seen = set()
    for run in runs:
        for r in load_run(run):
            key = (r["id"], r["answer"])
            if key not in grades and key not in seen:
                seen.add(key)
                print(json.dumps({"id": r["id"], "expected": r["expected_answer"], "answer": r["answer"]},
                                 ensure_ascii=False))
    print(f"{len(seen)} answers to grade", file=sys.stderr)


def score(grades_path: Path, groups: list[str]) -> None:
    grades = load_grades(grades_path)
    for spec in groups:
        label, runs = spec.split("=", 1)
        per_run, by_case = [], defaultdict(list)
        for run in runs.split(","):
            rows = load_run(run)
            missing = [r["id"] for r in rows if (r["id"], r["answer"]) not in grades]
            if missing:
                sys.exit(f"{run}: ungraded answers for {', '.join(missing)} (run `todo` first)")
            g = [grades[(r["id"], r["answer"])]["grade"] for r in rows]
            per_run.append((run, g.count("correct"), g.count("partial"), g.count("wrong"), len(g)))
            cases = defaultdict(list)
            for r, grade in zip(rows, g):
                cases[case_group(r)].append(grade == "correct")
            for c, v in cases.items():
                by_case[c].append((sum(v), len(v)))
        correct = [x[1] for x in per_run]
        total = per_run[0][4]
        print(f"\n== {label}: correct mean {statistics.mean(correct):.1f}/{total} "
              f"({statistics.mean(correct) / total:.0%}), min {min(correct)}, max {max(correct)}")
        for run, c, p, w, n in per_run:
            print(f"   {run:32} correct {c:2}  partial {p:2}  wrong {w:2}")
        for c, v in sorted(by_case.items(), key=lambda kv: sum(x for x, _ in kv[1]) / sum(n for _, n in kv[1])):
            runs_txt = " ".join(f"{x}/{n}" for x, n in v)
            print(f"   {c:30} {runs_txt}")


if __name__ == "__main__":
    cmd, path, *rest = sys.argv[1:]
    {"todo": todo, "score": score}[cmd](Path(path), rest)
