# Threat model

What can go wrong when miniharness runs an agent, and what stops it. Update it when a tool, provider, policy or persistence format is added. Risk IDs refer to the OWASP Top 10 for LLM Applications **2026** (LLMxx) and the OWASP Top 10 for Agentic Applications (ASIxx, December 2025).

## System and trust boundaries

```mermaid
flowchart LR
  user([User / example script]) --> harness[Harness facade]
  harness --> agent[Agent loop]
  agent -->|messages| provider[Provider: Anthropic / OpenRouter]
  provider -->|tool calls, untrusted| agent
  agent --> policy{Policy chain}
  policy -->|allowed| tools[Tools]
  tools -->|read/write| ws[(workspace/)]
  tools -->|delegate| sub[Sub-agent]
  agent --> persist[(traces .jsonl, checkpoints .json)]
```

Trust boundaries: **model output** (everything a provider returns, including tool-call arguments) and **tool output** (file contents, sub-agent results) are untrusted. The user's code, `.env` and the `workspace/` path chosen by the user are trusted.

## Assets

| Asset | Where | Why it matters |
|---|---|---|
| Provider API keys | `.env`, environment, `ant` profile | Spend, account abuse |
| Files outside `workspace/` | the user's machine | Integrity, confidentiality |
| Workspace files | `workspace/` | Integrity (undo must work) |
| Budget | `budget=` argument | Unbounded cost |
| Traces and checkpoints | local `.jsonl` / `.json` | Contain prompts, outputs and the working directory |

## Threats and mitigations

| Risk | How it could happen here | Mitigation in the code | Status |
|---|---|---|---|
| LLM01 / ASI01 Prompt injection, goal hijack | A file read by `ReadFile`, or a sub-agent's result, tells the agent to write elsewhere or run something | Tool output is returned as data; the default prompt says so; every resulting call still goes through the policy chain; protected paths are refused even with `approve=True` (D240, tested with a scripted hostile model) | partly mitigated: a prompt can't guarantee it, and no eval with a real model yet |
| LLM03 / ASI02 Excessive agency, tool misuse | The agent gets write tools it doesn't need | `--read-only` hides mutating tools; the policy chain defaults to `DENY`; `ASK` needs an approver | mitigated |
| ASI05 Unexpected code execution / path escape | A tool argument like `../../etc/passwd` or a symlink escapes the workspace | `resolve_in_workspace` resolves symlinks and `..` and rejects paths that leave the workspace; `.git` is refused; undo refuses a symlink added later (tested) | mitigated, except for a race: see accepted risks |
| ASI09 Human-agent trust | The user approves a write without seeing what it does | Approval prompts show the tool call; only `True` approves (D239); output can't fake a prompt with escape sequences (D244); `rewind()` undoes file changes | partly mitigated: the approver still has to read the call |
| ASI03 / ASI08 Privilege inheritance, cascading failures | A sub-agent inherits the parent's write tools or full budget, or loops | Delegated sub-agent is read-only; budget and retry limits apply per call | mitigated; re-check when delegation changes |
| LLM06 Unbounded consumption | A loop or retry storm burns tokens | Budget guard, `max_steps`, circuit breaker, dev cache; unknown, NaN and negative costs fail closed (D48, D239); skipped fallback replies are charged (D242); reads are bounded (D240) | mitigated |
| LLM02 / LLM08 Sensitive information disclosure | API keys or local paths end up in prompts, traces or checkpoints that get shared or committed | Keys are read from the environment, never put in prompts (the prompt's environment section holds only date, `cwd` and workspace); file tools refuse `.env` and its variants, key files and `.ssh` (D240); traces, checkpoints and cache are created with mode 0600 (D243); URL queries, fragments and user info are filtered from error text, best effort (D250); `.gitignore` excludes `.env`, `*.jsonl`, root `*.json`, `workspace/` | mitigated; the working directory still goes to the provider and into traces, and so does a secret in an error's text that the filter doesn't recognise |
| LLM10 Improper output handling | Tool-call arguments used without validation | Arguments are validated against the tool's schema before policies and `run()` (D241); terminal and HTML output is escaped (D244) | mitigated |
| Forged local state | The agent writes a cache entry, checkpoint or trace the harness trusts later | `Harness` refuses all three inside the workspace (D214, D243) | mitigated |
| ASI04 Agentic supply chain | A compromised dependency or CI action | `uv.lock` with a 7-day cooldown, pip-audit, Dependabot, actions pinned to SHAs, zizmor | mitigated |

## Accepted risks

| Risk | Why accepted | Revisit |
|---|---|---|
| No second human reviewer | Solo project; AI review and required CI checks are the mitigation | If a second maintainer joins |
| Claude Code's `Read` deny rules for `.env*` and key files don't stop shell commands (`cat`, `python -c`) from reading them; this also hides `.env.example` from Read | A `Bash(...)` deny list can't cover every way to read a file, so it would only look like a control. Running Claude Code in its sandbox is the real boundary | If Claude Code's sandbox is enabled for this repo |
| A process that swaps a folder for a symlink between the path check and the write can redirect a file tool | It must already be able to write to the workspace while the agent runs, and no tool here can create a symlink. Closing it needs `openat` for every path component | If a tool can create symlinks or run commands, or a workspace is shared between users |
| Protected paths are a list, so a secret in `config.yaml` can still be read | No list is complete. Use a dedicated workspace folder rather than a project root | If reads get their own approval rule |
| A call whose connection dies mid-reply may be billed without the budget knowing | The cost is never reported; treating it as unknown would let one network error end every budgeted run (D242) | If a provider offers a usage lookup |
| The working directory is sent to the provider and written to traces | Gives the agent useful context; traces are git-ignored | If traces are ever uploaded or shared by default |

## Open items

- Add eval cases for prompt injection through `ReadFile` output and sub-agent results.
