import pytest

from ayin import config
from ayin.connectors.csv_bank import import_csv
from ayin.connectors.profiles.fake_bank_tn import PROFILE
from ayin.generators.fake_bank import generate
from ayin.merchants.linker import link_entities, list_unmatched
from ayin.merchants.normalize import normalize_text
from ayin.merchants.rules import RuleMatcher, RulesError, load_rules_text


@pytest.fixture
def imported_db(db_conn, tmp_path):
    path1, path2 = generate(tmp_path / "samples")
    import_csv(db_conn, path1, PROFILE)
    import_csv(db_conn, path2, PROFILE)
    return db_conn


def _matcher(toml_text: str) -> RuleMatcher:
    return RuleMatcher(user_rules=[], repo_rules=load_rules_text(toml_text, origin="test"))


def _links_by_text(conn, role: str = "merchant") -> list[tuple[str, str]]:
    rows = conn.execute(
        """
        SELECT e.text, en.canonical_name FROM events e
        JOIN event_entities l ON l.event_id = e.id AND l.role = ?
        JOIN entities en ON en.id = l.entity_id
        """,
        (role,),
    ).fetchall()
    return [(row["text"], row["canonical_name"]) for row in rows]


def _event_ids_where_normalized_starts(conn, prefix: str) -> set[int]:
    rows = conn.execute("SELECT id, text FROM events").fetchall()
    return {row["id"] for row in rows if normalize_text(row["text"]).startswith(prefix)}


def _snapshot(conn):
    entities = conn.execute(
        "SELECT id, kind, canonical_name, category FROM entities ORDER BY id"
    ).fetchall()
    links = conn.execute(
        "SELECT event_id, entity_id, role, method, detail FROM event_entities "
        "ORDER BY event_id, role"
    ).fetchall()
    return [tuple(r) for r in entities], [tuple(r) for r in links]


# --- normalization -------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Café de la Place", "CAFE DE LA PLACE"),
        ("Épicerie El-Fjer #03", "EPICERIE EL FJER"),
        ("STATION AGIL 0042", "STATION AGIL"),
        ("  carrefour   market\t#12 ", "CARREFOUR MARKET"),
        ("Salaire Société", "SALAIRE SOCIETE"),
        ("1234 / 56", ""),
        ("مقهى 12", "مقهى"),  # non-Latin letters are kept
    ],
)
def test_normalize_text(raw, expected):
    assert normalize_text(raw) == expected


# --- rule matching -------------------------------------------------------


def test_keywords_match_whole_words_only():
    matcher = _matcher('[[rule]]\nname = "Agil"\ncategory = "fuel"\nkeywords = ["AGIL"]\n')

    assert matcher.candidates("FRAGILE") == []
    assert [m.name for m in matcher.candidates("STATION AGIL")] == ["Agil"]


def test_specific_rule_beats_general_rule():
    matcher = RuleMatcher.from_config()

    assert [m.name for m in matcher.candidates("CARREFOUR EXPRESS")] == ["Carrefour Express"]
    assert [m.name for m in matcher.candidates("CARREFOUR MARKET")] == ["Carrefour Market"]


@pytest.mark.parametrize(
    ("toml_text", "message"),
    [
        ('[[rule]]\nname = "X"\ncategory = "c"\nregex = ["("]\n', "invalid regex"),
        ('[[rule]]\nname = "X"\ncategory = "c"\nkind = "shop"\nkeywords = ["X"]\n', "kind"),
        ('[[rule]]\nname = "X"\ncategory = "c"\nkeyword = ["X"]\n', "unknown key"),
        ('[[rule]]\nname = "X"\nkeywords = ["X"]\n', "category"),
        ('[[rule]]\nname = "X"\ncategory = "c"\n', "at least one keyword or regex"),
        ('[[rule]]\nname = "X"\ncategory = "c"\nkeywords = ["#12"]\n', "empty after normal"),
        (
            '[[rule]]\nname = "X"\ncategory = "a"\nkeywords = ["X"]\n'
            '[[rule]]\nname = "X"\ncategory = "b"\nkeywords = ["Y"]\n',
            "disagree",
        ),
    ],
)
def test_invalid_rules_raise_clear_errors(toml_text, message):
    with pytest.raises(RulesError, match=message):
        load_rules_text(toml_text, origin="test")


def test_invalid_rule_error_names_the_rule():
    with pytest.raises(RulesError, match="'Broken'"):
        load_rules_text('[[rule]]\nname = "Broken"\ncategory = "c"\nregex = ["("]\n', "test")


# --- linking -------------------------------------------------------------


def test_variants_link_to_one_merchant(imported_db):
    link_entities(imported_db)
    links = _links_by_text(imported_db)

    for prefix, merchant in [
        ("CARREFOUR MARKET", "Carrefour Market"),
        ("CARREFOUR EXPRESS", "Carrefour Express"),
        ("CAFE DE LA PLACE", "Café de la Place"),
        ("EPICERIE EL FJER", "Épicerie El Fjer"),
    ]:
        matching = [(t, n) for t, n in links if normalize_text(t).startswith(prefix)]
        assert {name for _, name in matching} == {merchant}
        assert len({text for text, _ in matching}) >= 2  # really several spellings

    count = imported_db.execute(
        "SELECT COUNT(*) AS n FROM entities WHERE canonical_name = 'Carrefour Market'"
    ).fetchone()["n"]
    assert count == 1


def test_category_kind_and_role_follow_the_rule(imported_db):
    link_entities(imported_db)

    express = imported_db.execute(
        "SELECT kind, category FROM entities WHERE canonical_name = 'Carrefour Express'"
    ).fetchone()
    assert tuple(express) == ("merchant", "convenience")

    employer = imported_db.execute(
        "SELECT kind, category FROM entities WHERE canonical_name = 'Employer'"
    ).fetchone()
    assert tuple(employer) == ("counterparty", "income")
    assert ("Salaire Société", "Employer") in _links_by_text(imported_db, role="counterparty")


def test_linking_is_idempotent(imported_db):
    first = link_entities(imported_db)
    before = _snapshot(imported_db)

    second = link_entities(imported_db)

    assert _snapshot(imported_db) == before
    assert (first.linked, first.unmatched) == (second.linked, second.unmatched)


def test_rule_change_removes_stale_links(imported_db):
    link_entities(imported_db)
    agil_events = _event_ids_where_normalized_starts(imported_db, "STATION")
    assert agil_events

    only_cafe = _matcher(
        '[[rule]]\nname = "Café de la Place"\ncategory = "cafe"\n'
        'keywords = ["Cafe de la Place"]\n'
    )
    link_entities(imported_db, matchers=[only_cafe])

    linked_names = {name for _, name in _links_by_text(imported_db)}
    assert linked_names == {"Café de la Place"}
    assert _links_by_text(imported_db, role="counterparty") == []


def test_manual_links_are_never_touched(imported_db):
    salary_id = imported_db.execute(
        "SELECT id FROM events WHERE text = 'Salaire Société'"
    ).fetchone()["id"]
    imported_db.execute(
        "INSERT INTO entities (kind, canonical_name) VALUES ('counterparty', 'My Real Boss')"
    )
    imported_db.execute(
        """
        INSERT INTO event_entities (event_id, entity_id, role, method)
        SELECT ?, id, 'counterparty', 'manual' FROM entities WHERE canonical_name = 'My Real Boss'
        """,
        (salary_id,),
    )

    result = link_entities(imported_db)

    assert result.skipped == 1
    rows = imported_db.execute(
        "SELECT role, method FROM event_entities WHERE event_id = ?", (salary_id,)
    ).fetchall()
    assert [tuple(r) for r in rows] == [("counterparty", "manual")]


def test_conflict_is_reported_not_guessed(imported_db):
    link_entities(imported_db)  # first link them normally...
    bakery_events = _event_ids_where_normalized_starts(imported_db, "BOULANGERIE")
    assert bakery_events

    conflicting = _matcher(
        '[[rule]]\nname = "Bakery A"\ncategory = "groceries"\nkeywords = ["Dar Ejja"]\n'
        '[[rule]]\nname = "Bakery B"\ncategory = "groceries"\nkeywords = ["Dar Ejja"]\n'
    )
    result = link_entities(imported_db, matchers=[conflicting])  # ...then relink ambiguously

    assert {c.event_id for c in result.conflicts} == bakery_events
    assert {m.name for m in result.conflicts[0].candidates} == {"Bakery A", "Bakery B"}
    assert _links_by_text(imported_db) == []  # old links removed, nothing chosen
    assert "BOULANGERIE DAR EJJA" in {g.normalized_text for g in list_unmatched(imported_db)}


def test_same_merchant_tie_is_not_a_conflict(imported_db):
    duplicate_entries = _matcher(
        '[[rule]]\nname = "Bakery"\ncategory = "groceries"\nkeywords = ["Dar Ejja"]\n'
        '[[rule]]\nname = "Bakery"\ncategory = "groceries"\nkeywords = ["Dar Ejja"]\n'
    )
    result = link_entities(imported_db, matchers=[duplicate_entries])

    assert result.conflicts == []
    assert {name for _, name in _links_by_text(imported_db)} == {"Bakery"}


# --- unmatched listing ---------------------------------------------------


def test_list_unmatched_groups_variants_by_frequency(imported_db):
    link_entities(imported_db)

    groups = list_unmatched(imported_db)

    assert [(g.normalized_text, g.count) for g in groups] == [
        ("KIOSQUE LAC", 3),
        ("LIBRAIRIE AL KITAB", 2),
    ]
    assert set(groups[0].examples) == {"Kiosque Lac 2", "KIOSQUE LAC 2"}
    assert list_unmatched(imported_db, limit=1) == groups[:1]


# --- user rules ------------------------------------------------------------


def test_user_rules_override_repo_rules(imported_db, tmp_path, monkeypatch):
    data_dir = tmp_path / "user_data"
    data_dir.mkdir()
    (data_dir / config.USER_MERCHANT_RULES_FILE).write_text(
        # same name as a repo rule -> replaces it (new category)
        '[[rule]]\nname = "Carrefour Market"\ncategory = "supermarket"\n'
        'keywords = ["Carrefour Market"]\n'
        # captures something the repo rules leave unmatched
        '[[rule]]\nname = "Librairie Al Kitab"\ncategory = "books"\nkeywords = ["Kitab"]\n'
        # shorter than the repo keyword, but user rules win outright
        '[[rule]]\nname = "Cafe Chain"\ncategory = "cafe"\nkeywords = ["Cafe"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(config.DATA_DIR_ENV, str(data_dir))

    link_entities(imported_db)

    category = imported_db.execute(
        "SELECT category FROM entities WHERE canonical_name = 'Carrefour Market'"
    ).fetchone()["category"]
    assert category == "supermarket"

    links = dict(_links_by_text(imported_db))
    assert links["Librairie Al Kitab"] == "Librairie Al Kitab"
    assert links["Café de la Place"] == "Cafe Chain"
    assert links["Carrefour Express Lac"] == "Carrefour Express"  # repo rule still applies
    assert [g.normalized_text for g in list_unmatched(imported_db)] == ["KIOSQUE LAC"]


def test_missing_user_rules_file_falls_back_to_repo_rules(imported_db, tmp_path, monkeypatch):
    monkeypatch.setenv(config.DATA_DIR_ENV, str(tmp_path / "empty_data_dir"))

    assert config.user_merchant_rules_path() is None
    result = link_entities(imported_db)
    assert result.linked > 0
    assert result.conflicts == []
