@AGENTS.md
@docs/agent-rules.md

## Claude Code specifics

- Before opening a PR, run the `spec-review` skill (diff vs. the linked issue/ADR) and `/code-review`.
- Limits on reading and editing files are enforced in `.claude/settings.json`, not in this file. Shell commands are left to your permission mode. A PostToolUse hook formats files you edit.
- Path-specific rules live in `.claude/rules/`.
- Put personal preferences in `CLAUDE.local.md` only if you also keep the two imports at the top of this file; Claude Code otherwise skips both files.
