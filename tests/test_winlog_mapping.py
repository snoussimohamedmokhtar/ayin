from importlib import resources

import pytest

from ayin.config import DATA_DIR_ENV
from ayin.connectors.winlog_mapping import (
    KNOWN_TYPES,
    OTHER,
    MappingError,
    WinlogMapping,
    load_mapping_file,
    load_mapping_text,
)

ENTRY = """
[[event]]
type = "boot"
log = "System"
provider = "Some-Provider"
ids = [12]
"""


@pytest.fixture
def repo_mapping():
    return WinlogMapping.from_config()


@pytest.mark.parametrize(
    ("log", "provider", "event_id", "expected"),
    [
        ("System", "Microsoft-Windows-Kernel-General", 12, "boot"),
        ("System", "Microsoft-Windows-Kernel-General", 13, "shutdown"),
        ("System", "Microsoft-Windows-Kernel-Power", 41, "unexpected_shutdown"),
        ("System", "Microsoft-Windows-Kernel-Power", 42, "sleep"),
        ("System", "Microsoft-Windows-Kernel-Power", 506, "sleep"),
        ("System", "Microsoft-Windows-Power-Troubleshooter", 1, "wake"),
        ("System", "Microsoft-Windows-Kernel-Power", 507, "wake"),
        ("Application", "Application Error", 1000, "app_crash"),
        ("Application", "Application Hang", 1002, "app_hang"),
        ("System", "Microsoft-Windows-WindowsUpdateClient", 19, "update_installed"),
        ("System", "Microsoft-Windows-WindowsUpdateClient", 20, "update_failed"),
    ],
)
def test_repo_mapping_covers_the_well_known_ids(repo_mapping, log, provider, event_id, expected):
    assert repo_mapping.type_for(log, provider, event_id) == expected


@pytest.mark.parametrize(
    ("log", "provider", "event_id"),
    [
        ("System", "EventLog", 6005),  # duplicate boot marker: deliberately not counted
        ("System", "EventLog", 6006),
        ("System", "EventLog", 6008),  # same incident as Kernel-Power 41
        ("Application", "Windows Error Reporting", 1001),
        ("System", "Service Control Manager", 7036),
        ("Application", "Microsoft-Windows-Kernel-General", 12),  # right id, wrong log
        ("System", "Some-Other-Provider", 12),  # ids are per provider
    ],
)
def test_unmapped_events_are_other(repo_mapping, log, provider, event_id):
    assert repo_mapping.type_for(log, provider, event_id) == OTHER
    assert repo_mapping.rule_for(log, provider, event_id) is None


def test_provider_match_ignores_case(repo_mapping):
    assert repo_mapping.type_for("System", "microsoft-windows-kernel-general", 12) == "boot"


def test_crash_rules_carry_the_app_flag(repo_mapping):
    assert repo_mapping.rule_for("Application", "Application Error", 1000).app is True
    assert repo_mapping.rule_for("System", "Microsoft-Windows-Kernel-General", 12).app is False


def test_user_mapping_overrides_repo_entries_and_adds_new_ones(tmp_path, monkeypatch):
    (tmp_path / "winlog_events.toml").write_text(
        """
[[event]]
type = "shutdown"
log = "System"
provider = "Microsoft-Windows-Kernel-General"
ids = [12]

[[event]]
type = "boot"
log = "System"
provider = "EventLog"
ids = [6005]
""",
        encoding="utf-8",
    )
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path))

    mapping = WinlogMapping.from_config()

    assert mapping.type_for("System", "Microsoft-Windows-Kernel-General", 12) == "shutdown"
    assert mapping.type_for("System", "EventLog", 6005) == "boot"
    assert mapping.type_for("System", "Microsoft-Windows-Kernel-Power", 41) == "unexpected_shutdown"


def test_without_a_user_file_only_the_repo_mapping_is_used(tmp_path, monkeypatch):
    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path))

    assert WinlogMapping.from_config().type_for("System", "EventLog", 6005) == OTHER


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("not toml = =", "invalid TOML"),
        ("[rule]\nx = 1", "unknown top-level key"),
        ("event = 1", "array of tables"),
        (ENTRY.replace('type = "boot"', 'type = "reboot"'), "field 'type': must be one of"),
        (ENTRY.replace('type = "boot"', 'type = "other"'), "field 'type': must be one of"),
        (ENTRY.replace('log = "System"', 'log = "Security"'), "field 'log'"),
        (ENTRY.replace('provider = "Some-Provider"', 'provider = ""'), "field 'provider'"),
        (ENTRY.replace("ids = [12]", "ids = []"), "field 'ids'"),
        (ENTRY.replace("ids = [12]", "ids = [70000]"), "field 'ids'"),
        (ENTRY.replace("ids = [12]", 'ids = ["12"]'), "field 'ids'"),
        (ENTRY.replace("ids = [12]", "ids = 12"), "field 'ids'"),
        (ENTRY.replace("ids = [12]", "ids = [12, 12]"), "same id twice"),
        (ENTRY + 'app = "yes"\n', "field 'app'"),
        (ENTRY + 'colour = "red"\n', "field 'colour': unknown field"),
        (ENTRY.replace('log = "System"\n', ""), "field 'log': missing"),
        (ENTRY + ENTRY.replace('type = "boot"', 'type = "shutdown"'), "already mapped by event #1"),
    ],
)
def test_invalid_mappings_name_the_file_and_entry(text, message):
    with pytest.raises(MappingError, match=message) as caught:
        load_mapping_text(text, origin="mine.toml")

    assert str(caught.value).startswith("mine.toml")


def test_duplicate_check_is_case_insensitive_on_provider():
    twice = ENTRY + ENTRY.replace("Some-Provider", "SOME-PROVIDER").replace("boot", "shutdown")

    with pytest.raises(MappingError, match="already mapped"):
        load_mapping_text(twice, origin="m.toml")


def test_unreadable_user_file_is_a_clean_error(tmp_path):
    path = tmp_path / "winlog_events.toml"
    path.write_bytes(b"\xff\xfe\x00bad")

    with pytest.raises(MappingError, match="winlog_events.toml: cannot read file"):
        load_mapping_file(path)


def test_every_known_type_is_used_by_the_repo_mapping():
    text = (
        resources.files("ayin.connectors")
        .joinpath("winlog_events.toml")
        .read_text(encoding="utf-8")
    )
    used = {rule.type for rule in load_mapping_text(text, origin="repo")}

    assert used == set(KNOWN_TYPES)
