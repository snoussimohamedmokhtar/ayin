from pathlib import Path

from ayin.generators import fake_bank_year as year
from ayin.merchants.linker import list_unmatched

COMMITTED = Path(__file__).resolve().parents[1] / "samples" / "bank_year"


def test_committed_samples_match_the_generator(tmp_path):
    for generated in year.generate_year(tmp_path):
        committed = COMMITTED / generated.name
        # Compare lines, not bytes: git may rewrite line endings on checkout.
        committed_lines = committed.read_text(encoding="utf-8").splitlines()
        assert committed_lines == generated.read_text(encoding="utf-8").splitlines(), (
            f"{committed.name} is stale: run python -m ayin.generators.fake_bank_year"
        )


def test_overlapping_files_import_without_duplicates_or_errors(year_db):
    refs = year_db.execute("SELECT dedup_key FROM events").fetchall()
    assert len(refs) == len({row["dedup_key"] for row in refs})
    batches = year_db.execute("SELECT COUNT(*) AS n FROM import_batches").fetchone()["n"]
    assert batches == 2


def test_every_description_has_a_rule(year_db):
    assert list_unmatched(year_db) == []


def test_planted_patterns_are_in_the_data(year_txns):
    salary_months = {t.month for t in year_txns if t.text == year.SALARY[0]}
    assert "2026-06" not in salary_months
    assert len(salary_months) == 11

    streamflix = sorted(
        (t.day, t.amount_minor) for t in year_txns if t.text == year.SUBSCRIPTION_TEXT
    )
    assert {amount for day, amount in streamflix if day.month <= 7} == {year.SUBSCRIPTION_OLD}
    assert {amount for day, amount in streamflix if day.month >= 8} == {year.SUBSCRIPTION_NEW}

    habit_days = {t.day for t in year_txns if t.text == year.HABIT_TEXT}
    assert all(day.weekday() == year.SATURDAY for day in habit_days)
    assert all(day.weekday() == year.SATURDAY for day in year.HABIT_SKIPPED)
    assert not habit_days & set(year.HABIT_SKIPPED)

    one_off_day, one_off_text, one_off_amount = year.ONE_OFF
    assert [(t.day, t.amount_minor) for t in year_txns if t.text == one_off_text] == [
        (one_off_day, one_off_amount)
    ]
