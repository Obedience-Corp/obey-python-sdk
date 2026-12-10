import hashlib

from conformance_corpus import verify


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_matching_corpus_has_no_problems() -> None:
    fixtures = {"a.json": b"{}", "b.json": b"[]"}
    manifest = {"sha256": {name: digest(data) for name, data in fixtures.items()}}
    assert verify(manifest, fixtures) == []


def test_changed_fixture_is_reported() -> None:
    manifest = {"sha256": {"a.json": digest(b"{}")}}
    problems = verify(manifest, {"a.json": b"{} "})
    assert len(problems) == 1
    assert problems[0].startswith("a.json: sha256")


def test_unlisted_fixture_is_reported() -> None:
    manifest = {"sha256": {"a.json": digest(b"{}")}}
    problems = verify(manifest, {"a.json": b"{}", "extra.json": b"{}"})
    assert problems == ["extra.json: fixture is not listed in manifest"]


def test_listed_fixture_missing_on_disk_is_reported() -> None:
    manifest = {"sha256": {"a.json": digest(b"{}"), "gone.json": digest(b"{}")}}
    problems = verify(manifest, {"a.json": b"{}"})
    assert problems == ["gone.json: listed in manifest but missing from fixtures"]


def test_manifest_without_hashes_is_rejected() -> None:
    assert verify({}, {"a.json": b"{}"}) == ["manifest has no sha256 table"]
