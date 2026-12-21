import pytest

from ayin.google import apps, rules, urls
from ayin.google.apps import AppRules, AppsError, load_categories_text
from ayin.takeout import activity


@pytest.mark.parametrize(
    ("product", "verb", "ads", "event_type", "reason"),
    [
        ("Search", "Searched for", False, "search", None),
        ("Image Search", "Searched for", False, "search", None),
        ("Search", "Visited", False, "visit", None),
        ("YouTube", "Watched", False, "youtube_watch", None),
        ("YouTube", "Searched for", False, "youtube_search", None),
        ("Google Play Store", "Used", False, "app_use", None),
        ("Android", "Used", False, "app_use", None),
        ("Gemini Apps", "Prompted", False, "ai_prompt", None),
        ("Gemini Apps", "Used", False, "ai_prompt", None),
        ("Gemini Apps", "Visited", False, None, "other verb"),
        ("YouTube", "Watched", True, None, "ads"),
        ("Ads", "Used", False, None, "excluded product"),
        ("Maps", "Searched for", False, None, "excluded product"),
        ("Gmail", "Searched for", False, None, "excluded product"),
        ("Photos", "Viewed", False, None, "excluded product"),
        ("Drive", "Opened", False, None, "excluded product"),
        ("Google Assistant", "Said", False, None, "excluded product"),
        ("Discover", "Viewed", False, None, "product not used"),
        ("Google Play Store", "Installed", False, None, "other verb"),
        ("YouTube", "Liked", False, None, "other verb"),
        ("YouTube", None, False, None, "other verb"),
        (None, "Searched for", False, None, "unknown product"),
    ],
)
def test_classify(product, verb, ads, event_type, reason):
    decision = rules.classify(product, verb, ads)
    assert (decision.event_type, decision.reason) == (event_type, reason)


def test_every_rule_names_products_and_verbs_the_inspector_knows():
    for product, verb in rules.RULES:
        assert product in activity.PRODUCTS and verb in activity.LABELS
    assert rules.GEMINI in activity.PRODUCTS
    assert rules.GEMINI_VERBS <= set(activity.LABELS)
    assert rules.EXCLUDED_PRODUCTS <= set(activity.PRODUCTS)


# --- links ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.youtube.com/watch?v=abcDEF12345", "abcDEF12345"),
        ("https://music.youtube.com/watch?v=abcDEF12345&list=x", "abcDEF12345"),
        ("https://m.youtube.com/watch?v=abcDEF12345", "abcDEF12345"),
        ("https://youtu.be/abcDEF12345?t=3", "abcDEF12345"),
        ("https://www.youtube.com/shorts/abcDEF12345", "abcDEF12345"),
        ("https://www.youtube.com/embed/abcDEF12345", "abcDEF12345"),
        ("https://www.youtube.com/watch?v=", None),
        ("https://www.youtube.com/channel/UCxyz", None),
        ("https://example.com/watch?v=abcDEF12345", None),
        ("javascript:alert(1)", None),
        ("not a link", None),
    ],
)
def test_video_id(url, expected):
    assert urls.video_id(url) == expected


def test_one_video_gives_one_id_in_every_link_form():
    forms = [
        "https://www.youtube.com/watch?v=abcDEF12345",
        "http://youtube.com/watch?v=abcDEF12345&feature=x",
        "https://youtu.be/abcDEF12345",
    ]
    assert len({urls.video_id(u) for u in forms}) == 1


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://WWW.Example.COM:443/a/b?x=1#frag", "https://www.example.com/a/b?x=1"),
        ("http://example.com", "http://example.com/"),
        ("http://example.com:8080/p", "http://example.com:8080/p"),
        (
            "https://www.google.com/url?q=https://site.example/page?a=1&sa=U&usg=zz",
            "https://site.example/page?a=1",
        ),
        ("ftp://example.com/x", None),
        ("https:///nohost", None),
        ("", None),
    ],
)
def test_normalise_url(url, expected):
    assert urls.normalise_url(url) == expected


def test_search_term_from_the_link_or_the_text():
    assert urls.search_term("https://www.google.com/search?q=Hello+World", "x") == "hello world"
    assert urls.search_term("https://www.youtube.com/results?search_query=Cats", "x") == "cats"
    assert urls.search_term(None, "  Hello   WORLD ") == "hello world"
    assert urls.search_term("https://example.com/", "Fallback  Text") == "fallback text"


# --- apps -------------------------------------------------------------------------------


def test_app_categories_from_the_repo_file():
    rules_ = AppRules.from_config()
    assert rules_.category("WhatsApp") == "messaging"
    assert rules_.category("whatsapp messenger") == "messaging"
    assert rules_.category("Instagram Lite") == "social"
    assert rules_.category("YouTube Music") == "music"  # the longer keyword wins
    assert rules_.category("Totally Unknown App") == "other"
    assert rules_.category("") == "other"


def test_user_categories_beat_the_repo_and_clear_names_are_exact():
    repo = load_categories_text('[[category]]\nname = "social"\nkeywords = ["Facebook"]', "repo")
    user = load_categories_text('[[category]]\nname = "work"\nkeywords = ["Facebook"]', "user")
    combined = AppRules(repo, user, frozenset({"CALM"}))

    assert combined.category("Facebook") == "work"
    assert combined.is_clear("Calm") and combined.is_clear("  CALM ")
    assert not combined.is_clear("Calm Radio")


@pytest.mark.parametrize(
    "text",
    [
        "[[category]]\nname = 'a'",
        "[[category]]\nkeywords = ['a']",
        "[[category]]\nname = 'a'\nkeywords = []",
        "[[category]]\nname = 'a'\nkeywords = [1]",
        "[[category]]\nname = 'a'\nkeywords = ['123']",
        "[[category]]\nname = 'a'\nkeywords = ['a']\nextra = 1",
        "other = 1",
        "[[category]",
    ],
)
def test_bad_category_files_are_refused(text):
    with pytest.raises(AppsError):
        load_categories_text(text, "x")


def test_clear_file(tmp_path):
    good = tmp_path / "google_apps_clear.toml"
    good.write_text('apps = ["Calm", "Some App"]', encoding="utf-8")
    assert apps.load_clear(good) == frozenset({"CALM", "SOME APP"})
    assert apps.load_clear(tmp_path / "missing.toml") == frozenset()
    good.write_text("apps = 3", encoding="utf-8")
    with pytest.raises(AppsError):
        apps.load_clear(good)


def test_user_files_in_the_data_dir_are_used(data_dir):
    (data_dir / apps.USER_CATEGORIES_FILE).write_text(
        '[[category]]\nname = "mine"\nkeywords = ["ZZ Special"]', encoding="utf-8"
    )
    (data_dir / apps.USER_CLEAR_FILE).write_text('apps = ["ZZ Special"]', encoding="utf-8")
    loaded = AppRules.from_config()

    assert loaded.category("ZZ Special 2") == "mine"
    assert loaded.is_clear("ZZ Special")
    assert loaded.category("WhatsApp") == "messaging"
