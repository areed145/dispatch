---
name: ship
description: Finish a change in an Ops OS repo and open its pull request - definition of done, changelog, conventions check, PR from the template. Use when the work is done and the user wants a pull request.
---

# Ship a change

Work through the definition of done in `CLAUDE.md` ("Working here"), then open the pull request.

0. **Issue.** Name the issue this change fixes (in Relay's repo for cross-piece work, else this repo). If there is
   none, file one first with a type and a priority. One issue and one repo per pull request; split anything bigger.
1. **Scope.** Re-read the guiding principle at the top of `CLAUDE.md` and `docs/explanation/scope.md`. If the change
   stores, decides or acts on something another piece owns, stop and say which piece owns it.
2. **Checks.** For a bug, show the test or drill check that failed before the fix. Run the `check` skill. Everything `make check` runs must pass, apart from known gaps the change didn't
   touch (name them). If the change alters how pieces work together, run the five drills in `relay/drill/`
   (`relay/drill/README.md` says how) and say they passed.
3. **Docs.** Update the reference pages for any route, MCP tool, command or config key the change adds or changes.
   If a link between pieces changed (a subject, a route a neighbor calls), update `docs/ops-os.md` in the relay repo.
4. **Changelog.** Add a line under `## [Unreleased]` in `CHANGELOG.md` (Keep a Changelog headings: Added, Changed,
   Fixed, Removed). Create the file with that heading if it is missing.
5. **Branch and commit.** Never commit to `main`. Commit with a message that says what changed and why.
6. **Pull request.** Fill in `.github/pull_request_template.md`, starting with `Fixes areed145/<repo>#N` (or
   `Part of` for one step of it) so merging closes the issue. Paste the conventions findings the change fixed or
   left. Anything else you found goes in a new issue with a type and a priority, not in this pull request.
