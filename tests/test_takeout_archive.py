import zipfile
from pathlib import Path

import pytest

from ayin.takeout.archive import (
    SLACK,
    TakeoutError,
    collect,
    extension_of,
    members,
    open_archive,
    open_member,
)


def make_zip(path: Path, files: dict[str, bytes] | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in (files or {"a.txt": b"x"}).items():
            z.writestr(name, data)
    return path


def test_parts_are_grouped_and_gaps_reported(tmp_path):
    for n in (1, 3):
        make_zip(tmp_path / f"takeout-2026-{n:03d}.zip")
    exports, unreadable = collect([tmp_path])

    assert unreadable == 0
    assert len(exports) == 1
    assert sorted(exports[0].parts) == [1, 3]
    assert exports[0].missing == [2]


def test_two_prefixes_make_two_exports_and_plain_zips_are_single(tmp_path):
    make_zip(tmp_path / "a-001.zip")
    make_zip(tmp_path / "b-001.zip")
    make_zip(tmp_path / "other.zip")
    exports, _ = collect([tmp_path])

    assert len(exports) == 3
    assert all(not e.missing for e in exports)


def test_folders_are_searched_recursively_and_files_taken_directly(tmp_path):
    (tmp_path / "deep" / "er").mkdir(parents=True)
    make_zip(tmp_path / "deep" / "er" / "x-001.zip")
    single = make_zip(tmp_path / "solo.zip")

    assert len(collect([tmp_path])[0]) == 2
    assert len(collect([single])[0]) == 1


def test_files_that_are_not_zips_are_counted_not_named(tmp_path):
    (tmp_path / "notes.zip").write_bytes(b"not an archive")
    make_zip(tmp_path / "good.zip")
    exports, unreadable = collect([tmp_path])

    assert len(exports) == 1
    assert unreadable == 1


def test_a_missing_path_is_an_error_that_does_not_echo_it(tmp_path):
    with pytest.raises(TakeoutError) as caught:
        collect([tmp_path / "ZZSECRET-folder"])

    assert "ZZSECRET" not in str(caught.value)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a/b/history.JSON", "json"),
        ("x.csv", "csv"),
        ("x.HTML", "html"),
        ("Mail/All.mbox", "mbox"),
        ("photo.jpg", "other"),
        ("noextension", "other"),
        ("dir.json/file", "other"),
    ],
)
def test_extension_of(name, expected):
    assert extension_of(name) == expected


def test_members_skip_folders_and_carry_sizes(tmp_path):
    z = make_zip(tmp_path / "t.zip", {"d/": b"", "d/a.json": b"[]", "b.bin": b"abc"})
    with open_archive(z) as archive:
        listed = {m.name: (m.size, m.extension) for m in members(archive)}

    assert listed == {"d/a.json": (2, "json"), "b.bin": (3, "other")}


def test_a_member_is_streamed(tmp_path):
    z = make_zip(tmp_path / "t.zip", {"a.json": b"[1, 2]"})
    with open_archive(z) as archive:
        (member,) = list(members(archive))
        assert open_member(archive, member).read() == b"[1, 2]"


def test_a_member_that_yields_more_than_declared_is_refused(tmp_path):
    z = make_zip(tmp_path / "t.zip", {"a.json": b"x" * (SLACK + 5000)})
    with open_archive(z) as archive:
        (member,) = list(members(archive))
        lying = type(member)(member.name, 10, member.extension, False, member.info)
        with pytest.raises(TakeoutError) as caught:
            open_member(archive, lying).read()

    assert "a.json" not in str(caught.value)


def test_a_broken_archive_raises_without_the_name(tmp_path):
    bad = tmp_path / "ZZbad.zip"
    bad.write_bytes(b"PK\x03\x04 broken")
    with pytest.raises(TakeoutError) as caught:
        open_archive(bad)

    assert "ZZbad" not in str(caught.value)
