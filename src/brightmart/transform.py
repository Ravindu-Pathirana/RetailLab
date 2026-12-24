"""Silver, gold and the checks of one run, after bronze (Task 67 and 38, brief 1.1 and 5.4, ADR 0029, 0033).

pipeline.run_day calls run_layers() once the day's files are in bronze. Every piece of work is one
audit.step_log row (audit.step), in this order:

  silver <bronze table>          silver.usp_load_table for each file still waiting for silver (below),
                                 by landing date, then stores, categories, products, customers, sales,
                                 and returns, with the re-check of late returns before the returns
  silver recheck_late_returns    silver.usp_recheck_late_returns (a return whose sale has now arrived)
  gold dim_date ... fact_returns the gold loads: calendar, stores, products, customers, sales, returns
  check reconcile_run            audit.usp_reconcile_run   (received = rejected + duplicates + new + updates)
  check dq_score                 audit.usp_score_run       (score per source; below the threshold alerts)
  check reconcile_gold           audit.usp_reconcile_gold  (gold against silver, to the cent)

Waiting for silver = a LOADED file with no audit.silver_load row for that bronze table. Normally these are
the files this run just loaded; after a failure (a step failed, the process was killed) the next run picks
up what was left, in landing-date order, so no file is loaded into bronze and then forgotten.

Containing failures (brief 5.4, ADR 0033): "If one step fails, steps that don't depend on it still run,
and the run is marked as failed." NEEDS lists what each step depends on. A step is SKIPPED, with the
reason, when
  - a step it needs FAILED or was itself skipped, or a file of a source it needs FAILED in bronze;
  - it is a silver load and an earlier file of the same table FAILED or was skipped in this run: files of
    one table load in landing-date order (a delta builds on the one before it).
Its files stay waiting for the next run (audit.reconciliation counts them as rows_waiting). Everything
else runs. The checks always run: after a failure they show where the warehouse stopped. A check that
finds a difference (a source unbalanced, a gold check failed) fails its step, so the run is FAILED, but
holds nothing back: only a check that breaks does (the DQ score is made from the reconciliation). A low
DQ score does not fail the run: it alerts. If even the list of files waiting for silver cannot be read,
one step "silver plan" FAILED holds back every silver load; gold and the checks still run.

Each step commits its own work (audit.finish_step commits with the step row), like the procedures'
own transactions: a failure rolls back only the step that broke.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from brightmart import audit

log = logging.getLogger(__name__)

# (source, bronze table) in silver load order within one landing date: what a row is checked against
# loads first (ADR 0012). The ERP Categories sheet before the Products sheet.
SILVER_TABLES = [
    ("store_master", "store_master"),
    ("erp_products", "erp_category"),
    ("erp_products", "erp_product"),
    ("crm_customers", "crm_customer"),
    ("pos_sales", "pos_sales"),
    ("returns", "returns"),
]
SILVER_STEPS = {f"silver {table}" for _, table in SILVER_TABLES}  # one per file and bronze table
RECHECK = "silver recheck_late_returns"
PLAN = "silver plan"  # a step only when the files waiting for silver cannot be listed
GOLD_STEPS = [
    "gold dim_date",
    "gold dim_store",
    "gold dim_product",
    "gold dim_customer",
    "gold fact_sales",
    "gold fact_returns",
]
CHECK_STEPS = ["check reconcile_run", "check dq_score", "check reconcile_gold"]

# step -> the steps it needs in the same run. Sales are checked against stores and products (orphans),
# returns against sales; a gold table is built from its silver tables, the facts look up the dimensions.
NEEDS = {
    "silver erp_product": ["silver erp_category"],
    "silver pos_sales": ["silver store_master", "silver erp_product"],
    RECHECK: ["silver pos_sales"],
    "silver returns": ["silver pos_sales", RECHECK],
    "gold dim_store": ["silver store_master"],
    "gold dim_product": ["silver erp_category", "silver erp_product"],
    "gold dim_customer": ["silver crm_customer", "silver pos_sales"],
    "gold fact_sales": [
        "silver pos_sales",
        "gold dim_date",
        "gold dim_store",
        "gold dim_product",
        "gold dim_customer",
    ],
    "gold fact_returns": ["silver returns", "gold fact_sales"],
    "check dq_score": ["check reconcile_run"],  # scored from the run's reconciliation counts
}


@dataclass
class Waiting:
    """One bronze table of one file that is not in silver yet."""

    file_id: int
    source: str
    table: str
    landing_date: date


@dataclass
class LayerResult:
    """What silver, gold and the checks did in one run."""

    steps: list[tuple[str, str, str | None]] = field(default_factory=list)  # (step, status, error)
    silver_rows: int = 0  # rows inserted or updated in silver
    sources_unbalanced: int | None = None
    sources_below_threshold: int | None = None
    gold_checks_failed: int | None = None

    @property
    def failed(self) -> bool:
        return any(status == "FAILED" for _, status, _ in self.steps)

    def summary(self) -> str:
        """The part of audit.etl_run.message about silver, gold and the checks ('' if nothing ran)."""
        if not self.steps:
            return ""
        silver = sum(1 for name, status, _ in self.steps if name in SILVER_STEPS and status == "SUCCEEDED")
        text = f"silver: {silver} load(s), {self.silver_rows:,} rows written"
        text += "; gold: " + (
            "loaded" if all(self._status(s) == "SUCCEEDED" for s in GOLD_STEPS) else "incomplete"
        )
        if self.sources_unbalanced is not None:
            text += f"; {self.sources_unbalanced} source(s) unbalanced"
        if self.sources_below_threshold is not None:
            text += f", {self.sources_below_threshold} below the DQ threshold"
        if self.gold_checks_failed is not None:
            text += f", {self.gold_checks_failed} gold check(s) failed"
        for name, status, error in self.steps:
            if status in ("FAILED", "SKIPPED") and error:
                text += f"; {status} {name}: {error}"
        return text

    def _status(self, name: str) -> str | None:
        found = [status for step, status, _ in self.steps if step == name]
        return found[-1] if found else None


def plan_silver(waiting: list[Waiting]) -> list[str | Waiting]:
    """The silver work in order: by landing date, tables in SILVER_TABLES order (then file_id), and the
    re-check of late returns before a date's returns (or after its sales when no returns wait)."""
    order = [table for _, table in SILVER_TABLES]
    work: list[str | Waiting] = []
    for day in sorted({w.landing_date for w in waiting}):
        todo = sorted(
            (w for w in waiting if w.landing_date == day), key=lambda w: (order.index(w.table), w.file_id)
        )
        if any(w.table in ("pos_sales", "returns") for w in todo):
            at = next((i for i, w in enumerate(todo) if w.table == "returns"), len(todo))
            todo.insert(at, RECHECK)
        work += todo
    return work


def waiting_for_silver(conn, sources: list[str]) -> list[Waiting]:
    """Every (file, bronze table) LOADED in bronze but not loaded into silver yet, for the sources."""
    pairs = [(s, t) for s, t in SILVER_TABLES if s in sources]
    if not pairs:
        return []
    values = ", ".join("(?, ?)" for _ in pairs)
    rows = (
        conn.cursor()
        .execute(
            f"""SELECT f.file_id, f.source_name, t.table_name, f.landing_date
                FROM audit.file_log AS f
                JOIN (VALUES {values}) AS t (source_name, table_name) ON t.source_name = f.source_name
                WHERE f.status = 'LOADED'
                  AND NOT EXISTS (SELECT 1 FROM audit.silver_load AS s
                                  WHERE s.file_id = f.file_id AND s.table_name = t.table_name)""",
            *[v for pair in pairs for v in pair],
        )
        .fetchall()
    )
    return [Waiting(int(r[0]), r[1], r[2], r[3]) for r in rows]


def run_layers(
    conn,
    run_id: int,
    as_of: date,
    sources: list[str],
    threshold: float,
    failed_sources: set[str] = frozenset(),
    only: list[Waiting] | None = None,
) -> LayerResult:
    """Silver for every file waiting, then gold, then the checks, each its own step. Never raises for a
    step that fails: it is recorded, its dependants are skipped, the rest runs.

    only: load exactly these (file, bronze table) pairs into silver instead of the files waiting, even
    if they were loaded before (reprocess-file, Task 39)."""
    result = LayerResult()
    blocked: dict[str, str] = {}  # step -> why steps that need it must wait
    held: dict[str, str] = {}  # silver step -> FAILED/skipped: later files of that table wait (date order)
    for source, table in SILVER_TABLES:
        if source in failed_sources:
            blocked[f"silver {table}"] = f"a {source} file FAILED in bronze"

    def run_step(name: str, work, source: str | None = None, file_id: int | None = None) -> None:
        waits = [dep for dep in NEEDS.get(name, []) if dep in blocked]
        reasons = [f"{dep} ({blocked[dep]})" for dep in waits]
        if name in held:
            reasons.insert(0, f"an earlier file of the same table ({held[name]})")
        if reasons:
            reason = "waits for " + ", ".join(reasons)
            step_id = audit.start_step(conn, run_id, name, source)
            audit.finish_step(conn, step_id, "SKIPPED", 0, reason, file_id)
            blocked.setdefault(name, "skipped")
            held.setdefault(name, "skipped")
            result.steps.append((name, "SKIPPED", reason))
            log.warning("Step %s skipped: %s", name, reason)
            return
        try:
            with audit.step(conn, run_id, name, source) as s:
                s.file_id = file_id
                s.rows, problem = work(conn.cursor())
                if problem:
                    s.status, s.error = "FAILED", problem
        except Exception as e:  # recorded as FAILED by audit.step; the steps that do not need it go on
            blocked[name] = held[name] = "FAILED"
            result.steps.append((name, "FAILED", f"{type(e).__name__}: {e}"))
            log.exception("Step %s failed", name)
            return
        if problem:  # a check found a difference: the run fails, the steps after it still have their input
            log.error("Step %s failed: %s", name, problem)
        result.steps.append((name, "FAILED" if problem else "SUCCEEDED", problem))

    # 1. silver
    try:
        waiting = list(only) if only is not None else waiting_for_silver(conn, sources)
    except Exception as e:  # recorded as its own step; every silver load waits for the next run
        log.exception("Could not list the files waiting for silver")
        _rollback(conn)
        error = f"{type(e).__name__}: {e}"
        audit.finish_step(conn, audit.start_step(conn, run_id, PLAN), "FAILED", 0, error)
        result.steps.append((PLAN, "FAILED", error))
        waiting = []
        for _, table in SILVER_TABLES:
            blocked.setdefault(f"silver {table}", f"{PLAN} FAILED")
    for item in plan_silver(waiting):
        if item == RECHECK:
            run_step(
                RECHECK, lambda cur: (_out(cur, "silver.usp_recheck_late_returns", [run_id], 1)[0], None)
            )
            continue

        def load(cur, w=item):
            r = _out(cur, "silver.usp_load_table", [w.file_id, w.table, run_id, 1], 7)
            written = r[5] + r[6]  # received, rejected, warned, duplicate, outdated, inserted, updated
            result.silver_rows += written
            return written, None

        run_step(f"silver {item.table}", load, item.source, item.file_id)

    # 2. gold: the calendar before any fact
    run_step("gold dim_date", lambda cur: (_out(cur, "gold.usp_load_dim_date", [as_of], 1)[0], None))
    run_step("gold dim_store", lambda cur: (sum(_out(cur, "gold.usp_load_dim_store", [run_id], 2)), None))
    run_step("gold dim_product", lambda cur: (sum(_out(cur, "gold.usp_load_dim_product", [run_id], 3)), None))
    run_step(
        "gold dim_customer", lambda cur: (sum(_out(cur, "gold.usp_load_dim_customer", [run_id], 6)[:5]), None)
    )
    run_step(
        "gold fact_sales", lambda cur: (sum(_out(cur, "gold.usp_load_fact_sales", [run_id], 3)[:2]), None)
    )
    run_step(
        "gold fact_returns", lambda cur: (sum(_out(cur, "gold.usp_load_fact_returns", [run_id], 3)[:2]), None)
    )

    # 3. checks: always run
    def reconcile(cur):
        result.sources_unbalanced = _out(cur, "audit.usp_reconcile_run", [run_id], 1)[0]
        n = result.sources_unbalanced
        return n, (f"{n} source(s) do not balance: see audit.reconciliation" if n else None)

    def score(cur):
        result.sources_below_threshold = _out(cur, "audit.usp_score_run", [run_id, threshold], 1)[0]
        return result.sources_below_threshold, None  # low scores alert; they do not fail the run

    def reconcile_gold(cur):
        result.gold_checks_failed = _out(cur, "audit.usp_reconcile_gold", [run_id], 1)[0]
        n = result.gold_checks_failed
        return n, (f"{n} gold check(s) differ from silver: see audit.v_gold_reconciliation" if n else None)

    run_step("check reconcile_run", reconcile)
    run_step("check dq_score", score)
    run_step("check reconcile_gold", reconcile_gold)
    return result


def _rollback(conn) -> None:
    try:
        conn.rollback()
    except Exception:
        pass


def _out(cur, proc: str, params: list, outputs: int) -> list[int]:
    """EXEC a procedure with its inputs and `outputs` trailing int OUTPUT parameters; return them."""
    names = [f"@o{i}" for i in range(outputs)]
    sql = (
        f"SET NOCOUNT ON; DECLARE {', '.join(n + ' int' for n in names)}; "
        f"EXEC {proc} {', '.join(['?'] * len(params) + [n + ' OUTPUT' for n in names])}; "
        f"SELECT {', '.join(names)}"
    )
    return [int(v or 0) for v in cur.execute(sql, *params).fetchone()]
