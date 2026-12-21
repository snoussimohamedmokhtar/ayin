import pytest

from ayin.google import domains
from ayin.google.domains import ExcludeError, is_excluded, load_excluded, registrable_domain


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("www.example.com", "example.com"),
        ("example.com", "example.com"),
        ("a.b.c.example.co.uk", "example.co.uk"),
        ("MAIL.Example.COM.", "example.com"),
        ("blog.foo.blogspot.com", "blogspot.com"),  # the private section is not used
        ("city.kawasaki.jp", "city.kawasaki.jp"),  # an exception to a wildcard rule
        ("x.kobe.jp", None),  # matches the wildcard rule *.kobe.jp: it is a suffix
        ("www.ck", "www.ck"),
        ("a.unknowntld", "a.unknowntld"),
        ("bücher.de", "xn--bcher-kva.de"),
        ("com", None),
        ("co.uk", None),
        ("localhost", None),
        ("127.0.0.1", None),
        ("[::1]", None),
        ("", None),
        ("bad host.com", None),
        ("a" * 300 + ".com", None),
    ],
)
def test_registrable_domain(host, expected):
    assert registrable_domain(host) == expected


def test_the_list_is_pinned_and_licensed():
    text = (
        domains.resources.files("ayin.google")
        .joinpath("public_suffix_list.dat")
        .read_text(encoding="utf-8")
    )
    assert "Mozilla Public" in text and "mozilla.org/MPL/2.0" in text and "// VERSION:" in text
    plain, wild, exceptions = domains._rules()
    assert "co.uk" in plain and "kobe.jp" in wild and "city.kobe.jp" in exceptions
    assert "blogspot.com" not in plain


def write(tmp_path, text):
    path = tmp_path / "chrome_exclude.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_exclude_file_is_optional(tmp_path):
    assert load_excluded(tmp_path / "nothing.toml") == frozenset()


def test_exclusion_matches_the_registrable_domain(tmp_path):
    excluded = load_excluded(write(tmp_path, 'domains = ["Example.com", "*.bank.tn", "a.co.uk"]'))

    assert is_excluded("www.example.com", excluded)
    assert is_excluded("deep.sub.example.com", excluded)
    assert is_excluded("online.bank.tn", excluded)
    assert is_excluded("x.a.co.uk", excluded)
    assert not is_excluded("example.org", excluded)
    assert not is_excluded("notexample.com", excluded)
    assert not is_excluded("127.0.0.1", excluded)
    assert not is_excluded("www.example.com", frozenset())


@pytest.mark.parametrize(
    "text",
    ['domains = "example.com"', "domains = [1, 2]", 'domains = ["ZZsecret value"]', "domains = ["],
)
def test_bad_exclude_files_are_refused_without_quoting(tmp_path, text):
    with pytest.raises(ExcludeError) as caught:
        load_excluded(write(tmp_path, text))

    assert "ZZsecret" not in str(caught.value)
