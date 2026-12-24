"""Silver, gold and the checks of a run (Task 67): order, steps, and containing failures. CI-only fakes, no
SQL Server; the procedures themselves are tested end to end in tests/e2e (test_one_day runs them all)."""

from __future__ import annotations

import re
from datetime import date

import pytest

from brightmart import transform
from brightmart.transform import NEEDS, RECHECK, SILVER_TABLES, Waiting, plan_silver, run_layers

D0, D1 = date(2026, 11, 27), date(2026, 11, 28)


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, *params):
        flat = " ".join(sql.split())
        if flat.startswith("INSERT audit.step_log"):
            run_id, name, source = params
            self.conn.steps.append({"step": name, "source": source, "status": "RUNNING"})
            self._row = (len(self.conn.steps),)
        elif flat.startswith("UPDATE audit.step_log"):
            status, rows, error, file_id, step_id = params
            self.conn.steps[step_id - 1].update(status=status, rows=rows, error=error, file_id=file_id)
        elif "FROM audit.file_log AS f" in flat:
            self.conn.waiting_params = params
            self._rows = [(w.file_id, w.source, w.table, w.landing_date) for w in self.conn.waiting]
        else:
            proc = re.search(r"EXEC (\S+)", flat).group(1)
            self.conn.calls.append((proc, params))
            if proc in self.conn.fail:
                raise RuntimeError(f"{proc} broke")
            outputs = flat.count(" OUTPUT")
            self._row = self.conn.outputs.get(proc, (0,) * outputs)
            assert len(self._row) == outputs, proc
        return self

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, waiting=(), fail=(), outputs=None):
        self.waiting = list(waiting)
        self.fail = set(fail)
        self.outputs = outputs or {}
        self.steps: list[dict] = []
        self.calls: list[tuple] = []
        self.waiting_params = None

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass


ALL_SOURCES = [s for s, _ in SILVER_TABLES]
DAY0 = [
    Waiting(5, "returns", "returns", D0),
    Waiting(1, "store_master", "store_master", D0),
    Waiting(3, "pos_sales", "pos_sales", D0),
    Waiting(2, "erp_products", "erp_product", D0),
    Waiting(2, "erp_products", "erp_category", D0),
    Waiting(4, "crm_customers", "crm_customer", D0),
]
GOLD = transform.GOLD_STEPS
CHECKS = transform.CHECK_STEPS


def _run(conn, failed_sources=frozenset()):
    return run_layers(conn, 9, D1, ALL_SOURCES, 0.95, failed_sources)


def _steps(conn):
    return [(s["step"], s["status"]) for s in conn.steps]


def test_silver_work_goes_by_date_then_load_order_with_the_recheck_before_the_returns():
    later = [Waiting(7, "pos_sales", "pos_sales", D1), Waiting(6, "store_master", "store_master", D1)]
    work = plan_silver(later + DAY0)
    names = [w if w == RECHECK else (w.landing_date.day, w.table) for w in work]
    assert names == [
        (27, "store_master"),
        (27, "erp_category"),  # the Categories sheet before the Products sheet of the same file
        (27, "erp_product"),
        (27, "crm_customer"),
        (27, "pos_sales"),
        RECHECK,
        (27, "returns"),
        (28, "store_master"),
        (28, "pos_sales"),
        RECHECK,  # no returns that day: after the sales
    ]


def test_no_recheck_when_no_sales_or_returns_wait():
    assert plan_silver([Waiting(1, "store_master", "store_master", D0)]) == [DAY0[1]]
    assert plan_silver([]) == []


def test_a_whole_run_is_silver_then_gold_then_the_checks_each_a_step():
    load = (6, 3, 0, 0, 0, 3, 0)  # received, rejected, warned, duplicate, outdated, inserted, updated
    conn = FakeConn(DAY0, outputs={"silver.usp_load_table": load})

    result = _run(conn)

    assert _steps(conn) == [
        ("silver store_master", "SUCCEEDED"),
        ("silver erp_category", "SUCCEEDED"),
        ("silver erp_product", "SUCCEEDED"),
        ("silver crm_customer", "SUCCEEDED"),
        ("silver pos_sales", "SUCCEEDED"),
        (RECHECK, "SUCCEEDED"),
        ("silver returns", "SUCCEEDED"),
        *[(name, "SUCCEEDED") for name in GOLD + CHECKS],
    ]
    assert [s["file_id"] for s in conn.steps[:3]] == [1, 2, 2]  # a silver step names its file
    assert conn.steps[0]["rows"] == 3 and result.silver_rows == 6 * 3  # rows written = inserted + updated
    # every procedure gets the CURRENT run (the gold watermarks read silver by run); the calendar the date
    assert conn.calls[0] == ("silver.usp_load_table", (1, "store_master", 9, 1))
    assert ("gold.usp_load_dim_date", (D1,)) in conn.calls
    assert ("audit.usp_score_run", (9, 0.95)) in conn.calls
    assert not result.failed
    assert result.summary().startswith("silver: 6 load(s), 18 rows written; gold: loaded; 0 source(s)")


def test_only_the_chosen_sources_are_looked_for():
    conn = FakeConn()
    run_layers(conn, 9, D1, ["pos_sales", "returns"], 0.95)
    assert conn.waiting_params == ("pos_sales", "pos_sales", "returns", "returns")


def test_a_failed_step_skips_only_the_steps_that_need_it_and_fails_the_run(monkeypatch):
    conn = FakeConn(DAY0)
    real = FakeCursor.execute

    def stores_break(self, sql, *params):  # only the store file fails in silver
        if "usp_load_table" in sql and params[1] == "store_master":
            raise RuntimeError("deadlock")
        return real(self, sql, *params)

    monkeypatch.setattr(FakeCursor, "execute", stores_break)
    result = _run(conn)

    assert _steps(conn) == [
        ("silver store_master", "FAILED"),
        ("silver erp_category", "SUCCEEDED"),  # does not need the stores
        ("silver erp_product", "SUCCEEDED"),
        ("silver crm_customer", "SUCCEEDED"),
        ("silver pos_sales", "SKIPPED"),  # sales are checked against the stores: they wait for the next run
        (RECHECK, "SKIPPED"),
        ("silver returns", "SKIPPED"),
        ("gold dim_date", "SUCCEEDED"),
        ("gold dim_store", "SKIPPED"),
        ("gold dim_product", "SUCCEEDED"),
        ("gold dim_customer", "SKIPPED"),  # needs the sales (placeholders for late customers)
        ("gold fact_sales", "SKIPPED"),
        ("gold fact_returns", "SKIPPED"),
        *[(name, "SUCCEEDED") for name in CHECKS],  # the checks always run
    ]
    assert conn.steps[0]["error"] == "RuntimeError: deadlock"
    assert conn.steps[4]["error"] == "waits for silver store_master (FAILED)"
    assert conn.steps[6]["error"].startswith("waits for silver pos_sales (skipped)")
    assert result.failed
    assert "FAILED silver store_master: RuntimeError: deadlock" in result.summary()
    assert "gold: incomplete" in result.summary()


def test_a_source_that_failed_in_bronze_holds_back_what_needs_it():
    conn = FakeConn([Waiting(3, "pos_sales", "pos_sales", D1)])  # the day's store file stayed in Landing

    result = _run(conn, failed_sources={"store_master"})

    steps = dict(_steps(conn))
    assert steps["silver pos_sales"] == "SKIPPED" and steps["gold dim_store"] == "SKIPPED"
    assert conn.steps[0]["error"] == "waits for silver store_master (a store_master file FAILED in bronze)"
    assert steps["gold dim_product"] == "SUCCEEDED"
    assert not result.failed  # the run is FAILED already, by its bronze file (pipeline.run_day)


def test_a_gold_failure_skips_the_facts_and_the_checks_still_run():
    conn = FakeConn(fail={"gold.usp_load_dim_customer"})

    result = _run(conn)

    assert _steps(conn) == [
        ("gold dim_date", "SUCCEEDED"),
        ("gold dim_store", "SUCCEEDED"),
        ("gold dim_product", "SUCCEEDED"),
        ("gold dim_customer", "FAILED"),
        ("gold fact_sales", "SKIPPED"),
        ("gold fact_returns", "SKIPPED"),
        *[(name, "SUCCEEDED") for name in CHECKS],
    ]
    assert result.failed


@pytest.mark.parametrize(
    ("proc", "step", "fails"),
    [
        ("audit.usp_reconcile_run", "check reconcile_run", True),  # a source does not balance
        ("audit.usp_reconcile_gold", "check reconcile_gold", True),  # gold differs from silver
        ("audit.usp_score_run", "check dq_score", False),  # a low score alerts, it does not fail the run
    ],
)
def test_a_check_that_finds_a_difference_fails_the_run_a_low_score_does_not(proc, step, fails):
    conn = FakeConn(outputs={proc: (2,)})

    result = _run(conn)

    (found,) = [s for s in conn.steps if s["step"] == step]
    assert (found["status"], found["rows"]) == ("FAILED" if fails else "SUCCEEDED", 2)
    assert result.failed is fails
    assert (result.sources_unbalanced, result.sources_below_threshold, result.gold_checks_failed) == (
        2 if step == "check reconcile_run" else 0,
        2 if step == "check dq_score" else 0,
        2 if step == "check reconcile_gold" else 0,
    )


def test_needs_name_only_real_steps_and_point_backwards():
    order = [f"silver {t}" for _, t in SILVER_TABLES]
    order.insert(order.index("silver returns"), RECHECK)
    order += GOLD + CHECKS
    for step, needs in NEEDS.items():
        assert step in order
        for dep in needs:
            assert dep in order and order.index(dep) < order.index(step), (step, dep)


# --- Task 38: failure containment (brief 5.4, ADR 0033) ---


def test_a_later_file_of_a_table_waits_for_an_earlier_one_that_failed(monkeypatch):
    """Files of one table load in landing-date order: Day 1's stores wait for Day 0's, other tables go on."""
    conn = FakeConn(
        [
            Waiting(1, "store_master", "store_master", D0),
            Waiting(6, "store_master", "store_master", D1),
            Waiting(7, "crm_customers", "crm_customer", D1),
        ]
    )
    real = FakeCursor.execute

    def day0_stores_break(self, sql, *params):
        if "usp_load_table" in sql and params[0] == 1:
            raise RuntimeError("deadlock")
        return real(self, sql, *params)

    monkeypatch.setattr(FakeCursor, "execute", day0_stores_break)
    result = _run(conn)

    silver = [(s["step"], s["file_id"], s["status"]) for s in conn.steps if s["step"].startswith("silver")]
    assert silver == [
        ("silver store_master", 1, "FAILED"),
        ("silver store_master", 6, "SKIPPED"),
        ("silver crm_customer", 7, "SUCCEEDED"),
    ]
    assert conn.steps[1]["error"] == "waits for an earlier file of the same table (FAILED)"
    assert result.failed


def test_a_file_failed_in_bronze_does_not_hold_back_an_older_file_of_its_table():
    """Today's store file stayed in Landing; an older one already in bronze still loads (it is earlier)."""
    older = [Waiting(1, "store_master", "store_master", D0), Waiting(3, "pos_sales", "pos_sales", D0)]
    conn = FakeConn(older)

    _run(conn, failed_sources={"store_master"})

    steps = dict(_steps(conn))
    assert steps["silver store_master"] == "SUCCEEDED"
    assert steps["silver pos_sales"] == "SKIPPED"  # today's stores are still missing
    assert conn.steps[1]["error"] == "waits for silver store_master (a store_master file FAILED in bronze)"


def test_the_dq_score_waits_when_the_reconciliation_breaks():
    """The score is made from the run's reconciliation counts: without them it would score nothing."""
    conn = FakeConn(fail={"audit.usp_reconcile_run"})

    result = _run(conn)

    assert _steps(conn)[-3:] == [
        ("check reconcile_run", "FAILED"),
        ("check dq_score", "SKIPPED"),
        ("check reconcile_gold", "SUCCEEDED"),  # does not need the run's reconciliation
    ]
    assert conn.steps[-2]["error"] == "waits for check reconcile_run (FAILED)"
    assert result.failed and result.sources_below_threshold is None


def test_a_check_that_finds_a_difference_holds_nothing_back():
    conn = FakeConn(outputs={"audit.usp_reconcile_run": (1,), "audit.usp_score_run": (3,)})

    result = _run(conn)

    assert _steps(conn)[-3:] == [
        ("check reconcile_run", "FAILED"),
        ("check dq_score", "SUCCEEDED"),  # the reconciliation rows exist: they only do not add up
        ("check reconcile_gold", "SUCCEEDED"),
    ]
    assert result.sources_below_threshold == 3


def test_when_the_waiting_files_cannot_be_listed_silver_waits_and_the_rest_runs(monkeypatch):
    conn = FakeConn()
    real = FakeCursor.execute

    def listing_breaks(self, sql, *params):
        if "FROM audit.file_log AS f" in " ".join(sql.split()):
            raise RuntimeError("timeout")
        return real(self, sql, *params)

    monkeypatch.setattr(FakeCursor, "execute", listing_breaks)
    result = _run(conn)

    assert _steps(conn) == [
        (transform.PLAN, "FAILED"),
        ("gold dim_date", "SUCCEEDED"),
        ("gold dim_store", "SKIPPED"),
        ("gold dim_product", "SKIPPED"),
        ("gold dim_customer", "SKIPPED"),
        ("gold fact_sales", "SKIPPED"),
        ("gold fact_returns", "SKIPPED"),
        *[(name, "SUCCEEDED") for name in CHECKS],
    ]
    assert conn.steps[0]["error"] == "RuntimeError: timeout"
    assert conn.steps[2]["error"] == "waits for silver store_master (silver plan FAILED)"
    assert result.failed
