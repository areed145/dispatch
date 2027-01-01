---
name: release
description: Make a release of Ops OS, all the pieces at once, tested together, with an image of each. Also marks one piece's own version. Use when the user asks to release, tag or publish.
---

# Make a release

A release is all the pieces together, each at one commit on `main`. The **Release** workflow in Relay's repo makes it, and nothing else publishes an image. Follow
https://areed145.github.io/relay/how-to/make-a-release/.

1. Make sure that what should be in it is merged to each piece's `main`. The workflow takes what is there when it starts.
2. Try it. This runs every drill, builds the images and starts them, and publishes nothing:

   ```bash
   gh workflow run release.yml --repo areed145/relay
   ```

3. Read the run's summary, and tell the user what would be in the release. If a step failed, fix the cause in the piece that has it. Never leave out a drill.
4. Ask the user before you publish, unless they asked for exactly that. The images are likely to be public, and a public image can't be made private again. This run
   takes each `main` again, so say what was merged since the trial:

   ```bash
   gh workflow run release.yml --repo areed145/relay -f publish=true
   ```

5. Give the user the link to the release, and any warning that the run gave.

# Mark one piece's version

Only when the user asks for it. It publishes nothing. See https://areed145.github.io/relay/conventions/#versioning-and-releases.

1. Start from a clean, up-to-date `main` where `make check` passes.
2. Read `## Unreleased` in `CHANGELOG.md` and pick the version. Pieces are `0.x`: a breaking change to an HTTP route that a neighbor calls, a published schema or a
   config key bumps the minor, and anything else the patch. Say which entries decided it.
3. Set `version` in `pyproject.toml`, move the entries under `## [X.Y.Z] - YYYY-MM-DD` (UTC), and leave an empty `## Unreleased` above them.
4. Open a pull request named `Release X.Y.Z`. Once it is merged, give the user the command for the tag:

   ```bash
   git switch main && git pull && git tag -a vX.Y.Z -m "X.Y.Z" && git push origin vX.Y.Z
   ```
