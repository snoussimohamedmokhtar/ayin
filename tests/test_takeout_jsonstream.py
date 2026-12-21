import io
import json

import pytest

from ayin.takeout.jsonstream import JsonStreamError, iter_records


def stream(text, *, encoding="utf-8", **kw):
    return list(iter_records(io.BytesIO(text.encode(encoding)), **kw))


def test_a_top_level_array_gives_its_elements():
    assert stream('[{"a": 1}, {"a": 2}, 3, "x", null]') == [
        (None, {"a": 1}),
        (None, {"a": 2}),
        (None, 3),
        (None, "x"),
        (None, None),
    ]


def test_a_top_level_object_gives_array_members_by_key_and_other_members_whole():
    doc = '{"Browser History": [{"t": 1}, {"t": 2}], "version": 3, "meta": {"k": [1, 2]}}'

    assert stream(doc) == [
        ("Browser History", {"t": 1}),
        ("Browser History", {"t": 2}),
        ("version", 3),
        ("meta", {"k": [1, 2]}),
    ]


@pytest.mark.parametrize("doc", ["[]", "{}", " [ ] ", '{"a": []}'])
def test_empty_containers_give_nothing(doc):
    assert stream(doc) == []


@pytest.mark.parametrize("chunk", [1, 2, 3, 7, 64, 1 << 20])
def test_chunk_boundaries_never_change_the_result(chunk):
    records = [
        {
            "n": 12345678901234,
            "f": 0.125,
            "s": 'caf\u00e9 \u4e2d\u6587 \\ " \n',
            "e": [],
            "z": None,
        },
        *[{"i": i, "t": True} for i in range(30)],
        1234567,
        89,
    ]
    text = json.dumps(records, indent=1)
    assert [v for _, v in stream(text, chunk=chunk)] == records
    wrapped = json.dumps({"k": records, "after": 5})
    assert stream(wrapped, chunk=chunk)[-1] == ("after", 5)


def test_numbers_at_the_end_of_a_chunk_are_not_cut():
    text = "[" + ", ".join(str(10**k + 7) for k in range(1, 18)) + "]"

    assert [v for _, v in stream(text, chunk=3)] == [10**k + 7 for k in range(1, 18)]


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_bom_and_utf16_are_read(encoding):
    assert stream('[{"a": "\u00e9"}]', encoding=encoding) == [(None, {"a": "\u00e9"})]


@pytest.mark.parametrize(
    "doc",
    [
        '[{"a": 1}, {"a"',
        "[1, 2",
        '{"k": [1,',
        "[1 2]",
        '{"k" 1}',
        "hello",
        "42",
        '"text"',
        "",
        "[}",
    ],
)
def test_broken_documents_raise_without_quoting_them(doc):
    with pytest.raises(JsonStreamError) as caught:
        stream(doc, chunk=4)

    assert "hello" not in str(caught.value) and "text" not in str(caught.value)


def test_a_record_larger_than_the_limit_raises():
    big = json.dumps([{"s": "x" * 300_000}])

    with pytest.raises(JsonStreamError, match="larger than the allowed size"):
        stream(big, chunk=4096, max_record_bytes=100_000)
    assert len(stream(big, chunk=4096, max_record_bytes=1_000_000)) == 1


def test_invalid_utf8_raises():
    with pytest.raises(JsonStreamError, match="UTF"):
        list(iter_records(io.BytesIO(b'[{"a": "\xff\xfe\xfa"}]')))


def test_records_are_produced_before_the_whole_input_is_read():
    class Spy(io.BytesIO):
        reads = 0

        def read(self, size=-1):
            Spy.reads += 1
            return super().read(size)

    data = json.dumps([{"i": i} for i in range(100_000)]).encode()  # about 1.2 MB
    iterator = iter_records(Spy(data), chunk=1 << 16)
    next(iterator)

    assert Spy.reads < 6  # the first chunks only, not the 19 that make up the file
