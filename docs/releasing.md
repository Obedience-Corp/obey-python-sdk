# Releasing

Releases are published by hand. There is no CI workflow.

1. Set the version in `pyproject.toml`, run `uv lock` so `uv.lock` records it,
   and add an entry at the top of [release notes](release-notes.md).
2. Run the gates: `just lint`, `just test unit`, `just test conformance`,
   `just conformance check`, `just test process`, `just test consumer` and,
   when the Obey release matters, `just test installed`.
3. Commit, then run `just release check` on the clean tree. It:
   - refuses to run with uncommitted or untracked files
   - rebuilds `dist/` with `uv build`
   - checks that the wheel and sdist carry `LICENSE`, `py.typed` and the
     Apache-2.0 expression, and that no tests or scripts are packaged
     (`scripts/check_wheel.py`)
   - checks that there is exactly one wheel and one sdist of the
     `pyproject.toml` version, with name, summary, `Requires-Python`, project
     URLs, a Markdown README with no relative link or image targets, and no
     `Private` classifier (`scripts/check_release.py`)
   - runs `twine check --strict`, which also renders the README as PyPI will
   - prints the revision, the SHA-256 of each artifact and the upload command.
     It does not upload.
4. Upload those exact files with the printed command, using a PyPI API token
   scoped to `obey-sdk`:

   ```sh
   UV_PUBLISH_TOKEN=<pypi-token> uv publish dist/obey_sdk-<version>.tar.gz dist/obey_sdk-<version>-py3-none-any.whl
   ```

   To rehearse, upload to TestPyPI first with
   `--publish-url https://test.pypi.org/legacy/` and a TestPyPI token.
5. Tag the released revision `v<version>` and push the tag.

The README is also the PyPI project description. GitHub resolves its relative
links and the relative banner path, including while the repository is private,
but PyPI does not. At build time `hatch-fancy-pypi-readme`, a build
requirement only, rewrites every relative link to `github.com/.../blob/main/`
and the banner to its `raw.githubusercontent.com` URL on `main`. The
substitutions are in `pyproject.toml`, and `scripts/check_release.py` fails if
the built description still has a relative target. On PyPI the banner and the
links resolve only once the repository is public, and the PyPI version badge
shows a version only after the first upload.

PyPI trusted publishing can replace the token later: register this repository
as a trusted publisher for `obey-sdk` on PyPI, and run `uv publish` from a
GitHub Actions job with `id-token: write`. That needs a workflow, which this
repository does not have while CI is paused.
