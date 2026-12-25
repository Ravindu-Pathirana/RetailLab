"""Run the CLI and crash it at a chosen point, for the recovery tests (Task 40, brief 2.3, ADR 0035).

    python -m tests.crash <point> <cli arguments...>

The process ends with os._exit: no finally block, no rollback, no lock release, no "FAILED" row, exactly
like a process killed from Task Manager. Windows closes its sockets, so SQL Server ends its sessions: the
open transaction is rolled back and the session-owned run lock is released (ADR 0003, 0007).

Points:
  bronze             the sales file's rows are inserted, before its LOADED row commits (open transaction)
  move               the sales file is committed in bronze, before it is moved to Archive
  silver             silver.usp_load_table has run for the sales, before its step commits
  gold               gold.usp_load_fact_sales has run, before its step commits
  checks             audit.usp_reconcile_gold has run, before its step commits
  server_gone        silver.usp_load_table has run for the sales, then EVERY session of this process is
                     killed on the server, as SQL Server stopping does to its clients; the process
                     itself goes on and sees its connections fail (it is not killed)

The test process passes its environment (DATA_ROOT, SQL_DATABASE = the test database, ALERT_TO).
"""

from __future__ import annotations

import logging
import os
import sys

CRASH_EXIT = 9
POINTS = ("bronze", "move", "silver", "gold", "checks", "server_gone")


def _die(where: str) -> None:
    logging.getLogger("tests.crash").error("CRASH at %s", where)
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(CRASH_EXIT)


def _kill_my_sessions(cur) -> None:
    """KILL every session this process holds (the run's and the lock's), from a connection of its own."""
    from brightmart.config import load_settings
    from brightmart.db import connect

    killer = connect(load_settings())
    killer.autocommit = True
    try:
        rows = killer.cursor().execute(
            "SELECT session_id FROM sys.dm_exec_sessions WHERE host_process_id = ? AND session_id <> @@SPID",
            os.getpid(),
        )
        for (spid,) in rows.fetchall():
            killer.cursor().execute(f"KILL {int(spid)}")
    finally:
        killer.close()
    logging.getLogger("tests.crash").error("SERVER GONE: every session of process %s killed", os.getpid())


def install(point: str) -> None:
    from brightmart import transform
    from brightmart.ingest import bronze_loader, process

    if point == "bronze":
        real_insert = bronze_loader._bulk_insert

        def insert(cursor, table, df, run_id, file_id):
            real_insert(cursor, table, df, run_id, file_id)
            if table == "bronze.pos_sales":
                _die("bronze insert of bronze.pos_sales (not committed)")

        bronze_loader._bulk_insert = insert
    elif point == "move":
        real_move = process.move_file

        def move(landed, root):
            if landed.source == "pos_sales":
                _die(f"before moving {landed.path.name} to Archive (bronze committed)")
            return real_move(landed, root)

        process.move_file = move
    else:
        target = {
            "silver": ("silver.usp_load_table", "pos_sales"),
            "server_gone": ("silver.usp_load_table", "pos_sales"),
            "gold": ("gold.usp_load_fact_sales", None),
            "checks": ("audit.usp_reconcile_gold", None),
        }[point]
        real_out = transform._out

        def out(cur, proc, params, outputs):
            found = real_out(cur, proc, params, outputs)
            if proc == target[0] and (target[1] is None or target[1] in params):
                if point == "server_gone":
                    _kill_my_sessions(cur)
                else:
                    _die(f"after {proc}, before its step commits")
            return found

        transform._out = out


def main(argv: list[str]) -> int:
    point, cli_args = argv[0], argv[1:]
    if point not in POINTS:
        raise SystemExit(f"point must be one of {POINTS}")
    install(point)
    from brightmart.cli import main as cli_main

    return cli_main(cli_args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
