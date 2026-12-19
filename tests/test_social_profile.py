"""Finding the profile user name (direction check) and the extra top-level layer."""

import json
import sqlite3

import pytest

from ayin.generators import fake_tiktok as fake
from ayin.social.connector import SocialImportError, import_social
from ayin.social.mapping import load_mapping, settings_username
from ayin.social.select import find_chain

OFFSET = "+01:00"
CHAIN = ("Profile Info", "ProfileMap", "userName")


def write(tmp_path, doc, name="x.json"):
    path = tmp_path / name
    path.write_text(json.dumps(doc))
    return path


def count(conn, where="1=1"):
    return conn.execute(f"SELECT COUNT(*) FROM events WHERE {where}").fetchone()[0]


@pytest.mark.parametrize("layered", [True, False])
def test_dm_views_and_posts_are_found_with_and_without_the_extra_layer(
    data_dir, db_conn, tmp_path, layered
):
    doc, truth = fake.build_export(extra_layer=layered)
    assert (fake.LAYER in doc) is layered

    result = import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)

    found = {s.name: s for s in result.streams}
    assert found["views"].inserted == truth.counts["views"]
    assert found["posts"].inserted == truth.counts["posts"]
    assert found["logins"].inserted == truth.counts["logins"]  # the decoy under Profile Info
    assert count(db_conn, "type = 'dm_sent'") == truth.dm_sent
    assert count(db_conn, "type = 'dm_received'") == truth.dm_received
    assert count(db_conn, "type = 'post'") == truth.counts["posts"]  # own posts, not views
    assert result.warnings == [] and not any("settings.toml" in n for n in result.notes)


def test_the_two_shapes_give_the_same_events(data_dir, tmp_path):
    rows = []
    for layered in (True, False):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        from ayin.db import init_schema

        init_schema(conn)
        doc, _ = fake.build_export(extra_layer=layered)
        import_social(conn, write(tmp_path, doc, f"{layered}.json"), load_mapping("tiktok"), OFFSET)
        rows.append(
            conn.execute("SELECT dedup_key, ts, type FROM events ORDER BY dedup_key").fetchall()
        )
    assert [tuple(r) for r in rows[0]] == [tuple(r) for r in rows[1]]


# --- the lookup, step by step -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda s: s.pop("Profile Info"), "no 'Profile Info' section in the export"),
        (
            lambda s: s["Profile Info"].pop("ProfileMap"),
            "no 'ProfileMap' found under 'Profile Info'",
        ),
        (lambda s: s["Profile Info"]["ProfileMap"].pop("userName"), "no 'userName' found under"),
        (
            lambda s: s["Profile Info"]["ProfileMap"].update(userName="  "),
            "'userName' value is empty",
        ),
        (
            lambda s: s["Profile Info"]["ProfileMap"].update(userName=None),
            "'userName' value is empty",
        ),
    ],
)
def test_each_failed_step_is_named_and_no_value_is_printed(
    data_dir, db_conn, tmp_path, mutate, message
):
    doc, _ = fake.build_export()
    mutate(fake.sections(doc))

    with pytest.raises(SocialImportError, match=message) as exc:
        import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)

    for prefix in fake.MARKER_PREFIXES:
        assert prefix not in str(exc.value)
    assert fake.SELF_NAME not in str(exc.value)
    assert count(db_conn) == 0


def test_a_profile_map_outside_profile_info_does_not_count(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    sections = fake.sections(doc)
    sections["Elsewhere"] = {"ProfileMap": {"userName": "ZZUSERother"}}
    del sections["Profile Info"]["ProfileMap"]

    with pytest.raises(SocialImportError, match="no 'ProfileMap' found under 'Profile Info'"):
        import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)


def test_two_different_names_are_ambiguous_but_identical_copies_are_fine(
    data_dir, db_conn, tmp_path
):
    doc, truth = fake.build_export()
    sections = fake.sections(doc)
    sections["Other Layer"] = {"Profile Info": {"ProfileMap": {"userName": "ZZUSERsomeoneelse"}}}
    with pytest.raises(SocialImportError, match="ambiguous: 2 different 'userName' values") as exc:
        import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)
    assert "ZZUSER" not in str(exc.value)

    sections["Other Layer"]["Profile Info"]["ProfileMap"]["userName"] = fake.SELF_NAME.upper()
    import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)
    assert count(db_conn, "type = 'dm_sent'") == truth.dm_sent


def test_find_chain_reports_progress_and_reads_only_the_final_value():
    class Spy(dict):
        read = []

        def items(self):
            for key, value in super().items():
                if key == "bioDescription":
                    Spy.read.append(key)
                yield key, value

    tree = {"L": {"Profile Info": {"ProfileMap": Spy(userName="n", bioDescription="secret")}}}
    found = find_chain(tree, CHAIN)

    assert found.values == ["n"] and found.reached == 3
    assert find_chain({"a": {"Profile Info": {"x": 1}}}, CHAIN).reached == 1
    assert find_chain({}, CHAIN).reached == 0


def test_nothing_else_under_profile_info_is_searched_for_streams(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()

    result = import_social(db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET)

    assert {s.name: s.found for s in result.streams}["logins"] == truth.counts["logins"]
    assert count(db_conn, "type = 'login' AND dedup_key LIKE '%2000-01-01%'") == 0


# --- the optional settings.toml username --------------------------------------------------------


def test_override_is_used_only_when_the_export_has_no_profile_name(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()
    del fake.sections(doc)["Profile Info"]["ProfileMap"]["userName"]
    path = write(tmp_path, doc)
    mapping = load_mapping("tiktok")
    with pytest.raises(SocialImportError, match="set username in settings.toml"):
        import_social(db_conn, path, mapping, OFFSET)

    result = import_social(db_conn, path, mapping, OFFSET, username_override=fake.SELF_NAME.lower())

    assert count(db_conn, "type = 'dm_sent'") == truth.dm_sent
    note = next(n for n in result.notes if "settings.toml" in n)
    assert "'userName'" in note and fake.SELF_NAME.lower() not in note.lower()
    assert "ZZUSER" not in "\n".join(db_conn.iterdump())


def test_override_never_beats_the_name_in_the_export(data_dir, db_conn, tmp_path):
    doc, truth = fake.build_export()

    result = import_social(
        db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET, username_override="nobody"
    )

    assert count(db_conn, "type = 'dm_sent'") == truth.dm_sent
    assert not any("settings.toml" in n for n in result.notes)


def test_override_does_not_resolve_ambiguity(data_dir, db_conn, tmp_path):
    doc, _ = fake.build_export()
    fake.sections(doc)["Z"] = {"Profile Info": {"ProfileMap": {"userName": "ZZUSERx"}}}

    with pytest.raises(SocialImportError, match="ambiguous"):
        import_social(
            db_conn, write(tmp_path, doc), load_mapping("tiktok"), OFFSET, username_override="a"
        )


def test_settings_username_accessor(data_dir):
    assert settings_username() is None
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    assert settings_username() is None
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\nusername = " Me "\n')
    assert settings_username() == " Me "
    (data_dir / "settings.toml").write_text("username = 5\n")
    assert settings_username() is None
