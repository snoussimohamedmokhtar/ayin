import pytest

from ayin.social.select import Selector, SelectorError, select

DOC = {
    "Activity": {
        "Video Browsing History": {"VideoList": [{"Date": "a"}, {"Date": "b"}]},
        "Posts": {"VideoList": [{"Date": "own"}]},
        "Off TikTok Activity": {"OffTikTokActivityDataList": [{"Event": "x"}]},
        "Other": {"OffTikTokActivityDataList": [{"Event": "x"}]},
    },
    "Following": {"Following": [{"Date": "f"}]},
    "Direct Messages": {"ChatHistory": {"chat A": [{"Date": "1"}], "chat B": [{"Date": "2"}]}},
    "Profile Info": {"VideoList": [{"secret": 1}]},
}


def test_terminal_key_with_not_under_picks_the_right_list():
    got = select(
        DOC, Selector("VideoList", not_under=("Posts",)), "views", frozenset({"Profile Info"})
    )
    assert got.node == [{"Date": "a"}, {"Date": "b"}]


def test_under_picks_the_own_posts():
    got = select(DOC, Selector("VideoList", under=("Posts",)), "posts")
    assert got.node == [{"Date": "own"}]


def test_ambiguous_selector_is_an_error_naming_the_stream():
    with pytest.raises(SelectorError, match="stream 'views'.*2 different lists"):
        select(DOC, Selector("VideoList"), "views", frozenset({"Profile Info"}))


def test_no_match_is_an_error_naming_the_stream():
    with pytest.raises(SelectorError, match="stream 'logins'.*no list"):
        select(DOC, Selector("LoginHistoryList"), "logins")


def test_identical_copies_are_accepted_once_and_counted():
    got = select(DOC, Selector("OffTikTokActivityDataList"), "off_tiktok")
    assert got.copies == 2 and got.node == [{"Event": "x"}]
    only = select(
        DOC, Selector("OffTikTokActivityDataList", under=("Off TikTok Activity",)), "off_tiktok"
    )
    assert only.copies == 1


def test_a_dict_with_the_same_key_is_not_a_list():
    # the outer "Following" is an object; only the inner list matches
    got = select(DOC, Selector("Following", under=("Following",)), "following")
    assert got.node == [{"Date": "f"}]


def test_map_of_lists_shape():
    got = select(
        DOC, Selector("ChatHistory", under=("Direct Messages",), shape="map_of_lists"), "dm"
    )
    assert set(got.node) == {"chat A", "chat B"}


def test_excluded_sections_are_never_searched():
    with pytest.raises(SelectorError):
        select(
            {"Settings": {"LoginHistoryList": [1]}},
            Selector("LoginHistoryList"),
            "logins",
            frozenset({"Settings"}),
        )


def test_record_lists_are_not_entered():
    doc = {"A": [{"Inner": [1, 2]}]}
    with pytest.raises(SelectorError):
        select(doc, Selector("Inner"), "x")


def test_load_single_json_reads_a_zip_in_memory(tmp_path):
    import json
    import zipfile

    from ayin.jsonfile import JsonFileError, load_single_json

    path = tmp_path / "e.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("x.json", json.dumps({"a": 1}))
    root, data = load_single_json(path)
    assert root == {"a": 1} and data.startswith(b"{")

    two = tmp_path / "two.zip"
    with zipfile.ZipFile(two, "w") as zf:
        zf.writestr("x.json", "{}")
        zf.writestr("y.json", "{}")
    with pytest.raises(JsonFileError, match="exactly 1"):
        load_single_json(two)
