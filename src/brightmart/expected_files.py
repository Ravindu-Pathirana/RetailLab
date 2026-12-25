"""The expected-file calendar, from config into the database (Task 69, brief 5.3 and 7.4, ADR 0037).

Each contract in config/contracts says when its source's file is expected:

    arrival: daily | weekly | on_change
    weekdays: [Mon, Thu]        # weekly only
    due: D+1 07:00              # a file of business date D must be processed by then

The missing-file alert reads it from the contracts (alerts.missing_sources). The health views in SQL
(gold.vw_expected_file, gold.vw_file_arrival) need the same calendar. So every pipeline run first copies
it into audit.expected_file (sync). Config stays the one place to change it; the table is a copy, kept in
step under the run lock, before anything else is written.
"""

from __future__ import annotations

import logging

from brightmart.contracts import Contract

log = logging.getLogger(__name__)

MERGE = """
MERGE audit.expected_file AS t
USING (SELECT ? AS source_name, ? AS arrival, ? AS weekdays, ? AS due_minutes) AS s
   ON t.source_name = s.source_name
WHEN MATCHED AND (t.arrival <> s.arrival OR t.due_minutes <> s.due_minutes
                  OR ISNULL(t.weekdays, '') <> ISNULL(s.weekdays, ''))
    THEN UPDATE SET arrival = s.arrival, weekdays = s.weekdays, due_minutes = s.due_minutes,
                    changed_at = SYSDATETIME()
WHEN NOT MATCHED
    THEN INSERT (source_name, arrival, weekdays, due_minutes)
         VALUES (s.source_name, s.arrival, s.weekdays, s.due_minutes);
"""


def calendar_rows(contracts: dict[str, Contract]) -> list[tuple]:
    """(source_name, arrival, weekdays '1,4' or None, due_minutes) per contract, sorted by source."""
    return [
        (
            source,
            c.arrival,
            ",".join(map(str, c.weekdays)) if c.arrival == "weekly" else None,
            c.due_minutes,
        )
        for source, c in sorted(contracts.items())
    ]


def sync(conn, contracts: dict[str, Contract]) -> None:
    """Make audit.expected_file equal to the contracts' calendar, in one transaction.

    A source whose contract was removed is deleted; an unchanged row keeps its changed_at.
    """
    rows = calendar_rows(contracts)
    cur = conn.cursor()
    try:
        for row in rows:
            cur.execute(MERGE, *row)
        marks = ", ".join("?" * len(rows))
        cur.execute(f"DELETE audit.expected_file WHERE source_name NOT IN ({marks})", *[r[0] for r in rows])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    log.debug("Expected-file calendar synced: %s", rows)
