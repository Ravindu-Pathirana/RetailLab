"""The seven daily drops replayed day by day, each run picking up only that day's files (Task 41, brief 1.5).

Every business date of the real dataset is run on its own with `run --as-of <date>`, oldest first, the
way the daily Agent job runs one date each morning. After each run the test checks that the run took
exactly the files of its date (nothing earlier, nothing later), that the later dates' files are still
waiting in Landing, that the row counts of the files match bronze (check-counts), and what the day
changed in silver and gold. A second run of a date picks up nothing and changes nothing. At the end the
warehouse equals the one-command replay (run-all, test_pipeline_layers).

Run locally: pytest -m e2e tests/e2e/test_daily_replay.py   (needs the dataset under DATA_ROOT, ~45 s)
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from brightmart import pipeline
from brightmart.checks.row_counts import check_loaded_files
from brightmart.config import load_settings
from brightmart.contracts import load_contracts
from tests.e2e.conftest import DATASET, copy_dataset, needs_dataset
from tests.e2e.test_one_day import calendar_kept  # noqa: F401

pytestmark = pytest.mark.e2e

# What each run did, pinned from a clean replay of the real dataset (every file LOADED):
#   files    files the run logged (all of that date's folders, see _dates)
#   rows     rows read from them (= the rows in the files, check-counts)
#            Rows read includes the CRM header row (1 per day), which is not loaded to silver.
#   silver   rows of the run's silver loads: rejected, inserted, updated, duplicates (duplicate + outdated)
#   gold     gold.fact_sales and gold.fact_returns rows after the run
#   below    sources scored below the DQ threshold (returns on every daily drop)
#                   (files, rows, (rejected, inserted, updated, dups), (gold sales, gold returns), below)
EXPECTED = {
    date(2026, 11, 27): (5, 174_285, (1_942, 170_689, 0, 1_653), (165_264, 2_761), 0),
    date(2026, 11, 28): (3, 411, (9, 374, 24, 3), (165_546, 2_836), 1),
    date(2026, 11, 29): (4, 517, (6, 331, 36, 143), (165_789, 2_914), 1),
    date(2026, 11, 30): (4, 293, (11, 243, 25, 13), (165_937, 2_989), 1),
    date(2026, 12, 1): (3, 323, (23, 269, 26, 4), (166_121, 3_061), 1),
    date(2026, 12, 2): (3, 301, (15, 259, 21, 5), (166_299, 3_134), 1),
    date(2026, 12, 3): (3, 369, (16, 325, 25, 2), (166_536, 3_207), 1),
    date(2026, 12, 4): (3, 455, (17, 409, 24, 4), (166_865, 3_277), 1),
}


def _dates() -> dict[date, list[str]]:
    """Business date -> 'source/file' of the dataset's files in that date's Landing folders."""
    found: dict[date, list[str]] = defaultdict(list)
    for relative, _ in DATASET:
        source, yyyy, mm, dd, name = Path(relative).parts
        found[date(int(yyyy), int(mm), int(dd))].append(f"{source}/{name}")
    return {d: sorted(files) for d, files in sorted(found.items())}


def _zone(root: Path, zone: str) -> list[str]:
    """'source/file' of every data file in a zone (Archive, Landing, Rejected); notes left out."""
    return sorted(
        f"{p.relative_to(root / zone).parts[0]}/{p.name}"
        for p in (root / zone).rglob("*")
        if p.is_file() and not p.name.endswith(".reason.txt")
    )


def _one(conn, sql: str, *params) -> tuple:
    row = conn.cursor().execute(sql, *params).fetchone()
    conn.commit()
    return tuple(row)


def _all(conn, sql: str, *params) -> list[tuple]:
    rows = [tuple(r) for r in conn.cursor().execute(sql, *params).fetchall()]
    conn.commit()
    return rows


def _gold(conn) -> tuple:
    return _one(
        conn, "SELECT (SELECT COUNT(*) FROM gold.fact_sales), (SELECT COUNT(*) FROM gold.fact_returns)"
    )


def _what_the_run_did(conn, day: pipeline.DayResult) -> dict:
    files = _all(
        conn,
        "SELECT source_name, file_name, status, landing_date, rows_read FROM audit.file_log "
        "WHERE run_id = ? ORDER BY source_name, file_name",
        day.run_id,
    )
    silver = _one(
        conn,
        "SELECT ISNULL(SUM(rows_rejected), 0), ISNULL(SUM(rows_inserted), 0), ISNULL(SUM(rows_updated), 0), "
        "ISNULL(SUM(rows_duplicate + rows_outdated), 0) FROM audit.silver_load WHERE run_id = ?",
        day.run_id,
    )
    return {
        "files": [(s, f, st) for s, f, st, _, _ in files],
        "dates": sorted({d for *_, d, _ in files}),
        "rows": sum(r or 0 for *_, st, _, r in files if st == "LOADED"),
        "silver": silver,
        "gold": _gold(conn),
        "below": day.layers.sources_below_threshold if day.layers else None,
    }


@needs_dataset
def test_each_daily_run_picks_up_only_its_own_days_files(calendar_kept, test_db, env):  # noqa: F811
    conn, run_ids = test_db
    copy_dataset(env)
    settings = load_settings()
    contracts = load_contracts()
    dates = _dates()
    assert len(dates) == 8  # Day 0 and the seven daily drops

    seen: dict[date, dict] = {}  # what each run did
    archived: list[str] = []
    for as_of, its_files in dates.items():
        later = sorted(f for d, files in dates.items() if d > as_of for f in files)

        code, (day,) = pipeline.run(settings, as_of, trigger="TEST")
        run_ids.append(day.run_id)
        did = _what_the_run_did(conn, day)
        seen[as_of] = did

        assert code == pipeline.EXIT_OK and day.status == "SUCCEEDED", day.message
        # only that day's files: every one of them, none of another date
        assert sorted(f"{s}/{f}" for s, f, _ in did["files"]) == its_files
        assert did["dates"] == [as_of]
        # they left Landing, the later days' files did not move
        archived = sorted(archived + its_files)
        assert _zone(env, "Landing") == later
        assert _zone(env, "Archive") == archived and _zone(env, "Rejected") == []
        # the rows in bronze are the rows in the day's files
        checks = check_loaded_files(conn, contracts, settings.archive, as_of=as_of)
        conn.commit()
        assert len(checks) == len(its_files) and all(c.ok for c in checks), [c.problem for c in checks]
        assert did["silver"][1] + did["silver"][2] > 0 and day.layers.sources_unbalanced == 0
        assert day.layers.gold_checks_failed == 0  # gold equals silver after every day

    assert all(st == "LOADED" for did in seen.values() for _, _, st in did["files"])
    found = {d: (len(x["files"]), x["rows"], x["silver"], x["gold"], x["below"]) for d, x in seen.items()}
    assert found == EXPECTED

    # a date run again: nothing left in Landing for it, nothing changes
    before = _gold(conn), _zone(env, "Archive")
    code, (again,) = pipeline.run(settings, date(2026, 11, 30), trigger="TEST")
    run_ids.append(again.run_id)
    assert code == pipeline.EXIT_OK and again.files == []
    assert _all(conn, "SELECT COUNT(*) FROM audit.file_log WHERE run_id = ?", again.run_id) == [(0,)]
    assert (_gold(conn), _zone(env, "Archive")) == before

    # the end state is the one-command replay's (test_pipeline_layers, run-all)
    assert _one(
        conn,
        "SELECT (SELECT COUNT(*) FROM gold.fact_sales), (SELECT SUM(net_sales) FROM gold.fact_sales), "
        "(SELECT COUNT(*) FROM gold.fact_returns), (SELECT SUM(returned_value) FROM gold.fact_returns), "
        "(SELECT COUNT(*) FROM gold.dim_customer WHERE customer_key <> -1), "
        "(SELECT COUNT(*) FROM gold.dim_product)",
    ) == (166_865, Decimal("4980576.86"), 3_277, Decimal("73810.68"), 2_754, 161)


def test_a_file_dropped_in_the_wrong_days_folder_is_rejected_not_loaded_early(calendar_kept, test_db, env):  # noqa: F811
    """Day 1's sales file also lands in Day 0's folder: Day 0 rejects it by its name, Day 1 loads its own
    copy, and the warehouse is the same as without the stray copy (test_crash_recovery.CLEAN)."""
    import shutil

    from tests.e2e.test_crash_recovery import CLEAN, fingerprint
    from tests.e2e.test_one_day import _land_fixtures

    conn, run_ids = test_db
    _land_fixtures(env / "Landing")
    day1 = env / "Landing" / "pos_sales" / "2026" / "11" / "28" / "sales_20261128.csv"
    stray = env / "Landing" / "pos_sales" / "2026" / "11" / "27" / day1.name
    shutil.copy2(day1, stray)

    settings = load_settings()
    days = [pipeline.run(settings, d, trigger="TEST")[1][0] for d in (date(2026, 11, 27), date(2026, 11, 28))]
    run_ids += [d.run_id for d in days]

    assert [d.status for d in days] == ["SUCCEEDED", "SUCCEEDED"]  # a rejected file is not a failed run
    logged = _all(
        conn,
        "SELECT run_id, landing_date, status, reject_reason FROM audit.file_log "
        "WHERE file_name = ? ORDER BY run_id",
        day1.name,
    )
    assert logged == [
        (
            days[0].run_id,
            date(2026, 11, 27),
            "REJECTED",
            "Wrong file name: the date in the name (20261128) is not the folder date (20261127)",
        ),
        (days[1].run_id, date(2026, 11, 28), "LOADED", None),
    ]
    rejected = env / "Rejected" / "pos_sales" / "2026" / "11" / "27" / day1.name
    assert rejected.exists() and rejected.with_name(day1.name + ".reason.txt").exists()

    found, clean = fingerprint(conn, env), dict(CLEAN)
    for key in (
        "files",
        "on_disk",
    ):  # only the stray file's own REJECTED row and its place in Rejected differ
        found.pop(key), clean.pop(key)
    assert found == clean
