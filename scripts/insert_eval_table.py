"""Drop the latest eval summary into README between its markers.

Separate from the harness on purpose: the harness must never be able to
edit the README, or "re-run until the number looks good" becomes a one-line
temptation. This copies whatever the newest run actually produced.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "evals" / "results"
README = ROOT / "README.md"
START, END = "<!-- EVAL_TABLE_START -->", "<!-- EVAL_TABLE_END -->"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "run",
        nargs="?",
        help=(
            "Which run directory to publish. Defaults to the newest, but name "
            "it explicitly when the newest is not the one you mean — a resumed "
            "run can be more complete and still have worse columns."
        ),
    )
    args = parser.parse_args()

    if args.run:
        chosen = RESULTS / args.run if not Path(args.run).is_dir() else Path(args.run)
    else:
        runs = sorted(d for d in RESULTS.iterdir() if (d / "summary.md").is_file())
        if not runs:
            print("no runs with a summary.md")
            return 1
        chosen = runs[-1]

    if not (chosen / "summary.md").is_file():
        print(f"no summary.md in {chosen}")
        return 1
    latest = chosen
    table = (latest / "summary.md").read_text(encoding="utf-8").strip()

    readme = README.read_text(encoding="utf-8")
    if START not in readme or END not in readme:
        print("README markers missing")
        return 1

    head, rest = readme.split(START, 1)
    _, tail = rest.split(END, 1)
    README.write_text(f"{head}{START}\n{table}\n{END}{tail}", encoding="utf-8")
    print(f"inserted {latest.name} into README")
    return 0


if __name__ == "__main__":
    sys.exit(main())
