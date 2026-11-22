import pytest

from ayin.config import DATA_DIR_ENV
from ayin.connectors.profiles import (
    PROFILES,
    ProfileError,
    available_profiles,
    load_profile_file,
    load_user_profiles,
)

VALID = """
delimiter = ";"
date_format = "%d/%m/%Y"
decimal_separator = ","
encoding = "utf-8"
currency = "EUR"
decimal_places = 2
tz_offset = "+01:00"
date_column = "Date"
description_column = "Libellé"
amount_column = "Montant"
"""


def _write(directory, name, text):
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def test_a_valid_profile_loads_with_the_file_name_as_default_name(tmp_path):
    profile = load_profile_file(_write(tmp_path, "my_bank.toml", VALID))

    assert profile.name == "my_bank"
    assert (profile.currency, profile.decimal_places) == ("EUR", 2)
    assert profile.amount_column == "Montant"
    assert profile.reference_column is None


def test_name_can_be_set_explicitly(tmp_path):
    profile = load_profile_file(_write(tmp_path, "x.toml", VALID + 'name = "other-name"\n'))

    assert profile.name == "other-name"


def test_debit_and_credit_columns(tmp_path):
    text = VALID.replace('amount_column = "Montant"', 'debit_column = "D"\ncredit_column = "C"')

    profile = load_profile_file(_write(tmp_path, "dc.toml", text))

    assert (profile.debit_column, profile.credit_column, profile.amount_column) == ("D", "C", None)


@pytest.mark.parametrize(
    ("change", "field", "problem"),
    [
        (lambda t: t.replace('delimiter = ";"\n', ""), "delimiter", "missing"),
        (lambda t: t.replace('delimiter = ";"', 'delimiter = ";;"'), "delimiter", "one character"),
        (lambda t: t.replace('delimiter = ";"', "delimiter = 5"), "delimiter", "string"),
        (lambda t: t.replace('decimal_separator = ","', 'decimal_separator = ";"'),
         "decimal_separator", "differ"),
        (lambda t: t.replace('"utf-8"', '"utf-99"'), "encoding", "unknown encoding"),
        (lambda t: t.replace('"EUR"', '"euro"'), "currency", "3-letter"),
        (lambda t: t.replace("decimal_places = 2", "decimal_places = 2.5"),
         "decimal_places", "whole number"),
        (lambda t: t.replace("decimal_places = 2", "decimal_places = -1"),
         "decimal_places", "whole number"),
        (lambda t: t.replace("decimal_places = 2", "decimal_places = true"),
         "decimal_places", "whole number"),
        (lambda t: t.replace('"+01:00"', '"1h"'), "tz_offset", "+01:00"),
        (lambda t: t.replace('"%d/%m/%Y"', '"%d/%m"'), "date_format", "strptime"),
        (lambda t: t + 'name = "bad name!"\n', "name", "letters"),
        (lambda t: t + 'colour = "red"\n', "colour", "unknown field"),
        (lambda t: t + 'debit_column = "D"\n', "amount_column", "either"),
        (lambda t: t.replace('amount_column = "Montant"\n', ""), "amount_column", "either"),
        (lambda t: t + 'reference_column = ""\n', "reference_column", "non-empty"),
    ],
)
def test_invalid_profiles_name_the_file_and_the_field(tmp_path, change, field, problem):
    path = _write(tmp_path, "broken_bank.toml", change(VALID))

    with pytest.raises(ProfileError) as caught:
        load_profile_file(path)

    message = str(caught.value)
    assert message.startswith("broken_bank.toml: ")
    assert f"field {field!r}" in message
    assert problem in message


def test_invalid_toml_names_the_file(tmp_path):
    path = _write(tmp_path, "garbage.toml", "this is = = not toml")

    with pytest.raises(ProfileError, match="garbage.toml: invalid TOML"):
        load_profile_file(path)


def test_errors_never_include_field_values(tmp_path):
    path = _write(tmp_path, "p.toml", VALID.replace('"Libellé"', "12345"))

    with pytest.raises(ProfileError) as caught:
        load_profile_file(path)

    assert "12345" not in str(caught.value)


def test_load_user_profiles_reads_every_toml_in_name_order(tmp_path):
    _write(tmp_path / "profiles", "b_bank.toml", VALID)
    _write(tmp_path / "profiles", "a_bank.toml", VALID)
    _write(tmp_path / "profiles", "notes.txt", "ignored")

    assert list(load_user_profiles(tmp_path / "profiles")) == ["a_bank", "b_bank"]


def test_no_directory_means_no_user_profiles(tmp_path):
    assert load_user_profiles(None) == {}
    assert load_user_profiles(tmp_path / "missing") == {}


def test_two_files_defining_the_same_name_is_an_error(tmp_path):
    _write(tmp_path, "one.toml", VALID + 'name = "same"\n')
    _write(tmp_path, "two.toml", VALID + 'name = "same"\n')

    with pytest.raises(ProfileError, match="two.toml: field 'name': 'same' is already defined"):
        load_user_profiles(tmp_path)


def test_one_bad_file_fails_the_whole_load(tmp_path):
    _write(tmp_path, "good.toml", VALID)
    _write(tmp_path, "zbad.toml", "nonsense")

    with pytest.raises(ProfileError, match="zbad.toml"):
        load_user_profiles(tmp_path)


def test_repo_profiles_come_first_and_user_profiles_override_by_name(tmp_path, monkeypatch):
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path))
    _write(tmp_path / "profiles", "fake_bank_tn.toml", VALID)  # same name as the repo profile
    _write(tmp_path / "profiles", "mine.toml", VALID)

    profiles = available_profiles()

    assert list(profiles) == ["fake_bank_tn", "mine"]
    assert profiles["fake_bank_tn"].currency == "EUR"  # the user's version won
    assert PROFILES["fake_bank_tn"].currency == "TND"  # the repo registry is untouched


def test_without_a_data_dir_only_repo_profiles_exist():
    assert available_profiles() == PROFILES
