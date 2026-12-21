from datetime import date

import pytest

from ayin.takeout.dateshape import ZONES, date_shape


def shape(text):
    found = date_shape(text)
    assert found is not None, text
    return found


@pytest.mark.parametrize(
    ("text", "pattern", "language", "zone", "clock"),
    [
        (
            "Jan 5, 2026, 10:15:03 PM CET",
            "MON D, YYYY, H:MM:SS AMPM ZONE",
            "English",
            "CET",
            "12-hour",
        ),
        ("January 5, 2026 at 10:15 AM", "MON D, YYYY H:MM AMPM", "English", "none", "12-hour"),
        ("5 janv. 2026, 22:15:03 CEST", "D MON YYYY, H:MM:SS ZONE", "French", "CEST", "24-hour"),
        (
            "5 févr. 2026 à 22:15:03 UTC+01:00",
            "D MON YYYY H:MM:SS ZONE",
            "French",
            "offset",
            "24-hour",
        ),
        ("5 août 2026, 08:00", "D MON YYYY, H:MM", "French", "none", "24-hour"),
        ("2026-01-05 10:00:00", "YYYY-N-N H:MM:SS", None, "none", "24-hour"),
        ("5 Jan 2026", "D MON YYYY", "English", "none", "none"),
        (
            "Mon, Jan 5, 2026, 10:15 AM GMT+1",
            "MON D, YYYY, H:MM AMPM ZONE",
            "English",
            "offset",
            "12-hour",
        ),
        ("5 Jan 2026, 10:15 AM XYZ", "D MON YYYY, H:MM AMPM ZONE", "English", "unknown", "12-hour"),
    ],
)
def test_shapes_of_common_forms(text, pattern, language, zone, clock):
    found = shape(text)

    assert (found.pattern, found.language, found.zone, found.clock) == (
        pattern,
        language,
        zone,
        clock,
    )


def test_narrow_no_break_spaces_before_am_pm_are_spaces():
    assert shape("Jan 5, 2026, 10:15:03\u202fPM CET") == shape("Jan 5, 2026, 10:15:03 PM CET")


@pytest.mark.parametrize(
    "text",
    [
        "٢٤ يناير ٢٠٢٦، ١٠:١٥:٠٣ م غرينتش+01:00",
        "24 كانون الثاني 2026, 10:15:03 ص",
        "24 جانفي 2026 22:15:03",
        "24 أوت 2026 22:15:03 GMT+1",
    ],
)
def test_arabic_months_digits_and_markers(text):
    assert shape(text).language == "Arabic"
    assert shape(text).day is not None


def test_the_day_is_exact_when_it_can_be_known():
    assert shape("Jan 5, 2026, 10:15 AM").day == date(2026, 1, 5).toordinal()
    assert shape("5 janv. 2026 22:15").day == date(2026, 1, 5).toordinal()
    assert shape("2026-01-05").day == date(2026, 1, 5).toordinal()
    assert shape("13/01/2026").day == date(2026, 1, 13).toordinal()
    assert shape("01/13/2026").day == date(2026, 1, 13).toordinal()


def test_numeric_dates_do_not_guess_their_order():
    found = shape("03/04/2026, 10:15")

    assert found.order == "unknown" and found.day is None
    assert shape("13/04/2026").order == "day first"
    assert shape("04/13/2026").order == "month first"


@pytest.mark.parametrize("zone", ["IST", "CST", "BST", "AST"])
def test_ambiguous_abbreviations_are_flagged(zone):
    assert shape(f"Jan 5, 2026, 10:15 AM {zone}").zone == zone
    assert ZONES[zone] == (None, True)


def test_unambiguous_zones_have_offsets():
    assert ZONES["CET"] == (60, False) and ZONES["CEST"] == (120, False)
    assert ZONES["PST"] == (-480, False)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Watched a video",
        "hello 2026",
        "Jan 5, 2026 and something else",
        "Feb 30, 2026",
        "32 Jan 2026",
        "Jan 5, 2026, 10:15 AM xyz",  # a lower-case unknown word is not a zone
        "Jan 5, 2026 10:15 10:20",
        "PM 5 Jan 2026",  # a marker needs a time
        "Jan 5 2026 2027",
        "x" * 500 + " Jan 5, 2026",
        "12345",
        "Products: YouTube",
    ],
)
def test_other_texts_are_not_dates(text):
    assert date_shape(text) is None


def test_text_with_a_date_inside_prose_is_not_a_date():
    assert date_shape("Searched for something on Jan 5, 2026, 10:15 AM") is None


def test_the_pattern_contains_only_the_modules_own_tokens():
    pattern = shape("Mon, Jan 5, 2026, 10:15:03 PM CET").pattern

    assert "Jan" not in pattern and "2026" not in pattern and "CET" not in pattern
