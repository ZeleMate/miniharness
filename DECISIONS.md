# Design rationale

Every non-obvious design choice in `miniharness`, with the options that were
available, the one the code uses, and what it costs. The book cites these
entries by number (**D63**); read one when you want the full trade-off.
**Status:** `accepted` (what the code does), `open` (a known gap or a choice
worth revisiting), `superseded by Dn` (replaced by a later design), `notes`
(cross-cutting observations that decide nothing).

Entries are grouped by the stage that introduced them, in build order.
[`PATTERNS.md`](PATTERNS.md) is the learner's workbook; this file records
*why the code is shaped the way it is*.

---

## Stage 2: Strategy + Adapter

### D1. Pin the wire format with characterization tests *before* refactoring
**Status:** accepted
- **Context:** the translation code was buried inside `call_llm`, with no tests.
  A refactor could silently change what reaches the API.
- **Options:** (a) refactor and check with live runs; (b) characterization tests
  with fake SDK clients first; (c) record/replay real HTTP traffic (VCR-style).
- **Chosen:** (b). Offline, free and exact. Live runs (a) are slow, cost money,
  and only check that *a* reply came back, not that the payload is identical.
  (c) is more faithful but heavier, so it's worth it later if fakes start to drift.
- **Lesson:** to refactor safely, first lock down the current behavior, warts included.

### D2. The provider interface is a `typing.Protocol`
**Status:** accepted
- **Options:** `Protocol` (structural) · `abc.ABC` (nominal) · plain callable.
- **Why:** test doubles and third-party classes qualify without inheriting from
  anything. **Cost:** a missing method only fails when it's called (or under a type
  checker), not at instantiation the way an ABC does.

### D3. Translation lives in separate adapter objects
**Status:** accepted
- **Options:** separate `to_wire`/`from_wire` adapters composed into providers ·
  private methods inside each provider.
- **Why:** it splits two reasons to change, the *format* (adapter) and the
  *transport/config* (provider). `OpenAIChatAdapter` can be reused for Ollama/vLLM
  with no subclassing. **Cost:** more files and one more hop when reading the code.

### D4. Agent receives a provider instance
**Status:** accepted
- **Options:** inject an instance · keep `provider="openrouter"` with a lookup table.
- **Why:** `Agent` depends only on the `Provider` protocol. **Cost:** callers must
  build providers themselves. `examples/hello.py` now has an `if/elif` on purpose:
  that's the smell stage 3 (Factory) fixes.

### D5. SDK clients are injectable: `Provider(model, client=None)`
**Status:** accepted
- **Options:** (a) the provider always builds its own client; (b) `client` param
  with a real default; (c) client required, built by the caller or a factory.
- **Chosen:** (b). Tests pass a fake, and real use stays one line.
- **Trade-off:** the default hides a dependency on env vars (`OPENROUTER_API_KEY`).
  (c) is purer dependency injection, and stage 3's factory may move the code there.

### D6. SDKs are imported lazily inside the provider constructors
**Status:** superseded by D70 (stage 8)
- **Why:** importing `miniharness.providers` doesn't load both SDKs, so an
  Anthropic-only user wouldn't need `openai` installed.
- **Counterpoint:** both SDKs are required dependencies in `pyproject.toml`, so
  today this buys almost nothing and moves import errors to runtime.
- **Revisit when:** deciding whether the SDKs become optional extras
  (`uv add --optional anthropic ...`). If they don't, move the imports to the top.

### D7. Adapters build a *partial* request; providers add `model` and `max_tokens`
**Status:** accepted
- **Why:** the model choice and the token budget are configuration, not format.
  Keeping them out of the adapter keeps it a pure function of (messages, tools).
- **Trade-off:** you need both classes to see the full request. Anthropic
  *requires* `max_tokens` and OpenAI doesn't, so the requirement lives with the
  provider, which knows its API.

### D8. Keep `Message.raw` for Anthropic's replayed content
**Status:** open; serialization settled by D106 (stage 11), the leak itself remains
- **Problem:** Claude's thinking blocks must be sent back unchanged, but the
  neutral `Message` type can't represent them.
- **Options:** (a) an opaque `raw` field (current); (b) `extras: dict[str, Any]`
  keyed by provider name; (c) providers keep their own native history, and
  the agent's history becomes a view of it.
- **Trade-off:** (a) is simple but leaky. If you switch providers mid-conversation,
  OpenRouter silently ignores `raw` while Anthropic would replay it. (c) is the
  cleanest but is a big redesign.
- **Revisit when:** stage 11 (Memento/checkpoints) forces a decision on what a
  serializable conversation actually contains.

### D9. Delete `call_llm` outright instead of keeping a compatibility shim
**Status:** accepted
- **Why:** there are no external callers. A shim (`call_llm` delegating to providers)
  matters for a published library, where deprecation protects users. Here it
  would just be dead code.

### D10. Test fakes are duck-typed `SimpleNamespace` objects, not real SDK types
**Status:** accepted
- **Why:** short, readable and independent of SDK internals. It works because the
  adapters only read attributes (structural typing again, as in D2).
- **Risk:** fakes can drift from the real response shapes after an SDK upgrade.
  Mitigation: a live smoke test (`examples/hello.py` against each real provider).

### D11. `TOOLS` stays a global that `Agent` passes to providers
**Status:** superseded by D32 (stage 5)
- **Why defer:** it's out of scope for this refactor. Stage 5 (Command) redesigns
  tools, and the bonus stage replaces the global registry with dependency injection.

---

## Stage 3: Factory

### D12. Providers self-register with a decorator
**Status:** accepted
- **Options:** `@register_provider("name")` on each class · one explicit dict in
  one file · a `from_config()` Factory Method per class (still needs a lookup on top).
- **Why:** follows the Open/Closed principle. A new provider is one new class, and
  `create_provider` never changes. This is the core of the Factory idea: callers ask
  for *what* they want, and the registry knows *how* to build it.
- **Cost:** "magic at a distance". A provider only exists once its module is imported
  (see D16). An explicit dict is greppable and has no import side effects.

### D13. Providers are chosen with a `"provider:model"` spec string
**Status:** accepted
- **Options:** spec string · separate `name` + kwargs · TOML config profiles.
- **Why:** one value that works on the CLI, in env vars and in tests. It's also the
  convention in LangChain's `init_chat_model` and pydantic-ai.
- **Revisit when:** "Strategy part 2" (per-task model routing) needs named profiles.
  Config files can then *produce* spec strings, so the two don't conflict.

### D14. No Abstract Factory yet
**Status:** open (re-examined in stage 6, see D43)
- **Why:** an Abstract Factory builds *families* of objects that must match. Today a
  provider's only companion is its one fixed adapter, so a factory for families
  would be ceremony.
- **Trigger:** a second per-provider component that must pair correctly, e.g. stage
  6's pricing/token counting (OpenRouter returns cost; Anthropic needs a price table).

### D5 revisited: keep `client=None`
**Status:** accepted. `create_provider` stays a thin name-to-constructor mapping and
passes `client=` through as a kwarg, so tests still inject fakes.

### D15. Spec parsing splits on the *first* colon; no model means the provider's default
**Status:** accepted
- **Why:** OpenRouter model ids can contain colons (`deepseek/deepseek-chat:free`).
  `str.partition(":")` handles that, and a test pins it.

### D16. Registration happens through `providers/__init__.py` importing every module
**Status:** accepted
- **Risk:** add a provider module but forget the import, and the provider silently
  doesn't exist. `test_all_builtin_providers_are_registered` guards the built-ins.
- **Alternatives:** package entry points (`[project.entry-points]`, the plugin route
  that lets *other* packages add providers), or scanning the package with `pkgutil`.
  Both are more machinery than this project needs.

### D17. The registry is a module-level global
**Status:** superseded by D203 (bonus stage: Singleton → dependency injection)
- **Smell:** it's a mutable singleton. Tests that register providers must
  `monkeypatch` it to avoid leaking state into other tests, the same pain the old
  `MOCK_RESPONSES` caused.
- **Alternative:** a `ProviderRegistry` instance passed where needed. That's purer, but
  then the decorator needs to know *which* registry to use.
- **Revisit when:** the bonus Singleton → dependency injection stage, which tackles
  this together with the `TOOLS` global (D11).

### D18. Registering a duplicate name raises instead of overwriting
**Status:** accepted
- **Why:** fail loudly. A silent overwrite from a typo'd name or a double import
  would be very hard to debug.
- **Cost:** you can't deliberately replace a built-in provider (e.g. a patched
  OpenRouter) without adding an explicit `replace=True` option. Eased by D209: inject
  a different registry instead.

### D19. `create_provider` passes `**kwargs` through untyped
**Status:** accepted
- **Why:** each provider has different constructor options (`max_tokens`, `client`, ...).
- **Cost:** no validation at the factory. A misspelled kwarg only fails as a
  `TypeError` from the constructor, and type checkers can't help.

### D20. `MockProvider(responses=None, model="mock")`: uniform construction
**Status:** accepted
- **Why:** so `create_provider("mock")` works like any other provider.
- **Wart:** a mock built by the factory has no scripted responses, so
  `hello.py -m mock` fails on the first call. Mocks are meant for tests, which pass
  `responses=` directly.

---

## Stage 4: Builder

### D21. The Builder assembles the system prompt, not the Agent
**Status:** accepted
- **Options:** sectioned system-prompt builder · fluent `Agent.builder()` · skip the stage.
- **Why:** a Builder earns its place when construction has *rules*. Here the rule is
  real: stable sections first and volatile ones last, because prompt caching only reuses
  an unchanged prefix. A fluent Agent builder would duplicate what kwargs already do.

### D22. Mutable builder whose methods return `self`
**Status:** accepted
- **Options:** mutable `return self` · immutable copies (frozen dataclass + `replace`).
- **Cost:** a partially built builder can't be shared. Branching off it mutates the
  original, and `test_mutable_builder_is_shared_state` documents this. The director (D26)
  avoids the trap by returning a fresh builder each time.

### D23. Render order is fixed by the builder, not by the call order
**Status:** accepted
- **Why:** callers can't accidentally put the date above the instructions. This is
  the Builder's real job: it owns the *assembly rules*, so callers only provide the parts.
- **Alternative:** render in call order and document "put volatile things last".
  That's a rule every caller has to remember.

### D24. `tool_rules()` takes guidance text, not the `TOOLS` dict
**Status:** accepted
- **Why:** providers already send tool schemas through the API's `tools` field.
  Repeating names and descriptions in the prompt costs tokens on every call and can
  drift out of sync with the real schemas.

### D25. `build()` returns a plain string
**Status:** open
- **Alternative:** return structured blocks (stable part, volatile part) so the
  Anthropic adapter can put a `cache_control` breakpoint between them. That's the
  "same steps, different representations" side of Builder.
- **Revisit when:** stage 6 adds caching. Today no provider sets cache breakpoints, so
  the string is enough.

### D26. The Director is a function, `default_prompt()`, that returns a fresh builder
**Status:** accepted
- **Why:** in GoF, a Director class holds a construction recipe. In Python, a function
  that returns a pre-filled builder is the same idea with less ceremony. Returning
  the *builder* (not the string) lets callers extend the recipe before `build()`.

### D27. Per-section semantics: identity replaces, rules append, environment merges
**Status:** accepted
- `identity` is required, and `build()` raises without it. An agent with no identity
  is almost certainly a mistake. Empty sections are omitted entirely.
- Rendering uses markdown `## Heading` sections. XML tags (`<environment>`) would work
  equally well with Claude, and the choice lives in one place, so it's cheap to change.

### D28. Environment facts: coarse values and sorted keys
**Status:** accepted
- The example passes the *date*, not a timestamp. That breaks the cached suffix once a
  day instead of on every request. Keys are sorted, so the same facts always render the
  same bytes, regardless of keyword order.
- **Behavior change:** `Agent`'s default prompt now comes from `default_prompt()`, which
  adds "prefer tools over mental arithmetic". It's a small change to what the model is
  told.

---

## Stage 5: Command

### D29. One class per tool, sharing a `Tool` base class
**Status:** accepted
- **Options:** class per tool · `@tool` decorator that derives schemas from type hints.
- **Why:** classes give undo logic and per-tool state (a workspace root) a natural home.
- **Base class vs Protocol:** providers use a `Protocol` (D2), but tools use a base
  class because they share *defaults*: read-only, not reversible, and `undo()` raises.
  Inheritance carries defaults; a Protocol can't. The rule of thumb: Protocol for pure
  interfaces, a base class when there's shared behavior.

### D30. Tools declare `side_effects` and `reversible`
**Status:** accepted
- **Options:** declared reversibility · undo on everything (a no-op for read-only) ·
  no undo, only a log.
- **Why:** it's honest. A no-op `undo()` on "send email" would *look* like it worked.
  The two flags separate "changes nothing", "changes something reversibly" and
  "changes something permanently".

### D31. `read_file`/`write_file` confined to a workspace
**Status:** accepted
- `resolve_in_workspace` resolves `..` and symlinks *before* checking containment,
  so `../x`, absolute paths and symlinks pointing outside are all rejected (each is
  tested). Checking the raw string for `..` would miss symlinks.

### D32. The Agent receives an injected `Toolbox`
**Status:** accepted. This replaces the `TOOLS` global (D11). The Toolbox is the
*Invoker*: it looks tools up, runs each call as a `ToolCommand`, and keeps the history.

### D33. Undo by *snapshot*, not by *inverse operation*
**Status:** accepted
- **Options:** (a) the tool records the prior state at run time (`_WriteUndo.previous`)
  and undo restores it; (b) the tool defines a compensating command (the inverse of
  "create file" is "delete file") without recording state.
- **Chosen:** (a). It's exact, and it's simple for files. (b) is what you need when
  state can't be snapshotted, like refunding a payment instead of "un-charging" it.
  That's the *Saga* pattern, common in distributed systems.
- **Note:** the snapshot is a small *Memento*, which previews stage 11.

### D34. `undo_last` stops at an irreversible side effect instead of skipping it
**Status:** accepted
- **Why:** if a file was written and then emailed, undoing the write leaves the
  world inconsistent with what was sent. Stopping is the safe default, and a caller
  can still decide to skip deliberately.

### D35. Undo refuses if the file changed after the tool wrote it
**Status:** accepted
- This is *optimistic concurrency*: the tool remembers what it wrote and only restore if
  the file still contains it. Otherwise undo would silently destroy someone else's edit.

### D36. Failed calls become error text for the model and stay out of the history
**Status:** accepted; the non-atomic write is closed by D240
- **Why:** the model can recover from an error message. A failed call changed
  nothing, so there's nothing to undo. (`write_text` isn't atomic, so a crash halfway
  through a write is an accepted gap.)

### D37. The default toolbox is read-only; file tools need an explicit workspace
**Status:** accepted
- This is the *principle of least privilege*: `Agent(provider)` with no arguments can't
  touch the disk. You have to grant filesystem access deliberately with
  `default_tools(workspace)`.

### D38. `read_file` truncates at 20,000 characters
**Status:** accepted
- **Why:** one large file shouldn't flood the context window. The truncation note
  tells the model the file is longer. A smarter version would support line ranges.

### D39. Parallel tool calls run sequentially, in the order the model sent them
**Status:** superseded by D215 (concurrent read-only calls, bonus stage)
- The model sent `write_file` and `read_file` *in the same turn*. That worked only
  because they execute in order. Running them concurrently would race.
- **Revisit when:** tools become async or slow. Options include running only
  read-only calls concurrently, or always respecting the order.

### D40. History is in memory, unbounded, and shared across runs of the same Toolbox
**Status:** open
- `Agent.run()` doesn't reset `toolbox.history`, so a reused toolbox accumulates
  commands across tasks. That's handy for "undo the last task", but nothing marks
  where one run ends and the next begins.
- **Revisit when:** stage 11 (checkpoints) needs run boundaries and serializable history.

---

## Stage 6: Decorator

### D41. Four wrappers: usage tracking, budget guard, retry, dev cache
**Status:** accepted

### D42. Decorators are wrapper classes that are Providers themselves
**Status:** accepted
- **Options:** wrapper classes · a middleware list inside the Agent.
- **Why:** each wrapper is a `Provider`, so the Agent and the factory don't change.
  Wrappers stack, and the order is visible at the construction site.
- **Naming trap:** Python's `@decorator` syntax wraps *functions at definition time*.
  GoF Decorator wraps *objects at runtime*. These are different tools that share a name.

### D43. Each provider reports its own cost; still no Abstract Factory
**Status:** accepted
- OpenRouter returns `usage.cost` (USD) in every response; check a real response before
  writing code against a field name. The Anthropic API returns tokens only, so `AnthropicProvider.price()`
  multiplies by a small table.
- **D14 re-examined:** pricing is the second per-provider component, which was the
  stated trigger. But each provider still has exactly one adapter and one pricing rule,
  both fixed by its own constructor. There's no *family* to keep consistent, so an
  Abstract Factory would add a layer without preventing any mismatch. D14 stays open.

### D44. When the budget runs out, the Agent stops gracefully
**Status:** accepted. `run()` returns `"[stopped: budget] Spent $x of $y"`.

### D45. The Agent catches a `StopRun` base class, not `BudgetExceeded`
**Status:** accepted
- **Why:** the Agent shouldn't know which wrappers exist. Any wrapper (budget, a future
  rate limit, a kill switch) can end the run cleanly by raising a `StopRun` subclass.
  The dependency points from wrappers to the Agent's contract, not the other way round.

### D46. Recommended stack: `DiskCache(Retry(BudgetGuard(UsageTracker(base))))`
**Status:** accepted
- Order *is* behavior, and tests pin both cache placements:
  - cache outside the tracker: hits are free and don't count against the budget
  - cache inside the tracker: replayed responses count as spend again
  - retry outside the guard: every retry attempt is checked against the budget
  - tracker innermost: it sees every real call, including failed ones
- **Lesson:** decorators are composable, but they aren't *commutative*.

### D47. `BudgetGuard` wraps a `UsageTracker` specifically, not any Provider
**Status:** accepted
- **Why:** the guard needs spend data, and the tracker owns it.
- **Alternatives:** the guard keeps its own running total (duplicate bookkeeping),
  or guard and tracker merge into one class (two responsibilities in one object).
- **Cost:** the guard can only sit directly on a tracker, a constraint the type signature
  makes explicit.

### D48. The budget fails closed when any cost is unknown
**Status:** accepted
- **Why:** a budget you can't measure, you can't enforce. Treating unknown as $0 would
  let an unpriced model spend without limit.
- **Consequence:** an Anthropic model missing from the price table (D52) stops after
  its first call when a budget is set. That's loud on purpose.

### D49. `MalformedResponseError` carries usage, and the tracker records failed attempts
**Status:** accepted
- **Why:** a malformed reply was still generated and billed. Without this, retries
  would be invisible spend.

### D50. `Retry` handles semantic failures only, with no backoff
**Status:** accepted
- Both SDKs already retry 429s, 5xx errors and timeouts (2 retries by default). Adding
  network retries on top would multiply them: 3 of ours × 3 of theirs is up to 9 calls.
- Bad tool-call JSON isn't a rate problem, so an immediate retry is fine and no sleep is needed.

### D51. Cache key: namespace + model + tools + neutral messages; `raw` excluded; pickle storage
**Status:** accepted; the pickle storage is superseded by D231
- **What's in the key:** anything that could change the answer. **What's left out:**
  `raw`, which is provider-specific and derived from the rest. If it were included, the
  same conversation could hash differently.
- **Observed limit:** tool *outputs* are part of the conversation. After a `current_time`
  call the conversation differs every run, so the cache only helps up to the first
  non-deterministic tool call.
- `pickle` can store Anthropic's SDK objects, but loading a pickle can run code, so it's
  only safe for a cache directory you control. Errors aren't cached.
- **Not the same as prompt caching:** this cache skips the API entirely, client-side.
  Provider-side prompt caching (D25, open) makes repeated prefixes cheaper, but
  the call still happens.

### D52. Anthropic prices are a hardcoded, simplified table
**Status:** open
- It ignores prompt-cache pricing and Haiku's higher rate above 100K input tokens.
  Hardcoded prices go stale. The real fix would be a pricing source with a date,
  or the provider's own usage reporting.

### D53. A provider that reports no usage counts as unknown cost
**Status:** accepted
- `UsageTracker` records `Usage()` (cost `None`) when a response has no usage. With a
  budget, that fails closed (D48). Mock responses in tests must therefore include usage
  when a budget is involved.

### D54. The example composes the stack by hand instead of using a helper
**Status:** superseded by D175 (stage 16)
- **Why:** the order matters (D46) and should be visible where it's built.
- **Revisit when:** the same stack is built in more than one place. A helper
  would then be a small Director, like `default_prompt()` in stage 4.

---

## Stage 7: Chain of Responsibility

### D55. Two chains: tool-call policy and model fallback
**Status:** accepted
- **CoR vs Decorator (stage 6):** a decorator *always* passes the call on and adds
  behavior along the way. In a chain, each link may *handle* the request and stop it.
  The question a chain answers is "who deals with this?", not "what else happens?".

### D56. A policy chain is a list where the first verdict wins
**Status:** accepted
- **Options:** a list of `check() -> Decision | None` · GoF linked handlers with `next`.
- **Why:** policies don't know about each other, reordering means editing a list, and
  forgetting to call `next` (a classic bug in the linked form) can't happen. It's the
  same intent with a different structure.

### D57. `ASK` is a verdict, resolved by the chain's injected approver
**Status:** accepted
- **Why:** it separates *deciding to ask* (a policy) from *how to ask* (terminal, Slack,
  web UI). The policies stay pure, and the approver is swappable and easy to test.
- With no approver, `ASK` becomes `DENY`, so unattended runs fail closed.

### D58. When no policy decides, deny
**Status:** accepted. This is consistent with D37 (read-only default toolbox) and D48
(fail-closed budget).
- **Behavior change:** `Toolbox(default_tools(workspace))` with no policy can no
  longer write files. It now needs an approver or an explicit policy. The execution
  tests use `PolicyChain.allow_all()`, so their intent is visible.

### D59. Approver is an injected callback; a denial is returned to the model as text
**Status:** accepted
- **Effect:** after a declined `write_file`, a model can explain that it lacks
  permission and ask how to proceed. The run degrades gracefully instead of crashing.

### D60. Policy is checked in `Toolbox.execute`, before the command is created
**Status:** accepted
- **Why:** the invoker is the single gate every call passes through. Denied calls
  never become commands, so they're kept apart in `toolbox.denied` and aren't in
  the undo history.

### D61. Every `Decision` names its reason and the policy that made it
**Status:** accepted
- **Why:** "why was this allowed?" is the first question when a permission system
  surprises you. The example prints `denied write_file: ... (by AskBeforeSideEffects)`.

### D62. `MaxCalls` is a quota, not a rate limit
**Status:** accepted
- It counts calls over the chain's lifetime, with no time window. Naming it honestly
  avoids implying behavior it doesn't have.
- A call is counted when it passes `MaxCalls`, even if a later policy denies it.

### D63. Fallback only on *transient* errors, never on configuration errors
**Status:** accepted
- **Failure mode:** falling back on any SDK `APIError` means an invalid API key
  (`401 invalid x-api-key`) is quietly answered by the backup model. That hides a
  broken key and spends money on another model.
- **Rule:** fall back on connection errors, timeouts, rate limits, 5xx errors and
  malformed replies. Auth, permission, bad-request and not-found errors propagate.
- **Lesson:** decide which failures mean "try someone else" and which mean "you
  have a bug". A fallback that catches everything is a bug-hider.

### D64. Fallback on refusal; the last link's refusal is returned, not raised
**Status:** accepted
- A refusal is an answer, not an error, so if no one else can help, the caller sees it
  as a normal `stop_reason="refusal"`.

### D65. No circuit breaker: every call tries the failing provider first again
**Status:** superseded by D79 (stage 9)
- Without one, each of the agent's model calls hits the broken provider before
  falling back, which costs latency and money on every turn.
- **Revisit when:** stage 9 (State). A circuit breaker (closed → open → half-open) is a
  textbook State machine: after N failures, skip the provider for a cooldown period.

### D66. Usage of a refusal swallowed by the fallback is invisible to an outer tracker
**Status:** accepted: fixed by D213
- With `UsageTracker(FallbackChain([...]))`, the tracker only sees the response that
  was returned. A refused response was still billed, but nobody counts it.
- **Fix options:** a tracker inside each link, or the chain reporting swallowed usage.

### D67. After a fallback, one conversation mixes providers
**Status:** open
- Turn 1 may come from Anthropic (with `raw`) and turn 2 from OpenRouter (without it).
  Both adapters tolerate this today, but it's the D8 leak in action: the conversation
  type doesn't record which provider produced which turn.

---

## Stage 8: Proxy

### D68. Three proxies: virtual (lazy provider), protection (toolbox view), and BudgetGuard reclassified
**Status:** accepted
- **Proxy vs Decorator:** same structure (a wrapper with the same interface), different
  intent. A decorator *adds behavior*. A proxy *controls access to the real object*:
  whether you reach it, when, or where it runs.
- **Skipped:** the remote proxy (running a tool in a subprocess). It's the idea behind MCP
  servers and sandboxed execution, but it's the most code of the three, and nothing in the
  project needs process isolation yet.

### D69. A lazy provider fails at first use, with `materialize()` to fail fast on purpose
**Status:** accepted
- The example builds the main provider eagerly with `create_provider`, the same as
  materializing at startup, and keeps only the fallback lazy. A broken *main* config fails
  at startup, and a missing *backup* key only matters if the backup is ever needed.

### D70. SDK imports move to the top of each module; the lazy proxy owns laziness
**Status:** accepted (supersedes D6)
- **Why:** D6 made constructors import SDKs lazily, which bought almost nothing because
  both SDKs are required dependencies. Laziness that matters (no key and no client until
  needed) now lives in one explicit object instead of being scattered across constructors.

### D71. `LazyProvider.model` answers without building when the spec names a model
**Status:** accepted
- `lazy_provider("openrouter:qwen/...")` knows its model from the spec. With no model
  in the spec, the default lives in the provider's constructor (env var), so asking for
  `.model` has to build it. Proxies often face this: some questions can be answered by the
  stand-in, and others need the real thing.

### D72. `BudgetGuard` is a protection proxy, not a decorator
**Status:** accepted
- It never changes a response; it only decides whether the call happens. The D46
  stack therefore mixes both kinds: `UsageTracker`, `Retry` and `DiskCache` add behavior,
  while `BudgetGuard` controls access. The code stays in `wrappers.py`, and the docstring
  says what it really is. A classification by intent doesn't need to move code.

### D73. Code that unwraps wrappers must also see through proxies
**Status:** open
- `DiskCache` derives its namespace from the innermost provider. Wrapping a `LazyProvider`
  meant unwrapping it, which builds it. The namespace is now resolved on first use, and
  `_innermost` materializes lazy proxies.
- **Smell:** `isinstance`-based unwrapping has to know every wrapper and proxy type.
  Proxies are meant to be transparent, and introspection breaks that. An alternative is
  a small `inner_provider()` method on every wrapper and proxy.

### D74. Hidden tools look exactly like missing tools
**Status:** accepted
- Calling a tool the view hides returns `Error: unknown tool 'write_file'`, the same as
  a tool that doesn't exist. A "permission denied" message would confirm the tool exists.
  This is information hiding, a common security stance.

### D75. A view shares the real Toolbox's policy and history; undo stays on the Toolbox
**Status:** accepted
- The view only narrows *what can be called*. Allowed calls still pass the policy chain,
  which gives defense in depth: the view hides tools *before* the model can try them, and
  the chain decides *after* it tries.
- No `undo_last` on the view: undoing through a view would undo the shared Toolbox's
  last change, which might not be one the view made.

### D76. The Agent depends on a `ToolSet` protocol (`specs()` + `execute()`), not on `Toolbox`
**Status:** accepted
- This is the *interface segregation principle*: the Agent uses two methods, so it asks
  for exactly those two. That's what lets a `ToolboxView`, or a future remote tool set,
  stand in for a Toolbox.

### D77. Views take an allow list, checked at construction
**Status:** accepted
- An allow list is least privilege: new tools added to the Toolbox stay hidden from
  existing views. A typo in the list (`"writefile"`) raises immediately instead of
  silently hiding a tool.

### D78. `LazyProvider` is not thread-safe
**Status:** accepted
- Two threads calling it at the same moment could both build the real provider.
  Nothing in the harness is concurrent today. A lock fixes it if that changes (D39).

---

## Stage 9: State

### D79. Two state machines: a circuit breaker and the agent lifecycle
**Status:** accepted
- **Breaker:** fixes D65. An unreachable primary is tried until the threshold, the
  breaker opens, and later turns skip it instantly with no network call.
- **Lifecycle:** partly speculative, since `run()` worked fine as a loop. It earns its keep
  in stage 10 (each transition is a natural event to observe) and stage 11 (state boundaries
  are safe points to checkpoint and resume).

### D80. One class per state, GoF style
**Status:** accepted
- **Options:** state classes · an Enum plus a transition table.
- **Why:** each state's behavior lives in one place, and no method branches on "which
  state am I in?". A transition is assigning a new state object.
- **Cost:** more classes. For a two-state toggle, an Enum is simpler. The pattern pays off
  when states *behave* differently, as the breaker's three do.

### D81. An open breaker raises `CircuitOpenError`, which counts as transient
**Status:** accepted
- `FallbackChain`'s default errors include it, so an open breaker means "skip me".

### D82. Only transient errors trip the breaker
**Status:** accepted
- A bad key or an unknown model passes straight through without counting, which is
  consistent with D63. Waiting won't fix a configuration bug, so opening the circuit
  would only delay the real error.

### D83. The failure count is state-local data owned by `Closed`
**Status:** accepted
- **Why:** entering `Closed` creates a fresh object, so the count resets automatically.
  No "remember to reset the counter" code exists anywhere. State objects can carry the
  data that only matters in that state, like `Open.opened_at` and `ActingOnTools.calls`.
- **Trigger:** N *consecutive* failures, not a failure rate over a time window. Rates
  are more robust under steady traffic, but an agent makes few calls.

### D84. The breaker takes an injected clock, defaulting to `time.monotonic`
**Status:** accepted
- Tests drive time with a fake clock instead of sleeping. A monotonic clock is immune to
  wall-clock changes (NTP, daylight saving), so cooldowns can't jump.

### D85. The circuit breaker is a protection proxy whose behavior is a state machine
**Status:** accepted
- Patterns compose: by *intent* it's a proxy (it controls whether the provider is reached),
  and by *implementation* it's State. It subclasses the wrapper base, so unwrapping (D73)
  and `.model` work.

### D86. `Open` → `HalfOpen` happens lazily, on the next call after the cooldown
**Status:** accepted
- There's no timer thread. The cost is that `breaker.state` still reads "open" after the
  cooldown until something calls it. A passive transition is simpler, and nobody
  watches the state between calls.

### D87. `HalfOpen` lets one trial through; not thread-safe
**Status:** accepted
- With concurrent callers, all of them could pass in half-open. It's fine while the harness
  is sequential (D39, D78).

### D88. A refusal counts as success for the breaker
**Status:** accepted
- A provider that refuses is healthy, just unwilling. Whether to try another provider is the
  fallback's decision (D64), not the breaker's.

### D89. Lifecycle states call the Agent's Template Method hooks
**Status:** accepted
- `Thinking.step()` calls `agent.think()` and `agent.finish()`, so subclasses that override a
  hook keep working (tested with `Shouty`). State decides *when* a step happens; Template
  Method decides *how* it's done.

### D90. Exceeding `max_steps` still raises `RuntimeError`
**Status:** open (since D250 the agent can be used again afterwards)
- A `Stopped("max_steps")` state would be more consistent with budget stops, but it changes
  what callers see (a returned string instead of an exception). The refactor kept behavior
  identical, so the existing tests pass unchanged.

### D91. No `AwaitingHuman` state: approval stays synchronous inside the Toolbox
**Status:** open, now unblocked: stage 11 can persist a paused run (D118)
- The approver blocks inside `Toolbox.execute()`. A real `AwaitingHuman` state would mean
  *pausing* the run, returning control, and resuming when someone answers, possibly hours
  later or in another process.
- **Revisit when:** stage 11 (Memento) can persist a paused run. That's the
  missing piece for asynchronous approval.

### D92. `start()` works from `Idle` or a finished state; it refuses while running
**Status:** accepted
- Restarting resets messages and the model-call count. The Toolbox history is *not* reset (D40).

---

## Stage 10: Observer

### D93. Typed, frozen event dataclasses delivered through an `EventBus`
**Status:** accepted
- **Options:** typed events plus a bus · an observer base class with `on_*` hook methods.
- **Why:** adding an event type never changes an interface, so existing observers keep
  working. Subscribers pick events with `match`.
- **Cost:** less discoverable than hook methods. You read `events.py` to see what exists.

### D94. One shared bus, injected into the Agent and the Toolbox
**Status:** accepted
- Only the Toolbox knows a call's policy decision, so it emits `ToolCalled(decision=...)`.
  The Agent emits run, state and model events. With one bus, one subscriber sees the
  whole story in order.

### D95. A failing observer is isolated, recorded and warned about
**Status:** accepted
- A broken observer can't change the run's outcome (tested with a handler that
  divides by zero). This keeps the defining property of Observer: subjects don't depend
  on their observers.

### D96. Two observers: `ConsolePrinter` and `JsonlTracer`
**Status:** accepted. The example now shows progress live instead of reconstructing it
from `agent.messages` afterwards.

### D97. Events are emitted from framework code, not from overridable hooks
**Status:** accepted
- `StateChanged` comes from `Agent._transition` and `ModelCalled` from `Thinking.step`,
  not from `think()`. A subclass that overrides `think()` still produces events (tested).
  If the emit lived inside the hook, every override would have to remember `super()`.

### D98. The Agent always has a bus; it doesn't share it with the Toolbox automatically
**Status:** accepted: settled for the `Harness` path by D177 (stage 16) and for a hand-built `Agent` by D204 (bonus stage)
- `Agent(..., events=None)` creates an empty bus, so `agent.events.subscribe(...)` always
  works. The Toolbox's bus is optional, and the caller must pass the same one to both.
- **Risk:** forget to pass it to the Toolbox, and `ToolCalled` events silently never arrive.
  Auto-wiring (the Agent handing its bus to its tools) would fix that, at the cost of the
  Agent reaching into a component it otherwise treats as a black box (D76).

### D99. Delivery is synchronous, in the emitting thread
**Status:** accepted
- Simple, ordered and deterministic in tests. The cost is that a slow observer slows the
  agent. `JsonlTracer` opens the file once per event. A queue with a background writer
  would decouple them, but adds threads and shutdown handling.

### D100. Events carry live objects; frozen is shallow
**Status:** open
- `ToolCalled.call` is the same `ToolCall` the agent uses. An observer that mutates
  `call.arguments` would change the agent's data. Freezing only stops *reassigning* fields.
  Copying on emit would be safer but costs a copy per event.

### D101. No event for unexpected errors
**Status:** superseded by D250 (`RunFailed`)
- If a provider raises something that isn't `StopRun` (e.g. the `max_steps` `RuntimeError`,
  D90), the run aborts and observers never see `RunFinished`. A `RunFailed(error)` event
  emitted from `run()` would close the gap.

### D102. The events ↔ tools import cycle is broken with a `TYPE_CHECKING` import
**Status:** accepted
- `events.py` only needs `Decision` as an annotation. With
  `from __future__ import annotations`, it never imports the tools package at runtime,
  so the Toolbox can import events at the top of its module.

### D103. `--steps` removed; a stage 7 bug fixed in the example
**Status:** accepted
- The console printer shows every state, so `--steps` was redundant.
- **Bug found while editing:** the fallback report looped with `for provider, why in ...`,
  overwriting the `provider` variable that the cache summary read next. With
  `--fallback --cache` and a failure, it would have crashed. The loop now uses `link`.

### D104. Observers can watch but can't veto
**Status:** accepted
- `UsageTracker` could almost be an observer of `ModelCalled`. But `BudgetGuard` must stop a
  call *before* it happens, and an observer only hears about events after the fact. This is
  why the budget is a proxy (D72), not an observer. Observer is for *reacting*, not *controlling*.

---

## Stage 11: Memento + Prototype

### D105. Checkpoints support conversation rewind, file rewind, save/resume and fork
**Status:** accepted
- A run stopped by a budget can resume from its autosaved checkpoint in a new process.
  It continues with the next tool call and doesn't repeat model calls already made.

### D106. Checkpoints are JSON; `raw` is stored via `model_dump()`
**Status:** accepted; live replay against Anthropic unverified
- Anthropic's SDK blocks are dumped with `model_dump(mode="json", exclude_none=True)`, and the
  adapter replays the loaded dicts unchanged (tested offline with real `TextBlock` and
  `ToolUseBlock` objects).
- `exclude_none` avoids sending `null` for optional fields the API may not expect.
- **Unverified:** a resumed Claude run with thinking blocks is tested offline only, not
  against the real API.

### D107. A fork copies the conversation and shares everything else unless overridden
**Status:** accepted
- It warns when the fork shares the original's Toolbox (same workspace, same undo history).

### D108. The memento is a transparent frozen dataclass, not an opaque object
**Status:** accepted
- GoF's Memento is *opaque*: only the originator can read it. Here, serialization needs
  the fields, and Python can't enforce privacy anyway. The intent survives as a convention:
  only `Agent` builds and restores checkpoints, and everyone else just holds them.

### D109. Deep copies on capture *and* on restore
**Status:** accepted
- Capture copies, so later changes to the agent don't alter the checkpoint. Restore copies,
  so changes after restoring don't alter it either, and the same checkpoint can be restored
  many times (both tested). The cost is two copies of the conversation per round trip.

### D110. Lifecycle states serialize themselves
**Status:** accepted
- Each state's `snapshot()` returns only its own data (`ActingOnTools` → its pending calls,
  `Done` → the answer). `from_snapshot()` rebuilds it, so a run can resume with tool calls
  still pending. `from_snapshot` is a small `if` chain; a registry like stage 3's would be the
  next step if states multiply.

### D111. A `ToolMark` names its Toolbox; a foreign mark restores the conversation only
**Status:** accepted
- Each Toolbox has a random `id`. A checkpoint from another Toolbox (a fork, or a file
  loaded in a new process) can't safely rewind files: its history positions refer to commands
  this Toolbox never ran. `restore()` warns and restores just the conversation.
- **Consequence:** resuming from disk should pass `files=False`, which the example does.
  Persisting the command history (D40) would be needed to rewind files across processes.

### D112. File rewind checks for irreversible actions before undoing anything
**Status:** accepted, with a known gap
- `Toolbox.rewind_to()` scans the range first, and `Agent.restore()` rewinds files *before*
  touching the conversation. An irreversible action leaves everything exactly as it was (tested).
- **Gap:** an individual undo can still fail halfway, for example when a file changed since it
  was written (D35). Then earlier undos have already happened. True all-or-nothing would need
  a transaction or a redo log.

### D113. Rewound commands stay in the history, marked undone
**Status:** accepted
- The history is an audit log: "written, then rewound" is more truthful than silently deleting
  the record. Later marks still work because positions only grow.

### D114. Atomic saves and a format version
**Status:** accepted
- `save()` writes to a temporary file and renames it, so a crash mid-write never leaves half a
  checkpoint. A `version` field lets future formats be detected instead of misread.

### D115. `fork()` uses `copy.copy(self)`, so a fork of a subclass is that subclass
**Status:** accepted
- This is Prototype's real advantage over calling a constructor: the copy keeps the original's
  concrete class and configuration without the caller knowing either (tested with `Shouty`).
- Overrides are limited to known attributes, so `fork(model=...)` raises instead of silently
  adding an attribute nobody reads.
- **Shared by default:** the provider, and with it any `UsageTracker` or `CircuitBreaker`
  inside. A fork's spend counts against the same budget, which is usually what you want.
- A fork never rewinds the original's files (`restore(files=False)`).

### D116. Autosave is an observer in the example, not an Agent feature
**Status:** accepted
- It subscribes to `StateChanged` and saves after every non-final transition, and it deletes the
  file when the run finishes. The Agent didn't change, which shows patterns composing (Observer
  driving Memento).
- A resumed run emits no `RunStarted`, because it didn't start.

### D117. Checkpoints are taken between steps; resuming re-runs pending tool calls
**Status:** open
- A checkpoint in `ActingOnTools` holds calls that haven't run yet. If a process crashes *while*
  tools are running (after a write, before the next save), resuming runs that write again.
  That's *at-least-once* execution. Exactly-once would need per-call records written before
  and after each tool runs.

### D118. Persisted checkpoints make asynchronous approval possible
**Status:** open (enabler for D91)
- A run could stop in `ActingOnTools` when approval is needed, save, exit, and resume after a
  human approves, even in another process. The missing piece is an `AwaitingApproval` state
  and an approver that says "later" instead of yes or no.

---

## Stage 12: Composite

### D119. A sub-agent is an `AgentTool`, a regular `Tool`
**Status:** accepted
- **Why:** the Toolbox, policies, events and history all work unchanged, because the parent
  can't tell a sub-agent from `add`. That uniformity *is* the Composite pattern: leaves (tools)
  and composites (agents with tools) share one interface, so trees build naturally.
- The parent's context grows only by the sub-agent's final answer.

### D120. Each call runs a fresh copy of a prototype agent
**Status:** accepted
- `copy.copy(prototype)` (stage 11's Prototype) gives the same class and configuration with an
  empty conversation. The prototype itself never runs. Calls can't influence each other, and
  context stays small, which is the main reason harnesses use sub-agents.

### D121. `AgentTool.side_effects` is derived from its sub-agent's tools, recursively
**Status:** accepted
- This is the classic Composite *operation*: a property of the whole computed from its parts.
  A read-only researcher is read-only, so `AllowReadOnly` lets it run without asking.
  A sub-agent that can write needs approval, and that propagates up any depth of tree (tested).

### D122. Sub-agents share the parent's bus; events carry `agent` and `depth`
**Status:** accepted
- The console printer indents nested runs, and the JSONL trace records the tree.

### D123. Agent attribution uses a `ContextVar`, not parameters
**Status:** accepted
- **Problem:** a sub-agent's tool calls go through a Toolbox (often a view of the parent's)
  that doesn't know who's calling. Passing "agent, depth" explicitly would change
  `execute()`, `ToolSet` and every wrapper.
- **Chosen:** each agent enters `agent_scope(name)` for its `start`/`step`/`restore`. A sub-agent
  runs *inside* its parent's tool call, so the innermost scope is always the agent doing the work,
  and the bus tags events from it.
- **Trade-off:** implicit context is invisible in signatures. It works, but nothing in
  `Toolbox.execute()` tells a reader that attribution happens. ContextVars are thread- and
  asyncio-safe, unlike a global.

### D124. Events have `agent`/`depth` fields with defaults, filled in by the bus
**Status:** accepted
- Emitters didn't change, because the bus applies `dataclasses.replace()`. Events emitted outside
  any agent (e.g. a Toolbox used directly) keep `agent=""` and `depth=0`.
- Tests that compared whole events now compare the fields they care about.

### D125. `Tool` attributes are plain annotations, not `ClassVar`
**Status:** accepted
- `AgentTool` sets `name`/`description` per instance and *computes* `side_effects` as a property.
  `ClassVar` told type checkers that wasn't allowed. Simple tools still set them as class attributes.

### D126. When side effects can't be determined, assume there are some
**Status:** accepted
- A cycle (an agent that contains itself) or tools that can't be inspected count as side effects.
  This fails closed, consistent with D37, D48 and D58. A wrong "read-only" would skip approval.

### D127. An `AgentTool` call isn't undoable as a unit
**Status:** open
- A sub-agent's writes are recorded in whichever Toolbox it used. Through a view of the parent's
  Toolbox they're in the parent's history and can be undone one by one. With its own Toolbox,
  they're in that Toolbox's history.
- **Option:** make `AgentTool` reversible by remembering its sub-Toolbox's mark and rewinding to it
  (stage 11's `rewind_to`), so "undo the delegation" becomes one step.

### D128. A depth limit (default 3) stops runaway recursion
**Status:** accepted
- An agent that can call itself would otherwise recurse until the provider budget or Python's stack
  ran out. Past the limit, `run()` raises `RecursionError`, and the Toolbox turns it into error text
  for the model (tested).

### D129. Sub-agent copies share the prototype's provider (and everything shallow)
**Status:** accepted
- One `UsageTracker` counts every model call, the sub-agent's included, so one budget covers
  the whole tree. A breaker or cache inside the provider is shared too.
- `copy.copy` is shallow: the provider, the tools and the bus are shared, while `messages` and `state`
  are replaced on `start()`. A sub-agent with its own Toolbox needs its own prototype configured that way.

### D130. `Toolbox.add()` is public
**Status:** accepted
- Needed so a sub-agent can get a view of the Toolbox that will contain it (create the Toolbox,
  build the view, then add the `AgentTool`). The constructor uses it, so duplicate checks live in one place.

### D131. A sub-agent's stop or failure becomes a tool result for the parent
**Status:** open for trees; teams stop immediately instead (D141)
- If a sub-agent hits the budget, it *returns* `"[stopped: budget] ..."`, which the parent sees as
  the tool's output. The parent then tries its own next call, which the shared budget also refuses.
  It works out, but a `StopRun` inside a sub-agent arguably should stop the whole tree immediately.

### D132. Nested events arrive in post-order
**Status:** accepted
- The sub-agent's `ToolCalled` events arrive *before* the parent's `ToolCalled` for the `AgentTool`
  itself, because the outer call only finishes when the inner run does. Rebuilding the tree from a
  trace needs `depth` plus order. Stage 14's Visitor will walk that tree.

---

## Stage 13: Mediator

### D133. A peer team that talks only through a `Team` mediator
**Status:** accepted
- **Mediator vs Composite (stage 12):** in a tree, a parent *owns* its children and calls them.
  In a team, nobody owns anybody: members only get `send_message`, and the routing graph lives in
  one place. Changing who may talk to whom means editing `routes`, not the agents.
- Nothing earlier in the build forces it, but it covers a real multi-agent shape trees
  can't: equals talking back and forth (review loops, handoffs).

### D134. Each member sees only messages addressed to it
**Status:** accepted
- Contexts stay small and roles stay clean. Only the mediator (`team.log`) sees everything.
- **Cost:** a reviewer doesn't see the original task. See D142.

### D135. Members keep their conversation between turns: `Agent.follow_up()`
**Status:** accepted
- `follow_up(text)` continues a finished run with a new user message, so the writer revises with
  its earlier draft and the feedback in context. `max_steps` applies per turn, and each turn emits
  `RunStarted`.

### D136. Finishing is `approve()`: the result is the last message the finisher received
**Status:** accepted
- **Failure mode:** with `finish(result)`, a reviewer can "approve" by passing its *own* rewrite,
  which may ignore the task's constraints and isn't the writer's work.
- **Rule:** `approve()` takes no text. The team's output is always a teammate's message.
- **Lesson:** when a role matters, enforce it in the mediator's API, not in the prompt.

### D137. Team tools are added by wrapping each member's `ToolSet`, on copies of the agents
**Status:** accepted
- `_MemberTools` adds `send_message`/`approve` and delegates everything else to the member's own
  tools. It's a Decorator over `ToolSet`. The team holds `copy.copy`s of the agents, so the caller's
  agents are never modified (tested).
- Team tools skip the member's policy chain: they only queue a message for the mediator and touch
  nothing outside it.

### D138. Allowed recipients are both a schema `enum` and a server-side check
**Status:** accepted
- The `enum` steers the model toward valid recipients. `_send()` still rejects anything else.
  The schema is a hint and the check is the enforcement, the same defense-in-depth idea as D75.

### D139. A member's turn ends when its own run finishes
**Status:** open
- After `send_message`, the model gets "Message sent" and replies once more before its run ends.
  That's an extra short model call per turn (about two calls per message sent).
- **Alternative:** end the turn as soon as the member sends (a `StopRun`-like signal from the tool),
  which would halve the calls, at the cost of members never sending two messages in one turn.

### D140. Messages are delivered first in, first out; several sends in one turn are all delivered
**Status:** accepted

### D141. A team ends on approval, `max_turns`, a dead end, or a stopped member
**Status:** accepted
- **Dead end:** a member that finishes without sending or approving ends the team with
  `"[stopped: no messages] <its answer>"`.
- **Stopped member** (e.g. the shared budget): the whole team stops at once, unlike stage 12's
  trees (D131), where the parent carries on.

### D142. The mediator shares the team's brief on each member's first turn
**Status:** accepted
- **Failure mode:** with strict isolation (D134), a reviewer can't check "exactly 7 words"
  because it never sees the task. Asking the writer to forward it puts the requirements *inside* the
  draft, and that text can become the approved result.
- **Rule:** a member's first message is prefixed with `Team task: ...`. Sharing the brief is coordination,
  which is the mediator's job, while messages stay private.

### D143. Mechanical requirements belong in code, not in a reviewer's judgment
**Status:** open
- LLMs are unreliable at counting: a reviewer can approve a 6-word draft for a 7-word rule, or flag a
  correct 7-word draft as 8 words.
- **Option:** validators on `approve()`, e.g. `Team(..., validators=[exact_words(7)])`, that reject an
  approval with a concrete reason. Code checks what can be checked, and the LLM judges the rest.

### D144. `MessageRouted` is emitted by the mediator, outside any member's scope
**Status:** accepted
- So it's tagged `agent=""`, or with the enclosing agent if a team runs inside one (e.g. a team behind an
  `AgentTool`). The console shows `── writer → reviewer: ...`.

---

## Stage 14: Visitor

### D145. Classic `accept`/`visit` double dispatch
**Status:** accepted
- **Options:** `node.accept(visitor)` → `visitor.visit_<type>(node)` · `match` statements in plain functions.
- **Why:** it shows the pattern itself. The trade-off is the *expression problem*: a new operation is one
  new class (for example a throwaway visitor written inside a test or to debug one trace), while a new node type touches the base visitor and every visitor that cares.

### D146. Two visitors: `CostSummary` and `HtmlReport`
**Status:** accepted
- The summary's totals equal the run's own usage line, split per agent.
- **Why a tree matters:** when a final answer is wrong (say it claims 4 items where a file has 2),
  walking the trace shows which layer introduced the error: the tool output, the sub-agent's report,
  or the parent's synthesis. A flat log can't attribute it.

### D147. The tree is rebuilt from event *records* (the JSONL format), not from event objects
**Status:** accepted
- **Why:** one input format for files and, later, live streams. A live builder would just turn events
  into the same records the tracer writes.
- **Consequence:** the tracer's record keys are now a contract. Renaming an event field breaks old traces.
  A format version (like checkpoints, D114) would be the next step if traces need to last.

### D148. A nested run attaches to the *next* `ToolCalled` of the run that's open around it
**Status:** accepted, with a known dependency
- Events arrive in post-order (D132), so the builder holds deeper runs as pending until their parent's
  tool call finishes.
- **Relies on sequential tools (D39):** with tools running concurrently, two sub-runs and two tool
  calls could interleave and pair up wrongly. Robust pairing would need `RunStarted` to carry the id of
  the tool call that started it.

### D149. `StateChanged` is left out of the tree
**Status:** accepted
- Runs, model calls and tool calls already tell the story; state changes would double the nodes.

### D150. Team turns are top-level runs, with messages between them
**Status:** accepted
- Each `follow_up` turn is its own `RunNode`. A member's turns aren't grouped under the member, so the
  tree shows the conversation in the order it happened.

### D151. The base visitor walks children by default; overrides must call `super()` to keep walking
**Status:** accepted
- Visitors override only what they need. The risk is that an override that forgets `super()` silently
  skips that subtree, for example missing a sub-agent's costs. `CostSummary.visit_tool` calls it explicitly.

### D152. Visitors accumulate state; results are read after `accept()`
**Status:** accepted
- `CostSummary().by_agent`, `HtmlReport().page()`. Returning values from every `visit_*` would make
  combining results awkward. The cost is one visitor instance per traversal.

### D153. Visitors compose: the HTML report runs a cost summary per run
**Status:** accepted
- Each run's header shows its cost *including sub-agents*. Re-walking each subtree is quadratic for deep
  trees, which is fine at trace sizes. A single pass computing costs bottom-up would scale better.

### D154. The HTML report escapes all trace text
**Status:** accepted
- Tool outputs and model text are untrusted: a file containing `<script>` must not run when you open the
  report (tested). The page is self-contained, with light and dark styles.

### D155. Command line: `python -m miniharness.trace FILE [--html OUT]`
**Status:** accepted

---

## Stage 15: Iterator

### D156. A provider's `stream()` yields `TextDelta`s and ends with one `Completed(response)`
**Status:** accepted
- **Options:** typed chunks ending in `Completed` · a generator that yields strings and *returns* the
  `LLMResponse` · an `on_token` callback on `complete()`.
- **Why:** a plain `for` loop sees everything, including the final response. With the return-value
  version, `for` silently drops the response and only `yield from` gets it. The callback is push
  (Observer), not Iterator.
- **Cost:** consumers `match` on two chunk types. `collect()` drains a stream for callers that only
  want the response.

### D157. `stream()` is optional; `stream_from()` replays `complete()` for providers without one
**Status:** accepted
- The `Provider` protocol still only requires `complete()`, so every existing provider, test fake and
  user-written provider keeps working. `stream_from(provider, ...)` uses `stream()` if it exists,
  otherwise `as_stream(complete())`.
- `stream_from` is a generator, so nothing is called until the first chunk is requested. Lazy
  everywhere: `BudgetGuard` checks and `LazyProvider` builds on first `next()`, not on `stream()`.
- **Revisit when** a type checker should enforce it: a separate `StreamingProvider` protocol.

### D158. Wrappers: a safe default `stream()` via their own `complete()`, plus opt-in overrides
**Status:** accepted
- **Options:** safe default + overrides · forward to `inner.stream()` by default · stream from base
  providers only.
- **Why:** `_Wrapper.stream()` yields `as_stream(self.complete(...))`. A wrapper that knows nothing
  about streaming still applies its behavior and is just not live (tested with a `Shout` wrapper).
  Forwarding by default would have **silently skipped the budget and the usage tracking**: the Decorator
  stack only works if every path goes through every layer.
- All seven wrappers stream live: `UsageTracker` (records at `Completed`), `BudgetGuard` (checks before
  the first token), `Retry`, `FallbackChain`, `CircuitBreaker`, `DiskCache`, `LazyProvider`.
- **Cost:** each wrapper now has two code paths to keep in step.

### D159. Retry and FallbackChain only switch before the first text token
**Status:** open
- The consumer can't un-see tokens. Retrying after "half" was shown would print "halfok" (tested).
- **Consequences:** a `MalformedResponseError` (bad tool JSON) is detected at the end of the stream, so it
  is only retried if the model streamed no text first. A refusal that already streamed text is kept,
  not passed to the backup.
- **Revisit when** this bites: buffer text while the stream might still turn into tool calls, or add a
  "retracted" chunk that tells consumers to discard what they printed.

### D160. A stream that produced output but never completed counts as unknown cost
**Status:** open
- `UsageTracker` records an empty `Usage()` (cost `None`) when a stream breaks or is abandoned after its
  first chunk. Those tokens were generated and billed, but the usage chunk never arrived. With unknown
  spend, `BudgetGuard` fails closed (D48).
- **Example:** `examples/stream.py --max-words 12` stops mid-answer, and the run's total becomes
  "unknown". That's honest, but one Ctrl-C blocks further calls under a budget.
- **Revisit when** that's annoying: look up the real cost afterwards (OpenRouter's generation endpoint
  takes the response id), or estimate it from the streamed text.

### D161. `CircuitBreaker` states expose `admit` / `succeeded` / `failed` instead of `call(fn)`
**Status:** accepted
- `call(fn)` wrapped a function returning a response, which can't cover a stream whose outcome is only
  known after the last chunk. With three hooks, `complete()` and `stream()` share one state machine.
  The existing breaker tests passed unchanged.
- A stream the consumer abandons counts as neither success nor failure (tested).

### D162. A replayed response streams its whole text as one `TextDelta`
**Status:** accepted
- `as_stream()` (used by cache hits, the safe wrapper default and non-streaming providers) yields the
  text at once, then `Completed`. Consumers that only print tokens still show the answer.
  A cache hit therefore prints the full answer at once.

### D163. Generator steps: `iter_step()` yields mid-step and returns the next state
**Status:** accepted
- **Options:** generator steps · a worker thread feeding a queue · yielding only between steps.
- **Shape:** `AgentState.iter_step()` defaults to `return self.step(agent)` (plus an unreachable
  `yield`, which makes it a generator). Only `Thinking` overrides it to yield after each token.
  `step()` drains it, and `drain()` reads the next state from `StopIteration.value`.
- **Why:** live, single-threaded and deterministic (D99). It needs no threads, and `break` needs no
  cancellation protocol.
- **Cost:** the pull view can only interrupt where a generator yields. A sub-agent runs inside the
  parent's tool call, which doesn't yield, so in `iter_run()` its tokens arrive in one batch when the
  tool returns. Push observers see them live (`ConsolePrinter` does, with `--delegate`).

### D164. The agent scope is entered around each resume, never held across a `yield`
**Status:** accepted
- A ContextVar set inside a generator stays set in the *caller's* context while the generator is paused.
  Holding `agent_scope` across a yield would tag the consumer's own code (and anything it emits) as the
  agent. `_iter_step()` re-enters the scope for each `next()` (tested: the loop body sees depth -1).
- This is easy to get wrong, because generators and context managers look like they compose.

### D165. Tokens are `TokenStreamed` events on the bus; `iter_run()` is a pull view of the bus
**Status:** accepted
- **Options:** an event on the bus · tokens only in the iterator.
- **Why:** one event vocabulary. `iter_run()` subscribes a buffer and empties it whenever the agent
  pauses, so pull and push see the same events in the same order (tested with `==`). This closes the
  `on_token` item left open in stage 10.
- `ConsolePrinter` prints tokens inline. `JsonlTracer` skips them unless `tokens=True`, and the trace tree
  ignores them.

### D166. Streaming is opt-in per agent: `Agent(stream=True)`, with a separate `think_stream()` hook
**Status:** open; the Bridge stage didn't trigger it (D201)
- `Thinking` calls `think_stream()` when `agent.stream` is true and `think()` otherwise. `fork(stream=True)`
  is allowed.
- **Risk:** a subclass that overrides only `think()` is bypassed once streaming is on. The alternative is
  defining `think()` as `collect(think_stream())`, which makes the streaming hook the only one.
- **Revisit when** a subclass overrides thinking for real (e.g. stage 16's facade or a Bridge).

### D167. `iter_run()` is lazy, and breaking out leaves the agent at the start of the interrupted step
**Status:** accepted
- Nothing starts until the first `next()`. A `break` mid-stream closes the step generator, which closes
  the provider stream (and its HTTP connection, via the providers' `finally`). The model call isn't
  counted toward `max_steps` (it was, before D250), nothing is appended, and the state is still `thinking`, so `step()` thinks again from the
  same point (tested).
- **Cleanup timing:** after a `break`, CPython closes the generator immediately by reference counting.
  `examples/stream.py` uses `contextlib.closing()` to make that explicit and portable.

### D168. `iter_continue()` drives the agent from its current state
**Status:** accepted
- `follow_up()` and `restore()` move the agent without running it. `iter_continue()` is their pull-based
  counterpart to the `while not agent.done: agent.step()` loop.

### D169. Only text is streamed
**Status:** open
- Tool-call argument fragments are assembled by the adapter and appear only in `Completed`. Reasoning
  tokens (DeepSeek's `delta.reasoning`, Anthropic's thinking blocks) aren't surfaced. `ModelCalled`
  has no time-to-first-token.
- **Revisit when** a UI wants "writing file…" while arguments stream (a `ToolCallDelta` chunk), or
  latency matters (a `first_token_s` field, which changes the trace format, D147).

### D170. Anthropic streams through the SDK's `messages.stream()` helper
**Status:** accepted; unverified against the real API
- The helper assembles tool-use and thinking blocks (with signatures), and `get_final_message()` returns
  the same object `create()` would, so `raw` replay keeps working. Tested with a fake client only.

### D171. How stage 15 touches the earlier open decisions
**Status:** notes
- **D99 (synchronous delivery):** still synchronous. Pull adds natural backpressure: the agent only
  advances when the consumer asks for the next event.
- **D101 (no `RunFailed`):** a pull consumer gets the exception directly from its `for` loop, which is
  better than push, where observers never hear about it. (Since D250 the bus has `RunFailed` too.)
- **D100 (live objects):** `iter_run()` yields the same objects observers get.
- **D39 (sequential tools):** `ActingOnTools` doesn't yield between tools. With concurrent tools, the
  pull view would need a merge point.

### D172. Code after a generator's last `yield` may never run: wrappers act *at* `Completed`, consumers drain to the end
**Status:** accepted
- **Bug:** `Thinking` returned as soon as it saw `Completed`, then closed the stream. `CircuitBreaker.stream()`
  recorded success *after* its loop, so under an agent a success never reset the failure count, and two
  failures with a success between them would have opened the breaker. A regression test reproduces it.
- **Fix, on both sides:** `collect()` and `Thinking` read the stream to its end, and the breaker records
  success when it sees `Completed`, before passing it on. Every other wrapper already did its work
  before yielding `Completed`.
- **Lesson:** with push, the producer decides when it's finished. With pull, the *consumer* does, and it can
  stop at any `yield`. A producer's cleanup belongs in `finally`, and its bookkeeping before the last
  `yield`.

---

## Stage 16: Facade

### D173. The facade is a `Harness` class that owns its subsystems and exposes them
**Status:** accepted
- **Options:** a `Harness` class · a factory function that returns a ready `Agent` · a one-shot
  `miniharness.run("task")` function.
- **Why:** the common case becomes `Harness("openrouter", workspace="ws").run(task)`, and everything
  the facade built stays a public attribute (`agent`, `toolbox`, `stack`, `tracker`, `events`). A
  factory returning only the `Agent` would bury the tracker, the cache and the fallback chain inside
  the wrapper stack (`agent.provider.inner.inner...`). A one-shot function has nothing to follow up
  on, stream from or rewind.
- **API:** `run()`, `follow_up()`, `stream()`, `resume()`, `add_helper()`, `rewind()`, `changes`,
  `cost`, `report()`.
- **Cost:** a second way to build an agent. Bugs can now live in the wiring as well as in the parts.

### D174. Flat keyword arguments with safe defaults; `model` takes a spec or a ready Provider
**Status:** accepted
- **Options:** flat kwargs · a `HarnessConfig` dataclass · a fluent `Harness.builder()`.
- **Why:** the signature documents itself, and the IDE completes it. A fluent builder would repeat
  what kwargs already do, which D21 rejected for `Agent` too. A config dataclass pays off once
  configuration comes from files. Here it only comes from code and CLI flags.
- **One argument, not two:** there's no separate `provider=` argument. `model` accepts either a
  `"provider:model"` string or a `Provider` instance, the same as `build_stack()`. One parameter
  can't be set twice in conflicting ways, and tests pass a `MockProvider` straight in.
- **Cost:** 17 parameters, and the list grows with every feature. **Revisit when** configuration
  needs to be saved, diffed or loaded from TOML. That's when to add the dataclass.

### D175. The provider stack recipe is a public `build_stack()` in `providers/stack.py`
**Status:** accepted; supersedes D54
- **Why now:** D54 said "add a helper once the stack is built in more than one place". The facade
  and `examples/team.py` are those places. Like `default_prompt()` (D26), it's a Director written as a
  function. It knows the D46 order and leaves out the layers that weren't asked for.
- **Returns a `Stack`**, not just the provider. It holds handles to the layers callers read
  afterwards: `tracker` (cost), `cache` (hits/misses), `chain` (fallback failures) and `base`. Without
  them, every caller would walk `.inner` to find the tracker.
- `retries=3` is always applied. `Retry` is the D50 semantic retry, which is cheap and invisible
  when nothing fails.
- **Tested:** the full layer order, the minimal stack, a lazy fallback that's never built, and cache
  hits that don't count against the budget.

### D176. Side effects are denied unless `approve=` is given; the budget and the workspace are opt-out / opt-in
**Status:** accepted
- **Options:** deny by default · ask on the terminal · allow everything.
- **Why:** a library should never call `input()` on its own, because that hangs headless runs (CI, a
  server, a subprocess). `approve=None` (or `False`) means there's no approver, so the policy chain
  (stage 7) denies. `approve=True` allows everything, and a callable decides per call. `hello.py`
  passes its terminal prompt.
- **The other defaults point the same way:** `budget=0.05` (pass `None` to disable), and file tools
  only exist when a `workspace` is given.
- **Effect:** with all defaults, a `write_file` call gets "needs approval and no approver is
  available", and the model can only report that it lacks permission. No file is written.

### D177. The facade shares one bus between the agent, the toolbox and every helper
**Status:** accepted; settles D98 for the facade path
- D98 left the wiring to the caller, and forgetting it silently loses `ToolCalled`. The facade is
  exactly the place that knows all the parts, so it passes one bus to each. `Agent` itself still
  doesn't reach into its tools (D76 stays intact), so D98 stays open for hand-built agents.
- `events=` lets a caller share a bus between several harnesses (or with a `Team`).

### D178. `stream()` turns streaming on for one run and mutes the facade's own console printer
**Status:** accepted
- Whoever iterates `h.stream(task)` is the one displaying the run. If the `ConsolePrinter` kept
  printing, every token would be shown twice. The printer is subscribed through a closure that checks
  a mute flag, so it keeps its place in the subscriber order.
- Both changes are undone in a `finally`, so they're restored after a `break` too (tested). Observers
  subscribed by the caller, such as `trace=` or their own, keep receiving everything.
- **Cost:** it's a little magic. An explicit `console=False` would be more honest, but that would
  make the simplest streaming loop print everything twice.

### D179. With a default budget, breaking out of `stream()` blocks the next model call
**Status:** open; makes D160 more visible
- An abandoned stream records unknown cost (D160), and the budget fails closed on unknown cost (D48).
  Stage 15 only hit this with an explicit `--budget`. Now that every `Harness` has a budget by
  default, any `break` followed by `step()` or `follow_up()` stops with `[stopped: budget]` (tested).
- **Options:** (a) leave it, since it fails safe, and document it; (b) estimate the cost from the
  streamed text; (c) look up the real cost afterwards (OpenRouter's generation endpoint, D160).
- **Revisit when** breaking out of streams becomes a normal use, not an edge case.

### D180. The console printer is on by default
**Status:** accepted
- `Harness().run(task)` shows progress immediately. That's what a learning harness and its examples
  want. **Cost:** a library that prints to stdout by default is unusual, so embedding code passes
  `console=False` (the tests do).

### D181. The facade doesn't load `.env`
**Status:** accepted
- Loading environment files is the application's job. A library that reads `.env` on import or
  construction surprises whoever deploys it. Examples call `load_dotenv()`.
- **Gotcha:** `load_dotenv()` with no arguments searches from the calling *script's* directory,
  not the current directory. A script outside the repo finds no key (`KeyError: 'OPENROUTER_API_KEY'`);
  `load_dotenv(".env")` names the file explicitly.

### D182. Checkpoints: autosave only on the main agent's events; `run()` never resumes silently
**Status:** accepted
- **Failure mode:** an autosave observer that reacts to *every* agent's events breaks with sub-agents. With
  `--delegate --checkpoint`, a helper finishing (`RunFinished(state="done")` at depth 1) deleted the
  main run's checkpoint mid-run, and every helper step re-saves the main agent mid-tool-call. The
  facade's observer ignores events with `depth > 0`.
- `run(task)` always starts fresh. `resume()` finishes the saved run explicitly, and `saved_run`
  shows whether there is one. `hello.py` decides between them (and says so on screen). Silently
  ignoring the `task` argument in favor of a stale file would have been a surprising facade.
- **Example:** `--checkpoint run.json --budget 0.0001` stops after one call and keeps the file. A rerun
  resumes, finishes, and deletes it.

### D183. `policies=` are added before the defaults; `tools=` replaces the default tool set
**Status:** accepted
- The facade's chain is `default_policy(approver)`, and extra policies go in front of it, so
  `MaxCalls("write_file", 5)` (kept in `hello.py`) is checked before `AllowReadOnly`.
- `tools=[...]` replaces `default_tools(workspace)` but still goes into the facade's `Toolbox`, so
  the policy, the history (undo) and the bus still apply. To use a completely custom `ToolSet`, build
  the `Agent` by hand. The facade doesn't hide that path.

### D184. `add_helper()` only makes read-only sub-agents
**Status:** open
- It wraps the stage 12 recipe: an `AgentTool` around an `Agent` that shares the provider (and so
  the budget), the bus and the streaming setting, and sees `ToolboxView.read_only(toolbox)`. In a
  read-only harness the main agent's view is rebuilt, because a view fixes its allow-list when it's
  made (tested).
- **Why read-only only:** a writing helper raises questions the facade shouldn't answer silently,
  such as whose approval applies and whose undo history it uses. **Revisit when** a writing helper is
  actually needed.

### D185. The facade is not a Builder, and it reuses the Director
**Status:** notes
- **Builder** (stage 4) constructs *one complex object* step by step under assembly rules. **Facade**
  gives a *simple interface to a subsystem of many objects* and keeps using them after construction:
  `run()`, `report()`, `rewind()`. `Harness.__init__` does a builder-like job, but its value is the
  narrow API afterwards.
- It calls both Directors: `default_prompt()` (with `instructions=` appended and `date`/`cwd`/
  `workspace` as environment facts) and `build_stack()`. `system_prompt=` replaces the prompt
  entirely.

### D186. `examples/hello.py` maps flags to `Harness`; `team.py` uses `build_stack`; `stream.py` stays hand-wired
**Status:** accepted
- Almost all of `hello.py` is argparse. The prompt also states the workspace, and fallback failures
  are part of `report()`.
- `team.py` now gets `Retry` too, because the recipe always includes it.
- `stream.py` still wires an `Agent` by hand on purpose. It shows the bare Iterator pattern with no
  facade in between, so the parts stay visible somewhere.

### D187. How stage 16 touches the remaining open decisions
**Status:** notes
- **D166 (`think()` bypassed when streaming):** still open. The facade doesn't subclass `Agent`, so it
  never felt the risk. That leaves it to the Bridge stage (agent types × providers).
- **D17 (global provider registry):** untouched. `build_stack()` calls the global `create_provider`.
  That's the bonus Singleton → dependency-injection stage.
- **D160:** more visible now, see D179.

---

## Bonus stage: Bridge

### D188. Two new agent types: `PlannerAgent` and `ReviewerAgent`
**Status:** accepted
- **Options:** Planner + Reviewer · Planner only · a text-protocol ReAct agent · Reviewer only.
- **Why:** a Bridge needs *two* hierarchies that both grow. Until now only the provider side grew
  (OpenRouter, Anthropic, Mock and the wrappers: cache, retry, budget, tracker, fallback, breaker, lazy proxy); the agent side was one class, so `Agent` → `Provider`
  was stage 2's Strategy and nothing more. Two refined abstractions that vary *different ends* of the
  loop (before it: a plan; after it: a review round) show that the abstraction side is a real axis.
  3 agent types × any provider is 3 + N classes, not 3 × N.
- **Why not ReAct:** with native tool calling, ReAct is mostly a prompt (Builder territory, stage 4).
  A text-parsing ReAct agent would re-implement what the adapters already do. It would be the right
  choice for a provider *without* tool support, which this harness doesn't target.
- **Revisit when** a third type is wanted (e.g. a human-in-the-loop agent): it should need nothing
  from the provider side.

### D189. The types extend the loop through two new hooks and a `Planning` state
**Status:** accepted
- **Options:** new hooks (`first_state()`, `after_answer()`) + a `Planning` state · override the
  existing hooks only (`initial_messages()` makes the plan call, `finish()` the review call) ·
  composition (`Agent(provider, style=Planner())`).
- **Why:** an extra model call made inside `initial_messages()` would run before `RunStarted`,
  never stream, never emit `ModelCalled` (so the trace's cost summary under-counts it) and not count
  toward `max_steps`. As a state, planning is a `step()` like any other: it streams, it's traced,
  and it checkpoints (`{"name": "planning"}` restores to `Planning()`).
- **Composition was rejected** because it turns the abstraction side into a second Strategy on one
  class. Every hook would have to be forwarded, and GoF's abstraction side is a class hierarchy.
  It *would* win if agent types needed to be combined (a planner that also reviews): with
  subclasses that's a third class or multiple inheritance. **Revisit when** a combination is wanted.
- `after_answer()` defaults to `Done(self.finish(response))`, so `finish()` keeps working for
  subclasses that override it (the existing tests cover this).

### D190. The implementor interface is the `Provider` protocol, unchanged
**Status:** accepted
- **Options:** `Provider` as-is (`complete()` required, `stream()` optional via `stream_from()`) ·
  a narrower text-in/text-out protocol for side calls · `stream()` in the protocol.
- **Why:** the Bridge's implementor is the *primitive* interface the abstraction builds on. `complete()`
  is exactly that, and every wrapper and provider already implements it. A narrower protocol
  would need implementing by all of them and would skip usage and cost reporting. Making `stream()`
  mandatory would reverse D157 and burden every test double.
- **Note:** the implementor side needs **no new code** for this stage. Every concrete
  implementor (wrappers included) works with the new agent types unchanged, which is the whole
  promise of the pattern. The parametrized test runs 3 agent types × 4 providers (Mock, OpenRouter
  and Anthropic over fake SDK clients, a wrapped Mock).
- **Leak:** a planning call is a `complete(messages, tools={})`. Whether "no tools" is valid at that
  point is provider knowledge (Anthropic rejects tool blocks without tool definitions), so planning
  only happens at the start, where the conversation has no tool blocks yet (D194).

### D191. `Harness(agent_type=PlannerAgent)`: the class is the factory
**Status:** accepted
- **Options:** an `agent_type=` class argument · string names through a registry
  (`agent="planner"`) · examples only.
- **Why:** a string registry would mirror `create_provider("provider:model")`, but it adds a second
  global registry right before the stage about removing them (D17). The class already is a factory
  and can be a user's own subclass. `examples/hello.py` maps `--agent tool-use|planner|reviewer` to a
  class in a dict, which is where strings belong: at the edge.
- `model` and `agent_type` are independent arguments. That's the Bridge as seen from the facade.

### D192. One `model_call()` helper for every state that calls the model
**Status:** accepted
- `Thinking` and `Planning` both go through `lifecycle.model_call(agent, messages, tools=None)`. It
  checks `max_steps`, counts the call, streams (pausing at each token) when the agent streams, and
  emits `ModelCalled`. `tools=None` goes through the `think`/`think_stream` hooks; a dict asks the
  provider directly with exactly those tools.
- **Why:** without it, every new model-calling state would copy the bookkeeping, and the first one to
  forget `ModelCalled` would silently vanish from traces. This is the Bridge's "abstraction
  operations implemented in terms of implementor primitives", written once.
- **Cost:** side calls skip the `think` hooks, so a subclass that overrides `think()` (e.g. to log)
  doesn't see the planning call. **Revisit when** a subclass needs to intercept *every* model call.

### D193. The plan request is shown to the model but not kept
**Status:** accepted
- The planning call sees the conversation plus a "write a numbered plan" request. The conversation
  then gets the plan (assistant) and "now carry out the plan" (user). Roles stay strictly
  alternating (system, user, assistant, user), which every provider accepts, and the plan stays in
  context for every later step. **Tested** on the Anthropic wire format.
- **Cost:** the stored history reads as if the model planned unprompted.

### D194. The planning call gets no tools; the request names them; tool calls in a plan are dropped
**Status:** accepted
- The `Provider` protocol has no `tool_choice`, so "no tools" is the only way to stop the model from acting
  during planning. To plan *with* the tools, the request lists their names and descriptions.
- If a provider makes tool calls anyway, the plan is stored as a fresh text-only message (no
  `tool_calls`, no `raw`), so no unanswered tool call is replayed later (tested).
- **Typical run:** the model writes a numbered plan naming the tools it will use (`multiply`, `add`),
  then executes it in the next call.

### D195. A review round is one more pass of the normal loop, with tools
**Status:** accepted
- **Options:** one round (append a review request, go back to `Thinking`) · two calls (critique
  without tools, then revise) · a separate `Reviewing` state.
- **Why:** the revision may need tools to check a claim or fix a file, and the loop already knows how
  to use them. No new state is needed: `after_answer()` appends the request and returns `Thinking()`.
- **Cost:** the critique isn't a separate artifact; the model is asked to reply with only the final
  answer. **Revisit when** the critique itself is wanted (e.g. to show it, or to stop on "approved").

### D196. Whether a turn was reviewed is read from the conversation
**Status:** accepted
- `ReviewerAgent` reviews once per turn: if the last user message is the review request, the turn was
  reviewed. No counter on the agent, so `checkpoint()`, `restore()` and `fork()` need no changes
  (tested: a fork restored mid-review doesn't review twice). Each `follow_up()` turn is reviewed again.
- Only answers with `stop_reason == "end"` are reviewed; a refusal or a `max_tokens` cut-off
  finishes as before.
- **Cost:** a user who types the exact review request would skip the review. Unlikely enough.

### D197. The reviewer reviews with the same provider
**Status:** open
- **Limit:** asked to check an unverified factual claim with no tool to verify it, a model can only
  hedge, not correct. A model reviewing itself shares its own blind spots.
- A second provider for the critic (`ReviewerAgent(provider, critic=strong_model)`) would be a
  second implementor reference: the abstraction side would then hold two implementors. Easy to add,
  but it's the "per-request model choice" roadmap item, not this stage.
- **Revisit when** the Strategy part 2 stage (cheap vs strong model per request).

### D198. What was already Strategy, and what made it a Bridge
**Status:** notes
- Before this stage, `Agent(provider)` was a Bridge *in shape* (abstraction holds an implementor
  by composition) but Strategy *in intent*: one context class, interchangeable algorithms for one
  step. GoF's Bridge is designed up front so that two hierarchies can grow independently; Strategy
  lets one object swap one behavior. The code that differs is only `agent_types.py`, two hooks and
  one state.
- **Cost of the abstraction side:** a simple tool task takes about 2 / 3 / 4 model calls as `Agent` /
  `PlannerAgent` / `ReviewerAgent`, and cost grows with it. Planning and reviewing don't pay for
  trivial tasks.

### D199. `add_helper()` sub-agents stay plain `Agent`s
**Status:** accepted
- `agent_type=` applies to the main agent only. A planning or reviewing helper doubles the helper's
  calls inside every delegation, which nobody asked for. D184 (read-only helpers) is unchanged.
- **Revisit when** a helper type is wanted: `add_helper(..., agent_type=)` is a one-line change.

### D200. `examples/bridge.py` runs the grid
**Status:** accepted
- Each agent type × each `-m` model, through `Harness`, with a report per cell. A failing cell (e.g.
  a missing API key) is reported and the grid carries on. `hello.py` gains `--agent`.

### D201. How the Bridge stage touches the open decisions
**Status:** notes
- **D166 (`think()` bypassed when streaming):** still open. The two new agent types didn't override
  thinking at all, they added *phases*, so the risk never came up. It's now narrower: side calls
  bypass `think()` in both modes (D192).
- **Anthropic:** the wire format of a planning run (no `tools` on the first request, alternating
  roles) is covered by fake-client tests.
- **D17 (global provider registry) and D98 (bus wiring for a hand-built `Agent`):** untouched; they're
  the Singleton → dependency injection stage.

---

## Bonus stage: Singleton → dependency injection

### D202. The textbook Singleton lives in a test file as a specimen; the library never ships it
**Status:** accepted
- **Options:** a specimen in `tests/test_singleton.py` next to the DI version · straight to DI with the
  Singleton only as a snippet in `PATTERNS.md` · two commits (a real `__new__` Singleton first, then
  the refactor).
- **Why:** "naive first" says feel the smell before the fix, but the smell is already present in the
  code (D17: tests monkeypatching `_REGISTRY`). Shipping a Singleton only to remove it in the next
  commit would be ceremony. The specimen *runs*: it shows one instance, a "fresh" object that isn't
  fresh, state leaking from one test into the next, the reset fixture every test needs, and a
  dependency that no signature mentions. The DI tests sit right below it, written as the same scenarios.
- **Lesson inside the specimen:** `__init__` still runs on every `SingletonRegistry()` call, so a
  Singleton's `__init__` must not initialize anything (or it wipes the shared state each time).
- **Revisit when:** never in the library. A real need for "exactly one" (one process-wide connection
  pool, one rate limiter shared by every provider) would still be one *instance* created at startup
  and injected, not a class that enforces it.

### D203. A plain `ProviderRegistry` class, one default instance, and `registry=` wherever specs are resolved
**Status:** accepted; supersedes D17
- **Options:** default instance + injectable · no global at all (`builtin_registry()` builds a fresh
  one, no decorator) · an ambient `ContextVar` (`with use_registry(r):`).
- **Shape:** `ProviderRegistry` has `add()`, `register()` (the decorator form), `create()`, `names()`,
  `copy()` and `in`. The built-ins register into `default_registry`. `create_provider`,
  `register_provider` and `available_providers` are now one-line delegates to it, so no caller
  changed. `build_stack(registry=)`, `lazy_provider(registry=)` and `Harness(registry=)` take another
  one. Every test that monkeypatched the registry now builds or copies its own (no `monkeypatch` left
  for it in the suite).
- **Honest part:** `default_registry` is still a module-level, mutable object. What changed is the
  *dependency direction*: before, every caller reached for the global and couldn't be given anything
  else. Now the global is just the default argument. Singleton is "one instance, globally reachable,
  *enforced*"; this is "one instance by convention, passed in when it matters". Registering into the
  default from a test would still leak, and nothing forbids it; `copy()` makes it unnecessary.
- **Why not "no global":** it reverses D12 (self-registration) and makes `create_provider` build a
  registry on every call, for purity no caller asked for.
- **Why not a ContextVar:** it hides the dependency again, just scoped. It's the right tool for
  *per-execution* facts (D210), not for configuration that a constructor could take.
- **Revisit when:** providers come from plugins (entry points, D16). A plugin loader would then
  return a registry instead of mutating the default.

### D204. An `Agent` wires the Toolbox it builds; an injected Toolbox stays as its builder wired it
**Status:** accepted; settles D98
- **Options:** wire what it builds · also fill in a missing bus on an injected Toolbox · leave open.
- **Rule:** *whoever creates an object wires it.* With `tools=None` the Agent creates the default
  Toolbox itself, so it passes its own bus, and `ToolCalled` arrives (before, it was silently lost on
  exactly the shortest path, `Agent(provider)`). An injected Toolbox was built by the caller, who is
  the composition root for it. Filling in its bus would mutate an object the Agent was only handed
  (against D76) and pick a winner when two agents share one Toolbox.
- **Example:** `Agent(create_provider("openrouter")).run("What is 19 * 21?")` reports
  `ToolCalled(multiply → 399)` on `agent.events`.
- **Edge:** `agent.fork(events=other_bus)` shares the original's default Toolbox (and warns, D107), so
  the fork's tool calls still report to the *original's* bus. Pass `tools=` too, as the warning says.
- **Revisit when:** someone hand-wires a Toolbox, forgets the bus and loses events: then a warning
  for an injected Toolbox without a bus is the next step, not auto-wiring.

### D205. `registry=None` means the default, resolved when the call is made; `lazy_provider` resolves at creation
**Status:** accepted
- `resolve(registry)` turns `None` into `default_registry` inside the function, instead of
  `registry=default_registry` as the parameter default. Same result today; the `None` form is the
  Python convention for mutable defaults and keeps signatures from importing an object.
- `lazy_provider` picks its registry when the proxy is *created*, not at first use: the spec means
  what it meant where it was written. A late lookup would make "which provider is this?" depend on
  what happened between construction and the first call, the kind of action at a distance this stage
  removes. `build_stack` resolves once and uses the same registry for `model` and `fallback`.
- **Cost:** a registry copied after the lazy provider was made isn't seen by it. That's the point.

### D206. `@register_provider` targets only the default; another registry uses its own `@mine.register(...)`
**Status:** accepted
- **Options:** `register_provider(name, registry=None)` · the method on the instance.
- **Why:** one obvious spelling per target. The decorator on the instance reads as what it does
  (`@mine.register("echo")`), and the module-level function stays the import-time convenience for
  the built-ins (D12, D16).

### D207. `copy()` is a shallow snapshot, not a parent chain
**Status:** accepted
- **Options:** `copy()` (independent dict of the same factories) · a child registry that falls back
  to a parent (`ChainMap`-style) · subclassing.
- **Why:** both sides stay independent: registering in the copy never reaches the default, and
  registering in the default after the copy never reaches the copy (tested both ways). A parent
  chain would leak the second direction and make lookups depend on the parent's later state.
- **Revisit when:** providers get registered *after* applications have taken copies (lazy plugin
  loading). Then a chain, or copying later, would be needed.

### D208. A factory is any callable, not only a provider class
**Status:** accepted
- `ProviderRegistry({"scripted": lambda model="s": MockProvider([...], model=model)})` works, so an
  alias such as `cheap` → OpenRouter with a default model is three lines. Tests use
  it to give a name-built provider scripted responses, which also works around D20 (a factory-built
  mock has no script) without changing `MockProvider`.
- **Cost:** D19 is unchanged (kwargs untyped), and a lambda's default `model` is invisible to `names()`.

### D209. D18 stays (duplicates raise); deliberate replacement is now "use a different registry"
**Status:** accepted; eases D18's cost
- D18's cost was "you can't replace a built-in without `replace=True`". With injection you don't
  mutate the shared registry at all: build `ProviderRegistry({"openrouter": PatchedOpenRouter, ...})`
  and pass it. No `remove()` or `replace=` was added; a registry is only ever added to.

### D210. The `agent_scope` ContextVar stays: per-execution state, not a singleton
**Status:** notes
- `events._scope` is module-level too, but it holds *where execution currently is* (which agent,
  how deep), not shared configuration. Each thread and asyncio task sees its own value, `with`
  resets it on exit, and nothing can configure it from outside, so there's nothing to inject. The
  alternative, passing `(agent, depth)` through every tool call, would thread an execution detail
  through tools that don't care (stage 12's reason for it).
- **Rule of thumb:** inject *what an object needs to do its job* (registry, provider, bus, tools).
  Use a ContextVar for *facts about the current call stack* (who is running, a request id, a trace
  span), the way `logging`, OpenTelemetry's current span and `decimal`'s context do.
- **Remaining module-level state, audited:** `PRICES_PER_MTOK`, `_HEADINGS`, `_STOP_REASONS` and
  `_NUMBER_PAIR` are constant tables (mutable dicts by type, never mutated; D52 already tracks the
  prices). `os.environ` is read by provider constructors for API keys: ambient config, but already
  bypassable by injecting `client=` (D5). The disk cache is external state chosen by an injected path.
  No other singleton remains.

### D211. How this stage touches the open decisions
**Status:** notes
- **D17:** superseded by D203. **D98:** settled by D204 (and D177 for the facade). **D18:** eased by
  D209. **D12/D16:** unchanged; the built-ins still self-register at import, into the default.
- Nothing in this stage is provider-specific: the registry hands each class the same kwargs as
  before, covered by `test_kwargs_pass_through_to_the_constructor`.
- **Behavior to expect:** an injected copy with a `cheap` alias works, and a lazy fallback on it stays
  unbuilt until needed; `Harness("cheap")` *without* `registry=` fails at startup with
  "Unknown provider 'cheap'"; the default registry is unchanged afterwards.

### D212. Crediting refactoring.guru
**Status:** accepted
- **Why:** the pattern catalogue follows refactoring.guru, whose
  [Content Usage Policy](https://refactoring.guru/content-usage-policy) allows linking and
  original writing about the patterns, not copying.
- **Rule:** nothing in the repo copies the site's text, code examples or illustrations; the book and
  docs are original prose. Every chapter links its pattern name to the catalogue page (chapter 3's
  Factory goes to the factory comparison page, since the registry is a simple factory rather than
  Factory Method), and the README's Credits section states the policy's limits.
- **Revisit:** if a quote or illustration is ever added, link that specific page next to it.

---

## Corrections and hardening

### D213. Fixes from a full review of the code and the docs
**Status:** accepted; the lost cost of a skipped refusal is closed by D242
- **Overloaded Anthropic API wasn't transient.** The SDK raises `OverloadedError` for 529, and it is
  *not* a subclass of `InternalServerError`, so the comment "5xx, including overloaded" was wrong and an
  overloaded API neither fell back nor tripped the breaker. `transient_errors()` now lists it. **Still
  open:** an error that arrives *inside* an Anthropic stream is a plain `APIStatusError` (the HTTP status
  was 200), so it isn't treated as transient.
- **D66, and its malformed-reply twin.** A refusal or a malformed reply that `FallbackChain` skipped was
  billed but never reached the `UsageTracker` around the chain, so the budget under-counted. **Options:**
  a tracker inside every link (but `BudgetGuard` reads one tracker, D47) · the chain calls back into the
  tracker (wiring after construction) · the chain adds the skipped links' usage to the answer it
  returns. **Chosen:** the last one. A chain call's usage now means "everything this request was billed",
  and the error the chain gives up with carries it too when it's a `MalformedResponseError`.
  **Costs:** tokens from different models are summed into one `Usage`, and the call count still counts
  requests, not attempts (as before). If the backup then fails with an error that can't carry usage (an
  outage), the cost of a skipped refusal is still lost.
- **`Team.run()` twice returned the first run's result.** `_result`, the outbox and the last-received
  messages were never reset. Each run now resets them and the log, and shares the new brief on every
  member's first turn *of that run*. Members keep their conversations across runs, like `follow_up()`.
- **A team member shared the caller's `messages` list** (`copy.copy` is shallow), so a team built from an
  agent that had already run appended to the caller's conversation, breaking D137's promise. The copy
  now gets its own list.
- **`examples/bridge.py`** built each `Harness` outside its `try`, so a missing key crashed the whole
  grid, contrary to D200. Construction is inside the `try` now.
- **OpenAI-compatible `finish_reason="content_filter"`** is now `"refusal"`, not `"end"`, so a fallback
  chain can pass it on (D64).
- **Docstrings:** `Harness.rewind()` and `Toolbox.undo_all()` said they undo everything; both stop with
  `IrreversibleError` at a change that can't be undone (D34).
- **Tests added:** every fix above has a regression test, plus `report()` with cache and fallback together
  (the D103 path, untested until now) and a stopped run's checkpoint round trip.
- **Docs:** an empty `ANTHROPIC_API_KEY` only shadows the profile in some tools (the `ant` CLI), not
  in the Python SDK this project pins; the budget belongs to a `Harness`, not to one run.

### D214. Hardening from a security audit
**Status:** accepted
- **Audit:** the whole repo, not just a diff. No high- or medium-severity issue: the workspace sandbox
  (D31) catches `..`, absolute paths and symlinks; there is no shell tool; side effects are
  denied without an approver; checkpoints are JSON; secrets come from the environment and none are in
  the git history. Two low-severity gaps were fixed:
- **The pickle cache could sit inside the workspace.** `DiskCache` unpickles on a hit, and protocol-0
  pickle is plain ASCII, so `write_file` could plant one. `Harness(workspace=".", cache=True)` put
  `.cache/llm` right inside the agent's reach. Exploiting it also needed an approved write and the
  exact SHA-256 key of a later request, so it was hard, not impossible. **Options:** reject the
  overlap in `Harness` · make `DiskCache` itself check (but it doesn't know the workspace) · switch the
  cache to JSON (removes the risk, but every response type would need a serializer, like checkpoints).
  **Chosen:** `Harness` raises `ValueError` before it creates anything, comparing resolved paths so a
  symlink can't hide the overlap. **Costs:** only the facade checks; `build_stack(cache=...)` with
  hand-built file tools is the caller's responsibility, as `DiskCache`'s docstring says. JSON stays the fix if the
  cache ever stops being development-only.
- **`HtmlReport` didn't escape a run's state.** The only trace field written into the page raw, in a
  `class` attribute and in the text. The harness only writes `done`/`stopped`, so only a hand-crafted
  trace file could inject; now it goes through `_e()` like everything else.
- **Left as is** (both fixed later, in D241 and D244): `ConsolePrinter` prints model and tool text without stripping terminal escape
  sequences (lines are already cut to 80 characters and modern terminals limit the damage); a tool call
  whose arguments are JSON but not an object crashes `Team` instead of becoming an error message
  (robustness, not security).
- **Tests added:** a cache inside the workspace, the default cache with `workspace="."`, a symlink into
  the workspace, a cache beside it (allowed), and a crafted trace's state.

---

### D250. A step that raises emits `RunFailed`, and the agent can start again
**Status:** accepted; closes D101
- **Failure mode:** any exception (a network error, `max_steps`) left the agent in `Thinking` for good. The
  next `run()` raised "already running", so one failed call made a `Harness` unusable, and observers never
  heard that the run had ended.
- **Options:** a terminal `Failed` state (consistent with `Stopped`, but the failed step can't be retried
  and autosave would have to special-case it) · swallow the error into the answer (changes what callers
  see, D90) · keep the state, remember the error and announce it.
- **Chosen:** the last one. The exception still reaches the caller. The agent goes back to how it was before
  the step (state, messages and model-call count), so `step()`, `run_to_end()` or `Harness.resume()` retries
  it, while `start()` is allowed to give up on it (`agent.failure` is set). A *healthy* unfinished run still
  refuses `start()`.
- **Why undo the messages too:** if `finish()` raises, the reply is already in the conversation. A retry
  would then ask the model to answer its own answer, which some providers reject.
- **Follow-ups:** `follow_up()` after a failed follow-up drops that turn and continues from the last finished
  one, so a network error doesn't cost a `Harness` user or a team member the conversation so far. Files the
  dropped turn changed stay changed (rewinding them silently would be worse), and the model isn't told.
- **Leaving an `iter_run()` loop early** counts as cutting the step short, so the agent can be stepped on or
  started again. It isn't announced as a failure. It takes effect when the iterator is closed (D167).
- **Retries aren't limited by `max_steps`:** a failed step gives its count back, so a caller that retries in a
  loop needs its own limit. The budget still counts every call that was billed.
- **What the event says:** the error's type and text, minus the parts of a URL that can hold an API key: its
  query, its fragment and its user info. Failed tool calls and the fallback chain's notes go through the same
  filter (`describe_error`). When it isn't clear where the user info ends, the whole URL goes.
- **The filter is best effort:** a secret elsewhere in the text, after a space inside a URL, in user info
  without a scheme (`user:password@host`), or in a `#/path` under a name that doesn't look like a key's is
  still saved. A trace stays private data (D243).
- **`BaseException`, not `Exception`:** Ctrl-C ends a step like any error does, and it is re-raised.
- **Costs:** "failed" is a flag next to the state, not a state. Retrying a step that failed halfway through
  its tool calls runs the earlier calls again (at-least-once, as in D117).
- **Also:** `run_to_end()` replaces four copies of "step until done". A missing folder for `trace=` or
  `checkpoint=` is created up front; before, every event only produced a warning (D95) and nothing was saved.

### D251. A reply cut off mid tool call is kept without the call
**Status:** accepted
- **Failure mode:** a reply that stops at `max_tokens` can hold a `tool_use` block. The turn ends there, so
  the call never runs, but it stayed in the conversation. Providers require a result for every call, so the
  next `follow_up()` sent a conversation they reject.
- **Chosen:** `Thinking` keeps only the text (or a short note, since an empty reply isn't valid either).
  `raw` is dropped too, because it holds the same block. `Planning` already did this for its plan.
- **Alternatives:** answer the call with an error result (invents a tool turn that never happened) · run it
  anyway (its arguments may be cut off).

### D252. The trace builder uses `depth` to survive missing starts and ends
**Status:** accepted; extends D148
- **Failure modes:** a sub-agent that raised never closed, so the rest of its *parent's* run was attached to
  it and disappeared from the report. A resumed run emits no `RunStarted` (D116), so a trace started
  at the resume showed zero calls and zero cost.
- **Chosen:** an event at some depth closes every deeper run. Events without an open run start one with the
  task `(resumed)`. A sub-run whose tool call never came moves to the top level, so its cost still counts.
  After `RunFailed` the run stays open, because a retry continues it. An event from outside any agent
  (`agent=""`, such as a team's next message) never joins a failed run.
- **Matching:** an event belongs to the open run with its depth *and* agent name, so two agents that take
  turns on one bus stay apart. If there's no such run, it starts its own `(resumed)` one.
- **Resuming into the same file:** a run that starts again ends the same agent's last one. A
  sub-run that never said how it ended was cut short by a kill, so it isn't billed to the retried tool call.
  Two different agents with the same name can't be told apart.
  A tool that leaves one sub-agent's `iter_run()` early and then runs another looks like such a kill, so the
  first one moves to the top level too.
  Traces written before `RunFailed` existed are read the same way.
- **Unchanged:** pairing still relies on sub-agents running one at a time (D148, D216).

### D253. Optional capabilities are named protocols, and mypy is strict
**Status:** accepted
- **Context:** `stream()`, `execute_all()` and `mark()`/`rewind_to()` were found with `hasattr` and
  `getattr`. That worked, but nothing in the code listed them, and the type checker saw `Any`.
- **Chosen:** `StreamingProvider`, `BatchToolSet` and `RewindableToolSet`, still structural: a class
  implements one by having the methods, without importing or registering anything. The required protocols
  stay as small as before (D157). `can_stream()`, `can_batch()` and `can_rewind()` are typed `getattr` checks.
- **Rejected:** `isinstance` with `@runtime_checkable`. Since Python 3.12 it ignores `__getattr__`, so a
  proxy that delegates that way would silently lose undo, batching or streaming.
- **Limit:** the checks only see that the names exist, not their signatures. mypy checks those.
- **Strict:** `strict = true` replaces the three separate flags. It found that `Planning` calls hooks a
  plain `Agent` doesn't have, so restoring a planner's checkpoint into another agent type died with an
  `AttributeError`. It is a clear `TypeError` now.

## Bonus stage: Concurrent tools

### D215. Consecutive read-only calls run together; a call with side effects runs alone
**Status:** accepted; supersedes D39
- **Context:** a model often asks for several tools in one turn (read three files, then answer). Run
  one after another, the turn takes as long as all of them added up. D39 kept them sequential because
  a model can send `write_file` and `read_file` of the same path in one turn, which would race.
- **Options:** consecutive read-only calls together, side effects as barriers · every call at once ·
  a new per-tool opt-in flag (`parallel_safe = False` by default).
- **Chosen:** the calls are cut into groups in the model's order. A run of consecutive read-only calls
  is one group; each call with side effects is a group of its own. Groups run one after another.
  `[read a, read b, write c, read c]` is `{read a, read b}`, then `{write c}`, then `{read c}`, so
  `read c` always sees the write, as it did before.
- **Why:** it reuses `side_effects`, the flag every tool already sets correctly (the default policy
  and undo depend on it). "Everything at once" brings D39's race back. An opt-in flag is the most
  precise, but nothing gets faster until every tool author opts in.
- **Costs:** two reads on either side of a write don't merge, even when they touch other files: the
  harness can't tell which paths a call touches. A read-only tool that isn't thread-safe needs the
  opt-out of D216.

### D216. Leaf tools only: `AgentTool` stays sequential, through a `thread_safe` flag
**Status:** accepted; parallel sub-agents are the logged next step
- **Options:** leaf tools first · sub-agents (read-only helpers) in parallel too.
- **Why leaf tools first:** two sub-agents running at once would put two runs' events on one bus at
  the same time. The trace builder pairs a nested run with the parent's *next* `ToolCalled` (D148), so
  interleaved runs would pair up wrongly. Doing it right needs a run id on every event and a
  parent-call id on `RunStarted`, which changes the trace format (D147). The shared provider stack
  isn't thread-safe either: `LazyProvider` could build twice (D78), the breaker's half-open state could
  let several trials through (D87), and `BudgetGuard` checks the spend and then calls, so two runs
  could both pass the check and overspend together. That's roughly three times the work, and leaf
  tools already show which earlier decisions depend on running one at a time.
- **The flag:** `Tool.thread_safe = True` by default; `AgentTool` sets it to `False`. A call joins a
  parallel group only if its tool has no side effects *and* is thread-safe. An `isinstance(tool,
  AgentTool)` check in the Toolbox would have worked too, but a flag also lets a read-only tool that
  holds shared state (a client without a lock) opt out.
- **Revisit when** parallel helpers are wanted: run ids on events, id-based trace pairing, and locks
  in `LazyProvider`, `CircuitBreaker` and `BudgetGuard`.

### D217. Threads, not asyncio
**Status:** accepted
- **Options:** a `ThreadPoolExecutor` in the Toolbox · asyncio (`async def` tools and an event loop).
- **Why:** every tool, provider and `Agent.step()` is synchronous. Asyncio would mean `async def` all
  the way up, or `asyncio.to_thread()` around each synchronous tool, which is a thread pool with an
  event loop on top. The tools worth overlapping wait on I/O (files, HTTP), and Python releases the GIL
  while waiting, so threads give a real speedup for them. CPU-bound tools (`add`) gain nothing, but
  they're fast anyway.
- **Revisit when** tools or providers become async for another reason (streaming several model calls
  at once, for example).

### D218. A group's `ToolCalled` events are emitted after the group finishes, in the model's order
**Status:** accepted
- **Options:** in the model's call order, after the group · live, as each call finishes.
- **Why:** event order stays deterministic, so traces from two runs compare line by line and the
  existing tests keep their meaning. Handlers are only ever called from the agent's own thread, so the
  `EventBus`, the console printer and the JSONL tracer need no locks (D99 stays true).
- **Costs:** a slow call delays the events of the fast ones in its group. A console watching a long
  read sees nothing until the whole group is done.
- **Revisit when** there's a live UI that should show each result the moment it arrives. That would
  need a lock in `EventBus.emit()` and observers that don't assume an order.

### D219. Policies decide each group's calls in order, on the calling thread, before the group runs
**Status:** accepted
- **Why:** a policy chain is stateful (`MaxCalls` counts) and an approver may ask a human with
  `input()`. Deciding in the worker threads would race the counter and ask questions in random order
  from random threads. Deciding per *group*, not for the whole turn at once, keeps today's timing for
  side effects: a write's approval is asked right before it runs, after the reads before it finished.
- Unknown and denied calls never reach a worker; their outputs are ready before the group starts.

### D220. Each worker runs in a copy of the caller's context
**Status:** accepted
- **Trap:** a `ContextVar` (`agent_scope`, D123) is *not* inherited by a thread pool's threads. Without
  a copy, a tool running in a worker sees no agent at all (`current_depth() == -1`), and anything it
  emits would be tagged with an empty agent name at depth 0.
- **Fix:** `contextvars.copy_context()` per submitted call, and `ctx.run(command.execute)`. One copy
  *per call*, not one shared: a `Context` can't be entered by two threads at once (it raises
  `RuntimeError`). No leaf tool emits events today, but it costs one line and is required the day
  sub-agents run in parallel (D216).

### D221. Opt-in: `Toolbox(max_workers=1)` by default; `execute_all()` is optional on a `ToolSet`
**Status:** accepted
- **Opt-in** like streaming (D166): with `max_workers=1` there are no groups at all, so each call is
  decided, run and reported before the next one is looked at, exactly as before (grouping anyway and
  only skipping the pool would delay a read's `ToolCalled` until the next read had run).
  `Harness(tool_workers=4)` turns it on through the facade.
- **Shape:** `Toolbox.execute_all(calls) -> list[str]`, and `execute(call)` is now `execute_all([call])[0]`,
  so there is one code path. `Agent.act()` calls `execute_all()` when the tool set has it and falls
  back to one `execute()` per call, so a hand-written `ToolSet` keeps working (the same "optional
  method" test as `mark()` in `checkpoint()`).
- **Proxies must forward it** (D73 again): `ToolboxView` and a team member's tools answer some calls
  themselves (a hidden tool, `send_message`) and pass the rest on. Both now pass on *runs* of
  consecutive calls as one batch, so the parallelism survives the proxy and the event order doesn't
  change. Without this, a `Harness(read_only=True)` agent would silently lose all concurrency.

### D222. One thread pool per parallel group, not one per Toolbox
**Status:** accepted
- **Why:** a pool owned by the Toolbox would need a `close()` that every owner remembers to call, or
  threads left waiting at exit. A pool per group starts a few threads per turn, which is microseconds
  next to a model call. A group of one call, or `max_workers=1`, never makes a pool.
- **Revisit when** turns become so frequent that thread start-up shows in a profile.

### D223. How this stage touches the decisions that relied on D39
**Status:** notes
- **Undo history (D36, D113):** commands are appended in the model's order after their group, not in
  finish order, so `history` reads the same however the threads were scheduled. Only read-only calls
  ever overlap, and `undo` skips those.
- **Checkpoints (D117):** unchanged. A checkpoint is still taken between steps; a crash mid-group
  re-runs reads, which is harmless. Writes still run alone, so at-least-once is no worse.
- **Trace pairing (D148), the pull view (D171), `LazyProvider` (D78), the breaker (D87):** still true,
  because no sub-agent and no model call ever runs in a worker (D216).
- **`MaxCalls` (D62):** policies are still checked before a command is created (D60), and `MaxCalls`
  counts in the model's order (D219).

---

## CI pipeline

### D224. What CI runs, and how it's hardened
**Status:** accepted
- **Jobs:** `lint` (ruff check + format check), `typecheck` (mypy), `test` (pytest with coverage on
  3.12, 3.13 and 3.14), `deps` (both lockfiles current, pip-audit), `sast` (Semgrep), `secrets`
  (gitleaks over the full history), `workflows` (actionlint, zizmor). Triggers: PRs, pushes to
  `main`, Mondays for new advisories and rules, and by hand.
- **Hardening:** `permissions: {}` with read-only jobs, no secrets,
  `persist-credentials: false`, every action pinned to a commit SHA (zizmor enforces it), uv pinned
  by version *and* checksum, Go tools fetched as digest-checked release archives, and Dependabot with
  a 7-day cooldown. New tool versions are picked at least 7 days old for the same reason.
- **Semgrep CE, no account.** `semgrep scan` with `p/python`,
  `p/security-audit` and `p/secrets`, `--metrics=off`. **Options:** CE with no token · `semgrep ci`
  with a Semgrep AppSec token (cross-file taint, supply-chain reachability, a dashboard). **Cost:** no
  cross-file analysis, and the registry rulesets aren't versioned, so a new rule can turn a run red
  without a commit. Semgrep Cloud's managed scans also run on this repo (the
  `semgrep-cloud-platform/scan` check, run by Semgrep's GitHub App on its own servers); that
  doesn't show in the repo itself.
- **Both Semgrep scans stay.** **Options:** both · Semgrep Cloud only · the CI job only.
  **Why:** they answer different questions. Semgrep Cloud adds cross-file analysis and supply-chain
  reachability, with findings in its dashboard and no token in CI. The `sast` job fails the run on
  any finding, runs the same way locally, and keeps working if the app is removed. **Cost:** a
  finding can show up twice, and a suppression may need a `nosemgrep` comment (which both read) or a
  triage in the dashboard, which only Semgrep Cloud reads.
- **Ruff: its defaults, line length 88.** Ruff 0.17's default rule set is broad (about
  400 rules), so no `select` list. One mechanical formatting commit, listed in
  `.git-blame-ignore-revs`. RUF012 is off: `Tool.parameters` is a declarative class attribute.
- **mypy on `src/` only,** with `check_untyped_defs`. **Options:** mypy on src · pyright on
  everything (many more errors to fix first) · later. `--strict` followed in D253. Tests and examples aren't type-checked.
- **Coverage floor 95%,** a little below what the suite reaches: high enough to notice untested new
  code, with room to spare so one refactor doesn't go red.

### D225. The CI tools have their own lockfile in `.github/tools`
**Status:** accepted; the tools moved to `ci/` in D236
- **Context:** Semgrep, pip-audit and zizmor first went into a `security` dependency group of the
  app. uv resolves every group together, and Semgrep pins `opentelemetry-api~=1.37.0`, so the app's
  own copy (via `anthropic`) gets quietly pulled down to 1.37.0, which has a CVE.
- **Options:** a separate uv project for the tools · `uvx semgrep==…` in CI (no lock, no hashes) ·
  uv `conflicts` between groups (can't separate a group from the project's own dependencies).
- **Chosen:** a separate project. Tools stay hash-locked, Dependabot bumps them, and the app's
  resolution is exactly what it was without them. **Cost:** a second lockfile.

### D226. Fixes made so the checks could pass
**Status:** accepted; the ignored advisories are superseded by D238
- **`Provider.model` is a read-only property in the protocol.** As a plain `model: str` it's a
  settable attribute, which the wrappers' delegating property doesn't satisfy. Code that reads `.model` is unaffected.
- **`Agent.answer`** returns a finished run's answer (a stopped run's says why) and raises
  `RuntimeError` before then. It replaces five reads of `state.answer`, which only `Done` and
  `Stopped` have.
- **`Tool.run(self, *args, **arguments)`:** with `*args` too, mypy lets each tool narrow it to its
  own parameters, and `AgentTool` lost its `type: ignore`.
- **Pickle (D51) is suppressed for Semgrep in one place.** `DiskCache` now reads and writes through
  `_load`/`_store`, the only two lines with a `nosemgrep` for `avoid-pickle`.
- **Two ignored advisories in the CI tools only:** CVE-2026-59951 (`mcp`) and CVE-2026-114603
  (`opentelemetry-api`). Semgrep pins both exactly, its newest release included. Both are resource
  exhaustion in code `semgrep scan` doesn't run. The app's audit has no exceptions. **Revisit:**
  drop each `--ignore-vuln` once a Semgrep bump lets the fixed version in; pip-audit won't say
  when an ignore goes stale.

### D227. Three more ignored `mcp` advisories in the CI tools
**Status:** superseded by D238
- **Context:** CVE-2026-116684, CVE-2026-116685 and CVE-2026-116686 (all `mcp` 1.29.0, fixed in
  1.30.0) can turn the `deps` job red without a commit. Semgrep 1.181.0 pins `mcp==1.29.0`, and so does
  1.182.1, its newest release, so no bump lets the fix in.
- **What they are:** server bearer-token auth accepting another resource server's tokens; client
  transports following cross-origin redirects with custom headers; the client fetching `$ref` URLs
  while validating tool results. `semgrep scan` runs none of it: no MCP server, no MCP client.
- **Chosen:** ignore all three next to D226's two, same reasoning, same exit. **Revisit:** drop them
  with D226's `mcp` ignore once a Semgrep release allows `mcp>=1.30`. The app's own audit still has
  no exceptions.

### D228. Required checks on `main`, through a ruleset kept in the repo
**Status:** accepted
- **Context:** GitHub Free enforces rulesets only on public repos.
- **Rules:** every CI job is a required check (`lint`, `typecheck`, the three `test (...)` matrix
  legs, `deps`, `sast`, `secrets`, `workflows`); changes reach `main` only through a PR; no force
  pushes, no deleting the branch.
- **Bypass: admins, on PRs only.** **Options:** admin bypass on PRs only · no bypass ·
  admin bypass always. **Why:** `deps` and `sast` can turn red with no commit (D224, D227), and an
  unrelated fix shouldn't wait for that. The bypass is a visible checkbox on a PR; a direct or
  forced push to `main` is refused for everyone. **Cost:** the rule is only as strict as the admin.
- **Details:** 0 required approvals (a solo maintainer can't approve their own PR); the branch
  needn't be up to date before merging (less churn with Dependabot, at the cost of merging a PR
  tested against an older `main`); each check is pinned to the GitHub Actions app
  (`integration_id` 15368), so a status with the same name from another app can't satisfy it.
  Semgrep Cloud's scan isn't required, since it runs outside this repo (D224).
- **Kept as code:** `.github/rulesets/main.json` is the ruleset as the REST API takes it, applied
  with `gh api -X POST repos/{owner}/{repo}/rulesets --input .github/rulesets/main.json` (or `PUT
  .../rulesets/{id}` to update). GitHub doesn't read the file; it's the reviewable copy.
- **Revisit:** renaming a job or changing the test matrix needs the same change in the ruleset, or
  every PR waits on a check that never reports.

### D229. Security baseline: repo settings, review rubric, threat model, cooldown
**Status:** accepted
- **Context:** CI already covered lint, types, tests, dependency audits, SAST, secrets and workflow
  linting (D224 to D228). Missing were the GitHub settings that only exist outside the repo, a
  written threat model, guidance for AI reviewers, and a delay before new dependency releases are
  locked.
- **Repo settings (applied through the API, not in a file):** squash merges only, with the PR title
  as the commit message; Actions must be pinned to full commit SHAs (already true of every workflow,
  now enforced by GitHub); Dependabot security updates; immutable releases; CodeQL default setup,
  free on a public repo, on top of Semgrep. Secret scanning's validity checks and non-provider
  patterns need GitHub Secret Protection, so they stay off; Gitleaks and push protection cover secrets.
- **Cooldown:** `exclude-newer = "7 days"` in both `pyproject.toml` files, matching Dependabot's
  7-day cooldown, so `uv lock` and `uv add` also skip releases too new to have been vetted. uv
  stores it as a span (`P7D`), so `uv lock --check` stays stable.
- **Docs:** `docs/THREAT_MODEL.md` maps the harness's trust boundaries (model output and tool output
  are untrusted) to the OWASP LLM 2026 and Agentic Top 10 risks, with open items: no injection evals
  yet, and tool arguments aren't validated against their schemas. `SECURITY.md` names those classes
  as in scope. `REVIEW.md` is the rubric for human and AI review.
- **Claude Code:** `.claude/settings.json` denies reading `.env` and key files (it also denied
  publishing and force-pushing until D233); a PostToolUse hook runs the locked ruff on edited Python
  files; a read-only `code-reviewer` subagent and a `spec-review` skill apply `REVIEW.md` and check a diff against its
  spec. `claude-review.yml` posts an advisory AI review on PRs: it is not a required check, runs on
  `pull_request` only (never `pull_request_target`) and skips forks.
- **Local hooks:** `.pre-commit-config.yaml` runs Gitleaks, actionlint, zizmor and ruff before each
  commit, ruff and zizmor from this repo's lockfiles so local and CI versions agree.
- **Not adopted from the repo template:** its CI (this one is stricter: hash-locked CI tools, a
  Python matrix, one required check per job) and release automation (nothing is published).

### D230. SonarQube Cloud findings on `main`: ten fixed, two left
**Status:** accepted
- **Fixed:** `uv run --no-build` everywhere in `ci.yml` (S8541), so a dependency that only ships an
  sdist fails the job instead of running its setup code. Every locked dependency has wheels. uv still
  builds this project, whose code is in the repo anyway. `[[ ]]` in the format hook (S7688). The default
  `AgentState.iter_step` uses `yield from ()` instead of an unreachable `yield` (S1763). Pickle in
  `DiskCache` (S5135), see D231.
- **Left, false positive:** S8707 on `trace.main` and `load_trace`. The paths are this CLI's own
  arguments, given by the person running it with their own permissions. There is no shell tool, so a
  model can't supply them (D214), and restricting them would break `--html /some/path`.

### D231. `DiskCache` stores JSON, not pickle
**Status:** accepted
- **Context:** D51 chose pickle so the cache could hold Anthropic's SDK objects. D214 kept it because
  JSON would need a serializer for every response type. Checkpoints already serialize `Message`, `raw`
  included, and replay it, so that cost is gone. `LLMResponse` adds only `stop_reason` and `Usage`.
- **Chosen:** one JSON file per request, through the same functions, which moved to `types.py` so the
  providers don't import the checkpoint module and the tools behind it. Loading a file can no longer
  run code, and the last Semgrep suppression for pickle goes with it.
- **Costs:** a hit returns `raw` as plain dicts rather than SDK objects, as a restored checkpoint does.
  Existing `.pkl` files are never opened: each request misses once and the old files stay until
  deleted.
- **Still in place:** `Harness` rejects a cache inside the workspace (D214). A planted file can't run
  code now, but it can still forge a model response, tool calls included.

### D232. Ignored `wcmatch` advisory in the CI tools
**Status:** superseded by D238
- **Context:** CVE-2026-132276 (GHSA-53pm-wgxf-c6qf, moderate; `wcmatch` 8.5.2, fixed in 11.2) turns
  `deps` and the OSV scan red. Semgrep 1.186.0 (pinned here, the newest release past the cooldown)
  and 1.187.0 both require `wcmatch~=8.3`, so no bump lets the fix in.
- **What it is:** a polynomial-time ReDoS when untrusted names are matched against multi-star glob
  patterns. `semgrep scan` matches only this repo's own file paths against its own include/exclude
  globs, so no untrusted input reaches it.
- **Chosen:** ignore it next to D226 and D227, in `ci-local.yml`'s pip-audit step and
  `.github/tools/osv-scanner.toml` (review date 2027-01-28, the 60-day window for medium findings).
  **Revisit:** drop it once a Semgrep release allows `wcmatch>=11.2`. The app's own audit still has no
  exceptions.
- **Also:** CVE-2026-115563 (GHSA-qx49-fqc8-xw99, high; `mcp` 1.29.0, fixed in 1.30.0): the OAuth
  client (`mcp.client.auth`) could send credentials to an authorization server the MCP server picks.
  Semgrep pins `mcp==1.29.0` through 1.187.0, and `semgrep scan` never runs an MCP client. Ignored the
  same way with a 2026-12-06 review date, the 7-day window for high findings.
- **Renewed 2026-12-12:** Semgrep still pins `mcp==1.29.0` in 1.189.0, its newest release, so there is
  no fix to take. The advisory only affects HTTP MCP clients that use the SDK's OAuth providers, and
  CI runs none. The review date moves to 2027-02-10, with the other `mcp` ignores. That is on purpose
  longer than the 7-day window for high findings: a weekly renewal would change nothing until Semgrep
  moves. **Revisit:** drop it once a Semgrep release allows `mcp>=1.30.0`.

### D233. No Claude Code rules for shell commands
**Status:** accepted
- **Context:** the template's `ask` rules prompted on every `git push` and `gh pr merge`, in every
  permission mode, and a `PreToolUse` hook re-checked each command against the same rules.
- **Chosen:** drop the `Bash(...)` rules and the hook, and let the agent's own permission mode judge
  commands. The rules for reading `.env` and key files, editing `uv.lock` and editing
  `.copier-answers.yml` stay.
- **Costs:** publishing, force pushes and secret changes are no longer refused by the repo's own
  config. The `main` ruleset still refuses force pushes there.

### D234. A second ignored `wcmatch` advisory in the CI tools
**Status:** superseded by D238
- **Context:** CVE-2026-141598 (GHSA-5fhc-4v76-7q52, moderate; `wcmatch` 8.5.2, fixed in 13.0.0) turns
  `deps` and the OSV scan red. Semgrep 1.190.0, its newest release, still requires `wcmatch~=8.3`.
- **What it is:** the case D232's advisory left open: a ReDoS when a long untrusted path is matched
  against a pattern with three or more `**`. `semgrep scan` matches only this repo's own paths. The
  worst case is a CI job that runs into its timeout.
- **Chosen:** ignore it next to D232's, in the same two files, with a review date of 2027-01-23.
  **Revisit:** drop it once a Semgrep release allows `wcmatch>=13`.

### D235. Semgrep 1.190.0 retires the `opentelemetry-api` exceptions
**Status:** accepted; what it still ignores is superseded by D238
- **Context:** Semgrep 1.190.0 moves its pin from `opentelemetry-api~=1.37.0` to `~=1.45.2`, which
  has the fixes for CVE-2026-114603 (fixed in 1.45.1) and CVE-2026-126360 (fixed in 1.45.2).
- **Chosen:** bump Semgrep and drop both ignores, in `ci-local.yml` and `.github/tools/osv-scanner.toml`,
  as D226 planned. pip-audit without any ignores confirms neither is reported any more.
- **Still ignored:** the five `mcp` advisories (D226, D227, D232) and the two `wcmatch` ones (D232,
  D234). 1.190.0 still requires `mcp==1.29.0` and `wcmatch~=8.3`. Their review dates don't change.
- **Dependabot** keeps ignoring `opentelemetry-*` in `.github/tools`: the new pin is as tight as the
  old one, so an update to 1.46 wouldn't resolve either.

### D236. This repo's CI tools move from `.github/tools` to `ci/`
**Status:** accepted
- **Context:** Dependabot never opened a PR for `.github/tools`. It resolved each update, then GitHub
  refused the PR with "The request contains invalid or unauthorized changes". Under `.github/`,
  Dependabot accepts changes from only a few ecosystems, mainly `github-actions`, and no setting
  changes that (GitHub Support's answer, quoted in dependabot/dependabot-core#15721). Another uv
  project there got its PRs back by moving its lockfile out.
- **Options:** move only this repo's tools · move the whole folder, Copier included (the template's
  scripts and later updates expect `.github/tools`) · stay and bump by hand.
- **Chosen:** Semgrep, pip-audit, zizmor and `osv-scanner.toml` move to `ci/`. `.github/tools` goes
  back to the template's version, Copier only. No locked version changes.
- **Also:** Dependabot ignores `wcmatch` in `ci/`, next to `mcp` and `opentelemetry-*`. Semgrep caps
  it, so its security update could never resolve (D234).
- **Cost:** a third lockfile, and Copier's updates are still refused until the template moves its
  folder too.

### D237. Copier's lock moves from `.github/tools` to `.copier/`
**Status:** accepted
- **Context:** D236 moved this repo's own tools and left Copier behind, because the template owned
  that folder. Template v3.0.0 moves it (ZeleMate/repo-template#180), for the same reason.
- **Options:** take the template's folder · put Copier in `ci/` with the other tools (the template's
  scripts and later updates expect `.copier/`).
- **Chosen:** `.copier/`, as the template has it. The lock moves with its versions unchanged, and the
  `deps` job in `ci-local.yml` checks and audits it there.
- **Closes:** the cost D236 named. Dependabot can open Copier's updates again.

### D238. Override Semgrep's vulnerable pins instead of ignoring the advisories
**Status:** accepted
- **Context:** D226, D227, D232 and D234 ignored seven advisories in `mcp` 1.29.0 and `wcmatch` 8.5.2,
  because Semgrep pins both and no release lifts the pins. The ignores had to be renewed by date.
- **Options:** keep ignoring · uv's `override-dependencies`, which replaces a package's own requirement.
- **Chosen:** override to `mcp>=1.30.0,<2` and `wcmatch>=13.0.0` in `ci/pyproject.toml`. Compared before
  and after: the same findings on planted bugs, the same `--exclude` behavior, and no findings here.
- **Also:** the `--ignore-vuln` list, `ci/osv-scanner.toml` and Dependabot's `mcp`/`wcmatch` ignores are
  gone, so no audit in the repo has exceptions.
- **Cost:** Semgrep runs with versions its authors don't test. Its MCP server, which CI never starts, is
  the likeliest part to break. **Revisit:** drop each override once Semgrep allows the fixed version.

### D239. Approvals and budgets fail closed on values that aren't what they should be
**Status:** accepted
- **Only `True` approves.** The chain tested truthiness, so an `async` approver called without `await`
  returned a coroutine and approved everything, its own "no" included. Now it checks `is True`.
- **A NaN budget is rejected.** `spent >= nan` is never true, so `--budget nan` meant no limit. Negative
  limits are rejected too; `budget=None` stays the way to ask for no limit.
- **A provider's price must be a finite number of at least 0.** Anything else counts as unknown, which
  stops the budget (D48). A negative price would have refunded it.
- **Cost:** an approver that returns a truthy non-bool, such as `1`, is now a "no".

### D240. File tools refuse credentials, keep undo exact and never write halfway
**Status:** accepted
- **Protected paths.** `read_file` needs no approval, so with a project folder as the workspace an
  injected instruction could send `.env` to the provider and into the trace. `resolve_in_workspace` now
  refuses `.env` and its usual variants (not `.env.example`), key files, credential dotfiles, `.ssh` and `.git`, whose hooks
  run code. It checks the path as given and as resolved, ignoring case. **Options:** ask before such reads (approvers
  that always say yes don't help) · make the list configurable (not needed yet).
- **Writes are atomic.** Text that can't be encoded (a lone surrogate) failed *after* the file was
  truncated: the content was lost, and a failed call isn't in the history (D36), so undo couldn't help.
- **Undo works on bytes.** Newline translation changed CRLF files on undo, and made a write containing
  `\r\n` impossible to undo. Undo also refuses if a symlink now stands in the file's path.
- **Reads are bounded** and only open regular files, so a huge file or a named pipe can't stall a run.
- **Costs:** the list can't name every secret, so a dedicated workspace is still the real protection. An
  overwrite of a file above 10 MB is refused. The truncation note gives bytes, not characters. Replacing
  a file breaks its hard links and drops extended attributes, and needs a writable folder; its group is always kept, its
  owner only where the system allows it.

### D241. Tool arguments are checked against the schema before any policy runs
**Status:** accepted
- **Context:** the schema was only a hint to the model. `multiply(a="A", b=10**10)` is a read-only call,
  so it ran without approval and repeated a string until memory ran out.
- **Options:** the `jsonschema` package (complete, one more dependency) · a check in each tool (easy to
  forget) · a small validator for the keywords the tools use.
- **Chosen:** the last one, in the `Toolbox`, before the policy chain, so nobody is asked to approve a
  call that can't run. The model gets the error as text. `Team` checks `send_message` the same way.
- **Also:** the OpenAI adapter turns arguments that aren't JSON, NaN and infinite numbers, over-long ones, too
  deep nesting, replies without choices and errors sent inside a stream into `MalformedResponseError`. They used to crash the run without
  recording what the reply cost.
  A reply with neither choices nor usage counts as free, so it can be retried within a budget. An error
  with a code such as 401 or 402 is a `RequestRejectedError` instead: a fallback mustn't hide it. Both
  adapters refuse arguments nested over 50 levels deep, which tracing and checkpoints can't copy.
- **Tested** with Hypothesis too (a new dev dependency), as the Python rules ask for parsers.
- **Cost:** other JSON Schema keywords are ignored; a tool that relies on one must check it itself.

### D242. Any error a fallback chain gives up with carries what was billed
**Status:** accepted. Closes the gap D213 left.
- **Context:** if a skipped refusal was followed by an outage, its cost was lost. A sub-agent's error is
  text to its parent (D131), so the parent could loop on it, spending what the budget never saw.
- **Chosen:** the chain sets a `billed` attribute on the error and the `UsageTracker` reads it.
  Configuration errors that leave the chain carry it too. If text had already arrived when the stream
  broke, that reply's own cost is unknown, so the budget fails closed.
- **Still open:** when a connection dies mid-reply, the provider may bill tokens nobody reported.
  Counting that as unknown would let one network error stop every budgeted run.

### D243. The checkpoint and trace stay outside the workspace, and what's written is private
**Status:** accepted
- **Context:** D214 kept only the cache out of the agent's reach. A checkpoint restores the whole
  conversation, system prompt included, and a trace is the record of what the agent did.
- **Chosen:** `Harness` refuses all three inside the workspace, also under another spelling on a
  case-insensitive disk. A checkpoint's `model_calls` must be 0 or more, or it would lift `max_steps`.
- **Private files:** checkpoints, cache entries, HTML reports and new traces are created with mode 0600.
  The checkpoint's temporary file had a predictable name and followed a planted symlink; it no longer does.
- **Cost:** `Harness(workspace=".", trace="run.jsonl")` now raises. A trace file that already exists keeps
  its permissions.

### D244. Model and tool text is stripped of terminal control characters
**Status:** accepted. Reverses what D214 left as is.
- **Context:** streamed text was never shortened, so a model repeating an injected file could write to the
  clipboard (OSC 52), clear the screen or draw over an approval prompt.
- **Chosen:** `printable()` spells out control and bidirectional characters. `ConsolePrinter`, the trace
  summary and the examples use it. Events keep the original text: escaping belongs to the output, as in
  `HtmlReport`, which also gets a Content-Security-Policy that blocks scripts.
- **Also:** the default prompt says tool results are data, and `examples/stream.py` has a budget now.
- **Cost:** code that prints an answer itself must call `printable()` itself.
