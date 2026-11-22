"""End-to-end tests: the real CLI entry point against the fake sample datasets."""

import io
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ayin.cli import main
from ayin.config import DATA_DIR_ENV, repo_root

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
JANUARY = [SAMPLES / "bank" / "fake_bank_part1.csv", SAMPLES / "bank" / "fake_bank_part2.csv"]
YEAR = [
    SAMPLES / "bank_year" / "fake_bank_year_part1.csv",
    SAMPLES / "bank_year" / "fake_bank_year_part2.csv",
]
PROFILE = ["--profile", "fake_bank_tn"]
STATEMENT_HEADER = "Date;Libellé;Montant;Référence\n"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    path = tmp_path / "data"
    path.mkdir()
    monkeypatch.setenv(DATA_DIR_ENV, str(path))
    return path


@pytest.fixture
def ayin(capsys):
    def run(*args) -> tuple[int, str, str]:
        code = main([str(a) for a in args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def _ok(result) -> str:
    code, out, err = result
    assert code == 0, (out, err)
    return out


@pytest.fixture
def year(data_dir, ayin):
    """A data dir with the fake year imported, linked and analysed."""
    _ok(ayin("import", *YEAR, *PROFILE))
    _ok(ayin("link"))
    _ok(ayin("analyze"))
    return data_dir


def _ids(listing: str) -> dict[str, str]:
    """{insight type: short id} from `insights list` output (first of each type)."""
    found = {}
    for line in listing.splitlines():
        match = re.match(r"([0-9a-f]{8})\s+\w+\s+(\w+)\s", line)
        if match:
            found.setdefault(match.group(2), match.group(1))
    return found


# --- January: import, link, unmatched ------------------------------------------


def test_import_reports_counts_and_reimport_is_a_no_op(data_dir, ayin):
    out = _ok(ayin("import", *JANUARY, *PROFILE))

    assert "fake_bank_part1.csv: 55 imported, 0 duplicates, 1 errors" in out
    assert "fake_bank_part2.csv: 24 imported, 12 duplicates, 2 errors" in out
    again = _ok(ayin("import", *JANUARY, *PROFILE))
    assert "0 imported, 55 duplicates" in again
    assert (data_dir / "ayin.db").is_file()


def test_import_errors_show_line_and_reason_but_never_the_row(data_dir, ayin):
    out = _ok(ayin("import", *JANUARY, *PROFILE))

    assert "line 57: invalid date (expected %d/%m/%Y)" in out
    assert "line 38: invalid amount" in out
    for raw_text in ("invalide", "numérique", "Libellé;"):
        assert raw_text not in out


def test_import_errors_do_not_echo_cells(data_dir, ayin, tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text(
        STATEMENT_HEADER
        + "99/99/2026;SECRET-SHOP-1234;-10,000;R1\n"
        + "01/02/2026;SECRET-SHOP-5678;not-a-number;R2\n",
        encoding="utf-8",
    )

    code, out, err = ayin("import", bad, *PROFILE)

    assert code == 0
    assert "line 2: invalid date" in out and "line 3: invalid amount" in out
    shown = out + err
    assert "SECRET" not in shown and "not-a-number" not in shown and "99/99" not in shown
    assert "no row could be read" in out


def test_link_and_unmatched(data_dir, ayin):
    _ok(ayin("import", *JANUARY, *PROFILE))

    out = _ok(ayin("link"))
    assert "74 linked, 5 unmatched, 0 kept (manual links), 0 conflicts" in out
    unmatched = _ok(ayin("unmatched"))
    assert "KIOSQUE LAC" in unmatched and "LIBRAIRIE AL KITAB" in unmatched
    top = _ok(ayin("unmatched", "--limit", 1))
    assert "KIOSQUE LAC" in top and "LIBRAIRIE" not in top
    assert _ok(ayin("link")) == out  # idempotent


def test_user_rules_from_the_data_dir_are_used_by_link(data_dir, ayin):
    (data_dir / "merchant_rules.toml").write_text(
        '[[rule]]\nname = "Kiosque Lac"\ncategory = "shopping"\nkeywords = ["KIOSQUE LAC"]\n',
        encoding="utf-8",
    )
    _ok(ayin("import", *JANUARY, *PROFILE))

    out = _ok(ayin("link"))

    assert "77 linked, 2 unmatched" in out
    assert "KIOSQUE LAC" not in _ok(ayin("unmatched"))


def test_broken_user_rules_are_a_clear_error(data_dir, ayin):
    (data_dir / "merchant_rules.toml").write_text("[[rule]]\nname = 'x'\n", encoding="utf-8")
    _ok(ayin("import", *JANUARY, *PROFILE))

    code, _, err = ayin("link")

    assert code == 1 and "Merchant rules:" in err


# --- the year: analyze, report, insights ---------------------------------------


def test_analyze_then_report_shows_every_section(year, ayin):
    report = _ok(ayin("report"))

    for heading in ("SUMMARY 2026-12", "RECURRING ITEMS", "ANOMALIES IN 2026-12", "PROJECTION"):
        assert heading in report
    assert "Employer  monthly  +3,200.000 TND" in report
    assert "Total  low +578.268 TND  expected +1,440.282 TND  high +2,447.847 TND" in report


def test_the_planted_patterns_appear_in_their_months(year, ayin):
    august = _ok(ayin("report", "--month", "2026-08"))
    assert "StreamFlix changed from -29.900 TND to -34.900 TND" in august
    june = _ok(ayin("report", "--month", "2026-06"))
    assert "Employer" in june.split("MISSED PAYMENTS")[1]
    september = _ok(ayin("report", "--month", "2026-09"))
    assert "MEUBLES CARTHAGE" in september.split("ANOMALIES")[1]


def test_analyze_default_as_of_is_the_last_transaction(year, ayin):
    out = _ok(ayin("analyze"))

    assert "as of 2026-12-31" in out
    assert "0 new, 0 updated" in out


def test_analyze_as_of_ignores_later_data(year, ayin):
    out = _ok(ayin("analyze", "--as-of", "2026-06-30"))

    assert "as of 2026-06-30" in out
    assert "earlier insights were not produced this time" in out
    assert "PROJECTION 2026-07..2026-09" in _ok(ayin("report"))


def test_report_twice_is_byte_identical(year, ayin):
    assert ayin("report", "--month", "2026-09") == ayin("report", "--month", "2026-09")


def test_dismissed_stays_dismissed_after_reanalysis(year, ayin):
    anomaly_id = _ids(_ok(ayin("insights", "list")))["anomaly"]

    _ok(ayin("insights", "dismiss", anomaly_id, "--note", "new sofa"))
    _ok(ayin("analyze"))

    september = _ok(ayin("report", "--month", "2026-09"))
    assert "MEUBLES CARTHAGE" not in september.split("ANOMALIES")[1].split("PROJECTION")[0]
    assert anomaly_id not in _ok(ayin("insights", "list"))
    dismissed = _ok(ayin("insights", "list", "--status", "dismissed"))
    assert anomaly_id in dismissed and "note: new sofa" in dismissed


def test_accept_is_kept_and_marked(year, ayin):
    price_id = _ids(_ok(ayin("insights", "list")))["price_change"]

    out = _ok(ayin("insights", "accept", price_id, "--note", "known rise"))
    _ok(ayin("analyze"))

    assert f"{price_id} is now accepted" in out
    assert f"[{price_id} accepted]" in _ok(ayin("report", "--month", "2026-08"))
    assert "accepted" in _ok(ayin("insights", "list", "--type", "price_change"))


def test_insights_list_filters(year, ayin):
    only = _ok(ayin("insights", "list", "--type", "anomaly", "--type", "price_change"))

    types = {line.split()[2] for line in only.splitlines() if re.match(r"[0-9a-f]{8} ", line)}
    assert types == {"anomaly", "price_change"}


def test_insight_errors_exit_1(year, ayin):
    assert ayin("insights", "accept", "zzzzzzzz")[0] == 1
    code, _, err = ayin("insights", "accept", "abc")
    assert code == 1 and "at least 6" in err


def test_database_rebuilt_in_another_order_gives_identical_results(tmp_path, monkeypatch, ayin):
    outputs = []
    for name, files in (("a", YEAR), ("b", list(reversed(YEAR)))):
        directory = tmp_path / name
        directory.mkdir()
        monkeypatch.setenv(DATA_DIR_ENV, str(directory))
        _ok(ayin("import", *files, *PROFILE))
        _ok(ayin("link"))
        _ok(ayin("analyze"))
        outputs.append(
            (
                _ok(ayin("report", "--month", "2026-09")),
                _ok(ayin("report")),
                _ok(ayin("insights", "list")),
            )
        )

    assert outputs[0] == outputs[1]


# --- errors and safety ------------------------------------------------------------


def test_without_a_data_dir_nothing_is_created(tmp_path, monkeypatch, ayin):
    monkeypatch.delenv(DATA_DIR_ENV, raising=False)
    monkeypatch.chdir(tmp_path)

    for args in (["report"], ["import", *JANUARY, *PROFILE], ["analyze"]):
        code, _, err = ayin(*args)
        assert code == 2 and DATA_DIR_ENV in err

    assert list(tmp_path.iterdir()) == []


def test_data_dir_that_does_not_exist_is_refused(tmp_path, monkeypatch, ayin):
    missing = tmp_path / "nope"
    monkeypatch.setenv(DATA_DIR_ENV, str(missing))

    code, _, err = ayin("report")

    assert code == 2 and "not an existing folder" in err
    assert not missing.exists()


def test_data_dir_inside_the_repo_is_refused(monkeypatch, ayin):
    inside = repo_root() / "samples"
    before = sorted(p.name for p in inside.rglob("*"))
    monkeypatch.setenv(DATA_DIR_ENV, str(inside))

    code, _, err = ayin("report")

    assert code == 2 and "inside the source repo" in err
    assert sorted(p.name for p in inside.rglob("*")) == before  # no ayin.db was created


def test_repo_guard_resolves_dotdot_and_the_repo_root_itself(monkeypatch, ayin):
    root = repo_root()
    sneaky_paths = [
        root / "samples" / ".." / "samples" / "bank",
        root,
        root / "src" / ".." / "tests",
    ]
    for sneaky in sneaky_paths:
        monkeypatch.setenv(DATA_DIR_ENV, str(sneaky))
        code, _, err = ayin("report")
        assert code == 2 and "inside the source repo" in err, sneaky


def _link_to(link: Path, target: Path) -> None:
    """A symlink, or on Windows without the privilege, a directory junction."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            pytest.skip("cannot create symlinks here")
        command = ["cmd", "/c", "mklink", "/J", str(link), str(target)]
        made = subprocess.run(command, capture_output=True)
        if made.returncode != 0:
            pytest.skip("cannot create symlinks or junctions here")


def test_repo_guard_resolves_links_into_the_repo(tmp_path, monkeypatch, ayin):
    link = tmp_path / "innocent"
    _link_to(link, repo_root() / "samples")
    monkeypatch.setenv(DATA_DIR_ENV, str(link))

    code, _, err = ayin("report")

    assert code == 2 and "inside the source repo" in err


def test_a_folder_outside_the_repo_is_fine(data_dir, ayin):
    assert _ok(ayin("unmatched")) == "Every transaction is linked to a merchant.\n"


def test_unknown_profile_lists_the_available_ones(data_dir, ayin):
    code, _, err = ayin("import", *JANUARY, "--profile", "nope")

    assert code == 2 and "fake_bank_tn" in err


def test_missing_file_exits_1_but_other_files_are_still_imported(data_dir, ayin):
    code, out, err = ayin("import", SAMPLES / "nope.csv", JANUARY[0], *PROFILE)

    assert code == 1 and "file not found" in err
    assert "55 imported" in out


def test_wrong_encoding_is_reported_not_a_traceback(data_dir, ayin, tmp_path):
    latin1 = tmp_path / "latin1.csv"
    latin1.write_bytes(STATEMENT_HEADER.encode("latin-1"))

    code, _, err = ayin("import", latin1, *PROFILE)

    assert code == 1 and "cannot be decoded" in err


def test_analyze_and_report_before_any_data(data_dir, ayin):
    code, _, err = ayin("analyze")
    assert code == 1 and "ayin import" in err
    code, _, err = ayin("report")
    assert code == 1 and "ayin analyze" in err


def test_bad_arguments(data_dir, ayin):
    assert ayin("report", "--month", "12/2026")[0] == 1
    assert ayin("analyze", "--as-of", "yesterday")[0] == 2
    assert ayin("frobnicate")[0] == 2
    assert ayin("import", JANUARY[0])[0] == 2  # --profile is required


def test_output_is_utf8_even_on_a_legacy_console(data_dir, ayin, tmp_path, monkeypatch):
    statement = tmp_path / "arabic.csv"
    statement.write_text(STATEMENT_HEADER + "01/02/2026;مقهى النخيل;-5,000;R1\n", encoding="utf-8")
    _ok(ayin("import", statement, *PROFILE))
    _ok(ayin("link"))
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", console)

    code = main(["unmatched"])
    console.flush()

    assert code == 0
    assert "مقهى النخيل" in raw.getvalue().decode("utf-8")


# --- user profiles via the CLI --------------------------------------------------------

USER_PROFILE = (
    'delimiter = ";"\ndate_format = "%d/%m/%Y"\ndecimal_separator = ","\n'
    'encoding = "utf-8"\ncurrency = "EUR"\ndecimal_places = 2\ntz_offset = "+01:00"\n'
    'date_column = "Date"\ndescription_column = "Libellé"\n'
    'debit_column = "Débit"\ncredit_column = "Crédit"\nreference_column = "Référence"\n'
)


def test_user_profile_can_be_used_for_import(data_dir, ayin, tmp_path):
    (data_dir / "profiles").mkdir()
    (data_dir / "profiles" / "my_bank.toml").write_text(USER_PROFILE, encoding="utf-8")
    statement = tmp_path / "statement.csv"
    statement.write_text(
        "Date;Libellé;Débit;Crédit;Référence\n"
        "02/03/2026;Courses;12,50;;A1\n"
        "03/03/2026;Salaire;;1000,00;A2\n",
        encoding="utf-8",
    )

    out = _ok(ayin("import", statement, "--profile", "my_bank"))

    assert "2 imported" in out
    assert "0 imported, 2 duplicates" in _ok(ayin("import", statement, "--profile", "my_bank"))


def test_user_profile_overrides_a_repo_profile_of_the_same_name(data_dir, ayin):
    (data_dir / "profiles").mkdir()
    (data_dir / "profiles" / "fake_bank_tn.toml").write_text(
        USER_PROFILE.replace('"Date"', '"d"').replace('"Libellé"', '"t"'), encoding="utf-8"
    )

    out = _ok(ayin("import", JANUARY[0], *PROFILE))

    assert "0 imported" in out and "is 'fake_bank_tn' the right profile?" in out


def test_broken_user_profile_names_file_and_field(data_dir, ayin):
    (data_dir / "profiles").mkdir()
    (data_dir / "profiles" / "oops.toml").write_text(
        USER_PROFILE.replace('delimiter = ";"', 'delimiter = ";;"'), encoding="utf-8"
    )

    code, _, err = ayin("import", JANUARY[0], *PROFILE)

    assert code == 1 and "oops.toml" in err and "'delimiter'" in err


# --- the real process ---------------------------------------------------------------------


def test_python_dash_m_ayin_runs_the_whole_flow(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    env = {**os.environ, DATA_DIR_ENV: str(data), "PYTHONIOENCODING": "cp1252"}

    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "ayin", *map(str, args)],
            capture_output=True,
            env=env,
            cwd=tmp_path,
            timeout=120,
        )

    steps = [["import", *YEAR, *PROFILE], ["link"], ["analyze"], ["report", "--month", "2026-08"]]
    results = [run(*step) for step in steps]

    assert [r.returncode for r in results] == [0, 0, 0, 0], [r.stderr for r in results]
    assert "StreamFlix changed from" in results[-1].stdout.decode("utf-8")
    assert run("report", "--month", "bad").returncode == 1
