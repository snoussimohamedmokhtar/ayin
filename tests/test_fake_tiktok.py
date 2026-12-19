import json
import zipfile
from pathlib import Path

from ayin.generators import fake_tiktok as fake
from ayin.jsonfile import load_single_json
from ayin.social.mapping import load_mapping
from ayin.social.select import select

COMMITTED = Path(__file__).resolve().parents[1] / "samples" / "social"


def test_committed_samples_match_the_generator(tmp_path):
    json_path, zip_path = fake.generate(tmp_path)

    stale = "is stale: run python -m ayin.generators.fake_tiktok"
    committed_json = (COMMITTED / json_path.name).read_text(encoding="utf-8")
    assert committed_json.splitlines() == json_path.read_text(encoding="utf-8").splitlines(), stale
    with zipfile.ZipFile(COMMITTED / zip_path.name) as old, zipfile.ZipFile(zip_path) as new:
        assert old.read(fake.ENTRY_NAME) == new.read(fake.ENTRY_NAME), stale


def test_zip_holds_the_same_json(tmp_path):
    json_path, zip_path = fake.generate(tmp_path)
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.namelist() == [fake.ENTRY_NAME]
        assert archive.read(fake.ENTRY_NAME) == json_path.read_bytes()


def test_every_mapped_stream_is_found_with_the_planted_count():
    doc, truth = fake.build_export()
    mapping = load_mapping("tiktok")

    for stream in mapping.streams:
        found = select(doc, stream.select, stream.name, mapping.exclude).node
        if stream.select.shape == "list":
            assert len(found) == truth.counts[stream.name], stream.name
    assert truth.counts["dm"] == truth.dm_sent + truth.dm_received + truth.dm_unknown
    assert truth.dm_sent > 0 and truth.dm_received > 0


def test_markers_are_planted_everywhere_a_leak_could_come_from():
    text = json.dumps(fake.build_export()[0])

    for prefix in fake.MARKER_PREFIXES:
        assert prefix in text, prefix


def test_late_night_viewing_rises_in_the_last_three_weeks():
    _, truth = fake.build_export()

    assert truth.late_views_after > 5 * truth.late_views_before > 0 or (
        truth.late_views_after > 100 and truth.late_views_before < 100
    )


def test_off_tiktok_list_appears_twice_with_identical_content():
    doc, _ = fake.build_export()

    assert fake.sections(doc)["Activity"]["Mirror"] == fake.sections(doc)["Off TikTok Activity"]


def test_loadable_by_the_shared_reader():
    root, _ = load_single_json(COMMITTED / "fake_tiktok.zip")
    assert "Activity" in fake.sections(root)
