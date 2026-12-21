---
name: release
description: Cut a release of an Ops OS piece - pick the semantic version, move the changelog, bump pyproject, tag vX.Y.Z on main. Use when the user asks to release, tag or publish a version.
---

# Release a version

Follows https://areed145.github.io/relay/conventions/#versioning-and-releases.

1. Make sure the working tree is clean, you are on an up-to-date `main`, and `make check` passes.
2. Read `## [Unreleased]` in `CHANGELOG.md` and pick the version. Pieces are `0.x`: a breaking change to an HTTP
   route a neighbor calls, a published schema or a config key bumps the minor; anything else bumps the patch. Say
   which entries drove the choice.
3. Set `version` in `pyproject.toml`. Move the Unreleased entries under `## [X.Y.Z] - YYYY-MM-DD` (UTC date) and
   leave an empty `## [Unreleased]` above it.
4. Commit as `Release X.Y.Z` on a branch and open a pull request. Tagging happens after it merges.
5. Once merged, give the user the commands rather than pushing the tag yourself, because a tag publishes the image
   `ghcr.io/areed145/<piece>:X.Y.Z`:

   ```bash
   git switch main && git pull && git tag -a vX.Y.Z -m "X.Y.Z" && git push origin vX.Y.Z
   ```
