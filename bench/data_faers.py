"""Load two quarters of FDA adverse event reports (FAERS) into data/db/reports.duckdb."""
import hashlib
import subprocess
import zipfile

import duckdb

from bench.data import DATA, REPORTS

URL = "https://fis.fda.gov/content/Exports/faers_ascii_{}.zip"
FILES = {
    "2024q3": "c13ce123e26e12d1533ebf494e482e7ae697d18b7169b9627f8b576a75111030",
    "2024q4": "3866a1ccc5b08fcbc35c333239efd651ca08fa861244ac90f73d46ca5b17ab59",
}
TABLES = ["demo", "drug", "reac", "outc", "ther", "indi", "rpsr"]
NUMBERS = {  # everything else stays text, as in the files
    "BIGINT": ["primaryid", "caseid", "caseversion", "event_dt", "mfr_dt", "init_fda_dt", "fda_dt", "rept_dt",
               "drug_seq", "dsg_drug_seq", "indi_drug_seq", "start_dt", "end_dt"],
    "DOUBLE": ["age", "wt", "dur"],
}


def download(quarter: str):
    path = DATA / f"faers_{quarter}.zip"
    for _ in range(8):  # the server often cuts the connection, so resume
        if path.exists() and zipfile.is_zipfile(path):
            break
        subprocess.run(["curl", "-sL", "-C", "-", "-o", str(path), URL.format(quarter)], check=False)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != FILES[quarter]:
        raise SystemExit(f"{path.name}: checksum mismatch {digest}")
    with zipfile.ZipFile(path) as z:
        z.extractall(DATA / "raw" / quarter)


def main() -> None:
    for quarter in FILES:
        download(quarter)
    REPORTS.unlink(missing_ok=True)
    casts = {c: t for t, cols in NUMBERS.items() for c in cols}
    with duckdb.connect(str(REPORTS)) as con:
        for table in TABLES:
            parts = []
            for quarter in FILES:
                csv = (DATA / "raw" / quarter / "ASCII" / f"{table.upper()}{quarter[2:].upper()}.txt").as_posix()
                read = (f"read_csv('{csv}', delim='$', header=true, quote='', escape='', all_varchar=true, "
                        "encoding='latin-1', strict_mode=false, null_padding=true)")
                names = [r[0] for r in con.execute(f"describe select * from {read}").fetchall()]
                cols = ", ".join(f"try_cast({n} as {casts[n]}) as {n}" if n in casts else n for n in names)
                parts.append(f"select '{quarter}' as quarter, {cols} from {read}")
            con.execute(f"create table {table} as " + " union all by name ".join(parts))
            print(table, con.execute(f"select count(*) from {table}").fetchone()[0])


if __name__ == "__main__":
    main()
