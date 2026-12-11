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
4. Tag the checked revision with an annotated tag `v<version>` and push the
   tag. Leave `dist/` as it is: those exact files are the upload.
5. From the same worktree, compare the printed SHA-256 values, then upload the
   files. Read the token without echoing it, and do not write it to disk:

   ```sh
   read -rs UV_PUBLISH_TOKEN && export UV_PUBLISH_TOKEN
   uv publish dist/obey_sdk-<version>.tar.gz dist/obey_sdk-<version>-py3-none-any.whl
   unset UV_PUBLISH_TOKEN
   ```

   To rehearse, upload to TestPyPI first with
   `--publish-url https://test.pypi.org/legacy/` and a TestPyPI token.
6. Create the GitHub Release for the tag, with the release notes entry.

0.3.1, the first upload, followed these steps: the tag was pushed before the
upload, and the uploaded files match the hashes `just release check` printed.
PyPI only issues a token scoped to one project once that project exists, so
the first upload used an account-wide token. After it, create a token scoped
to `obey-sdk`, use that for later releases, and revoke the account-wide one.

The README is also the PyPI project description. GitHub resolves its relative
links and the relative banner path, including while the repository is private,
but PyPI does not. At build time `hatch-fancy-pypi-readme`, a build
requirement only, rewrites every relative link to `github.com/.../blob/main/`
and the banner to its `raw.githubusercontent.com` URL on `main`. The
substitutions are in `pyproject.toml`, and `scripts/check_release.py` fails if
the built description still has a relative target. The description on PyPI
is fixed per release: a link or image change in the README reaches PyPI only
with the next upload.

PyPI trusted publishing can replace the token later: register this repository
as a trusted publisher for `obey-sdk` on PyPI, and run `uv publish` from a
GitHub Actions job with `id-token: write`. That needs a workflow, which this
repository does not have while CI is paused.
