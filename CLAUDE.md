@AGENTS.md

## Claude Code specifics

- Before opening a PR, run the `spec-review` skill (diff vs. the linked issue/ADR) and `/code-review`.
- Limits on reading and editing files are enforced in `.claude/settings.json`, not in this file. Shell commands are left to your permission mode. A PostToolUse hook formats files you edit.
- Path-specific rules live in `.claude/rules/`.
- Put personal preferences in `CLAUDE.local.md` only if you also keep the `@AGENTS.md` import here; Claude Code otherwise skips AGENTS.md.
