import io

import pytest

from ayin.takeout.htmlstream import MAX_DEPTH, HtmlStreamError, iter_events

DOC = (
    b"<!DOCTYPE html><html><head><style>.a{color:red}</style>"
    b"<script>var x = '<p>ZZscript</p>';</script></head>"
    b"<body><div class='a b' data-x=1><p>one<br>two &amp; <b>three</p>stray</i></div>"
    b"<!-- ZZcomment --></body></html>"
)


def events(data: bytes, **kw) -> list:
    return list(iter_events(io.BytesIO(data), **kw))


def texts(evs) -> list[str]:
    return [e[1] for e in evs if e[0] == "text"]


def test_events_are_balanced_and_scripts_are_dropped():
    evs = events(DOC)

    starts = [e[1] for e in evs if e[0] == "start"]
    ends = [e[1] for e in evs if e[0] == "end"]
    assert sorted(starts) == sorted(ends)
    assert texts(evs) == ["one", "two & ", "three", "stray"]
    assert all("ZZ" not in t for t in texts(evs))


def test_attributes_are_kept_with_their_values():
    (div,) = [e for e in events(DOC) if e[0] == "start" and e[1] == "div"]

    assert div[2] == [("class", "a b"), ("data-x", "1")]


@pytest.mark.parametrize("chunk", [1, 2, 3, 7, 64, 1 << 16])
def test_chunk_size_never_changes_the_events(chunk):
    assert events(DOC, chunk=chunk) == events(DOC)


def test_text_split_by_a_chunk_boundary_is_joined():
    evs = events(b"<p>" + b"a" * 1000 + b"</p>", chunk=10)

    assert texts(evs) == ["a" * 1000]


def test_bom_utf16_and_entities():
    doc = "<p>caf\u00e9 &eacute; &#8364;</p>"
    assert texts(events(b"\xef\xbb\xbf" + doc.encode())) == ["caf\u00e9 \u00e9 \u20ac"]
    assert texts(events(doc.encode("utf-16"))) == ["caf\u00e9 \u00e9 \u20ac"]


def test_invalid_text_is_an_error_without_content():
    with pytest.raises(HtmlStreamError) as caught:
        events(b"<p>ZZ\xff\xfe\xfa</p>")

    assert "ZZ" not in str(caught.value)


def test_an_unterminated_tag_beyond_the_limit_is_an_error():
    with pytest.raises(HtmlStreamError):
        events(b"<div class='" + b"x" * 5000, chunk=100, max_buffer=1000)


def test_deep_nesting_is_an_error():
    with pytest.raises(HtmlStreamError):
        events(b"<div>" * (MAX_DEPTH + 5))


def test_upper_case_unclosed_and_odd_markup_is_repaired():
    evs = events(b"<DIV><P>a<P>b</DIV></SPAN><Br/>c")

    starts = [e[1] for e in evs if e[0] == "start"]
    assert starts == ["div", "p", "p", "br"]
    assert sum(e[0] == "end" for e in evs) == 4
    assert texts(evs) == ["a", "b", "c"]


def test_empty_input_has_no_events():
    assert events(b"") == []
    assert texts(events(b"   ")) in ([], ["   "])


def test_a_very_long_single_line_streams():
    body = "".join(f"<div><a href='x'>t{i}</a></div>" for i in range(20000))

    evs = events(body.encode(), chunk=4096)

    assert sum(e == ("start", "div", []) for e in evs) == 20000
