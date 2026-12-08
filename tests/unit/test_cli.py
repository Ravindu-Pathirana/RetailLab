from brightmart.cli import main
from tests.conftest import drop_file


def test_dry_run_lists_files_and_flags_bad_names(env, capsys):
    drop_file(env, "pos_sales", "20261128", "sales_20261128.csv")
    drop_file(env, "pos_sales", "20261128", "sales-final.csv")

    assert main(["run", "--as-of", "2026-11-28", "--dry-run"]) == 0

    out = capsys.readouterr().out
    assert "sales_20261128.csv" in out
    assert "sales-final.csv" in out and "REJECT" in out


def test_bad_as_of_is_refused(env):
    import pytest

    with pytest.raises(SystemExit):
        main(["run", "--as-of", "28/11/2026"])
