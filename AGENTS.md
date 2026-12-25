# Repo Instructions (loaded by your agent harness at every session start)

You are the **agent**, hosted by your harness (e.g., OpenCode, Claude Code, or any
other). You are working inside **HoardCore**, a research toolkit and memory
protocol for AI agents: a single-file Python module (SQLite vault + CLI). The
`research` command runs one DISCOVER→INGEST→RECALL→EMIT pass, which the agent
iterates as the **Hardcore Research Loop**; HoardCore also provides hybrid
retrieval and provenance tagging. It is **not** an agent harness itself — it is a
tool you, the agent, call into. Your harness hosts the LLM and manages context;
you execute HoardCore via its CLI (SQLite FTS5 + hybrid retrieval, web discovery,
Cloudflare-aware fetching).

## Mandatory first step: read `skill.md` before every task

**Before you do anything else in this repository — any scrape, crawl, search,
discover, research, or artifact write — you MUST load `skill.md` first.** It is
the agent operating manual: how to invoke the `hoardcore` CLI, which action maps
to which user request, the `[V]/[E]/[H]` provenance discipline, the adversarial
audit step (including source-scoped `[V#N]` checks), artifact conventions, and
the output-contract step: confirm what artifact the user wants before producing
one. Follow it.

- **Full read mandatory** for research/solve/artifact-emitting work.
- **Section load sufficient** for mechanical single actions (`stats`, `check`,
  `local --list`, `search`, `verify`): `venv/bin/python hoardcore.py --print-skill
  --skill-section <action>` (frontmatter + Expected Behaviors always included).
- The Provenance Mandate and Output Contract sections stay mandatory whenever
  citing sources or emitting an artifact.

- If you run a task *without* having read `skill.md`, stop and read it first.
- If the user asks to research/scrape/crawl/search content, default to driving
  HoardCore rather than trusting your own (decaying or invented) memory.
- `README.md` is for human maintainers (install/config/architecture); `skill.md`
  is for you, the agent.
- Canonical CLI syntax is short form (`hoardcore ACTION [ARG] [flags]`); the
  `_ --action` form remains supported and is what `skill.md` teaches.

## Repo quick map

- `hoardcore.py` — the entire engine (config, fetcher, parsers, crawler,
  discovery, vault, CLI, research and SIEGE actions).
- `skill.md` — **read this first**, the agent operating manual.
- `README.md` — human install/config/architecture docs.
- `spec/` — frozen refactor specification, decisions and findings ledger.
- `tools/` — version-sync gate, solver health check, benchmarks.
- `artifacts/` — provenance-tagged research deliverables `[V]/[E]/[H]`.
- `tests/` — pytest suite (run `make test`).
- `hoardcore_data/` — the local SQLite vault (runtime, git-ignored).
- `local_inputs/` — the read-only folder for `local` (git-ignored):
  drop files there (`.pdf .docx .epub .html .htm .txt .md`), then
  `venv/bin/python hoardcore.py local` ingests them into the primary vault
  without any network.

```bash
# Drive the engine: short form is canonical; `_ --action` is supported (see skill.md)
venv/bin/python hoardcore.py research "..." --discover 5 --recall 6
```