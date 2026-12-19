import pytest

from ayin.social.mapping import (
    SocialMappingError,
    load_mapping,
    load_mapping_text,
    local_offset_text,
    parse_offset,
)

MINIMAL = """
platform = "x"
[[stream]]
name = "a"
select = { key = "AList" }
type = "t"
time = "Date"
"""


def test_the_shipped_tiktok_mapping_loads():
    mapping = load_mapping("tiktok")
    names = [s.name for s in mapping.streams]

    assert mapping.platform == "tiktok" and mapping.assume_zone == "UTC"
    assert {"views", "posts", "logins", "dm", "off_tiktok", "live_comments", "searches"} <= set(
        names
    )
    assert len(names) == len(set(names))
    views = next(s for s in mapping.streams if s.name == "views")
    posts = next(s for s in mapping.streams if s.name == "posts")
    assert views.select.not_under == ("Posts",) and posts.select.under == ("Posts",)
    assert posts.value_field == "Likes"


def test_the_allow_list_is_only_what_the_mapping_names():
    by_name = {s.name: s for s in load_mapping("tiktok").streams}

    assert by_name["logins"].fields == ("Date",)  # never IP, device, carrier ...
    assert by_name["searches"].fields == ("Date",)  # never the search term
    assert by_name["comments"].fields == ("date",)  # never the comment text
    assert set(by_name["dm"].fields) == {"Date", "From"}  # never Content
    assert set(by_name["live_comments"].fields) == {"CommentTime", "RawTime"}
    assert set(by_name["off_tiktok"].fields) == {"TimeStamp", "Source", "Event"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("platform = 'x'\n", "no \\[\\[stream\\]\\]"),
        (MINIMAL + "bogus = 1\n", "unknown key 'bogus'"),
        (MINIMAL.replace('time = "Date"', ""), "stream 'a': time"),
        (
            MINIMAL + '\n[[stream]]\nname = "a"\nselect = {key="B"}\ntype="t"\ntime="D"\n',
            "used twice",
        ),
        (MINIMAL.replace('{ key = "AList" }', '{ key = "AList", shape = "tree" }'), "shape"),
        (MINIMAL + "enum = { Event = 0 }\n", "limit from 1 to"),
        (MINIMAL + "enum = { Event = 500 }\n", "limit from 1 to"),
        (MINIMAL + 'enum = { Event = "many" }\n', "limit from 1 to"),
        (MINIMAL + 'direction = "From"\n', "go together"),
        (MINIMAL + 'group_hash = "conversation"\n', "needs a map shape"),
        (MINIMAL.replace('"x"', '"x"\nassume_zone = "Europe/Tunis"'), "assume_zone"),
        ("not toml [", "not valid TOML"),
        (MINIMAL + "[stream.hash]\nnonsense = 'F'\n", "unknown key"),
    ],
)
def test_bad_mappings_are_rejected(text, message):
    with pytest.raises(SocialMappingError, match=message):
        load_mapping_text(text, "t.toml")


def test_direction_needs_a_profile_username_path():
    text = MINIMAL.replace('type = "t"', 'type = { sent = "s", received = "r" }').replace(
        'select = { key = "AList" }', 'select = { key = "A", shape = "map_of_lists" }'
    )
    text += 'direction = "From"\n'
    with pytest.raises(SocialMappingError, match="username_path"):
        load_mapping_text(text, "t.toml")


def test_user_mapping_replaces_the_repo_one(data_dir):
    (data_dir / "social").mkdir()
    (data_dir / "social" / "tiktok.toml").write_text(MINIMAL.replace('"x"', '"tiktok"'))

    assert [s.name for s in load_mapping("tiktok").streams] == ["a"]


def test_unknown_platform():
    with pytest.raises(SocialMappingError, match="no mapping for platform 'nope'"):
        load_mapping("nope")


def test_offsets():
    assert parse_offset("UTC").utcoffset(None).total_seconds() == 0
    assert parse_offset("+01:00").utcoffset(None).total_seconds() == 3600
    assert parse_offset("-05:30").utcoffset(None).total_seconds() == -19800
    for bad in ("1", "+1:00", "+25:00", "Europe/Tunis", "+01:75"):
        with pytest.raises(ValueError):
            parse_offset(bad)


def test_local_offset_is_required_and_explained(data_dir):
    with pytest.raises(SocialMappingError, match='local_offset = "\\+01:00"'):
        local_offset_text()
    (data_dir / "settings.toml").write_text("other = 1\n")
    with pytest.raises(SocialMappingError, match="missing"):
        local_offset_text()
    (data_dir / "settings.toml").write_text('local_offset = "Tunis"\n')
    with pytest.raises(SocialMappingError, match="not valid"):
        local_offset_text()
    (data_dir / "settings.toml").write_text('local_offset = "+01:00"\n')
    assert local_offset_text() == "+01:00"
