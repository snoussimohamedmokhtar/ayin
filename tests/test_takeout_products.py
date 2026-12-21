import pytest

from ayin.takeout import products
from ayin.takeout.products import (
    classify_folder,
    classify_sub_product,
    is_history_folder,
    item_of,
    normalise,
    top_level_parts,
)


@pytest.mark.parametrize(
    ("folder", "product"),
    [
        ("YouTube and YouTube Music", "YouTube"),
        ("YouTube et YouTube Music", "YouTube"),
        ("YOUTUBE", "YouTube"),
        ("Mon activité", "My Activity"),
        ("MON ACTIVITE", "My Activity"),
        ("my activity", "My Activity"),
        ("Fit", "Fit"),
        ("Google Photos", "Photos"),
        ("Mail", "Gmail"),
        ("Messagerie", "Gmail"),
        ("Location History (Timeline)", "Location"),
        ("Historique des positions", "Location"),
        ("Chrome", "Chrome"),
        ("نشاطي", "My Activity"),
    ],
)
def test_known_folders_in_several_languages_and_casings(folder, product):
    assert classify_folder(folder) == product


@pytest.mark.parametrize(
    "folder", ["ZZSECRET", "Fitbit", "Fit Notes", "Alice's Album", "", "Takeout", "yt"]
)
def test_unknown_folders_are_other_never_a_guess(folder):
    assert classify_folder(folder) == "other"


def test_only_a_few_products_are_below_my_activity():
    assert classify_sub_product("Recherche") == "Search"
    assert classify_sub_product("YouTube") == "YouTube"
    assert classify_sub_product("Fit") == "other"
    assert classify_sub_product("ZZ") == "other"


def test_normalise_drops_accents_case_and_punctuation():
    assert normalise("Mon Activité (2)!") == "mon activite 2"


def test_member_paths_lose_the_file_name_and_the_takeout_folder():
    assert top_level_parts("Takeout/YouTube/history/watch-history.json") == ["YouTube", "history"]
    assert top_level_parts("takeout\\Chrome\\History.json") == ["Chrome"]
    assert top_level_parts("YouTube/history/x.json") == ["YouTube", "history"]
    assert top_level_parts("archive_browser.html") == []
    assert top_level_parts("") == []


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (["YouTube", "history"], ("YouTube", "history")),
        (["YouTube et YouTube Music", "historique"], ("YouTube", "history")),
        (["YouTube", "playlists"], ("YouTube", "other files")),
        (["YouTube"], ("YouTube", "other files")),
        (["My Activity", "Search"], ("My Activity", "Search")),
        (["Mon activité", "Recherche"], ("My Activity", "Search")),
        (["My Activity", "ZZ"], ("My Activity", "other")),
        (["My Activity"], ("My Activity", "other")),
        (["Chrome"], ("Chrome", "other files")),
        (["Fit", "Daily activity metrics"], ("Fit", "")),
        (["Drive"], ("Drive", "")),
        (["ZZSECRET", "x"], ("other", "")),
        ([], ("other", "")),
    ],
)
def test_items_separate_history_from_the_rest_of_a_product(parts, expected):
    assert item_of(parts) == expected


def test_history_folder_names():
    assert is_history_folder("History") and is_history_folder("historique")
    assert not is_history_folder("Playlists")


def test_the_vocabulary_holds_every_product_and_nothing_else():
    words = set(products.vocabulary_words().split())
    assert {"YouTube", "Chrome", "Fit", "Photos", "other"} <= words
    assert "ZZ" not in words
