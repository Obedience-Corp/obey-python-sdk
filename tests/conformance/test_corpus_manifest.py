import json

from conformance_corpus import CORPUS, load, verify


def test_vendored_corpus_matches_manifest() -> None:
    manifest, fixtures = load(CORPUS)
    assert verify(manifest, fixtures) == []
    assert len(fixtures) == 68


def test_source_note_names_the_go_sdk_commit() -> None:
    source = json.loads((CORPUS.parent / "source.json").read_bytes())
    assert source["repository"] == "Obedience-Corp/obey-go-sdk"
    assert source["commit"] == "4277561a9d25c01b0be8760964e6f082ec0b3a62"
    assert source["path"] == "internal/protocol/testdata"
