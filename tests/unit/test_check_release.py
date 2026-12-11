"""The release metadata check, on in-memory metadata."""

from __future__ import annotations

from email.message import Message

from check_release import problems, relative_targets

DESCRIPTION = "# Title\n\n[guide](https://example.invalid/guide.md)\n"


def metadata(*, description: str | None = DESCRIPTION, **overrides: str | None) -> Message:
    fields: dict[str, str | None] = {
        "Name": "obey-sdk",
        "Version": "0.3.0",
        "Summary": "Python client",
        "Requires-Python": ">=3.11",
        "License-Expression": "Apache-2.0",
        "Description-Content-Type": "text/markdown",
        "Project-URL": "Source, https://example.invalid",
        "Classifier": "Development Status :: 4 - Beta",
    }
    fields.update(overrides)
    meta = Message()
    for key, value in fields.items():
        if value is not None:
            meta[key] = str(value)
    meta.set_payload(description or "")
    return meta


def test_complete_metadata_passes() -> None:
    assert problems(metadata(), "0.3.0", "wheel") == []


def test_private_classifier_version_and_urls_are_reported() -> None:
    found = problems(
        metadata(Classifier="Private :: Do Not Upload", Version="0.0.0", **{"Project-URL": None}),
        "0.3.0",
        "wheel",
    )
    assert found == [
        "wheel Version is '0.0.0', not '0.3.0'",
        "wheel has a Private classifier, which PyPI refuses",
        "wheel has no Project-URL",
    ]


def test_missing_fields_and_plain_readme_are_reported() -> None:
    found = problems(
        metadata(**{"Requires-Python": None, "Description-Content-Type": "text/plain"}),
        "0.3.0",
        "sdist",
    )
    assert found == ["sdist lacks Requires-Python", "sdist README is not declared as Markdown"]


def test_relative_targets_are_found_in_markdown_and_html() -> None:
    text = (
        '<img src="docs/images/banner.jpg"> <a href="#installation">x</a> '
        '<a href="LICENSE">l</a> [guide](docs/guide.md) [site](https://example.invalid) '
        "[anchor](#errors)"
    )
    assert relative_targets(text) == ["docs/images/banner.jpg", "LICENSE", "docs/guide.md"]


def test_relative_and_missing_descriptions_are_reported() -> None:
    found = problems(metadata(description='<img src="docs/images/banner.jpg">'), "0.3.0", "wheel")
    assert found == ["wheel description has relative target docs/images/banner.jpg"]
    assert problems(metadata(description=""), "0.3.0", "sdist") == ["sdist has no description"]
