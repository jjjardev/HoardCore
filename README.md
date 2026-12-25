# HoardCore

Adaptive research engine for AI agents - a memory it can prove, tools you can swap, and a loop that adapts.

![Version](https://img.shields.io/badge/version-0.18.2-blue)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

## Contents

- [What it is](#what-it-is)
- [How it adapts](#how-it-adapts)
- [Install](#install)
- [Quick start](#quick-start)
- [Working with an agent](#working-with-an-agent)
  - [Output contract](#output-contract)
  - [Hardcore Research Loop](#hardcore-research-loop)
- [Core capabilities](#core-capabilities)
- [CLI reference](#cli-reference)
  - [Actions](#actions)
  - [Flags](#flags)
  - [Exit codes](#exit-codes)
  - [`verify` and `audit`](#verify-and-audit)
  - [Configuration (`hoardcore.toml`)](#configuration-hoardcoretoml)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [License](#license)

## What it is

HoardCore is a research toolkit for AI agents: a single-file Python engine plus CLI that fetches web pages and local documents into a persistent SQLite vault, retrieves from that vault with hybrid search (SQLite FTS5 fused with ONNX vector search via Reciprocal Rank Fusion — subject to the `fts_fast_path` shortcut below), and gives every claim a provenance tag that can be machine-audited.

**Research mode on crack, with the hood off.** The agent-level [Hardcore Research Loop](#hardcore-research-loop) has depth presets and termination guards. A hard question is split into fronts that are re-hunted when evidence runs thin. Fetching escalates from plain HTTP to TLS impersonation to a browser solver. Four plugin entry points and a lifecycle event bus let you swap in parsers, fetchers, discovery providers, and chunkers. The engine is **extensible, not self-modifying**: it does not write new tools at runtime.

HoardCore is **not an agent harness**. It hosts no LLM and manages no context. Your harness (OpenCode, Claude Code, or any other) hosts the agent; the agent reads `skill.md` and calls HoardCore through its CLI. The relationship is a protocol, not a portal: you set the discovery budget (`--discover N`), recall depth (`--recall N`), fetch strategy (`--strategy`), vault scope (`--vault NAME`), and epistemic standard (`[V]/[E]/[H]`) instead of hoping a chat product applied them.

Retrieval is dense by default: an ONNX-quantized sentence-transformer runs on `onnxruntime` (no PyTorch, no GPU), with an automatic sparse-hash fallback if the model is unavailable. The vault is schema-versioned and embedding-fingerprinted, so a model or config change never serves stale vectors.

## How it adapts

| What adapts | Mechanism |
|---|---|
| Research depth | Agent-loop presets in `skill.md` (3/6/10 passes, 5/8/15 sources, saturation guards) — the `research` command itself runs one DISCOVER→INGEST→RECALL→EMIT pass; the agent loops it as the Hardcore Research Loop |
| Attack on a hard question | `solve` skips fronts the vault already answers, then re-hunts unsaturated fronts with refined queries on later passes |
| Fetch strategy | `fast` to `balanced` to `aggressive`: aiohttp, then concurrent aiohttp + curl_cffi, then FlareSolverr for challenge pages (discovery retries with backoff; the fetch legs fall through on failure) |
| Retrieval backend | Dense ONNX embeddings by default, sparse hashing as fallback, RRF fusion either way |
| Tool surface | Four plugin groups (`parsers`, `fetchers`, `providers`, `chunkers`) and four event hooks, all failure-tolerant |

The judgment stays with the agent. HoardCore supplies the adaptive evidence machinery and the audit trail.

## Install

Requirements: Python 3.11+, and Docker only if you need Cloudflare-protected pages.

```bash
git clone https://github.com/jjjardev/HoardCore.git
cd HoardCore
make install                 # venv + core deps: fastembed, onnxruntime, curl_cffi, parsers, test/lint tools
make test                    # full pytest suite
```

Editable install for development: `pip install -e ".[pdf,docx,epub,test]"` gives a `hoardcore` console script. The agent operating manual ships with the package: `venv/bin/python hoardcore.py --print-skill` prints it. Running in place works too: `venv/bin/python hoardcore.py ...`. All three launch the same CLI. The vault lives at `hoardcore_data/vault.db` and deliverables at `artifacts/` by default; both are git-ignored. Run from the directory containing your `hoardcore.toml` — storage paths resolve relative to cwd unless `--config` pins a file (the first-run config warning names an ignored parent config when one exists).

**FlareSolverr (only for protected pages).** Open pages work without it. For challenge pages, use the known-good compose deployment (`flaresolverr/flaresolverr:latest`, the same image used by `deploy/docker-compose.flaresolverr.yml`) and enable the solver:

```bash
sudo docker compose -f deploy/docker-compose.flaresolverr.yml up -d --force-recreate
```

```toml
[solver]
enabled = true
```

The compose file sets `dns: [1.1.1.1, 8.8.8.8]` because hosts using systemd-resolved (`127.0.0.53`) copy loopback DNS into the container, where Chrome gets `ERR_NAME_NOT_RESOLVED` and every solve times out; it sets `shm_size: "1g"` because Chromium can crash on tab startup with Docker's default 64 MB `/dev/shm`. The default `aggressive` strategy then routes challenges through `http://localhost:8191/v1`. One browser session is reused per run and destroyed on exit, so a bulk crawl does not re-pay the challenge for every URL. Extra endpoints go in `[solver] urls`; a dead endpoint degrades instead of failing the run. Check health with `venv/bin/python tools/check_flaresolverr.py` (exit 0 healthy / 1 degraded / 2 unreachable). Without Docker, leave the solver off and rely on curl_cffi, accepting more blocks.

Optional: `pip install rapidocr_onnxruntime` (or `pip install .[ocr]`) enables local OCR of scanned/image-only PDF pages.

## Quick start

**Easiest path with an agent:** clone the repo, open your harness inside the `HoardCore/` folder, and either say *"set up HoardCore"* or just ask your first research question. `AGENTS.md` makes the agent read `skill.md` before any task, and `skill.md` tells it to run `make install` when Python prerequisites are missing, so the first real request usually bootstraps the venv on its own. To be certain, ask explicitly:

> Read `skill.md` first, then set up HoardCore (`make install`) and start FlareSolverr if I need protected pages.

The commands below are the manual path. From the repo root, after install:

```bash
venv/bin/python hoardcore.py                                   # prints a short guide; scrapes nothing
venv/bin/python hoardcore.py scrape https://example.com         # fetch one page into the vault
venv/bin/python hoardcore.py search "example domain"            # recall what you stored
venv/bin/python hoardcore.py research "what is reciprocal rank fusion" --discover 3 --recall 5
venv/bin/python hoardcore.py verify "RRF ignores scores and uses rank positions"   # exit 0/1/2
venv/bin/python hoardcore.py stats                              # vault summary
```

Canonical syntax is the short form: `hoardcore ACTION [ARG] [flags]`. See [CLI reference](#cli-reference) for the supported `_ --action` form.

More one-liners:

```bash
venv/bin/python hoardcore.py ingest "https://a.test/1,https://b.test/2"
venv/bin/python hoardcore.py discover "renewable energy negros" --limit 5
venv/bin/python hoardcore.py crawl https://docs.python.org --strategy aggressive
venv/bin/python hoardcore.py audit artifacts/YYYY-MM-DD/report.md --vault mytopic
venv/bin/python hoardcore.py lint artifacts/YYYY-MM-DD/report.md --strict
venv/bin/python hoardcore.py check --migrate
venv/bin/python hoardcore.py export backup.jsonl --vault mytopic
venv/bin/python hoardcore.py stats --json
```

## Working with an agent

HoardCore is usually driven by an agent, not typed by a human. Three documents define the contract:

| File | Audience | Role |
|---|---|---|
| `README.md` | Humans / maintainers | Install, config, architecture, CLI reference |
| `AGENTS.md` | The agent | Trigger file auto-loaded at session start; requires reading `skill.md` first |
| `skill.md` | The agent | Operating manual: action mapping, provenance rules, audit step |

The chain is: harness loads `AGENTS.md` -> `AGENTS.md` forces `skill.md` -> `skill.md` drives the CLI. If your harness does not auto-load `AGENTS.md`, start by telling the agent to read `skill.md` first.

### Output contract

Before producing any artifact, the agent confirms what the deliverable is. If your prompt already contains a one-shot brief, it should not ask again. The brief uses five fields:

```text
ARTIFACT: decision memo
AUDIENCE: founder choosing a vendor
DECISION: which vendor to pilot
FORMAT: two pages, subject line, three options, kill criteria
GATES: strict
```

`ARTIFACT`, `AUDIENCE`, and `DECISION` are required. `FORMAT` may be one sentence; `GATES` is `normal` or `strict`. Aliases: `TYPE`/`OUTPUT` for `ARTIFACT`, `FOR` for `AUDIENCE`. The parser is available as `hoardcore.parse_output_brief(text)` and `hoardcore.output_brief_missing(brief)`.

If the brief is incomplete, the agent asks at most two forced-choice questions (artifact type, then audience or decision). If you say "whatever you think", it picks the best fit and marks the artifact `[ASSUMED]`. Every authored artifact opens with an `Output contract:` line so the purpose is visible to later readers.

### Hardcore Research Loop

The **Hardcore Research Loop** is the agent-level multi-pass protocol defined in `skill.md`: parse the question, run one `research` pass (DISCOVER→INGEST→RECALL→EMIT), hybrid-recall 5–10 chunks, emit grounding context, then adversarially audit every `[V]` tag — repeating passes until a termination guard fires. `research` itself is **one DISCOVER→INGEST→RECALL→EMIT pass**, not the multi-pass loop; the agent loops it at a depth preset. Depth is a direction, not a guessed number:

| Direction | Passes | Sources |
|---|---|---|
| `research` (default) | 3 | at least 5 |
| `research deep` | 6 | at least 8 |
| `research exhaustive` | up to 10 | at least 15 |

`research x N <topic>` is a prompt directive to the agent that caps passes at exactly N; it is not a CLI flag. The loop stops on answer saturation, source quota, diminishing returns, pass cap, or user interrupt, emits an artifact, and returns a three-bullet executive summary. "Go deeper" adds one more pass; "enough" finalizes.

Typical agent calls (agent/script form, as in `skill.md`):

```bash
venv/bin/python hoardcore.py _ --action research --query "lunar exploration 2026" --discover 6 --recall 8
venv/bin/python hoardcore.py _ --action search --query "bagasse wind capacity"
venv/bin/python hoardcore.py _ --action verify --claim "Change-of-control clause is unenforceable per Delaware Ch. 251"
```

First-class controls the agent can expose directly: `--discover N` (`0` = recall-only, no web hunt), `--recall N`, `--strategy`, `--vault NAME` (or `a,b,c` for read-only companion vaults), depth presets, output schema, and `[V]/[E]/[H]` tags.

## Core capabilities

### Ingest: scrape, crawl, local files

`scrape` fetches one URL; `crawl` follows sitemap/robots URLs with a bounded worker pool; `ingest` takes an explicit `--urls` list; `local` indexes files from `local_inputs/` with no network (`.pdf .docx .epub .html .htm .txt .md`, `--path` scopes inside that folder, `--list` previews).

Each document goes through: fetch (strategy chain) -> parse (trafilatura + readability for HTML; PyMuPDF / python-docx / ebooklib for binaries, optional OCR) -> junk filter (boilerplate, 404s, captchas, transport-error stubs) -> heading-aware chunking -> store in FTS5 plus a content-addressed chunk table, with embeddings backfilled. Batch ingests stream `[ingest n/N]` progress with an ETA and close with an `INGEST LEDGER` naming skipped URLs and reasons. Sitemap indexes are recursed; a crawl that finds URLs but indexes nothing is an error, not a pass. SSRF protection is on by default: non-HTTP schemes, private/LAN/loopback/link-local addresses, and DNS-special names are refused, and redirect hops are re-validated before fetching (the FlareSolverr browser leg is the documented exception: only its final URL can be checked, because hops inside the solver cannot be pre-validated).

### Hybrid retrieval

`search` fuses two candidate lists with RRF (`k=60`): FTS5 keyword ranking and dense vector similarity (or sparse hashing if the dense model is absent). With the default `embeddings.fts_fast_path=true`, a query whose all-term FTS match fills the result limit returns that FTS ranking directly (hits tagged `fts_fast`, confidence `medium`) and the vector scan never runs; set `fts_fast_path=false` to force the vector+RRF path. Hits carry:

- **Confidence bands** (`high`/`medium`/`low`). Default relative mode ranks within the returned set; only a keyword-backed set can crown `high`. `conf_mode = "absolute"` restores the legacy fixed thresholds.
- **`corroborated`** count: distinct vault URLs holding the exact same text. Distinct URL is not independence, so treat it as a lead.
- **`chrome` demotion**: text repeated across at least `retrieval.chrome_min_urls` (default 3) URLs is moved to the tail and flagged, never deleted, so it stays verifiable.

Empty queries return `[]`; punctuation-only queries still run the vector leg in hybrid mode. Query operators are sanitized. The dense scan is a single cached numpy matrix-vector product, not a per-row loop.

### Discovery and research

`discover` turns a query into ingested sources through DuckDuckGo HTML, falling back to Bing if DuckDuckGo is blocked, and then to `hoardcore.providers` plugins. It uses bounded retry and backoff. If both built-in providers are blocked, harness-side search plus `ingest --urls` is the documented rescue path.

`research` runs one DISCOVER→INGEST→RECALL→EMIT pass: optional answer-first vault recall, DISCOVER, INGEST, RECALL, EMIT. It writes a grounding-context file (source URLs, scores, confidence bands, distinct-source summary, Source Links block) into `artifacts/YYYY-MM-DD/grounding/`. `--no-answer-first` forces a live hunt; `--discover 0` makes it recall-only. The command itself is one pass — the 3/6/10-pass presets in `skill.md` instruct the agent to loop it as the Hardcore Research Loop.

`solve` runs the SIEGE Protocol for grand-challenge questions: decompose into fronts, hunt each front per pass (skipping satisfied fronts, refining unsaturated ones), then emit an Attack Dossier with up to three deduplicated complete-sentence quotes per chunk, claimed barriers, cross-front tensions, bridge candidates, and an honest siege budget. A topic-and-entity gate filters recall before quoting: a chunk must contain a main-question anchor, a place/entity anchor, and front vocabulary; off-topic chunks stay in the vault but are dropped from the dossier, and a front with no on-topic evidence is marked OPEN. The dossier passes `audit` by construction. It is grounding, not an answer; the agent writes the final argument.

### Provenance and artifacts

Every artifact claim is tagged:

- `[V]` / `[V#N]` - verbatim in a stored source; `[V#N]` also maps to source `N`. Only `[V#N]` is machine-audited.
- `[E]` - external or earlier knowledge, or table/list data rather than contiguous prose.
- `[H]` - hypothesis or authored framing, ideally with a falsification experiment.

A `[V#N]` tag must sit immediately after a verbatim double-quoted passage in a body paragraph, never in a table row or on an `[E]`/`[H]` line. The artifact ends with a **Source Links / Citations** block (`[#N] URL`, one per line, last). `write_artifact()` refuses path-traversing filenames; day-foldering is automatic. `verify` checks one claim against stored text; `audit` checks each scanned `[V#N]` (tags before the closing Source Links block, not backtick-wrapped mentions): verbatim, mapped to a listed source, chunks present in the vault, and the quote present in that cited source itself.

### Extending the toolbox

No engine edits required. Installed packages advertise entry points:

```toml
[project.entry-points."hoardcore.parsers"]
myparser = "mylib:parser_entry"
```

Groups: `hoardcore.parsers`, `hoardcore.fetchers`, `hoardcore.providers`, `hoardcore.chunkers` (select with `chunking.strategy = "plugin.<name>"`). Broken plugins are skipped with a warning; they never abort a run. The discovery seam is implemented and failure-tolerant but ships no example plugin yet — smoke-test any plugin with one ingest before relying on it. For in-process automation, use the event bus:

```python
import asyncio
import hoardcore as hc

async def main():
    engine = hc.HoardCore()
    engine.bus.on("document.ingested",
                  lambda **e: print("stored:", e.get("url")))
    await engine.fetch("https://example.com", action="scrape",
                       force_refresh=True)  # cached pages do not re-emit

asyncio.run(main())
```

Hooks: `document.ingested`, `chunk.embedded`, `discovery.completed`, `search.completed`.

### Vault durability and proof

Documents are append-only by version; chunks are BLAKE2b content-addressed and embedded once. `check` runs a three-phase integrity verification (counts, canonical hashes, vector dimensions) with exit 0/1. Switching embedding config recomputes vectors in place using an embedding fingerprint, so stale vectors are never served and migration is resumable. SQLite runs in WAL mode through a pooled connection manager.

## CLI reference

Canonical syntax: `hoardcore ACTION [ARG] [flags]` (or `venv/bin/python hoardcore.py ACTION [ARG] [flags]` in place). The supported agent/script form `hoardcore _ --action ACTION` (and URL-first `hoardcore URL --action ACTION`) is used in `skill.md` examples and `_EXAMPLES`; `AGENTS.md` uses short form.

### Actions

| Action | Purpose |
|---|---|
| `scrape` (default) | Fetch and index one URL/document, or an explicit `--urls` list |
| `crawl` | Walk a site via robots.txt/sitemap, or ingest `--urls` |
| `search` | Query the vault with `--query`; a URL positional restricts to that host; `--limit` caps chunks |
| `ingest` | Index a comma/space separated `--urls` list |
| `discover` | Web-search `--query`, ingest the top `--limit` results |
| `research` | One DISCOVER -> INGEST -> RECALL -> EMIT pass; memory-first unless `--no-answer-first` |
| `solve` | SIEGE Protocol: fronts, passes, barriers/tensions/bridges, Attack Dossier |
| `verify` | Check `--claim` against stored text (verbatim, partial, unverified) |
| `audit` | Check an artifact's `[V#N]` chain: verbatim + mapped + ingested + in cited source |
| `lint` | Pre-audit authoring checks on an artifact; `--strict` escalates warnings |
| `prune` | Find and optionally delete transport-error ghost sources (dry-run unless `--apply`) |
| `check` | Three-phase vault integrity check; `--migrate` rebuilds at the configured page size |
| `stats` | Sources, versions, chunks, vectors, embedding mode/dim, schema, DB size, confidence sample |
| `export` | Stream the vault as JSONL to `--out PATH` or stdout |
| `local` | Index local files from `local_inputs/` (no network); `--list` previews, `--path` scopes |

### Flags

| Flag | Meaning |
|---|---|
| `--action ACTION` | Legacy/agent form action selector; all 15 actions above are valid |
| `--config PATH` | Pin an explicit config file (or `$HOARDCORE_CONFIG`); a missing explicit file is an error, never auto-created, and relative storage paths resolve against its directory |
| `--query Q` | Required for `search`, `discover`, `research`, `solve` |
| `--claim C` / `--claim-file PATH` / `--claim-list PATH` | `verify`: one claim, one claim from a file (keeps `$` intact), or a file of claims (one per line; prints accuracy, exits with worst verdict) |
| `--hint` | `verify`: on denial, print the nearest vault phrase to reword toward (optional `verify.hint_vector` semantic assist) |
| `--recall N` | `research`/`solve`: recalled chunk count; `verify`: candidate recall depth for checking a claim |
| `--artifact PATH` | `audit` / `lint`: artifact to check |
| `--strict` | `lint`: warnings become failures |
| `--discover N` | `research`: sources to discover+ingest (`0` = recall-only, no web hunt); `solve`: positive sources per front |
| `--fronts "F1; F2"` / `--passes N` | `solve`: attack fronts and pass budget |
| `--no-answer-first` / `--keep-low` | Force live discovery; retain low-confidence hits at EMIT |
| `--limit N` | `discover` top results; `search` max chunks |
| `--urls U1,U2` | Explicit URL list for scrape/crawl/ingest/prune |
| `--vault NAME` | Per-topic vault; `a,b,c` adds read-only companions for cross-vault recall |
| `--out PATH` | Research/solve output path, or `export` JSONL destination |
| `--mode fast|hybrid` / `--preview-chars N` | Force FTS-only or hybrid (subject to `fts_fast_path`, see above); CLI preview length (`0` = full) |
| `--strategy fast|balanced|aggressive` | Fetch chain selection (default from config) |
| `--parallel` / `--no-parallel` | Per-run override of threaded ingest (8+ chunks) |
| `--log-level LEVEL` | `debug`, `info` (default), `warning`, `error` |
| `--json` | Exactly one JSON document on stdout for JSON actions (all except `export`), on success and error paths alike (progress and human errors go to stderr); `export` streams native JSONL by default to `--out PATH` or stdout and does not take `--json`; exit codes unchanged |
| `--path PATH` / `--list` | `local`: scoped path inside `local_inputs/`; read-only preview |
| `--apply` / `--migrate` / `--force` | Execute prune deletions; rebuild page size; bypass cache |

`--query` is required for the query actions: omitting it exits 2 with a `Try:` line. Unknown commands such as `hoardcore serach` suggest the closest action.

### Exit codes

| Actions | Codes |
|---|---|
| `verify`, `audit`, `lint` | `0` pass/verified, `1` partial/strict warnings, `2` unverified/error |
| `check`, `research` | `0` pass/grounding written, `1` fail/nothing retrieved, `2` usage/hard error |
| `local` | `0` ok, `2` per-file error |
| `solve` | `0` all fronts saturated, `1` dossier written with open fronts, `2` hard error |
| `scrape`, `crawl`, `ingest`, `discover` | `0` ingested or served from cache, `1` nothing retrievable, `2` hard error |
| `search` | `0` even for an empty result set (`chunks: []` under `--json`) |

Never pipe a gate through `tail`/`head`: the shell reports the pipe's exit status, not the gate's. Capture `$?` from an unpiped run.

### `verify` and `audit`

`verify` returns `VERIFIED` (exit 0), `PARTIAL` (exit 1), or `UNVERIFIED` (exit 2). It folds typographic dashes, smart quotes and apostrophes, full-width Unicode, Unicode case in every script, whitespace, and markdown markers. It does not fold word identity, order, presence, or `%` versus "percent". A denial means "not stored verbatim in this wording", not "false"; `--hint` helps reword. The candidate scan is widened so long claims and non-ASCII text still resolve.

`audit` checks each scanned `[V#N]`: the quoted claim must verify, `N` must appear in the Source Links block as `[#N] URL`, that URL must have chunks in the vault, and the quote must appear in **that cited source** (not merely somewhere in the vault). It prints a per-claim table and citation accuracy, then exits `0`/`1`/`2` as above. Tags inside the Source Links block itself and backtick-wrapped mentions are not audited; scanning resumes at the next non-links heading after a mid-document links block.

### Configuration (`hoardcore.toml`)

Generated on first run. Pin a specific file with `--config PATH` or `$HOARDCORE_CONFIG`. Key sections:

| Section | Notable keys |
|---|---|
| `[general]` | `timeout_seconds`, `user_agent` |
| `[network]` | `default_strategy`, `enable_preflight`, `ssrf_protection`, `max_body_bytes` |
| `[auth]` | `cookie_string` (e.g. `cf_clearance=...`) |
| `[storage]` | `root_dir`, `artifacts_dir`, `artifacts_by_day`, `grounding_subdir`, `local_dir`, `page_size`, `save_binary`, `save_raw_html` |
| `[parsers]` | `enable_pdf`, `enable_docx`, `enable_epub`, `enable_pdf_ocr` |
| `[solver]` | `enabled` (default false), `url`, `urls`, `solver_timeout`, `session_reuse` |
| `[crawler]` | `respect_robots`, `sitemap_limit`, `sitemap_index_depth`, `parallel_workers` |
| `[indexer]` | `enable_fts`, `search_limit`, `parallel`, `near_dedup`, `near_dedup_threshold` |
| `[embeddings]` | `enabled`, `mode`, `dense_model`, `dim`, `mrl_dims`, `batch_size`, `cache_dir`, `offline`, `hybrid_search`, `top_k`, `quantize`, `fts_fast_path`, `conf_mode`, `conf_high_abs`, `conf_low_abs`, `recency_half_life_days`, `reranker_model` |
| `[discovery]` | `max_results`, `top_rank`, `max_retries`, `backoff_seconds`, `demote_hosts` |
| `[solve]` | `passes`, `sources_per_front`, `facets`, `refinements`, `barrier_patterns`, `barrier_classes`, `bridge_threshold`, `bridge_top_k`, `tension_min_shared`, `topic_anchor_min`, `front_overlap_min`, `entity_anchor_min`, `required_anchors`, `relevance_fallback`, `topic_anchors`, `saturation_min_sources`, `answer_first` |
| `[research]` | `answer_first`, `filter_low`, `max_per_source` |
| `[chunking]` | `max_tokens`, `overlap_tokens`, `strategy` |
| `[retrieval]` | `chrome_min_urls` |
| `[plugins]` | `enabled` |
| `[cache]` | `ttl_seconds` |
| `[verify]` | `hint_vector` (opt-in semantic assist for `verify --hint`, default `false`) |

The `[discovery] demote_hosts` key (default `researchgate.net`) demotes junk-host pages in discovery ranking; PDF results are sequenced after plain HTML. The ONNX model is cached in `~/.cache/hoardcore/models` (`embeddings.cache_dir`) and downloaded once; `offline = true` loads only from that directory and fails loudly if absent.

## Architecture

```text
 Fetch   aiohttp + curl_cffi (concurrent) -> FlareSolverr (challenge pages)
   |
 Parse   trafilatura/readability (HTML) | lazy PDF/DOCX/EPUB | local text
   |
 Filter  boilerplate / captcha / transport-error stubs
   |
 Chunk   heading-aware splitting (or paragraph / plugin)
   |
 Store   SQLite FTS5 + content-addressed chunks + vectors + markdown mirror
```

Retrieval fuses FTS5 rank and vector rank with `1 / (k + rank + 1)`, `k = 60`. The vector scan is one cached numpy matrix-vector product with `argpartition`; embeddings carry a fingerprint (model + dim + quantization) so config switches trigger in-place, resumable backfill. All database access goes through a pooled connection manager with WAL, commit/rollback context managers, and connection reuse. FlareSolverr sessions are destroyed on every exit path, including errors and Ctrl-C.

## Repository layout

```text
hoardcore.py       Entire engine: config, fetcher, parsers, chunker, crawler,
                   discovery, vault, CLI, research and SIEGE actions
skill.md           Agent operating manual (read by AGENTS.md)
AGENTS.md          Agent trigger file loaded at session start
tools/             Version-sync gate, solver health check, benchmarks
deploy/            FlareSolverr compose deployment
spec/              Frozen refactor specification, decisions and findings ledger
tests/             pytest suite (CLI, vault, network, audit, solve, OCR, ...)
artifacts/         Runtime deliverables (git-ignored)
hoardcore_data/    Vault files (git-ignored)
local_inputs/      Read-only source folder for local (git-ignored)
```

## Development

```bash
make install     # venv + deps
make test        # pytest suite
make lint        # ruff
make audit       # bandit
make typecheck   # pyright
make coverage    # 77% gate
make bench       # vector-search benchmark
make check       # all of the above; same gate types as CI (single interpreter, editable extras)
make clean       # wipe vault + caches (hoardcore.toml is kept)
```

Python 3.11+, `from __future__ import annotations` throughout, annotated public signatures, heavy dependencies lazy-imported, minimal global state. Run `venv/bin/python tools/check_version.py` before a release: it verifies locally that `__version__`, `pyproject.toml`, the README badge, and the CHANGELOG top heading agree; equality with the git tag is enforced on `v*` pushes (`GITHUB_REF`). Bump the version once per release (not per commit); pushing a `v*` tag builds the distribution + `SHA256SUMS` via `.github/workflows/release.yml`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Status 403 Blocked` on a protected site | Default `aggressive` strategy plus a running FlareSolverr (`flaresolverr/flaresolverr:latest`) deployed with `deploy/docker-compose.flaresolverr.yml` and `[solver] enabled = true` |
| Solver times out or every solve fails | Check `docker ps`, verify `[solver] url`, and run `venv/bin/python tools/check_flaresolverr.py` (0 healthy / 1 degraded / 2 unreachable). For wedged DNS or `/dev/shm` crashes, recreate from `deploy/docker-compose.flaresolverr.yml` (explicit public DNS + `shm_size: "1g"`); meanwhile use harness search plus `ingest --urls` |
| Discovery returns nothing | Both built-in providers may be blocked; use harness search plus `ingest --urls`, or add a `hoardcore.providers` plugin |
| curl_cffi leg fails or crashes | The curl leg runs in a subprocess; a native failure degrades to the next fetch leg. Check the warning and the successful leg's status |
| Search returns empty | Empty queries return `[]` safely; try hybrid mode or a broader query |
| Vault has junk or ghost sources | Purge with `prune --apply`, then re-ingest with `--force` |
| Cache seems stale | `cache.ttl_seconds` defaults to 86400; set to `0` never to expire, or use `--force` |
| Missing PyMuPDF / python-docx / ebooklib | `make install` or install those packages directly |

## Contributing

Fork, branch, add tests under `tests/`, run `make check`, commit with a conventional prefix (`fix:`, `feat:`, `docs:`, `chore:`), and open a pull request. Useful areas: live plugin-provider coverage, multi-process config reload, end-to-end crawl and discovery tests.

## License

MIT. See [LICENSE](LICENSE). For personal, research, and educational use; respect the terms of service and robots.txt of sites you access.
