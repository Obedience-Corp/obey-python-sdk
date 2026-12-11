import json

from conformance_corpus import CORPUS, load, verify


def test_vendored_corpus_matches_manifest() -> None:
    manifest, fixtures = load(CORPUS)
    assert verify(manifest, fixtures) == []
    assert len(fixtures) == 68


def test_source_note_names_the_go_sdk_commit() -> None:
    source = json.loads((CORPUS.parent / "source.json").read_bytes())
    assert source["repository"] == "Obedience-Corp/obey-go-sdk"
    assert source["tag"] == "v0.3.1"
    assert source["commit"] == "89d8d2cad5ad3948767e1273bdebcc766e21ca12"
    assert source["path"] == "internal/protocol/testdata"
