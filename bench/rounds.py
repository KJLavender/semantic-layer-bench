"""The test rounds: which definitions, which database, which prompt conditions, where results go."""
from dataclasses import dataclass
from pathlib import Path

from bench.data import DB, REPORTS, ROOT

MARKET = "Database: orders of an online marketplace."
FAERS = "Database: reports of drug side effects. Two quarterly files are loaded into the same tables."


@dataclass(frozen=True)
class Round:
    truth: Path
    runs: Path
    out: Path
    correct_mdl: Path
    db: Path
    intro: str
    conditions: tuple[str, ...]
    repeats: int


def _round(truth, runs, out, mdl, db, intro, conditions, repeats):
    return Round(ROOT / truth, ROOT / "results" / runs, ROOT / "results" / out, ROOT / "mdl" / mdl, db, intro,
                 conditions, repeats)


ROUNDS = {
    "pilot": _round("truth.yml", "runs", "pilot.json", "clean.yml", DB, MARKET, ("A", "B", "RA", "RB", "A0", "RA0"), 3),
    "main": _round("truth-20.yml", "runs-20", "main.json", "clean-20.yml", DB, MARKET,
                   ("B", "RB", "B0", "RB0", "BS", "RBS"), 5),
    "faers": _round("truth-faers.yml", "runs-faers", "faers.json", "clean-faers.yml", REPORTS, FAERS, ("B", "B0"), 5),
}
