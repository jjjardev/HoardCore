#!/usr/bin/env python3
"""
HoardCore - Research toolkit for AI agents: retrieval & deep research.
Ingests HTML, PDF, DOCX, EPUB, and TXT into a persistent, searchable SQLite Vault.
Hybrid retrieval fuses FTS5 keyword search with vector search (RRF), a
web-discovery action feeds the crawler from a live search query, and an
entry-point plugin system lets third-party parsers/fetchers/providers/chunkers
drop in without editing the module.

Usage (short form canonical; supported legacy `URL --action ...` and `_ --action ...`):
    python hoardcore.py                                  # quick start
    python hoardcore.py scrape <URL>                     # fetch one page
    python hoardcore.py ingest "u1,u2,u3"                # explicit URL list
    python hoardcore.py discover "negros renewable energy" --limit 5
    python hoardcore.py search "solar" --mode fast       # FTS-only
    python hoardcore.py search "solar" --mode hybrid     # force vector+RRF
    python hoardcore.py verify "..." --hint              # nearest-vault coaching
    python hoardcore.py check --migrate                  # rebuild at configured page size
    python hoardcore.py stats                            # vault summary

Sections (single-file layout):
    1. Data models            2. Configuration manager
    3. Embedding engine       4. Persistent storage & vault
    5. Network resilience core 6. Document parsers
    7. Semantic chunker       8. Crawler (sitemap & robots)
    9. Web discovery         10. Event bus & plugin system
   11. Main orchestrator     12. CLI entrypoint
"""
from __future__ import annotations

__version__ = "0.18.1"

import argparse
import asyncio
import base64
import contextvars
import difflib
import hashlib
import importlib.metadata
import inspect
import io
import ipaddress
import json
import logging
import os
import queue
import re
import secrets
import socket
import sqlite3
import subprocess  # nosec B404 - isolated curl_cffi leg, fixed argv
import sys
import threading
import time
import tomllib
import unicodedata
import weakref
import zipfile
from array import array
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from html import unescape as _html_unescape
from itertools import combinations, islice
from typing import Any, NoReturn
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler as _HTTPRedirectHandler
from urllib.request import Request as _SyncRequest
from urllib.request import build_opener as _sync_build_opener

# --- GUARANTEED DEPENDENCIES (Installed via Makefile) ---
import aiohttp
from aiohttp import ClientTimeout, TCPConnector
from yarl import URL

# trafilatura/readability are guaranteed dependencies but cost ~0.5s of import
# time — dead weight on the vault-only actions (search/verify/stats/check/
# export) that never touch HTML. They are imported lazily on first parse.
_TRAFILATURA: Any = None
_READABILITY_DOC: Any = None


def _trafilatura_mod() -> Any:
    """Lazily imported trafilatura module (cached after first use)."""
    global _TRAFILATURA
    if _TRAFILATURA is None:
        import trafilatura
        _TRAFILATURA = trafilatura
    return _TRAFILATURA


def _readability_document() -> Any:
    """Lazily imported readability Document class (cached after first use)."""
    global _READABILITY_DOC
    if _READABILITY_DOC is None:
        from readability import Document
        _READABILITY_DOC = Document
    return _READABILITY_DOC

# Heavy binary parsers are lazy-imported so that HTML/text-only usage works
# even without PDF/DOCX/EPUB libraries installed. Modules are fetched on first
# use in DocumentParser (see _import_binary_parsers) and cached.
FITZ_AVAILABLE = False
DOCX_AVAILABLE = False
EPUB_AVAILABLE = False
RAPIDOCR_AVAILABLE = False
_BINARY_IMPORTED = False

# numpy is optional but strongly recommended: it makes the brute-force cosine
# scan 50-100x faster than the pure-Python fallback. fastembed pulls it in
# transitively, but sparse-mode-only installs can live without it.
try:
    import numpy as _np
except ImportError:
    _np = None

# curl_cffi is optional but highly recommended (installed via Makefile)
try:
    from curl_cffi import requests as curl_requests
    CURL_AVAILABLE = True
except ImportError:
    curl_requests = None  # type: ignore[assignment]
    CURL_AVAILABLE = False
    # No import-time warning: it fired before --log-level existed and broke
    # stdout discipline for importers. _fetch_curl_cffi warns once instead.

# curl_cffi is a native extension: a malformed/203 response can abort the whole
# process with `munmap_chunk(): invalid pointer`, which no Python try/except
# can catch. The leg therefore runs in a short-lived child process. A child
# crash is treated exactly like any other leg failure: the chain falls through.
_CURL_CHILD = r'''
import base64, json, os, sys
try:
    from curl_cffi import requests as cr
except Exception:
    sys.exit(3)
p = json.load(sys.stdin)
try:
    # Redirects are NOT followed here: the parent validates every hop
    # before fetching it (SSRF). Older curl_cffi builds without redirect
    # control fall back to internal following; the parent then validates
    # the final URL exactly as before.
    _streamed = True
    try:
        r = cr.get(p["url"], cookies=p.get("cookies"), headers=p.get("headers"),
                   impersonate=p.get("impersonate", "chrome120"),
                   timeout=p.get("timeout", 30), allow_redirects=False,
                   stream=True)
    except TypeError:
        _streamed = False
        try:
            r = cr.get(p["url"], cookies=p.get("cookies"), headers=p.get("headers"),
                       impersonate=p.get("impersonate", "chrome120"),
                       timeout=p.get("timeout", 30), allow_redirects=False)
        except TypeError:
            r = cr.get(p["url"], cookies=p.get("cookies"), headers=p.get("headers"),
                       impersonate=p.get("impersonate", "chrome120"),
                       timeout=p.get("timeout", 30))
    ct = r.headers.get("Content-Type", "text/plain").split(";")[0].strip()
    out = {"status": r.status_code,
           "final_url": str(getattr(r, "url", p["url"]) or p["url"]),
           "location": r.headers.get("Location"),
           "content_type": ct, "text": None, "binary_b64": None}
    if r.status_code == 200:
        _maxb = p.get("max_bytes", 20000000)
        content = None
        _iter = getattr(r, "iter_content", None) if _streamed else None
        if callable(_iter):
            # Streamed read: stop AT the cap instead of materializing a
            # hostile body whole and measuring it afterwards (OOM before
            # the check was the bug).
            _buf = bytearray()
            _too_large = False
            for _chunk in _iter(8192):
                if isinstance(_chunk, str):
                    _chunk = _chunk.encode("utf-8", "ignore")
                _buf.extend(_chunk)
                if len(_buf) > _maxb:
                    _too_large = True
                    break
            if _too_large:
                # No r.close(): in stream mode it joins curl_cffi's pump
                # thread until EOF — exactly the drain we are refusing.
                # The hard exit after printing (below) aborts the child.
                out["error"] = "BODY_TOO_LARGE"
            else:
                content = bytes(_buf)
        else:
            content = getattr(r, "content", None) or b""
            if len(content) > _maxb:
                out["error"] = "BODY_TOO_LARGE"
                content = None
        if content is not None:
            if b"%PDF" in content[:1024]:
                out["binary_b64"] = base64.b64encode(content).decode("ascii")
                out["content_type"] = "application/pdf"
            elif "text" in ct or not content:
                out["text"] = (r.text if not _streamed
                               else content.decode("utf-8", "ignore"))
            else:
                out["binary_b64"] = base64.b64encode(content).decode("ascii")
    print(json.dumps(out), flush=True)
    if out.get("error") == "BODY_TOO_LARGE":
        # Hard-exit: curl_cffi's download pump thread is non-daemon and
        # would otherwise keep this child alive until the drip ends
        # (r.close() alone does not unblock it). The verdict is already
        # flushed; the parent treats any child exit shape uniformly.
        os._exit(0)
except Exception as exc:
    print(json.dumps({"error": str(exc)}))
'''

# --- Logging ---
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("hoardcore")

# =============================================================================
# 1. DATA MODELS
# =============================================================================

@dataclass
class Chunk:
    """A semantic chunk of text ready for LLM injection."""
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "metadata": self.metadata}

# =============================================================================
# 2. CONFIGURATION MANAGER
# =============================================================================

# SIEGE defaults ([solve]): shared by ConfigManager._defaults and the engine's
# fallbacks, so a config stub that omits [solve] (tests, minimal TOML) still
# gets the full protocol instead of silently disabling it.
DEFAULT_SOLVE_FACETS = ("mechanisms and underlying science,state of the art 2026,"
                        "known barriers and impossibility results,"
                        "benchmarks and evaluation methods,"
                        "leading critiques and failure modes")
DEFAULT_SOLVE_REFINEMENTS = "review,critique,limitations,benchmark,replication,2026"
DEFAULT_SOLVE_BARRIERS = ("no known,open problem,remains unsolved,unproven,"
                          "lower bound,np-hard,impossible,"
                          "has not been demonstrated,fundamental limit,"
                          "major unsolved,yet to be demonstrated,no evidence that")

# Topic-agnostic barrier *classes* (regex), tried when no phrase-list hit
# lands in a chunk. Each record is labelled with its class so the dossier
# never presents a projection caveat as an impossibility theorem.
_BARRIER_CLASSES: list[tuple[str, re.Pattern[str]]] = [
    ("projection-shortfall", re.compile(
        r"\b(?:remain|remains|projected|forecast)\b[^.!?]{0,80}"
        r"\bbelow\s+\d+(?:\.\d+)?\s*%", re.I)),
    ("target-shortfall", re.compile(
        r"\b(?:fail|fails|failed|fall|falls|unable|shortfall)\b[^.!?]{0,60}"
        r"\b(?:meet|reach|achiev\w+|target)\b", re.I)),
    ("challenge", re.compile(
        r"\b(?:considerable|significant|major|substantial|serious)\s+challenge\b"
        r"|\bchallenge of\b", re.I)),
    ("constraint-limit", re.compile(
        r"\bconstrain\w*\b[^.!?]{0,60}\blimits?\b", re.I)),
    ("author-caveat", re.compile(
        r"\brelatively optimistic\b|\bmay be more severe\b"
        r"|\bmore severe than presented\b", re.I)),
]

DEFAULT_CONFIG = f"""
# HoardCore v{__version__} Configuration

[general]
timeout_seconds = 30
user_agent = "HoardCore/5.0"

[network]
default_strategy = "aggressive"   # fast, balanced, aggressive
enable_preflight = true
ssrf_protection = true            # refuse non-public (private/local/link-local)
                                  # and non-http(s) fetch targets, and re-check
                                  # every redirect hop. Disable only on trusted
                                  # isolated networks.
max_body_bytes = 20000000         # hard cap on any single fetched/local body
                                  # (20 MB default): a hostile or broken server
                                  # must not be able to OOM the process.

[auth]
cookie_string = ""

[solver]
enabled = false
url = "http://localhost:8191/v1"
urls = ""                   # OPTIONAL extra solver endpoints, comma/space
                           # separated. Commands are tried in order, so a second
                           # FlareSolverr container doubles throughput on a
                           # challenge-protected bulk crawl, and a dead endpoint
                           # degrades instead of failing every fetch. `url` above
                           # is always tried first.
solver_timeout = 60
session_reuse = true        # create ONE browser session per run and reuse it for
                           # every solve. Without this each request.get spins up a
                           # fresh context and re-pays the Cloudflare challenge
                           # (~50 s per URL); with it only the first solve is slow.
                           # Set false to solve statelessly; a session rejected
                           # mid-batch is dropped and retried statelessly once.

[storage]
root_dir = "hoardcore_data"
artifacts_dir = "artifacts"          # Finished research deliverables (reports, syntheses, audits)
artifacts_by_day = true          # Organize deliverables into artifacts/YYYY-MM-DD/ subfolders
grounding_subdir = "grounding"   # Research EMITs a grounding context (a working
                                 # instrument, not a deliverable): it lands in
                                 # artifacts/YYYY-MM-DD/<grounding_subdir>/ so it
                                 # never pollutes the day folder of finished
                                 # syntheses/audits.
local_dir = "local_inputs"       # Read-only local folder for --action local: only
                                 # this directory (relative to the project root)
                                 # may be ingested from disk; paths that resolve
                                 # outside it are refused.
save_binary = true               # Save original PDF/DOCX/EPUB files
save_raw_html = false            # Save raw HTML for debugging
page_size = 16384                # SQLite page size (bytes). 16 KB keeps 384-dim
                                 # vectors inline (no overflow pages): ~1.7x faster
                                 # vector lookups than the 4 KB default. Applies
                                 # to new vaults; migrate existing ones with
                                 # `--action check --migrate`.

[parsers]
enable_pdf = true
enable_docx = true
enable_epub = true
enable_pdf_ocr = true            # auto-OCR scanned/image-only PDF pages (needs rapidocr_onnxruntime)

[crawler]
respect_robots = true
sitemap_limit = 500
sitemap_index_depth = 3    # how deep to recurse into a <sitemapindex> (a CMS
                           # sitemap that lists child sitemaps instead of pages).
                           # 1 already fixes the common single-level index; 0
                           # disables recursion (legacy, non-recursive behaviour).
parallel_workers = 5

[indexer]
enable_fts = true
search_limit = 20
parallel = true           # threaded ingest: engages the reader→embed→write
                          # pipeline for batches of 8+ chunks (--no-parallel
                          # forces sequential)
near_dedup = false        # simhash near-duplicate chunk filter (off: preserves
                          # cross-source corroborating text as evidence)
near_dedup_threshold = 3  # hamming-distance cutoff for a near-dup block (0-64)

[embeddings]
enabled = true
mode = "dense"           # dense = ONNX sentence-transformer (default); sparse = lightweight hash fallback
dense_model = "BAAI/bge-small-en-v1.5"
                         # English (384-d) by default. Multilingual-alternatives:
                         #   intfloat/multilingual-e5-small  (384-d — same dim as
                         #     the default, so vectors do NOT need re-embedding)
                         #   BAAI/bge-small-zh-v1.5     (512-d — needs backfill re-embed)
                         # The model name participates in the embedding cache
                         # fingerprint, so switching models can never serve
                         # stale cross-model vectors.
dim = 256                # used in sparse mode; dense uses the model's dimension
mrl_dims = 0             # Matryoshka truncation: store only the first N dims of
                         # dense vectors (0 = keep the full model dim). Shrinks
                         # the vector table ~4x at 384->96; best on MRL-trained
                         # models. Existing rows rebuild via backfill.
cache_dir = ""             # where the ONNX model is stored ON DISK. Empty =
                          # auto `~/.cache/hoardcore/models`. fastembed's own
                          # default is `<tempdir>/fastembed_cache`, which lives
                          # under /tmp and is wiped on every reboot — that is why
                          # the model used to re-download each boot. This path
                          # persists, so the model is downloaded exactly once.
                          # It is NOT part of the embedding fingerprint: moving
                          # the cache never invalidates stored vectors.
offline = false           # true = load the model from cache_dir only, never
                          # contacting HuggingFace. Speeds startup (skips the
                          # per-run revision check) and makes runs work with no
                          # network. If the model was never downloaded, loading
                          # FAILS loudly instead of silently demoting to sparse
                          # hashing (which would quietly degrade recall quality).
hybrid_search = true       # merge FTS + vector via RRF
top_k = 40                 # candidate pool from vector search
batch_size = 16            # chunks per model forward pass at ingest (bit-identical
                           # output to per-chunk; 0 = no batching, one chunk at a time)
quantize = "float32"       # "float32" (default) or "int8" (~4x smaller disk; numpy upcast makes warm scans ~2x SLOWER than float32 here — choose for storage, not speed)
fts_fast_path = true       # skip the vector scan when FTS5 alone fills the result set (all-term AND match)
recency_half_life_days = 0 # recency weighting in RRF: 0 = disabled; e.g. 30 halves an old hit's score per month
conf_mode = "relative"     # confidence bands: "relative" (set-ordinal, default) or "absolute" (legacy)
conf_high_abs = 0.025      # absolute mode: fused score >= this -> high
conf_low_abs = 0.020       # absolute mode: fused score >= this -> medium, else low
reranker_model = ""        # optional cross-encoder re-ranker applied to the final
                           # recalled set: e.g. "BAAI/bge-reranker-base" (MIT,
                           # English) or "jinaai/jina-reranker-v2-base-multilingual"
                           # (CC-BY-NC, ~1.1 GB). Empty = disabled (default).
                           # Loads lazily via fastembed on first search.

[research]
answer_first = true      # skip live DISCOVER only on a confidence='high' AND
                         # and_hit=true (all-term FTS5) match in the vault
filter_low = true        # at EMIT, drop duplicate confidence='low' chunks but
                         # keep one low chunk per distinct source (all-low: keep all)
max_per_source = 2       # cap recall chunks per source URL so one rich page
                         # can't crowd out every other source (0 = unlimited)

[solve]
passes = 2                # siege passes: each pass re-hunts only the fronts that
                         # are still unsaturated (0/None = front hunt runs once)
sources_per_front = 4     # DISCOVER budget per front per pass
facets = "{DEFAULT_SOLVE_FACETS}"
                         # default attack fronts when --fronts is not given:
                         # "<task> — <facet>" becomes one front query each
refinements = "{DEFAULT_SOLVE_REFINEMENTS}"
                         # terms cycled into re-hunt queries for unsaturated fronts
barrier_patterns = "{DEFAULT_SOLVE_BARRIERS}"
barrier_classes = true        # additional regex barrier-class detector when no
                              # barrier phrase matched (projection-shortfall, ...)
bridge_threshold = 0.55   # cosine to a front centroid for a chunk to count as
                         # "near" that front (bridge evidence: near >= 2 fronts)
bridge_top_k = 8          # max bridge candidates surfaced in the dossier
tension_min_shared = 5    # min shared tokens for a cross-front tension to count
saturation_min_sources = 3  # a front with fewer distinct sources is unsaturated
topic_anchor_min = 1      # recalled chunks must mention >= N main-question anchors
entity_anchor_min = 1     # ... and >= N place/entity anchors (auto-extracted from capitals)
required_anchors = ""     # optional comma list: "bacolod,deped" overrides entity extraction
front_overlap_min = 1     # ... and share >= N distinctive front-query tokens
relevance_fallback = true # keep the single best chunk when a front would go empty
topic_anchors = ""        # optional comma list: "dengue,bacolod,aedes" overrides extraction
answer_first = true       # skip a front already saturated by >= saturation_min_sources
                         # front-stamped sources with on-topic quotable chunks

[discovery]
max_results = 10
top_rank = 6                   # ingest only the top-N ranked results
max_retries = 2                # per-provider transient-failure retries
backoff_seconds = 1.5          # exponential backoff base
demote_hosts = "researchgate.net"  # hosts demoted in discovery ranking
                              # (junk-host pages); PDFs are sequenced
                              # after plain HTML in the first wave

[chunking]
max_tokens = 512
overlap_tokens = 50                  # sliding-window overlap between chunks: N tokens
                                     # of the previous chunk reopen the next one so
                                     # boundary-split sentences stay in context (CJK-aware)
strategy = "heading"                 # heading, paragraph, or plugin.<name> for a
                                     # plugin chunker (throws back to the built-in
                                     # pipeline on any plugin failure)

[retrieval]
chrome_min_urls = 3           # recall-time site-chrome demotion. A chunk whose
                              # text is stored under >= N distinct URLs is
                              # template boilerplate replicated by every page of
                              # a site (nav menus, accessibility statements,
                              # cookie banners) and is pushed to the tail of the
                              # recalled set — never deleted, so it stays
                              # verifiable for [V]. 0 disables the demotion.
                              # 2 is aggressive; 3+ is safe; 5+ only catches
                              # chrome shared across a whole site.

[plugins]
enabled = true                       # discover entry-point plugins (hoardcore.parsers,
                                     # .fetchers, .providers, .chunkers). Safe to leave
                                     # on with zero plugins installed.

[cache]
ttl_seconds = 86400              # 24 hours

[verify]
hint_vector = false       # opt-in: add a semantic (vector) assist to
                          # verify --hint's nearest-phrase rescue. Off by
                          # default: FTS hints are exact-phrase, vector hints
                          # can suggest paraphrases that will not verify.
"""

class ConfigManager:
    """Load, merge and cache HoardCore TOML configuration."""

    CONFIG_PATH = "hoardcore.toml"
    _instance = None

    def __new__(cls, config_path: str | None = None) -> ConfigManager:
        # Singleton ONLY on the default path. A per-instance config_path must
        # build a fresh, independent instance so callers can point at a
        # non-default file without shared-state contamination.
        if config_path is None:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
            return cls._instance
        return super().__new__(cls)

    def __init__(self, config_path: str | None = None):
        if not hasattr(self, '_initialized'):
            self._config: dict[str, Any] = {}
            _env_path = os.environ.get("HOARDCORE_CONFIG")
            # Explicit pinning: --config flag or HOARDCORE_CONFIG env. An
            # explicit path that does not exist is an error (never silently
            # minted), and relative storage paths resolve against its dir.
            self._explicit_config = config_path is not None or bool(_env_path)
            self.config_path = config_path or _env_path or self.CONFIG_PATH
            self.config_path_resolved = os.path.abspath(self.config_path)
            self._load()
            self._initialized = True

    def _load(self) -> None:
        if not os.path.exists(self.config_path):
            if self._explicit_config:
                raise FileNotFoundError(
                    f"explicit config not found: {self.config_path}")
            logger.info(f"Creating default config: {self.config_path}")
            with open(self.config_path, 'w', encoding='utf-8') as f:
                f.write(DEFAULT_CONFIG.strip())
            # cwd destiny warning: a config in a parent directory is
            # IGNORED by default resolution — say so loudly (stderr via
            # logging) instead of letting an agent verify against a
            # silently-minted empty vault in a subdirectory.
            _parent = os.path.dirname(os.path.abspath(os.getcwd()))
            while True:
                _candidate = os.path.join(_parent, self.CONFIG_PATH)
                if os.path.exists(_candidate):
                    logger.warning(
                        f"Created NEW config at {self.config_path_resolved}; "
                        f"parent config {_candidate} is IGNORED (cwd "
                        "resolution). Pass --config or set "
                        "HOARDCORE_CONFIG to pin it.")
                    break
                _next = os.path.dirname(_parent)
                if _next == _parent:
                    break
                _parent = _next

        try:
            with open(self.config_path, 'rb') as f:
                self._config = tomllib.load(f)
        except Exception as e:
            # Loud, not silent: every setting in the file (cookies, solver,
            # an intentional ssrf_protection=false) is about to be ignored.
            logger.error(
                f"Config parse error in {self.config_path}: {e}. ALL "
                "settings in this file are being IGNORED; using defaults.")
            self._config = self._defaults()

        defaults = self._defaults()
        for key, value in defaults.items():
            if key not in self._config:
                self._config[key] = value
            elif isinstance(value, dict):
                for sub_key, sub_value in value.items():
                    if sub_key not in self._config[key]:
                        self._config[key][sub_key] = sub_value

        if self._explicit_config:
            # Relative storage paths resolve against the CONFIG FILE's
            # directory, not the process cwd — pinning must mean the same
            # vaults from any cwd.
            _cfg_dir = os.path.dirname(self.config_path_resolved)
            _storage = self._config.get("storage") or {}
            for _k in ("root_dir", "artifacts_dir", "local_dir"):
                _v = _storage.get(_k)
                if _v and not os.path.isabs(_v):
                    _storage[_k] = os.path.normpath(
                        os.path.join(_cfg_dir, _v))

    def _defaults(self) -> dict[str, Any]:
        # Single source of truth: the shipped TOML template. Parsing it
        # here (fresh dicts per call) keeps template and defaults from
        # ever drifting apart — tests/test_config_defaults.py pins the
        # equivalence, and SIEGE defaults interpolate from the constants
        # above DEFAULT_CONFIG.
        return tomllib.loads(DEFAULT_CONFIG)

    def get(self, path: str, default: Any = None) -> Any:
        keys = path.split('.')
        value = self._config
        for key in keys:
            if isinstance(value, dict) and key in value:
                value = value[key]
            else:
                return default
        return value

# =============================================================================
# 3. EMBEDDING ENGINE (Vector basis for hybrid retrieval)
# =============================================================================

# Embedding dimensions of the models documented in DEFAULT_CONFIG, known
# WITHOUT loading the model. This lets dense mode stay lazy (the ONNX model
# only loads when a query or ingest actually embeds) while the vault still
# knows the true vector dimension up front — the fingerprint, the vector-scan
# expected byte length, and backfill all depend on it. A model not in this
# table falls back to eager loading so its real dimension is probed.
_KNOWN_DENSE_DIMS: dict[str, int] = {
    "BAAI/bge-small-en-v1.5": 384,
    "intfloat/multilingual-e5-small": 384,
    "BAAI/bge-small-zh-v1.5": 512,
}


# --- Shared hashing, text & claim normalization ---

def _fnv1a(data: bytes) -> int:
    """FNV-1a 64-bit hash. Deterministic feature hashing for the sparse fallback."""
    h = 0xcbf29ce484222325
    for b in data:
        h = ((h ^ b) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return h


def hamming64(a: int, b: int) -> int:
    """Popcount of the XOR of two 64-bit hashes (simhash near-dup distance)."""
    return bin(a ^ b).count("1")


# Near-duplicate index bucketing. To avoid loading the whole chunks_simhash
# table for every ingest (O(N) memory + candidates), each stored simhash also
# records a `bucket` = low 16 bits. Because a hamming distance of <= D changes
# at most D of those 16 bits, every simhash within distance D of a candidate
# has a bucket that is the candidate's bucket with <= D bits flipped — so
# probing only those (sum C(16,i)) bucket values finds all near-duplicates.
_SIMHASH_BUCKET_BITS = 16
_SIMHASH_BUCKET_MASK = (1 << _SIMHASH_BUCKET_BITS) - 1
_SIMHASH_PATTERN_CACHE: dict[int, list[int]] = {}
# SQLite's default max bound variables is ~999; keep a headroom margin so
# bucket probing never raises "too many SQL variables" on large thresholds.
_MAX_SQL_VARIABLES = 900


def is_ad_tracking_url(url: str) -> bool:
    """True if a URL is an ad-redirect or tracking beacon, not content.

    Search engines occasionally surface ad-redirect links (e.g. DuckDuckGo's
    /y.js tracker, Bing's /aclick redirector) as if they were organic results.
    Ingesting one stores an ad landing page as a "source", polluting recall.
    Recognized by host, path, or query markers and dropped before fetch/index.
    """
    if not url or not url.startswith("http"):
        return False
    parts = urlparse(url)
    host = (parts.netloc or "").lower()
    path = (parts.path or "").lower()
    query = (parts.query or "").lower()
    if any(s in host for s in (
            "doubleclick.net", "googlesyndication.com", "googleadservices.com",
            "amazon-adsystem.com", "adsrvr.org", "adservice.google")):
        return True
    # DuckDuckGo ad tracker / Bing ad-click redirector.
    if host == "duckduckgo.com" and path.startswith("/y.js"):
        return True
    if host.endswith("bing.com") and path.startswith("/aclick"):
        return True
    # Explicit ad metadata carried in the query string.
    return any(k in query for k in ("ad_domain=", "ad_provider=", "ad_type=",
                                    "ad_url=", "ad_clickid=", "bct=ad"))


_MARKED_RUN = re.compile(r"[\*`]+")
_WORDISH = re.compile(r"\w")


def _strip_markdown_markers(text: str) -> str:
    """Remove parser-emitted markdown emphasis/code markers (**, *, `) from
    *text*, but ONLY where at least one side is a non-word boundary (whitespace,
    punctuation, or the string edge). A marker glued between two word
    characters — the `*` in `2*3` — is content, not a render artifact, and must
    survive normalization; stripping it would glue tokens together ("2*3" ->
    "23") and open a false-verify vector. A closing marker followed by
    punctuation ("…2025**.") still strips, so quoted sentences ending in
    emphasis keep verifying."""
    if not text or ("*" not in text and "`" not in text):
        return text  # fast path: nothing to strip (the overwhelmingly common case)

    def _repl(m: re.Match[str]) -> str:
        s, e = m.span()
        left_boundary = s == 0 or not _WORDISH.match(text[s - 1])
        right_boundary = e >= len(text) or not _WORDISH.match(text[e])
        return "" if (left_boundary or right_boundary) else m.group(0)

    return _MARKED_RUN.sub(_repl, text)


def normalize_claim(text: str) -> str:
    """Normalize a claim for verbatim matching: fold *typographic* noise only.
    It deliberately does NOT add/remove tokens: "400K" stays distinct from
    "400K+" and reordered words never match. Typography-blind, semantics-strict.
    """
    if not text:
        return ""
    # Strip parser-emitted markdown emphasis/code markers (**bold**, *italic*,
    # `code`) before folding: they are render artifacts, not wording, so a
    # sentence stored as "increased by **17% in 2025**" verifies against
    # "increased by 17% in 2025" (same principle as folding typographic dashes).
    # Applied symmetrically to claim and stored text; boundary-aware, so a
    # marker glued inside a token (2*3) is content and survives.
    t = _strip_markdown_markers(text)
    t = t.translate({
        0x2010: "-", 0x2011: "-", 0x2012: "-", 0x2013: "-",
        0x2014: "-", 0x2015: "-", 0x2212: "-",
        0x2018: "'", 0x2019: "'", 0x201A: "'", 0x201B: "'",
        0x201C: '"', 0x201D: '"', 0x201E: '"', 0x201F: '"',
    })
    # NFKC folds full-width variants (FVPLUS "+"/FVHYPHEN) onto ASCII, and
    # unifies look-alike punctuation; do it on the translated string.
    norm = unicodedata.normalize("NFKC", t)
    # casefold (not lower): full Unicode case folding, so "STRASSE" ≡ "straße"
    # and final sigma ς ≡ σ, matching the documented typography-blind promise.
    return re.sub(r"\s+", " ", norm).strip().casefold()


def _width_like_fragments(fragment: str) -> list[str]:
    """Width-folded LIKE candidate variants for typography-blind verify.

    SQLite lower()/LIKE and the unicode61 FTS tokenizer do not NFKC-fold
    full-width letters/digits, so a stored "ＡＢＣ" row would never be
    shortlisted for an "ABC" claim (or the reverse). Over-widening here is
    sound: `normalize_claim` remains the authoritative verdict on each
    candidate row."""
    nfkc = unicodedata.normalize("NFKC", fragment)
    expanded = "".join(
        "\u3000" if ch == " " else (
            chr(ord(ch) + 0xFEE0) if 0x21 <= ord(ch) <= 0x7E else ch)
        for ch in nfkc)
    return list(dict.fromkeys([fragment, nfkc, expanded]))


def _tidy_markdown_text(text: str) -> str:
    """Strip parser-emitted markdown emphasis/code markers from stored chunk
    text so the vault's canonical text is clean prose (mirrors the verifier's
    marker-strip in `normalize_claim`, applied at ingest so the stored form
    already matches the compared form). Preserves newline structure and leaves
    code fences (```` ``` ````) and their content intact. Collapses only the
    horizontal whitespace a removed marker orphans, so "a **b** c" -> "a b c"
    but line structure is untouched."""
    if not text:
        return text
    in_fence = False
    out: list[str] = []
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            out.append(line)          # keep the fence marker itself
            continue
        if in_fence:
            out.append(line)          # code content left untouched
            continue
        t = _strip_markdown_markers(line)  # strip emphasis + inline code markers
        out.append(re.sub(r"[ \t]{2,}", " ", t))
    return "\n".join(out)


def _nearest_phrase_probe(text: str, needle: str) -> tuple[float, int, int]:
    """Best fuzzy overlap of `needle` in `text`.

    Returns (score, start, size). Score is *needle coverage* — the fraction of
    the claim's normalized length covered by the best matching block — not a
    symmetric similarity. Symmetric ratios punish long-but-topical candidates
    (a full abstract containing every claim keyword scored below an unrelated
    short heading); coverage ranks the chunk that actually explains the claim
    highest regardless of its own length.
    """
    hay = normalize_claim(text)
    if not hay:
        return (0.0, 0, 0)
    m = SequenceMatcher(None, needle, hay).find_longest_match(
        0, len(needle), 0, len(hay))
    score = m.size / len(needle) if len(needle) else 0.0
    return (score, m.b, m.size)


def _fts_token(token: str) -> str:
    """Normalize a single query token for FTS MATCH, aligned with the index.

    The vault uses the `porter unicode61` tokenizer, which treats currency
    symbols as separators: `$13` is indexed as the token `13`, not `$13`. To
    make a keyword/OR-fallback MATCH agree with the stored index, a `$` directly
    followed by digits (e.g. `$13`, `$21.3`, `$1`) is reduced to its digit-only
    form for the FTS phrase — while `verify`'s raw-text `LIKE` still confirms
    the verbatim `$13` for `[V]` (see `normalize_claim`).
    """
    if "$" in token:
        stripped = token.replace("$", "")
        if stripped and stripped[0].isdigit():
            return stripped
    return token


def _token_matches(cursor: sqlite3.Cursor, token: str) -> bool:
    """True if a single quoted FTS token matches at least one stored chunk.

    Used by the hybrid OR-fallback guard: it counts how many distinct query
    tokens are genuinely present in the corpus, so a long research question is
    rescued by the OR fallback only when it is actually topical (>=2 matching
    tokens), never by a single coincidental word. `$`+number tokens are aligned
    to the index via `_fts_token`.
    """
    q = f'"{_fts_token(token)}"'
    try:
        cursor.execute("SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT 1", (q,))
        return cursor.fetchone() is not None
    except sqlite3.OperationalError:
        return False


def _simhash_bucket_patterns(k: int) -> list[int]:
    """All 16-bit masks whose popcount is <= min(k, 16), for hamming probing.

    Probe buckets for a candidate are `candidate_bucket ^ p` over these
    patterns; this set provably contains the bucket of any stored simhash
    within hamming distance k. For thresholds high enough that the pattern set
    would blow past SQLite's bound-variable limit, callers must fall back to a
    full-table scan (see _near_duplicate_candidates).
    """
    k = min(int(k), _SIMHASH_BUCKET_BITS)
    if k in _SIMHASH_PATTERN_CACHE:
        return _SIMHASH_PATTERN_CACHE[k]
    pats: list[int] = []
    for i in range(k + 1):
        for bits in combinations(range(_SIMHASH_BUCKET_BITS), i):
            m = 0
            for b in bits:
                m |= 1 << b
            pats.append(m)
    _SIMHASH_PATTERN_CACHE[k] = pats
    return pats


# Persistent on-disk home for the ONNX embedding model. fastembed's own default
# is `<tempdir>/fastembed_cache`, which lives under /tmp and is wiped on every
# reboot — the reason the model used to be re-downloaded each boot. HoardCore
# therefore points fastembed at a path that survives reboots, so the model is
# fetched exactly once (overridable via `embeddings.cache_dir`).
_DEFAULT_MODEL_CACHE = os.path.join("~", ".cache", "hoardcore", "models")


class EmbeddingsEngine:
    """Turns chunk text into fixed-dimension vectors for hybrid retrieval.

    Default mode is dense: an ONNX-quantized sentence-transformer embedding
    (via fastembed on onnxruntime, no PyTorch) that captures semantic
    similarity. A lightweight sparse fallback (FNV-1a feature hashing of word
    + char n-gram features into a unit vector) remains for environments where
    the dense model is unavailable. Both fuse with FTS5 keyword search via
    Reciprocal Rank Fusion, keeping HoardCore fast and single-file.
    """

    def __init__(self, config: ConfigManager):
        self.config = config
        self.enabled = config.get('embeddings.enabled', True)
        # Mode: "dense" (default, ONNX-quantized sentence-transformer via
        # fastembed) or "sparse" (dependency-light FNV-1a lexical hash). Dense
        # is lazily loaded and falls back to sparse if fastembed is missing.
        self.mode = str(config.get('embeddings.mode', 'dense')).lower()
        self.dim = int(config.get('embeddings.dim', 256))
        # Matryoshka-style dimension truncation (MRL): embed at full model
        # dim, then STORE only the first `mrl_dims` dimensions (models trained
        # for MRL like nomic/mxbai retain most quality when truncated; e.g.
        # 93% retention at 12x compression on OpenAI's text-embedding-3-large).
        # Queries are truncated the same way so cosine stays consistent; the
        # existing backfill dimension-migration rebuilds any stale rows.
        self.mrl_dims = int(config.get('embeddings.mrl_dims', 0) or 0)
        self.base_dim = self.dim
        # Vector storage format: "float32" (4 bytes/dim) or "int8" (1 byte/dim,
        # ~4x smaller vault, tiny recall cost). int8 is applied to dense output
        # only — the sparse hash already produces compact normalized vectors.
        self.quantize = str(config.get('embeddings.quantize', 'float32')).lower()
        if self.mode == 'dense' and self.quantize not in ('float32', 'int8'):
            logger.warning(
                f"Unrecognized quantize={self.quantize!r}; falling back to float32."
            )
            self.quantize = 'float32'
        self._dense = None  # lazy fastembed backend (model + dim)
        # One ONNX forward pass at a time. A single InferenceSession is already
        # internally multi-threaded, so concurrent embed callers only oversubscribe
        # cores. See `vectorize_batch`.
        self._embed_lock = threading.Lock()
        # Offline mode (`embeddings.offline`): load the model from the local
        # cache only, never contacting HuggingFace. Under offline a load failure
        # is surfaced instead of silently demoting to sparse hashing, which would
        # quietly degrade recall quality while every command still "worked".
        self.offline = bool(config.get('embeddings.offline', False))
        self.cache_dir = self._model_cache_dir()
        self._dense_attempted = False
        if self.mode == 'dense':
            model_name = str(config.get('embeddings.dense_model',
                                        'BAAI/bge-small-en-v1.5'))
            known = _KNOWN_DENSE_DIMS.get(model_name)
            if known is not None:
                # The model's dimension is known without loading it: stay lazy
                # (the ONNX model only loads when something actually embeds) —
                # this removes a ~5s model-load tax from every vault-only CLI
                # action (check/stats/verify/search --mode fast).
                self.dim = known
                self.base_dim = known
            else:
                # Exotic model: load eagerly so the real dim is probed once.
                self._load_dense_or_demote()
        if self.mode == 'dense' and self.mrl_dims > 0 and self.mrl_dims < self.base_dim:
            self.dim = self.mrl_dims
            logger.info(
                f"MRL dim truncation active: storing first {self.dim} of "
                f"{self.base_dim} embedding dims."
            )

    def _load_dense_or_demote(self) -> None:
        """Load the dense model once; demote to sparse on failure.

        Under `embeddings.offline` a load failure raises instead of demoting —
        a silently missing model would quietly degrade recall quality while
        every command still "worked". When the dimension was assumed from
        _KNOWN_DENSE_DIMS, the probe result is verified: a mismatch corrects
        self.dim, and the embedding fingerprint changes with it, so cached
        vectors built under the wrong assumption rebuild via the existing
        backfill/fingerprint machinery instead of being served stale.
        """
        self._dense_attempted = True
        try:
            dim = self._load_dense()
        except Exception as e:  # fastembed missing or model download failed
            if self.offline:
                raise RuntimeError(
                    f"embeddings.offline=true but the model could not be "
                    f"loaded from {self.cache_dir}: {e}. Run one online "
                    f"session (embeddings.offline=false) to download it, or "
                    f"point embeddings.cache_dir at an existing copy."
                ) from e
            logger.warning(
                f"Dense mode requested but unavailable ({e}); "
                f"falling back to sparse lexical hashing."
            )
            self.mode = 'sparse'
            # Reset dim to the configured sparse dim: keeping the assumed
            # dense dim (e.g. 384) would write sparse blobs byte-identical in
            # length to dense ones, and length-only staleness checks could
            # then never tell them apart when dense recovers.
            self.dim = int(self.config.get('embeddings.dim', 256))
            return
        if dim != self.base_dim:
            logger.warning(
                f"Dense model dim {dim} != assumed {self.base_dim}; the "
                f"embedding fingerprint changes, so stale cached vectors "
                f"will rebuild."
            )
            self.base_dim = dim
            self.dim = dim
            if self.mrl_dims > 0 and self.mrl_dims < self.base_dim:
                self.dim = self.mrl_dims

    def _ensure_dense(self) -> bool:
        """Load the dense model on first use; True when dense output is ready.

        Vault-only actions (check/stats/verify/search --mode fast) never call
        this, so they skip the model load entirely; the first embed or
        vector-scan pays it once."""
        if self.mode != 'dense':
            return False
        if not self._dense_attempted:
            self._load_dense_or_demote()
        return self._dense is not None

    @property
    def bytes_per_dim(self) -> int:
        """On-disk bytes per embedding dimension (4 for float32, 1 for int8)."""
        return 1 if (self.mode == 'dense' and self.quantize == 'int8') else 4

    def fingerprint(self) -> str:
        """Cache-safe fingerprint of the embedding configuration.

        The content-addressable vector cache (chunk_vectors_ca) is keyed by
        content hash; without this fingerprint a chunk embedded under an old
        model / dimension / mrl / quantize could be served to the current
        configuration. The fingerprint captures every knob that changes the
        stored bytes (mode, stored dim, mrl truncation, quantize, and the
        dense model name), so a cache hit is only ever served when it was
        built with today's embedding settings.
        """
        model = str(self.config.get('embeddings.dense_model', 'BAAI/bge-small-en-v1.5'))
        parts = "|".join((self.mode, str(self.dim), self.quantize,
                          str(self.mrl_dims), model))
        return hashlib.blake2b(parts.encode("utf-8"), digest_size=8).hexdigest()

    def _model_cache_dir(self) -> str:
        """Resolve the on-disk home for the ONNX model (`embeddings.cache_dir`).

        Empty config -> `~/.cache/hoardcore/models` (XDG-style, persists across
        reboots, shared by every HoardCore clone on the machine). An explicit
        value is expanded (`~`) and used verbatim. The directory is created on
        demand; if it cannot be created (read-only home, permissions) we hand
        fastembed an empty cache_dir so it falls back to its own default rather
        than crashing — the download still works, it just won't persist.
        """
        raw = str(self.config.get('embeddings.cache_dir', '') or '').strip()
        path = os.path.expanduser(raw) if raw else os.path.expanduser(_DEFAULT_MODEL_CACHE)
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as e:
            logger.warning(
                f"Embedding model cache {path!r} is not creatable ({e}); "
                "falling back to fastembed's default (temp) location."
            )
            return ""
        return path

    def _load_dense(self) -> int:
        """Lazily import fastembed and load the ONNX-quantized model.

        The model is cached in `self.cache_dir` (persistent by default), so it
        is downloaded once and reused on every later run. Under
        `embeddings.offline` the load is strictly local — no HuggingFace call —
        and a missing model raises instead of triggering a download.

        Returns the model's embedding dimension. Raises if fastembed is not
        installed or the model cannot be loaded, so the caller can fall back
        to sparse (or fail loudly, in offline mode).
        """
        from fastembed import TextEmbedding

        model_name = str(self.config.get('embeddings.dense_model',
                                         'BAAI/bge-small-en-v1.5'))
        # cache_dir is passed explicitly (never left to fastembed's /tmp
        # default); local_files_only is only set under offline, so a normal run
        # still resolves a *missing* model by downloading it once.
        kwargs: dict[str, Any] = {"cache_dir": self.cache_dir}
        if self.offline:
            kwargs["local_files_only"] = True
        model = TextEmbedding(model_name, **kwargs)

        # Probe a short real token to discover the embedding dimension (an empty
        # string can produce a degenerate vector on some tokenizers).
        probe = next(iter(model.embed(['probe'])), None)
        dim = len(probe) if probe is not None else 384
        if dim <= 0:
            # Fall back to the documented MiniLM dimension if probe is empty.
            dim = 384
        self._dense = (model, dim)
        logger.info(f"Dense embeddings loaded: {model_name} (dim={dim}, "
                    f"cache={self.cache_dir or 'fastembed-default'}"
                    f"{', offline' if self.offline else ''})")
        return dim

    @staticmethod
    def _tokens(text: str) -> list[str]:
        """Word unigrams + 3-gram shingles for sparse lexical features."""
        words = re.findall(r"[a-zà-ÿ0-9']+", text.lower())
        shingles: list[str] = []
        for w in words:
            if len(w) <= 3:
                shingles.append(w)
                continue
            for i in range(len(w) - 2):
                shingles.append(w[i:i + 3])
        return words + shingles

    def _hash_vector(self, text: str) -> bytes:
        """Feature-hash tokens into an L2-normalized float32 vector."""
        vec = [0.0] * self.dim
        counts: dict[str, int] = {}
        for t in self._tokens(text):
            counts[t] = counts.get(t, 0) + 1
        for token, n in counts.items():
            digest = _fnv1a(token.encode('utf-8'))
            idx = digest % self.dim
            sign = 1.0 if (digest >> 62) & 1 else -1.0
            vec[idx] += sign * (1.0 + n ** 0.5)
        norm = (sum(v * v for v in vec)) ** 0.5
        if norm > 0:
            vec = [v / norm for v in vec]
        arr = array('f', vec)
        return arr.tobytes()

    def vectorize(self, text: str) -> bytes:
        was_dense = self.mode == 'dense' and self._ensure_dense()
        raw = self._vectorize_dense(text) if was_dense else self._hash_vector(text)
        return self._finalize(raw, was_dense)

    def vectorize_batch(self, texts: list[str]) -> list[bytes]:
        """Embed many texts in a single model call; returns a list aligned to
        `texts`.

        Bit-identical to calling `vectorize` per text (shared normalization and
        post-processing), so batching is a pure throughput win with no recall
        cost. Falls back to per-item embedding if the model returns a mismatched
        count or raises.
        """
        if not texts:
            return []
        if self.mode == 'dense' and self._ensure_dense() and self._dense is not None:
            model, _dim = self._dense
            vectors: list = []
            # Serialized: one ONNX forward pass at a time. A single
            # InferenceSession is already internally multi-threaded, so N
            # concurrent callers (crawler.parallel_workers x the embed pipeline's
            # WORKER_THREADS) oversubscribe every core and spin instead of
            # progressing — observed as 427% CPU with no forward progress on a
            # 27-URL Cloudflare batch. The lock costs nothing when callers are
            # already serialized and prevents the pathological case. BUGFIX
            try:
                with self._embed_lock:
                    vectors = list(model.embed(list(texts)))
            except Exception as e:
                logger.warning(f"Batch embed failed ({e}); per-item fallback.")
            if len(vectors) == len(texts):
                return [
                    self._finalize(self._dense_vec_to_bytes(v) if v is not None else b"", True)
                    for v in vectors
                ]
            logger.warning("Batch embed returned a different count; per-item fallback.")
        return [self.vectorize(t) for t in texts]

    def _dense_vec_to_bytes(self, vec) -> bytes:
        """Normalize a raw dense vector to a unit float32 blob (shared by the
        single- and batch-embedding paths so tokenization/output is identical)."""
        from array import array

        if _np is not None:
            arr = _np.asarray(vec, dtype=_np.float32).reshape(-1)
            norm = float(_np.linalg.norm(arr))
            if norm > 0:
                arr = arr / norm
            return array('f', arr).tobytes()
        arr = list(vec)
        norm = float(sum(v * v for v in arr)) ** 0.5
        if norm > 0:
            arr = [v / norm for v in arr]
        return array('f', arr).tobytes()

    def _finalize(self, vec: bytes, was_dense: bool) -> bytes:
        """Apply mode-specific post-processing (MRL truncation, int8) to a
        serialized vector. Shared by single and batched embedding."""
        if was_dense and self.mrl_dims > 0:
            vec = self._truncate_f32(vec, self.dim)
        if was_dense and self.quantize == 'int8' and vec:
            return self._quantize_int8(vec)
        return vec

    @staticmethod
    def _truncate_f32(vec: bytes, dims: int) -> bytes:
        """Slice a float32 vector blob to its first `dims` dimensions.

        Matryoshka-style truncation for models trained for progressive dim
        reduction (MRL). Query and stored vectors are truncated identically so
        the cosine dimension check stays consistent. Empty/invalid payloads
        pass through unchanged.
        """
        if not vec:
            return vec
        arr = array('f')
        arr.frombytes(vec)
        if len(arr) <= dims:
            return vec
        return array('f', arr[:dims]).tobytes()

    @staticmethod
    def _quantize_int8(vec: bytes) -> bytes:
        """Convert a float32 vector to signed int8 (scale to [-127, 127]).

        Dequantization for cosine is just dividing back by 127, so vectors stay
        comparable without a per-vector scale factor. numpy is ~100x faster
        than the per-element Python loop on the ingest path (50K chunks used to
        pay ~10s of pure-Python quantization); `np.round` and Python `round`
        share the same round-half-to-even rule, so output is bit-identical.
        """
        if _np is not None:
            a = _np.frombuffer(vec, dtype=_np.float32)
            q = _np.clip(_np.round(a * 127.0), -127, 127).astype(_np.int8)
            return q.tobytes()
        arr = array('f')
        arr.frombytes(vec)
        q = array('b', (max(-127, min(127, round(v * 127))) for v in arr))
        return q.tobytes()

    def _vectorize_dense(self, text: str) -> bytes:
        """Encode one text with the loaded dense model, normalized to a unit
        float32 blob. Post-processing (MRL truncation, int8) is applied by
        `_finalize` so the single and batched paths stay byte-identical."""
        dense = self._dense
        if dense is None:
            return b""
        model, _dim = dense
        with self._embed_lock:
            vec = next(iter(model.embed([text])), None)
        if vec is None:
            return b""
        return self._dense_vec_to_bytes(vec)

    @staticmethod
    def cosine(a: bytes, b: bytes, dim: int) -> float:
        """Cosine similarity between two serialized vectors.

        Vectors are stored L2-normalized at build time, so a plain dot product
        equals cosine. int8-quantized vectors are exactly `dim` bytes; float32
        are `dim * 4`. Any other payload length signals corruption or a stale
        embedding format, and is surfaced instead of silently truncated,
        so mismatches are never hidden by a plausible-but-wrong score.
        """
        int8_desc = (dim, dim)
        f32_desc = (dim * 4, dim * 4)
        if (len(a), len(b)) != int8_desc and (len(a), len(b)) != f32_desc:
            logger.warning(
                "vector dim mismatch: query=%d bytes, stored=%d bytes, "
                "expected int8=%d or float32=%d; scoring as 0.0",
                len(a), len(b), dim, dim * 4,
            )
            return 0.0
        if len(a) == dim:  # int8 path
            if _np is not None:
                # Must upcast to int32, NOT int16/int8: the worst-case element
                # product is 127*127 = 16129, and int16 overflows at 32767 in
                # just 2-3 dimensions; int8 would silently wrap. int8's value is
                # 4x smaller on-disk storage, not scan speed — the float32 path
                # below is the fast one (no copy/upcast).
                va = _np.frombuffer(a, dtype=_np.int8).astype(_np.int32)
                vb = _np.frombuffer(b, dtype=_np.int8).astype(_np.int32)
                return float(_np.dot(va, vb)) / (127.0 ** 2)
            va = array('b')
            va.frombytes(a)
            vb = array('b')
            vb.frombytes(b)
            # Both confirmed to be exactly `dim` bytes above, so strict is safe.
            return float(sum(x * y for x, y in zip(va, vb, strict=True))) / (127.0 ** 2)
        # float32 path (all dimensions are identical by the check above)
        if _np is not None:
            va = _np.frombuffer(a, dtype=_np.float32)
            vb = _np.frombuffer(b, dtype=_np.float32)
            return float(_np.dot(va, vb))
        va = array('f')
        va.frombytes(a)
        vb = array('f')
        vb.frombytes(b)
        # Both confirmed to be exactly `dim * 4` bytes above, so strict is safe.
        return float(sum(x * y for x, y in zip(va, vb, strict=True)))

# =============================================================================
# 4. PERSISTENT STORAGE & VAULT (SQLite + Filesystem)
# =============================================================================

# Ingest pipeline tuning (kept modest to stay lightweight)
DB_TIMEOUT           = 30.0


def _env_int(name: str, default: int) -> int:
    """Parse an integer env var; a malformed value falls back to the default
    instead of making the whole module unimportable."""
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


CONNECTION_POOL_SIZE = _env_int("HC_POOL_SIZE", 8)
PIPELINE_QUEUE_SIZE  = 20
WORKER_THREADS       = _env_int("HC_WORKERS", 4)

# Schema versioning: PRAGMA user_version is the source of truth.
# 0 = legacy unversioned vault (pre-0.9.0 inline migrations still run), which
# gets stamped to _SCHEMA_VERSION on open. Future schema changes bump the
# constant and append a (description, DDL) entry to _SCHEMA_MIGRATIONS — never
# edit a shipped migration, append the next one.
_SCHEMA_VERSION = 1
_SCHEMA_MIGRATIONS: dict[int, tuple[str, str]] = {}

class ConnectionPool:
    """Reusable bounded pool of SQLite connections.

    Each connection is configured for WAL mode, a memory-mapped I/O window, an
    in-memory temp store, and a page cache for better concurrent read/write
    throughput than the previous open-a-new-connection-per-query behaviour.
    """

    def __init__(self, db_path: str, pool_size: int = CONNECTION_POOL_SIZE,
                 page_size: int = 16384, read_only: bool = False,
                 memory_name: str | None = None):
        self.db_path = db_path
        self.pool_size = pool_size
        self.page_size = page_size
        self._read_only = read_only
        self._memory_name = memory_name
        self._memory_sealed = False
        self._pool: queue.Queue = queue.Queue(maxsize=pool_size)
        for _ in range(pool_size):
            self._pool.put(self._create_connection())

    def _create_connection(self) -> sqlite3.Connection:
        if self._memory_name:
            # Shared-cache in-memory DB for read-only opens of MISSING
            # vaults: reads see a freshly-initialized empty schema and no
            # file is ever created on disk.
            conn = sqlite3.connect(
                f"file:{self._memory_name}?mode=memory&cache=shared",
                uri=True, timeout=DB_TIMEOUT, check_same_thread=False)
            conn.execute(f"PRAGMA page_size = {self.page_size}")
            if self._memory_sealed:
                conn.execute("PRAGMA query_only = ON")
        elif self._read_only:
            # Physical read-only: SQLite mode=ro — no WAL/journal writes,
            # no schema creation, content writes fail at the engine.
            uri = "file:" + quote(os.path.abspath(self.db_path)) + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=DB_TIMEOUT,
                                   check_same_thread=False)
        else:
            conn = sqlite3.connect(self.db_path, timeout=DB_TIMEOUT,
                                   check_same_thread=False)
            conn.execute(f"PRAGMA page_size = {self.page_size}")
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA mmap_size = 536870912")    # 512 MB mmap window
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA cache_size = -64000")      # 64 MB page cache
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def seal_memory(self) -> None:
        """Make a shared-memory pool physically read-only (query_only) once
        its schema is initialized: future connections inherit it, pooled
        ones get it now."""
        self._memory_sealed = True
        conns: list[sqlite3.Connection] = []
        while not self._pool.empty():
            conns.append(self._pool.get_nowait())
        for conn in conns:
            with suppress(Exception):
                conn.execute("PRAGMA query_only = ON")
            self._pool.put(conn)

    def get(self, timeout: float = 30.0) -> sqlite3.Connection:
        """Acquire a connection, creating an overflow one if the pool is busy."""
        try:
            conn = self._pool.get(timeout=timeout)
            try:
                conn.execute("SELECT 1")
                return conn
            except sqlite3.Error:
                # Discard the dead connection so its fd/WAL handles aren't
                # leaked, and hand out a fresh one in its place.
                with suppress(Exception):
                    conn.close()
                return self._create_connection()
        except queue.Empty:
            return self._create_connection()

    def put(self, conn: sqlite3.Connection) -> None:
        """Return a connection to the pool, or close it if the pool is full."""
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            with suppress(Exception):
                conn.close()

    def close_all(self) -> None:
        """Close every connection currently sitting in the pool."""
        while not self._pool.empty():
            with suppress(Exception):
                self._pool.get_nowait().close()

# Single source for the documents table schema, shared by the legacy rebuild
# and normal creation paths so both can never drift apart.
_DOCUMENTS_DDL = """
    CREATE TABLE documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        url TEXT,
        domain TEXT,
        file_name TEXT,
        content_type TEXT,
        fetched_at REAL,
        parser_used TEXT,
        quality_score REAL,
        total_chunks INTEGER,
        metadata_json TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        content_hash TEXT,
        UNIQUE(url, version)
    )
"""
_DOCUMENTS_DDL_IF_NOT_EXISTS = _DOCUMENTS_DDL.replace(
    "CREATE TABLE documents", "CREATE TABLE IF NOT EXISTS documents", 1)


class VaultManager:
    """Handles SQLite FTS indexing and filesystem storage."""

    def __init__(self, config: ConfigManager, vault_name: str | None = None,
                 event_bus: EventBus | None = None,
                 embeddings: EmbeddingsEngine | None = None,
                 backfill: bool = True, read_only: bool = False):
        self.config = config
        self.vault_name = vault_name
        self.bus = event_bus
        root_dir = config.get('storage.root_dir', 'hoardcore_data')
        if vault_name:
            # Guard against path traversal: a vault name must be a single
            # path-safe token (no separators, '..', or leading dots).
            safe = re.sub(r'[^A-Za-z0-9._-]+', '-', vault_name).strip('.-')
            if not safe:
                # An empty sanitized name ("..", ".", "---") must never alias
                # the shared default vault: refuse instead of falling back.
                raise ValueError(f"invalid vault name: {vault_name!r}")
            if safe != vault_name:
                logger.warning(
                    f"Sanitized vault name {vault_name!r} -> {safe!r}"
                )
                vault_name = safe
            self.vault_name = vault_name
            root_dir = os.path.join(root_dir, vault_name)
        self.root_dir = root_dir
        self.read_only = read_only
        if not read_only:
            os.makedirs(self.root_dir, exist_ok=True)
        self.artifacts_dir = config.get('storage.artifacts_dir', 'artifacts')
        if not read_only:
            os.makedirs(self.artifacts_dir, exist_ok=True)
        self.root_dir = os.path.abspath(self.root_dir)
        self.db_path = os.path.join(self.root_dir, 'vault.db')
        # One EmbeddingsEngine is shared across companion vaults (multi-vault
        # reads previously built one engine — and, eagerly, one dense model —
        # per vault). Callers may inject their own; None builds a fresh one,
        # which keeps per-instance isolation for tests.
        self.embeddings = embeddings or EmbeddingsEngine(config)
        self._vector_dim = self.embeddings.dim
        self.page_size = int(config.get('storage.page_size', 16384))
        # Physical read-only (cross-vault companions): an existing vault
        # opens SQLite mode=ro with NO schema initialization; a MISSING
        # vault gets an empty shared-memory schema instead of creating
        # directories/DB files on disk (a typo'd companion name must not
        # silently mint a vault). Content reads then behave exactly like
        # an empty vault; content writes fail at the engine.
        self._db_missing = bool(read_only
                                and not os.path.exists(self.db_path))
        if self._db_missing:
            _mem = "hcro_" + hashlib.blake2b(
                os.path.abspath(self.db_path).encode("utf-8"),
                digest_size=8).hexdigest()
            self._pool = ConnectionPool(self.db_path, CONNECTION_POOL_SIZE,
                                        self.page_size, memory_name=_mem)
            self._init_db()
            self._pool.seal_memory()
        else:
            self._pool = ConnectionPool(self.db_path, CONNECTION_POOL_SIZE,
                                        self.page_size, read_only=read_only)
            if not read_only:
                self._init_db()
        # Brute-force vector-scan cache (numpy matmul): keyed on the vault's
        # vector count so a rebuild happens exactly when a new row lands.
        # MUST exist before backfill_vectors(): a pending rebuild clears this
        # cache during __init__ (AttributeError on fresh/partially-vectorized
        # vaults otherwise).
        self._vec_mat_cache: dict[str, Any] = {"count": None}
        # Backfills are writes: read-only consumers (search/verify/audit/
        # stats/... and cross-vault companions) pass backfill=False so that
        # merely opening a vault never mutates its CONTENT as a side effect
        # of reading. (A writable open may still create/initialize schema
        # for a brand-new vault; read_only opens never touch disk at all.)
        if backfill and not read_only:
            self.backfill_vectors()
            # Cross-URL ledger for recall-time chrome demotion (one-off).
            self.backfill_chunk_urls()

        # Lazy-loaded cross-encoder reranker (embeddings.reranker_model).
        self._reranker = None

    @contextmanager
    def _db(self) -> Iterator[tuple[sqlite3.Connection, sqlite3.Cursor]]:
        """Yield a committed-on-success, surfaced-on-exception DB cursor.

        Uses the connection pool (WAL + mmap + page cache). Guarantees the
        connection is always returned to the pool and transactions are never
        left dangling, even if a query raises mid-method.
        """
        conn = self._pool.get()
        try:
            cursor = conn.cursor()
            yield conn, cursor
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            self._pool.put(conn)

    @staticmethod
    def _fetched_at_by_url(cursor: sqlite3.Cursor,
                           urls: list[str]) -> dict[str, float]:
        """Latest document fetch timestamp per URL (for recency decay)."""
        if not urls:
            return {}
        out: dict[str, float] = {}
        for i in range(0, len(urls), _MAX_SQL_VARIABLES):
            batch = urls[i:i + _MAX_SQL_VARIABLES]
            placeholders = ",".join("?" * len(batch))
            cursor.execute(
                f"SELECT url, MAX(fetched_at) FROM documents "  # nosec B608
                f"WHERE url IN ({placeholders}) GROUP BY url",
                batch,
            )
            out.update(cursor.fetchall())
        return out

    @staticmethod
    def _write_vector_rows(cursor: sqlite3.Cursor,
                           vec_rows: list[tuple[int, str, Any]]) -> None:
        """Persist a batch of (chunk_rowid, url, vector) rows."""
        if vec_rows:
            cursor.executemany(
                "INSERT OR REPLACE INTO chunk_vectors "
                "(chunk_rowid, url, vector) VALUES (?, ?, ?)",
                vec_rows,
            )

    def _init_db(self) -> None:
        """Initialize SQLite with FTS5 virtual table."""
        with self._db() as (_conn, cursor):
            # Enable FTS5
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")

            # --- v0.6.0 schema migration ----------------------------------
            # Older vaults (pre-0.6.0) had documents without `version` /
            # `content_hash` and a UNIQUE(url) constraint. Rebuild the table in
            # place, preserving existing rows (each becomes version 1).
            cursor.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='documents'"
            )
            row = cursor.fetchone()
            if row and "version" not in (row[0] or ""):
                logger.info("Migrating documents table to v0.6.0 schema (WORM versions).")
                cursor.execute("ALTER TABLE documents RENAME TO documents_old")
                cursor.execute(_DOCUMENTS_DDL)
                cursor.execute("""
                    INSERT INTO documents (
                        id, url, domain, file_name, content_type, fetched_at,
                        parser_used, quality_score, total_chunks, metadata_json,
                        version
                    )
                    SELECT id, url, domain, file_name, content_type, fetched_at,
                           parser_used, quality_score, total_chunks, metadata_json,
                           1
                    FROM documents_old
                """)
                cursor.execute("DROP TABLE documents_old")

            # Main table for metadata
            cursor.execute(_DOCUMENTS_DDL_IF_NOT_EXISTS)

            # Cross-URL occurrence ledger for site-chrome detection at RECALL.
            # A chunk whose text appears on N distinct URLs is boilerplate
            # replicated by a template (nav menus, accessibility statements,
            # cookie banners) — it is real stored evidence, but it is not
            # page-specific, and on a large site it outranks the actual topical
            # content in every hybrid recall. This table counts DISTINCT urls per
            # chunk hash so recall can demote those hits WITHOUT deleting
            # anything: the text stays in the vault and stays verifiable.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS chunk_urls (
                    chunk_hash TEXT,
                    url TEXT,
                    PRIMARY KEY (chunk_hash, url)
                )
            """)
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_chunk_urls_hash ON chunk_urls(chunk_hash)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_chunk_urls_url ON chunk_urls(url)"
            )
            # Tiny key/value store for one-off migration stamps (e.g.
            # chunk_urls_backfilled) whose completion a count comparison
            # cannot prove.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS vault_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)

            # Content-addressable chunk index for cross-document deduplication.
            # chunk_hash is the BLAKE2b-256 of the raw chunk text. The vector
            # table is keyed by this hash so identical chunks share one vector.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS chunks_ca (
                    chunk_hash TEXT PRIMARY KEY,
                    text TEXT NOT NULL,
                    url TEXT,
                    header_path TEXT,
                    metadata_json TEXT,
                    first_seen REAL
                )
            """)

            # FTS5 virtual table for full-text search
            cursor.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    url,
                    header_path,
                    text,
                    metadata_json,
                    tokenize = 'porter unicode61'
                )
            """)

            # No automatic cascade on document delete: chunks_fts rows carry no
            # version column, so a URL-scoped DELETE would nuke every version's
            # chunks on a single-row surgery. Nothing in the normal flow
            # deletes documents (WORM append-only), so the old URL-scoped
            # trigger is dropped to remove that data-loss trap; users pruning
            # rows by hand own the chunks accordingly.
            cursor.execute("DROP TRIGGER IF EXISTS documents_after_delete")

            # Vector index for hybrid retrieval. chunk_rowid mirrors the implicit
            # rowid of chunks_fts rows so vector and FTS results can be fused.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS chunk_vectors (
                    chunk_rowid INTEGER PRIMARY KEY,
                    url TEXT,
                    vector BLOB
                )
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_chunk_vec_url ON chunk_vectors(url)")

            # Recency weighting looks up documents by (url, fetched_at);
            # this index turns those searches from O(N) scans into index seeks.
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_url_fetched "
                "ON documents(url, fetched_at DESC)"
            )

            # Content-addressable vector cache: identical chunks share one
            # embedding, so cross-document duplicate text is embedded once.
            # embed_fp stores the embedding-config fingerprint that built the
            # vector; a cache entry is only served when its fingerprint matches
            # the current embedding settings (model/dim/mrl/quantize), so a
            # stale cross-model vector can never be reused.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS chunk_vectors_ca (
                    chunk_hash TEXT PRIMARY KEY,
                    vector BLOB,
                    embed_fp TEXT
                )
            """)
            _ca_cols = [c[1] for c in cursor.execute(
                "PRAGMA table_info(chunk_vectors_ca)").fetchall()]
            if 'embed_fp' not in _ca_cols:
                cursor.execute("ALTER TABLE chunk_vectors_ca ADD COLUMN embed_fp TEXT")

            # Near-duplicate index (optional, indexer.near_dedup): a 64-bit
            # simhash per stored chunk. Exact content handling stays in
            # chunks_ca; this catches near-identical re-crawled text whose
            # boilerplate differs. First-write wins, like chunks_ca.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS chunks_simhash (
                    simhash INTEGER PRIMARY KEY,
                    chunk_hash TEXT,
                    url TEXT,
                    text TEXT,
                    first_seen REAL,
                    bucket INTEGER
                )
            """)

            # Vaults created before the bucket-based near-dup probe index lack
            # the column; add and backfill it before any bucket queries run.
            cols = [c[1] for c in cursor.execute(
                "PRAGMA table_info(chunks_simhash)").fetchall()]
            if 'bucket' not in cols:
                cursor.execute("ALTER TABLE chunks_simhash ADD COLUMN bucket INTEGER")
                cursor.execute(
                    "UPDATE chunks_simhash SET bucket = simhash & ?",
                    (_SIMHASH_BUCKET_MASK,),
                )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_chunks_simhash_bucket "
                "ON chunks_simhash(bucket)"
            )

            # --- Schema versioning ---
            # PRAGMA user_version is the single source of truth. 0 marks a
            # legacy (pre-0.9.0) vault: the inline migrations above already
            # brought the schema current, so stamp it to baseline. Newer
            # versions run the numbered migrations in order — each migration
            # is appended to _SCHEMA_MIGRATIONS, never edited, and the version
            # bump commits atomically with the DDL (SQLite DDL is
            # transactional).
            current_ver = cursor.execute("PRAGMA user_version").fetchone()[0]
            if current_ver == 0:
                cursor.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
                logger.info(f"Vault stamped baseline schema version {_SCHEMA_VERSION}.")
            elif current_ver < _SCHEMA_VERSION:
                for target in range(current_ver + 1, _SCHEMA_VERSION + 1):
                    migration = _SCHEMA_MIGRATIONS.get(target)
                    if migration is None:
                        raise sqlite3.OperationalError(
                            f"Missing schema migration for version {target}"
                        )
                    description, statements = migration
                    logger.info(f"Applying schema migration {target}: {description}")
                    for statement in (s.strip() for s in statements.split(";") if s.strip()):
                        cursor.execute(statement)
                    cursor.execute(f"PRAGMA user_version = {target}")
            elif current_ver > _SCHEMA_VERSION:
                logger.error(
                    f"Vault schema version {current_ver} is newer than this build "
                    f"supports ({_SCHEMA_VERSION}); refusing to open it."
                )
                raise sqlite3.OperationalError(
                    f"vault schema v{current_ver} > supported v{_SCHEMA_VERSION}"
                )

    def _get_domain_folder(self, url: str) -> str:
        parsed = urlparse(url)
        domain = parsed.netloc or "unknown_domain"
        domain = re.sub(r'[^\w\-\.]', '_', domain)
        folder = os.path.join(self.root_dir, domain)
        os.makedirs(folder, exist_ok=True)
        os.makedirs(os.path.join(folder, 'binaries'), exist_ok=True)
        os.makedirs(os.path.join(folder, 'extracted'), exist_ok=True)
        return folder

    def _generate_filename(self, url: str, content_type: str) -> str:
        """Generate a safe filename from URL."""
        parsed = urlparse(url)
        path = parsed.path or '/'
        name = os.path.basename(path) or 'index'
        # Remove query strings
        name = re.sub(r'\?.*$', '', name)
        # Sanitize characters that are illegal in filenames on some platforms
        # (Windows `:`/`*`, path separators, etc.) instead of hoping the URL
        # author cooperated.
        name = re.sub(r'[^A-Za-z0-9._-]+', '_', name).strip('.-') or 'index'
        if not name:
            name = hashlib.blake2b(url.encode(), digest_size=8).hexdigest()[:16]

        # Determine extension
        ext_map = {
            'application/pdf': '.pdf',
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
            'application/epub+zip': '.epub',
            'text/html': '.html',
            'text/plain': '.txt'
        }
        ext = ext_map.get(content_type, '.bin')
        # Ensure unique by hashing. BLAKE2b-64 (16 hex chars) has a negligible
        # collision risk, vs the old 24-bit MD5 suffix which hit a 50% collision
        # probability around 4k URLs and silently overwrote files.
        hash_suffix = hashlib.blake2b(url.encode(), digest_size=8).hexdigest()[:16]
        return f"{name}_{hash_suffix}{ext}"

    def save_binary(self, url: str, content_type: str, data: bytes) -> str:
        """Save binary file to domain/binaries/ folder."""
        folder = self._get_domain_folder(url)
        bin_dir = os.path.join(folder, 'binaries')
        filename = self._generate_filename(url, content_type)
        bin_path = os.path.join(bin_dir, filename)

        if not os.path.exists(bin_path):
            with open(bin_path, 'wb') as f:
                f.write(data)
            logger.info(f"Saved binary: {bin_path}")
        return bin_path

    def save_extracted_text(self, url: str, markdown: str, chunks: list[Chunk], meta: dict[str, Any]) -> None:
        """Save extracted text and chunks to domain/extracted/."""
        folder = self._get_domain_folder(url)
        ext_dir = os.path.join(folder, 'extracted')

        # Create a safe filename
        filename = self._generate_filename(url, meta.get('content_type', 'text/plain'))
        base_name = os.path.splitext(filename)[0]

        # Save full markdown
        md_path = os.path.join(ext_dir, f"{base_name}.content.md")
        with open(md_path, 'w', encoding='utf-8') as f:
            f.write(markdown)

        # Save chunks JSON
        chunks_path = os.path.join(ext_dir, f"{base_name}.chunks.json")
        with open(chunks_path, 'w', encoding='utf-8') as f:
            json.dump([c.to_dict() for c in chunks], f, indent=2, ensure_ascii=False)

        logger.info(f"Saved extracted text to {ext_dir}")

    @staticmethod
    def _simhash(tokens: list[str]) -> int:
        """63-bit simhash over token features (FNV-1a feature hashing).

        Standard weighted simhash: each token's 64-bit hash votes up/down on
        every bit; the sign of each bit's total vote becomes the bit value.
        The top bit is forced clear so the value always fits SQLite's *signed*
        64-bit INTEGER — otherwise ~44% of documents fail ingest with
        "Python int too large to convert to SQLite INTEGER". All bits still
        vote; comparisons only ever see masked values, so hamming distances
        between them are unaffected.
        """
        v = [0] * 64
        for t in set(tokens):
            h = _fnv1a(t.encode("utf-8"))
            for i in range(64):
                v[i] += 1 if (h >> i) & 1 else -1
        out = 0
        for i in range(63):
            if v[i] > 0:
                out |= 1 << i
        return out

    def _drop_near_dupes(self, cursor: sqlite3.Cursor, url: str,
                         chunks: list[Chunk]) -> list[Chunk]:
        """Drop chunks near-duplicate (simhash hamming <= threshold) to already
        stored text, optionally, when config indexer.near_dedup is true.

        READ-ONLY: no simhash rows are written here. Recording the kept
        chunks' simhashes is `_record_simhashes`, called inside the writer's
        transaction — previously the filter INSERTed in its own committed
        transaction, so a crash between the two left "ghost" simhash rows for
        never-stored chunks that then filtered every future re-ingest of the
        same content to zero, silently.

        Exact-duplicate handling stays in chunks_ca; this catches near-identical
        re-crawled pages whose boilerplate differs. Off by default because
        collapsing cross-source corroborating text would hide evidence — enable
        when crawling large sites and duplicate growth matters.
        """
        if not self.config.get('indexer.near_dedup', False):
            return chunks
        threshold = int(self.config.get('indexer.near_dedup_threshold', 3))
        kept: list[Chunk] = []
        local_seen: set[int] = set()
        for chunk in chunks:
            tokens = EmbeddingsEngine._tokens(chunk.text)
            if not tokens:
                kept.append(chunk)  # no lexical features -> cannot judge
                continue
            sh = self._simhash(tokens)
            if self._is_near_duplicate(cursor, sh, threshold, local_seen):
                logger.debug(f"near-dup block (hamming<= {threshold}) for {url}")
                continue
            local_seen.add(sh)
            kept.append(chunk)
        if len(kept) != len(chunks):
            logger.info(f"near-dedup kept {len(kept)}/{len(chunks)} chunks for {url}")
        return kept

    def _record_simhashes(self, cursor: sqlite3.Cursor, url: str,
                          chunks: list[Chunk]) -> None:
        """Persist simhash rows for already-filtered chunks (first-write wins).

        Must run inside the SAME transaction that stores the chunks, so a
        crash can never leave a simhash row whose chunk text was never stored.
        """
        if not self.config.get('indexer.near_dedup', False):
            return
        for chunk in chunks:
            tokens = EmbeddingsEngine._tokens(chunk.text)
            if not tokens:
                continue
            sh = self._simhash(tokens)
            c_hash = hashlib.blake2b(chunk.text.encode("utf-8"),
                                     digest_size=32).hexdigest()
            cursor.execute(
                "INSERT OR IGNORE INTO chunks_simhash "
                "(simhash, chunk_hash, url, text, first_seen, bucket) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (sh, c_hash, url, chunk.text, time.time(),
                 sh & _SIMHASH_BUCKET_MASK),
            )

    def _near_duplicate_candidates(self, cursor: sqlite3.Cursor,
                                   sh: int, threshold: int) -> list[int]:
        """Stored simhashes within hamming `threshold` of `sh`.

        Probes only the buckets that could contain a near-duplicate (see
        _simhash_bucket_patterns) instead of scanning the whole table, so
        ingest cost stays bounded by the near-dup cluster size rather than the
        vault's total chunk count.
        """
        base = sh & _SIMHASH_BUCKET_MASK
        probes = [base ^ p for p in _simhash_bucket_patterns(threshold)]
        if len(probes) > _MAX_SQL_VARIABLES:
            # Pattern count (sum of C(16,i)) explodes past SQLite's bound
            # variable limit at threshold >= 4-5; degrade gracefully to a
            # full-table scan, which stays correct (only slower).
            rows = cursor.execute(
                "SELECT simhash FROM chunks_simhash"
            ).fetchall()
            return [r[0] for r in rows]
        qmarks = ",".join("?" * len(probes))
        rows = cursor.execute(
            f"SELECT simhash FROM chunks_simhash WHERE bucket IN ({qmarks})",  # nosec B608
            probes).fetchall()
        return [r[0] for r in rows]

    def _is_near_duplicate(self, cursor: sqlite3.Cursor, sh: int,
                           threshold: int, local_seen: set[int]) -> bool:
        """True if `sh` is within hamming threshold of a stored or just-kept
        simhash. `local_seen` avoids re-querying the DB for chunks kept earlier
        in the same document.
        """
        for e in local_seen:
            if hamming64(sh, e) <= threshold:
                return True
        for e in self._near_duplicate_candidates(cursor, sh, threshold):
            if e in local_seen:
                continue
            if hamming64(sh, e) <= threshold:
                return True
        return False

    def _write_document(self, cursor: sqlite3.Cursor, url: str,
                        chunks: list[Chunk], meta: dict[str, Any],
                        hashes: list[str],
                        vec_by_hash: dict[str, bytes] | None = None,
                        ) -> tuple[int, list[tuple[int, str, str]]]:
        """Insert the documents row + per-chunk rows in the caller's tx.

        The single writer shared by `index_document` (sequential) and
        `ingest_chunks_parallel` (parallel) — output parity between the two
        paths is a hard requirement, so the SQL lives in exactly one place:
        WORM version allocation, the documents insert, content-addressed
        chunks_ca, the cross-URL chunk_urls ledger, and chunks_fts.
        `hashes` are the chunks' content hashes, aligned by position.

        When `vec_by_hash` is given (parallel path: vectors precomputed
        outside the transaction), chunk_vectors rows are written in the
        same pass and the returned embed-job list is empty. When it is
        None (sequential path), embed jobs (rowid, hash, text) are
        returned so the caller can embed after inserting — the
        _embed_chunk_batch CA-cache write happens on this same cursor.
        Returns (version, embed_jobs).
        """
        domain = urlparse(url).netloc
        content_hash = hashlib.blake2b(
            "\n".join(c.text for c in chunks).encode("utf-8"),
            digest_size=32,
        ).hexdigest()
        cursor.execute(
            "SELECT COALESCE(MAX(version), 0) FROM documents WHERE url = ?",
            (url,),
        )
        version = cursor.fetchone()[0] + 1
        cursor.execute("""
            INSERT INTO documents (
                url, domain, file_name, content_type, fetched_at,
                parser_used, quality_score, total_chunks, metadata_json,
                version, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            url,
            domain,
            meta.get('file_name', ''),
            meta.get('content_type', ''),
            time.time(),
            meta.get('parser_used') or meta.get('parser', 'unknown'),
            meta.get('quality_score', 0.0),
            len(chunks),
            json.dumps(meta),
            version,
            content_hash,
        ))
        embed_jobs: list[tuple[int, str, str]] = []
        vec_rows: list[tuple[int, str, bytes]] = []
        for chunk, c_hash in zip(chunks, hashes, strict=True):
            text = chunk.text
            header = chunk.metadata.get('header_path', 'Root')
            # Canonical dedup entry (INSERT OR IGNORE = first-write wins).
            cursor.execute("""
                INSERT OR IGNORE INTO chunks_ca (
                    chunk_hash, text, url, header_path, metadata_json, first_seen
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (c_hash, text, url, header, json.dumps(chunk.metadata), time.time()))
            # Cross-URL occurrence ledger (chrome detection at recall).
            cursor.execute(
                "INSERT OR IGNORE INTO chunk_urls (chunk_hash, url) VALUES (?, ?)",
                (c_hash, url),
            )
            cursor.execute("""
                INSERT INTO chunks_fts (url, header_path, text, metadata_json)
                VALUES (?, ?, ?, ?)
            """, (url, header, text, json.dumps(chunk.metadata)))
            rowid = cursor.lastrowid
            if vec_by_hash is None:
                if rowid is not None:
                    embed_jobs.append((rowid, c_hash, text))
            elif rowid is not None:
                vec = vec_by_hash.get(c_hash)
                if vec:
                    vec_rows.append((rowid, url, vec))
        self._write_vector_rows(cursor, vec_rows)
        return version, embed_jobs

    def index_document(self, url: str, chunks: list[Chunk], meta: dict[str, Any]) -> None:
        """Insert/update document and chunks in SQLite FTS.

        WORM semantics: re-ingesting the same URL creates a new *version* row
        rather than overwriting the previous one, so the vault is append-only.
        Chunks are content-addressed (BLAKE2b-256); identical chunk text across
        documents shares a single canonical entry and is embedded only once.
        """
        if not self.config.get('indexer.enable_fts', True):
            return

        embed_ok = self.config.get('embeddings.enabled', True)

        with self._db() as (_conn, cursor):
            # Optional near-duplicate filter (indexer.near_dedup) runs inside
            # the same transaction so skipped chunks never half-persist; the
            # kept chunks' simhash rows persist in this transaction too.
            chunks = self._drop_near_dupes(cursor, url, chunks)
            hashes = [
                hashlib.blake2b(c.text.encode("utf-8"), digest_size=32).hexdigest()
                for c in chunks
            ]
            version, embed_jobs = self._write_document(
                cursor, url, chunks, meta, hashes)
            if not embed_ok:
                embed_jobs = []

            # Chunk rows were written by _write_document above; the CA-vector
            # lookup below runs on the SAME connection (no nested pool acquires).

            # Batch-embed the whole document (one model call over many chunks),
            # then write vectors keyed by their FTS rowid. Dedup-aware and
            # bit-identical to per-chunk embedding.
            if embed_jobs:
                vec_by_hash = self._embed_chunk_batch(
                    cursor, [(c_hash, text) for _r, c_hash, text in embed_jobs])
                vec_rows = [
                    (rowid, url, vec_by_hash[c_hash])
                    for rowid, c_hash, _text in embed_jobs
                    if vec_by_hash.get(c_hash) is not None
                ]
                self._write_vector_rows(cursor, vec_rows)
            self._record_simhashes(cursor, url, chunks)

        # chunk_vectors changed; drop the stale vector-scan matrix.
        self._vec_mat_cache.clear()

        if self.bus is not None:
            self.bus.emit("document.ingested", url=url, version=version,
                          chunks=len(chunks))
        logger.info(f"Indexed {len(chunks)} chunks for {url} (v{version})")

    def _ca_lookup(self, cursor: sqlite3.Cursor, hashes: list[str],
                   embed_fp: str, expected: int) -> dict[str, bytes]:
        """Batch content-addressed vector cache lookup, sliced to SQLite's
        bound-variable limit so a huge document degrades to more lookups
        instead of a raised query (a silent failure here used to look like
        "no cache" and re-embed everything). Shared by the sequential
        embed path and the parallel pipeline's pre-pass."""
        cached: dict[str, bytes] = {}
        for i in range(0, len(hashes), _MAX_SQL_VARIABLES):
            slice_h = hashes[i:i + _MAX_SQL_VARIABLES]
            ph = ",".join("?" * len(slice_h))
            try:
                cursor.execute(
                    f"SELECT chunk_hash, vector FROM chunk_vectors_ca "  # nosec B608
                    f"WHERE chunk_hash IN ({ph}) AND embed_fp = ?",
                    (*slice_h, embed_fp),
                )
                for ch, vec in cursor.fetchall():
                    if vec is not None and len(vec) == expected:
                        cached[ch] = vec
            except Exception as e:
                logger.debug(f"CA batch cache lookup failed: {e}")
        return cached

    def _embed_chunk_batch(self, cursor: sqlite3.Cursor,
                           items: list[tuple[str, str]]) -> dict[str, bytes]:
        """Embed many (c_hash, text) items in a single model call, reusing
        content-addressed vectors for any already embedded under the current
        fingerprint.

        Returns `{c_hash: vector_bytes}` for every item that produced a vector
        (cached or freshly embedded). Runs on the caller's connection. Batch
        lookup + batch embed so the model does one forward pass over many texts
        instead of one per chunk; bit-identical output to per-chunk embedding.
        Non-fatal: a failed item is simply absent from the result.
        """
        embed_fp = self.embeddings.fingerprint()
        expected = self.embeddings.dim * self.embeddings.bytes_per_dim
        result: dict[str, bytes] = {}

        # 1. Batch content-addressed cache lookup for every hash at once.
        cached = self._ca_lookup(cursor, [h for h, _t in items],
                                 embed_fp, expected)

        pending: list[tuple[str, str]] = []
        for c_hash, text in items:
            if c_hash in cached:
                result[c_hash] = cached[c_hash]
            else:
                pending.append((c_hash, text))

        if not pending:
            return result

        # 2. Batch-embed only the missing texts, in slices so huge documents
        # don't allocate one giant batch.
        batch_size = int(self.config.get('embeddings.batch_size', 16) or 0)
        if batch_size <= 0:
            batch_size = len(pending)
        for i in range(0, len(pending), batch_size):
            slice_ = pending[i:i + batch_size]
            try:
                vecs = self.embeddings.vectorize_batch([t for _h, t in slice_])
            except Exception as e:
                logger.warning(f"Batch embedding failed ({e}); item skipped.")
                vecs = []
            for (c_hash, _text), vec in zip(slice_, vecs, strict=False):
                if not vec:
                    continue
                result[c_hash] = vec
                with suppress(Exception):
                    cursor.execute(
                        "INSERT OR REPLACE INTO chunk_vectors_ca "
                        "(chunk_hash, vector, embed_fp) VALUES (?, ?, ?)",
                        (c_hash, vec, embed_fp),
                    )
                    if self.bus is not None:
                        self.bus.emit("chunk.embedded", chunk_hash=c_hash,
                                      vector_dim=self.embeddings.dim)
        return result

    def backfill_vectors(self) -> int:
        """Compute and store embeddings for chunks missing one (or with a stale
        dimension). Returns count backfilled.

        If the configured embedding mode/dimension differs from what is stored
        (e.g. switching from the 256-dim sparse hash to a 384-dim dense model),
        the mismatched rows are recomputed in place. Rebuilds are resumable: an
        interrupted run simply leaves some rows stale, which the next run picks
        up, so no destructive DELETE-all is ever needed.
        """
        if not self.config.get('embeddings.enabled', True):
            return 0
        expected_bytes = self._vector_dim * self.embeddings.bytes_per_dim
        stale_dim = False
        with self._db() as (_conn, cursor):
            # Detect dimension mismatch across ALL stored vectors, not just a
            # LIMIT 1 sample: an interrupted earlier backfill can leave some
            # rows fresh and some stale, and a one-row probe would miss it.
            cursor.execute("SELECT COUNT(*) FROM chunk_vectors")
            vec_count = cursor.fetchone()[0]
            if vec_count > 0:
                cursor.execute(
                    "SELECT COUNT(*) FROM chunk_vectors WHERE length(vector) != ?",
                    (expected_bytes,),
                )
                stale_count = cursor.fetchone()[0]
                stale_dim = stale_count > 0
                if stale_dim:
                    logger.info(
                        f"{stale_count} of {vec_count} vectors have a stale "
                        f"dimension (expected {expected_bytes} bytes); "
                        f"recomputing them in place."
                    )

        # Cheap count check: fully vectorized AND matching dim -> 0 work.
        # Skip the count shortcut when dims are stale (rows exist but are wrong).
        if not stale_dim:
            with self._db() as (_conn, cursor):
                cursor.execute("SELECT COUNT(*) FROM chunks_fts")
                fts_count = cursor.fetchone()[0]
            if fts_count == vec_count:
                return 0

        # Select chunks that are missing a vector OR carry a wrong-dimension one,
        # in keyset-paginated batches: each batch is its own committed
        # transaction and the scan advances by rowid, so (a) a long backfill
        # stays resumable and never pins a giant write transaction, and
        # (b) we never INSERT into chunk_vectors while a cursor over a JOIN on
        # chunk_vectors is open — SQLite gives undefined results for rows
        # inserted during a scan, which could skip or double rows.
        count = 0
        embed_fp = self.embeddings.fingerprint()
        batch_sz = max(1, int(self.config.get('embeddings.batch_size', 16) or 0) or 16)
        if stale_dim:
            with self._db() as (_conn, cursor):
                # Any content-addressable vector built by a different embedding
                # setting can never be served again; drop it so the next embed
                # recomputes fresh instead of lazily expiring one row at a time.
                cursor.execute(
                    "DELETE FROM chunk_vectors_ca WHERE embed_fp IS NULL OR embed_fp != ?",
                    (embed_fp,),
                )
                if cursor.rowcount:
                    logger.info(
                        f"Cleared {cursor.rowcount} stale CA cache entries "
                        f"(embedding config changed)."
                    )
        last_rowid = 0
        while True:
            with self._db() as (_conn, cursor):
                cursor.execute(
                    "SELECT c.rowid, c.url, c.text FROM chunks_fts c "
                    "LEFT JOIN chunk_vectors v ON v.chunk_rowid = c.rowid "
                    "WHERE c.rowid > ? AND (v.chunk_rowid IS NULL "
                    "OR length(v.vector) != ?) "
                    "ORDER BY c.rowid LIMIT 1000",
                    (last_rowid, expected_bytes),
                )
                rows = cursor.fetchall()
            if not rows:
                break
            last_rowid = rows[-1][0]
            # Batched embedding: one model forward pass
            # per slice instead of one call per row — ~batch_size-x fewer
            # model invocations during rebuilds. Per-item fallback keeps
            # single bad rows non-fatal.
            with self._db() as (_conn, cursor):
                for i in range(0, len(rows), batch_sz):
                    sl = rows[i:i + batch_sz]
                    try:
                        vecs = self.embeddings.vectorize_batch([t for _r, _u, t in sl])
                    except Exception as e:
                        logger.warning(f"Batch backfill embedding failed ({e}); "
                                       "falling back to per-item.")
                        vecs = [None] * len(sl)
                    vec_rows = [
                        (rowid, url, vec)
                        for (rowid, url, _text), vec in zip(sl, vecs, strict=False)
                        if vec
                    ]
                    self._write_vector_rows(cursor, vec_rows)
                    count += len(vec_rows)
        if count:
            logger.info(f"Backfilled {count} chunk embeddings.")
            self._vec_mat_cache.clear()
        return count

    def backfill_chunk_urls(self) -> int:
        """Populate the cross-URL occurrence ledger for vaults indexed before it
        existed. Returns the number of (chunk_hash, url) pairs recorded.

        Without this a pre-existing vault silently gets no chrome detection (the
        table is empty, every count reads 1) and recall quality would appear to
        regress on upgrade. Runs once: a cheap COUNT comparison short-circuits
        every later open.
        """
        if not self.config.get('indexer.enable_fts', True):
            return 0
        with self._db() as (_conn, cursor):
            def _mark_done() -> None:
                cursor.execute(
                    "INSERT OR REPLACE INTO vault_meta (key, value) "
                    "VALUES ('chunk_urls_backfilled', '1')")

            # Completion stamp FIRST: the count comparison below can never
            # short-circuit on a vault with duplicate chunks (distinct
            # (hash, url) pairs < FTS rows forever), which used to rescan
            # the entire FTS table on every open. The stamp is proof the
            # one-off scan already ran; new ingest maintains the ledger.
            cursor.execute(
                "SELECT value FROM vault_meta "
                "WHERE key = 'chunk_urls_backfilled'")
            if cursor.fetchone():
                return 0
            cursor.execute("SELECT COUNT(*) FROM chunks_fts")
            fts_count = cursor.fetchone()[0]
            if fts_count == 0:
                # Deliberately unstamped: an empty vault may later gain
                # pre-ledger rows that still need the one-off scan.
                return 0
            cursor.execute("SELECT COUNT(*) FROM chunk_urls")
            if cursor.fetchone()[0] >= fts_count:
                _mark_done()
                return 0  # already populated (or over-counted); nothing to do
            logger.info(
                "Backfilling cross-URL chunk ledger for %d chunk(s) (one-off).",
                fts_count,
            )
            inserted = 0
            cursor.execute("SELECT url, text FROM chunks_fts")
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                for url, text in rows:
                    if not text:
                        continue
                    h = hashlib.blake2b(text.encode("utf-8"),
                                        digest_size=32).hexdigest()
                    cursor.execute(
                        "INSERT OR IGNORE INTO chunk_urls (chunk_hash, url) "
                        "VALUES (?, ?)", (h, url),
                    )
                    inserted += cursor.rowcount
                _conn.commit()
            _mark_done()
        if inserted:
            logger.info("Recorded %d cross-URL chunk occurrence(s).", inserted)
        return inserted

    def verify_vault(self) -> bool:
        """Run a three-phase integrity check over the vault.

        Phase 1 — verify every document's chunk count and content hash.
        Phase 2 — verify content-addressable chunks are internally consistent.
        Phase 3 — verify every stored vector's dimension matches the engine.

        Returns True if no errors were found.
        """
        errors = 0
        checks = 0

        # Phase 1: for each URL, the total FTS chunk count must equal the sum of
        # the declared chunk counts across all of that URL's document versions
        # (WORM means one URL may span several version rows). Two GROUP BY
        # queries joined as dicts — not a COUNT query per URL.
        with self._db() as (_conn, cursor):
            declared_by_url = dict(cursor.execute(
                "SELECT url, SUM(total_chunks) FROM documents GROUP BY url"
            ).fetchall())
            actual_by_url = dict(cursor.execute(
                "SELECT url, COUNT(*) FROM chunks_fts GROUP BY url"
            ).fetchall())
            for url, declared_total in declared_by_url.items():
                fts_count = actual_by_url.get(url, 0)
                checks += 1
                if fts_count != declared_total:
                    logger.error(
                        "MISMATCH: %s declares %d chunks (all versions) but FTS has %d",
                        url, declared_total, fts_count,
                    )
                    errors += 1

        # Phase 2: content-addressable chunks must have non-empty text.
        with self._db() as (_conn, cursor):
            cursor.execute("SELECT chunk_hash, text FROM chunks_ca")
            while True:
                batch = cursor.fetchmany(1000)
                if not batch:
                    break
                for c_hash, text in batch:
                    checks += 1
                    recomputed = hashlib.blake2b(
                        (text or "").encode("utf-8"), digest_size=32
                    ).hexdigest()
                    if recomputed != c_hash:
                        logger.error(
                            "CORRUPTION: chunk %s… text hash does not match",
                            c_hash[:16],
                        )
                        errors += 1

        # Phase 3: every vector must match the configured dimension.
        expected_bytes = self._vector_dim * self.embeddings.bytes_per_dim
        with self._db() as (_conn, cursor):
            cursor.execute("SELECT chunk_rowid, length(vector) FROM chunk_vectors")
            while True:
                batch = cursor.fetchmany(1000)
                if not batch:
                    break
                for rid, vlen in batch:
                    checks += 1
                    if vlen != expected_bytes:
                        logger.error(
                            "BAD DIM: vector for chunk %d is %d bytes (expected %d)",
                            rid, vlen, expected_bytes,
                        )
                        errors += 1

        if errors == 0:
            logger.info(f"Vault integrity PASS ({checks} checks).")
        else:
            logger.error(f"Vault integrity FAIL ({errors} error(s) across {checks} checks).")
        return errors == 0

    def stats(self) -> dict[str, Any]:
        """High-level vault statistics for the `stats` action.

        Counts sources (distinct URLs), document versions, chunks, embedded
        vectors, schema version and page size — the numbers a promotion or
        maintenance pass needs to quantify the vault. Uses single aggregate
        queries (batched, not one COUNT per URL).
        """
        with self._db() as (_conn, cursor):
            sources = cursor.execute(
                "SELECT COUNT(DISTINCT url) FROM documents").fetchone()[0]
            doc_versions = cursor.execute(
                "SELECT COUNT(*) FROM documents").fetchone()[0]
            chunks = cursor.execute(
                "SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
            vectors = cursor.execute(
                "SELECT COUNT(*) FROM chunk_vectors").fetchone()[0]
            schema_version = cursor.execute(
                "PRAGMA user_version").fetchone()[0]
            page_size = cursor.execute(
                "PRAGMA page_size").fetchone()[0]
        try:
            db_bytes = os.path.getsize(self.db_path)
        except OSError:
            db_bytes = 0
        dim = getattr(self.embeddings, "dim", None) or 0
        return {
            "vault": self.vault_name,
            "sources": sources,
            "doc_versions": doc_versions,
            "chunks": chunks,
            "vectors": vectors,
            "dim": dim,
            "mode": str(getattr(self.embeddings, "mode", "")),
            "conf_mode": str(self.config.get('embeddings.conf_mode', 'relative')),
            "schema_version": schema_version,
            "page_size": page_size,
            "db_bytes": db_bytes,
        }

    def confidence_distribution(self, probes: int = 4, recall: int = 6) -> dict[str, int]:
        """Run a handful of diagnostic probes through the real hybrid search and
        aggregate the resulting confidence bands.

        Confidence is computed at retrieval time (it is query-relative), so it
        cannot be read from stored rows. This samples how the vault's own
        content actually ranks, so the histogram reveals "all-medium" flatness
        (the sign of a mis-tuned band) versus a healthy high/medium/low spread.

        Probe queries are the most *distinctive* header segments — the deepest,
        longest portion of each header path (e.g. the "… > Yield by region"
        tail, preferring multi-word segments). Generic single-word headers
        ("Production", "Farmers") are avoided: they match too broadly to be
        keyword-backed, so probing them would report a misleading all-medium
        distribution even when real topical queries spread normally.
        """
        # Probing via hybrid search would force the lazy dense model to load
        # for a mere diagnostic. When dense mode is configured but the model
        # has not been loaded/attempted yet, skip the probe (all-zero counts
        # render as "no probe" in stats) instead of taxing every stats run.
        eng = self.embeddings
        if (getattr(eng, "mode", None) == "dense"
                and not getattr(eng, "_dense_attempted", True)):
            return {"high": 0, "medium": 0, "low": 0}
        with self._db() as (_conn, cursor):
            rows = cursor.execute(
                "SELECT header_path FROM chunks_ca "
                "WHERE header_path IS NOT NULL AND trim(header_path) != '' "
                "LIMIT 200").fetchall()
        # Split each header path and keep its deepest segment; rank by length
        # (multi-word, specific) and drop generic single-word labels.
        candidates: list[str] = []
        seen: set[str] = set()
        for (hp,) in rows:
            segs = [s.strip() for s in hp.split(">") if s and s.strip()]
            seg = segs[-1] if segs else ""
            if not seg or seg in seen:
                continue
            seen.add(seg)
            if seg.lower() in ("production", "farmers", "history", "introduction",
                               "overview", "summary", "conclusion", "abstract"):
                continue
            candidates.append(seg)
        # Prefer the longest (most specific, keyword-dense) segments.
        candidates.sort(key=lambda s: len(s.split()), reverse=True)
        phrases = candidates[: max(1, probes * 4)] or sorted(seen) or ["crop"]
        if not phrases:
            return {"high": 0, "medium": 0, "low": 0}
        chosen = phrases[: max(1, probes)]
        counts: dict[str, int] = {"high": 0, "medium": 0, "low": 0}
        for q in chosen:
            for chunk in self.search_vault(q, limit=recall, hybrid=True):
                counts[chunk.metadata.get("confidence", "low")] = \
                    counts.get(chunk.metadata.get("confidence", "low"), 0) + 1
        return counts

    def migrate_page_size(self, target: int | None = None) -> str:
        """Rewrite the vault DB at a different SQLite page size via `VACUUM INTO`.

        SQLite only honors `PRAGMA page_size` while a database file is still
        empty, so vaults created before the 16 KB default keep their old page
        size (typically 4096). This rebuilds the file at `target` bytes per
        page without touching live connections, preserving all data.

        Returns "migrated" if the vault was rewritten, "already" if it was
        already at the target size, or "failed" if the rewrite failed. Three
        distinct outcomes let the CLI surface a failed rebuild instead of
        silently reporting it as "already at target".
        """
        target = int(target or self.page_size)
        with self._db() as (_conn, cursor):
            current = cursor.execute("PRAGMA page_size").fetchone()[0]
        if current == target:
            return "already"

        tmp_path = f"{self.db_path}.ps{target}"
        # SQLite's VACUUM INTO refuses to overwrite an existing file, so clear
        # any stale temp from a previous failed attempt before retrying.
        with suppress(FileNotFoundError):
            os.remove(tmp_path)
        try:
            # A dedicated connection outside the pool so WAL is quiet.
            conn = sqlite3.connect(self.db_path, timeout=DB_TIMEOUT)
            try:
                conn.execute(f"PRAGMA page_size = {target}")
                # Cannot parameterize VACUUM INTO's filename; escape any single
                # quote in the path so a root_dir with one can't break the SQL.
                escaped = tmp_path.replace("'", "''")
                conn.execute(f"VACUUM INTO '{escaped}'")
            finally:
                conn.close()
            with sqlite3.connect(tmp_path) as v:
                new_size = v.execute("PRAGMA page_size").fetchone()[0]
            if new_size != target:
                logger.error(
                    f"migrate_page_size: VACUUM INTO produced {new_size}, "
                    f"expected {target}."
                )
                with suppress(FileNotFoundError):
                    os.remove(tmp_path)
                return "failed"
        except Exception as e:
            logger.error(f"migrate_page_size failed: {e}")
            with suppress(FileNotFoundError):
                os.remove(tmp_path)
            return "failed"

        # Swap the rebuilt file into place and refresh the pool.
        self._pool.close_all()
        os.replace(tmp_path, self.db_path)
        for suffix in ("-wal", "-shm"):
            with suppress(FileNotFoundError):
                os.remove(self.db_path + suffix)
        self.page_size = target
        self._pool = ConnectionPool(self.db_path, CONNECTION_POOL_SIZE, target)
        logger.info(f"Vault page size migrated {current} -> {target} bytes.")
        return "migrated"

    def ingest_chunks_parallel(self, url: str, chunks: list[Chunk],
                               meta: dict[str, Any]) -> None:
        """Ingest chunks through a parallel reader→embed→write pipeline.

        Kept optional (guarded by config 'indexer.parallel'): for typical
        research vaults the sequential path is fast enough, and this avoids
        thread overhead on small batches. When enabled, embedding work is
        spread across WORKER_THREADS threads while the DB writer stays single.
        Output parity with `index_document` is a hard requirement: identical
        chunks reuse content-addressed vectors, the CA cache is populated, and
        simhash rows persist only in the writer's transaction.
        """
        if not self.config.get('indexer.enable_fts', True):
            return
        if not self.config.get('indexer.parallel', False) or len(chunks) < 8:
            return self.index_document(url, chunks, meta)

        # Near-duplicate filter BEFORE the embed pipeline. READ-ONLY: the kept
        # chunks' simhash rows are recorded by _record_simhashes inside the
        # writer's transaction below, so a crash mid-pipeline can never leave
        # ghost rows that permanently filter re-ingests to zero.
        with self._db() as (_conn, cursor):
            chunks = self._drop_near_dupes(cursor, url, chunks)
        if not chunks:
            return

        embed_ok = self.config.get('embeddings.enabled', True)
        # Content-addressed cache first (parity with _embed_chunk_batch): the
        # threaded pipeline used to re-embed every chunk and never populated
        # chunk_vectors_ca, so duplicate text paid full model cost and the
        # sequential path's cache stayed cold.
        c_hashes = [
            hashlib.blake2b(c.text.encode("utf-8"), digest_size=32).hexdigest()
            for c in chunks
        ]
        embed_fp = self.embeddings.fingerprint() if embed_ok else ""
        expected = self.embeddings.dim * self.embeddings.bytes_per_dim
        cached: dict[str, bytes] = {}
        if embed_ok:
            with self._db() as (_conn, cursor):
                cached = self._ca_lookup(cursor, c_hashes, embed_fp, expected)
        pending_idx = [i for i, h in enumerate(c_hashes) if h not in cached]

        batch_size = max(1, int(self.config.get('embeddings.batch_size', 16) or 0) or 16)
        # Slice the PENDING chunks into embedding mini-batches keyed by their
        # start index in the pending list, so the model does one forward pass
        # over several texts per worker instead of one pass per chunk.
        # Bit-identical output.
        pending_texts = [chunks[i].text for i in pending_idx]
        work_batches: list[tuple[int, list[str]]] = [
            (i, pending_texts[i:i + batch_size])
            for i in range(0, len(pending_texts), batch_size)
        ]
        work_q: queue.Queue = queue.Queue(maxsize=PIPELINE_QUEUE_SIZE)
        result_q: queue.Queue = queue.Queue(maxsize=PIPELINE_QUEUE_SIZE)
        error_holder: list[Exception] = []
        # (start, vecs) results aligned to the pending list, then mapped to
        # chunk hashes so cached and freshly embedded vectors share one lookup.
        results: list[bytes | None] = [None] * len(pending_texts)
        embedded: dict[str, bytes] = {}
        # A sentinel is pushed to the WORK queue (not result_q) and consumed
        # by the workers themselves, so shutdown never races the consumer.
        # The reader then collects exactly len(work_batches) results.
        sentinel = (-1, None)

        def _embed_worker() -> None:
            while True:
                start, texts = work_q.get()
                try:
                    if start == -1:
                        return
                    vecs = (self.embeddings.vectorize_batch(texts) if embed_ok
                            else [None] * len(texts))
                except Exception as e:
                    error_holder.append(e)
                    vecs = [None] * len(texts)
                finally:
                    work_q.task_done()
                result_q.put((start, vecs))

        if work_batches:
            # Start the workers, then feed work and sentinels.
            threads = [threading.Thread(target=_embed_worker, daemon=True)
                       for _ in range(WORKER_THREADS)]
            for t in threads:
                t.start()

            # Drain result_q CONCURRENTLY with feeding work_q via a reader
            # thread started BEFORE any feeding. result_q is bounded, so it
            # must be read while the main thread feeds work; otherwise the
            # workers block on result_q.put() once it fills and stop consuming
            # work_q, deadlocking the main thread's work_q.put() — a real hang
            # for any batch larger than PIPELINE_QUEUE_SIZE once embeddings
            # are non-trivial.
            collected: list[tuple[int, object]] = []

            def _collector() -> None:
                # Exactly len(work_batches) real results are produced
                # (sentinels are consumed by workers and produce no result),
                # so this cannot hang.
                for _ in range(len(work_batches)):
                    start, vecs = result_q.get()
                    collected.append((start, vecs))

            reader = threading.Thread(target=_collector, daemon=True)
            reader.start()

            for start, texts in work_batches:
                work_q.put((start, texts))
            # Wake EXACTLY the number of workers we started so none hang.
            for _ in threads:
                work_q.put(sentinel)
            # reader has now collected exactly len(work_batches) results; every
            # worker has seen its sentinel and exited, so join cannot hang.
            reader.join()
            for start, vecs in collected:
                for j, vec in enumerate(vecs):  # type: ignore[arg-type]
                    results[start + j] = vec  # type: ignore[assignment]
            for t in threads:
                t.join()

        for pos, vec in enumerate(results):
            if vec:
                embedded[c_hashes[pending_idx[pos]]] = vec

        # Single writer thread commits the whole batch (dedup + vectors +
        # simhash + CA cache) in ONE transaction.
        with self._db() as (_conn, cursor):
            vec_by_hash: dict[str, bytes] = {
                h: v for h in c_hashes
                if (v := (cached.get(h) or embedded.get(h)))}
            version, _jobs = self._write_document(
                cursor, url, chunks, meta, c_hashes, vec_by_hash)
            self._record_simhashes(cursor, url, chunks)
            if embedded:
                cursor.executemany(
                    "INSERT OR REPLACE INTO chunk_vectors_ca "
                    "(chunk_hash, vector, embed_fp) VALUES (?, ?, ?)",
                    [(h, v, embed_fp) for h, v in embedded.items()],
                )
        # chunk_vectors changed; drop the stale vector-scan matrix.
        self._vec_mat_cache.clear()
        if self.bus is not None:
            for h in embedded:
                self.bus.emit("chunk.embedded", chunk_hash=h,
                              vector_dim=self.embeddings.dim)
        if error_holder:
            logger.warning(f"{len(error_holder)} embedding errors during parallel ingest.")
        if self.bus is not None:
            self.bus.emit("document.ingested", url=url, version=version,
                          chunks=len(chunks), parallel=True)
        logger.info(f"Indexed {len(chunks)} chunks for {url} (v{version}, parallel)")

    TRANSPORT_ERROR_RE = re.compile(
        r"\bhttp error \d{3}\b|\berr_(?:timed_out|connection_[a-z]+|name_not_resolved)\b"
        r"|this page isn['\u2019]t working|took too long to respond"
        r"|gateway time-out|service unavailable|too many requests",
        re.IGNORECASE,
    )

    def find_transport_error_sources(self) -> dict[str, int]:
        """Distinct URLs whose stored chunks look like transport-error stubs
        (historically indexed before the junk detector caught them)."""
        found: dict[str, int] = {}
        with self._db() as (_conn, cursor):
            cursor.execute("SELECT url, text FROM chunks_fts")
            for url, text in cursor.fetchall():
                if text and self.TRANSPORT_ERROR_RE.search(text[:1200]):
                    found[url] = found.get(url, 0) + 1
        return found

    def prune_urls(self, urls: list[str], dry_run: bool = True) -> list[dict[str, Any]]:
        """Remove all indexed traces of the given URLs (documents row, FTS
        chunks, vectors, simhash rows). Content-addressed shared rows in
        chunks_ca/chunk_vectors_ca are left alone by design. Extracted-text
        files on disk are not touched."""
        report: list[dict[str, Any]] = []
        # Table names are compile-time constants below (never interpolated),
        # so every statement is fully static apart from the bound ? parameter.
        count_sql = {
            "chunks_fts": "SELECT COUNT(*) FROM chunks_fts WHERE url = ?",
            "chunk_vectors": "SELECT COUNT(*) FROM chunk_vectors WHERE url = ?",
            "chunks_simhash": "SELECT COUNT(*) FROM chunks_simhash WHERE url = ?",
            "chunk_urls": "SELECT COUNT(*) FROM chunk_urls WHERE url = ?",
            "documents": "SELECT COUNT(*) FROM documents WHERE url = ?",
        }
        delete_sql = {
            "chunks_fts": "DELETE FROM chunks_fts WHERE url = ?",
            "chunk_vectors": "DELETE FROM chunk_vectors WHERE url = ?",
            "chunks_simhash": "DELETE FROM chunks_simhash WHERE url = ?",
            # The cross-URL ledger must follow the chunks it describes: leaving
            # its rows behind inflates every chrome count for the remaining
            # pages, so content that is now unique keeps being demoted as if it
            # were still a site-wide template.
            "chunk_urls": "DELETE FROM chunk_urls WHERE url = ?",
            "documents": "DELETE FROM documents WHERE url = ?",
        }
        with self._db() as (conn, cursor):
            for url in urls:
                counts = {}
                for table, sql in count_sql.items():
                    try:
                        cursor.execute(sql, (url,))
                        counts[table] = cursor.fetchone()[0]
                    except sqlite3.OperationalError:
                        counts[table] = 0
                total = sum(counts.values())
                entry = {"url": url, "rows": counts, "total": total,
                         "deleted": 0}
                if not dry_run and total:
                    for sql in delete_sql.values():
                        cursor.execute(sql, (url,))
                    conn.commit()
                    entry["deleted"] = total
                report.append(entry)
        return report

    def latest_content_hash(self, url: str) -> str | None:
        """Return the newest stored `content_hash` for a URL, or None.

        Local ingestion uses this to skip re-indexing a file whose extracted
        content is unchanged since the last ingest (content-based freshness
        instead of the HTTP cache TTL): identical content -> identical hash ->
        no new WORM version is written. `--force` bypasses the check.
        """
        with self._db() as (_conn, cursor):
            cursor.execute(
                "SELECT content_hash FROM documents WHERE url = ? "
                "ORDER BY version DESC LIMIT 1",
                (url,),
            )
            row = cursor.fetchone()
        return row[0] if row else None

    @staticmethod
    def _fts_query(query: str, op: str = "AND") -> str | None:
        """Build a safe FTS5 MATCH expression from a raw user query.

        Wraps each whitespace token as a quoted phrase so FTS operators
        (quotes, parentheses, *, ^, :, -) in user input cannot alter the
        query semantics or raise syntax errors. Returns None if the query
        contains no usable tokens (e.g. empty, punctuation-only).

        `op` joins the quoted tokens: "AND" requires every token (strict, used
        for the fts_fast strong-signal gate and exact recall), "OR" matches any
        token (lenient fallback so a long research question with a couple of
        absent terms still surfaces keyword-backed candidates instead of
        collapsing to a pure-vector search).
        """
        tokens = []
        for token in re.findall(r'\S+', query):
            cleaned = re.sub(r'["()*^:\-]', ' ', token)
            cleaned = ' '.join(cleaned.split())
            if cleaned:
                tokens.append(f'"{_fts_token(cleaned)}"')
        if not tokens:
            return None
        return f' {op} '.join(tokens)

    def search_vault(self, query: str, limit: int = 20, domain: str | None = None,
                     hybrid: bool | None = None, max_per_source: int = 0) -> list[Chunk]:
        """Perform FTS5 search (or hybrid FTS+vector when enabled).

        Args:
            query: free-text query.
            limit: max results.
            domain: restrict to a netloc substring, if given.
            hybrid: None -> use config; True/False -> override.
            max_per_source: cap on chunks from any one source URL in the result
                (0 = unlimited). Research recall uses this to keep the set
                source-diverse so a single rich page can't crowd out every other
                source.
        """
        if not self.config.get('indexer.enable_fts', True):
            return []

        if not query or not query.strip():
            return []  # empty/whitespace query -> no results, not a crash

        use_hybrid = self.config.get('embeddings.hybrid_search', True) if hybrid is None else hybrid
        if use_hybrid and self.embeddings.enabled:
            return self._search_hybrid(query, limit, domain, max_per_source=max_per_source)

        results = []
        with self._db() as (_conn, cursor):
            fts_match = self._fts_query(query)
            if not fts_match:
                return []  # punctuation-only query -> nothing to match
            where = "chunks_fts MATCH ?"
            params: list[Any] = [fts_match]

            if domain:
                where += " AND url LIKE ?"
                params.append(f'%{domain}%')

            # FTS5 query with ranking. When a per-source cap is active, fetch
            # a deeper pool so the cap-walk can still fill `limit` with
            # diverse sources instead of truncating in SQL first.
            pool = limit * 4 if max_per_source > 0 else limit
            sql = f"SELECT url, header_path, text, metadata_json, rank, rowid FROM chunks_fts WHERE {where} ORDER BY rank LIMIT ?"  # nosec B608
            cursor.execute(sql, (*params, pool))

            rows = cursor.fetchall()
            if max_per_source > 0:
                per_src: dict[str, int] = {}
                capped: list[tuple[Any, ...]] = []
                for row in rows:
                    if len(capped) >= limit:
                        break
                    if per_src.get(row[0], 0) >= max_per_source:
                        continue
                    per_src[row[0]] = per_src.get(row[0], 0) + 1
                    capped.append(row)
                rows = capped
            for row in rows:
                url, header_path, text, meta_json, rank, rowid = row
                meta = json.loads(meta_json)
                meta['search_rank'] = rank
                meta['source_url'] = url
                meta['chunk_id'] = rowid
                meta['keyword_hit'] = True
                meta['retrieval'] = 'fts'
                results.append(Chunk(text=text, metadata=meta))
            self._stamp_corroboration(cursor, results)

            # Same site-chrome demotion as the hybrid path: an FTS-only query
            # over a template-heavy site returns the nav menu verbatim, and it
            # must not outrank the page body just because it repeats more often.
            content, chrome = self._split_chrome(cursor, results)

        return (content + chrome) if content else results

    def _stamp_corroboration(self, cursor: sqlite3.Cursor,
                             chunks: list[Chunk]) -> None:
        """Stamp each hit with `corroborated`: how many distinct source URLs in
        this vault hold the exact same chunk text (1 = uncorroborated).

        Distinct-URL corroboration is not independence (syndicated reprints
        inflate it), but exact-duplicate text across sources is the cheapest
        honesty signal an agent can read before deciding what to cite. One
        grouped scan over the final hit set only."""
        if not chunks:
            return
        texts = list({c.text for c in chunks})
        try:
            # Fast path: when the chunk_urls ledger backfill has stamped
            # completion, corroboration counts are an indexed (hash, url)
            # PK-prefix lookup instead of an FTS table scan per recall.
            # An unstamped (legacy, not-yet-healed) ledger falls through to
            # the exact FTS scan below, since read-only opens skip backfill.
            try:
                stamped = cursor.execute(
                    "SELECT value FROM vault_meta "
                    "WHERE key = 'chunk_urls_backfilled'").fetchone()
            except sqlite3.OperationalError:
                stamped = None
            if stamped:
                by_hash: dict[str, int] = {}
                hashes = [hashlib.blake2b(t.encode("utf-8"),
                                          digest_size=32).hexdigest()
                          for t in texts]
                for i in range(0, len(hashes), _MAX_SQL_VARIABLES):
                    slice_h = hashes[i:i + _MAX_SQL_VARIABLES]
                    ph = ",".join("?" * len(slice_h))
                    cursor.execute(
                        f"SELECT chunk_hash, COUNT(DISTINCT url) FROM chunk_urls "  # nosec B608
                        f"WHERE chunk_hash IN ({ph}) GROUP BY chunk_hash",
                        slice_h,
                    )
                    by_hash.update(dict(cursor.fetchall()))
                for c in chunks:
                    h = hashlib.blake2b(c.text.encode("utf-8"),
                                        digest_size=32).hexdigest()
                    n = by_hash.get(h)
                    if n:
                        c.metadata['corroborated'] = n
                return
            for i in range(0, len(texts), _MAX_SQL_VARIABLES):
                slice_t = texts[i:i + _MAX_SQL_VARIABLES]
                ph = ",".join("?" * len(slice_t))
                cursor.execute(
                    f"SELECT text, COUNT(DISTINCT url) FROM chunks_fts "  # nosec B608
                    f"WHERE text IN ({ph}) GROUP BY text",
                    slice_t,
                )
                counts = dict(cursor.fetchall())
                for c in chunks:
                    n = counts.get(c.text)
                    if n:
                        c.metadata['corroborated'] = n
        except sqlite3.OperationalError as e:
            logger.debug(f"corroboration probe skipped: {e}")

    def _vector_scan(self, cursor: sqlite3.Cursor, qvec: bytes,
                     top_k: int, domain: str | None) -> list[tuple[float, int, str]]:
        """Brute-force cosine over the whole vector table in one numpy matmul.

        All stored vectors are loaded into a single contiguous float32 buffer
        and dotted with the query vector — BLAS/LAPACK speed instead of a
        per-row Python cosine loop, which is ~15x slower on a 100k-row vault
        (H2.11, B2: one fetchall, one buffer, no per-row Python). The matrix
        is cached keyed on (row count, total vector bytes) so repeated
        searches on an unchanged vault skip BOTH the blob read and the
        rebuild: cache validation probes COUNT(*)+SUM(length(vector)) —
        metadata pages only — instead of re-reading every blob just to learn
        nothing changed (measured ~10x warm-path win at 50K vectors).
        Falls back to the per-row cosine path when numpy is absent or a
        payload is malformed.
        """
        vec_where = ""
        vec_params: list[Any] = []
        if domain:
            vec_where = " WHERE url LIKE ?"
            vec_params.append(f'%{domain}%')
        expected_bytes = self._vector_dim * self.embeddings.bytes_per_dim

        # --- Cheap cache validation BEFORE touching blobs -----------------
        # The previous version loaded every BLOB on each query (~82 MB at
        # 50K vectors) only to discover the cached matrix was still valid;
        # COUNT + SUM(length()) reads metadata pages instead, cutting warm
        # scans from ~120-230 ms to the ~13-15 ms matmul itself. MAX(rowid)
        # joins the key so a 1:1 same-size replacement (re-ingest of equal-
        # sized vectors) cannot serve a stale matrix.
        row = cursor.execute(
            "SELECT COUNT(*), COALESCE(SUM(length(vector)), 0), "  # nosec B608
            "COALESCE(MAX(chunk_rowid), 0) "
            "FROM chunk_vectors" + vec_where,
            vec_params,
        ).fetchone()
        cnt, total_bytes, max_rid = row if row else (0, 0, 0)
        if cnt == 0:
            return []  # empty table: nothing can match, skip all further work
        cache_valid = (
            _np is not None
            and domain is None
            and bool(qvec)
            and self._vec_mat_cache.get("count") == cnt
            and self._vec_mat_cache.get("total") == total_bytes
            and self._vec_mat_cache.get("max_rid") == max_rid
            and self._vec_mat_cache.get("expected") == expected_bytes
            and self._vec_mat_cache.get("mat") is not None
        )
        if cache_valid and _np is not None:
            mat = self._vec_mat_cache["mat"]
            rids = self._vec_mat_cache["rids"]
            urls = self._vec_mat_cache["urls"]
            k = min(top_k, mat.shape[0])
            if k <= 0:
                return []
            q = (_np.frombuffer(qvec, dtype=_np.int8).astype(_np.float32) / 127.0
                 if self.embeddings.bytes_per_dim == 1
                 else _np.frombuffer(qvec, dtype=_np.float32))
            sims = mat @ q
            idx = _np.argpartition(-sims, k - 1)[:k]
            idx = idx[_np.argsort(-sims[idx])]
            return [(float(sims[i]), rids[i], urls[i]) for i in idx]

        cursor.execute(
            "SELECT chunk_rowid, url, vector FROM chunk_vectors" + vec_where,  # nosec B608
            vec_params,
        )
        rows = cursor.fetchall()
        if not rows or not qvec:
            return []

        expected_bytes = self._vector_dim * self.embeddings.bytes_per_dim
        mat: Any = None
        rids: list[int] = []
        urls: list[str] = []
        if _np is not None:
            rids = [r[0] for r in rows]
            urls = [r[1] for r in rows]
            blobs = [r[2] for r in rows]
            well_formed = all(isinstance(b, (bytes, bytearray))
                              and len(b) == expected_bytes for b in blobs)
            if well_formed:
                try:
                    if self.embeddings.bytes_per_dim == 1:
                        arr = _np.frombuffer(b"".join(blobs), dtype=_np.int8)
                        arr = arr.astype(_np.float32) / 127.0
                    else:
                        arr = _np.frombuffer(b"".join(blobs), dtype=_np.float32)
                    mat = arr.reshape(-1, self._vector_dim)
                    if domain is None:
                        self._vec_mat_cache.update(
                            count=len(rows),
                            total=sum(len(b) for b in blobs),
                            max_rid=max(rids),
                            expected=expected_bytes,
                            mat=mat, rids=rids, urls=urls,
                        )
                except ValueError:
                    mat = None

        if mat is not None and _np is not None:
            try:
                if self.embeddings.bytes_per_dim == 1:
                    q = _np.frombuffer(qvec, dtype=_np.int8).astype(_np.float32) / 127.0
                else:
                    q = _np.frombuffer(qvec, dtype=_np.float32)
                sims = mat @ q
                if len(sims) == len(rids):
                    k = min(top_k, len(sims))
                    if k <= 0:
                        return []
                    # argpartition is O(N) for the top-k, then a tiny sort.
                    idx = _np.argpartition(-sims, k - 1)[:k]
                    idx = idx[_np.argsort(-sims[idx])]
                    return [(float(sims[i]), rids[i], urls[i]) for i in idx]
            except (ValueError, TypeError):
                pass  # malformed query payload -> fall through to per-row

        # Fallback: per-row cosine (numpy absent, or malformed payloads).
        scored: list[tuple[float, int, str]] = []
        for rid, u, blob in rows:
            s = EmbeddingsEngine.cosine(qvec, blob, self._vector_dim)
            scored.append((s, rid, u))
        scored.sort(key=lambda t: t[0], reverse=True)
        return scored[:top_k]

    def _rerank(self, query: str, chunks: list[Chunk]) -> list[Chunk]:
        """Optionally re-order a recalled set with a cross-encoder reranker.

        Gated on `embeddings.reranker_model` (empty = disabled, the default).
        Loaded lazily via fastembed's TextCrossEncoder and cached on the
        instance. Any load/run failure degrades to the input order (a reranker
        is an enhancement, never a recall gate).
        """
        model_name = str(self.config.get('embeddings.reranker_model', '') or '')
        if not model_name or len(chunks) < 2:
            return chunks
        try:
            if self._reranker is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder
                # Same persistent cache as the embedding model: without an
                # explicit cache_dir the reranker weights would also be
                # re-downloaded from /tmp on every reboot.
                kwargs: dict[str, Any] = {"cache_dir": self.embeddings.cache_dir}
                if self.embeddings.offline:
                    kwargs["local_files_only"] = True
                self._reranker = TextCrossEncoder(model_name, **kwargs)
            docs = [c.text for c in chunks]
            ranked = list(self._reranker.rerank(query, docs))
            score_by_idx: dict[int, float] = {}
            for item in ranked:
                if isinstance(item, tuple):
                    idx, score = item[0], item[1]
                else:
                    idx, score = item.index, item.score  # pyright: ignore[reportAttributeAccessIssue]
                score_by_idx[idx] = float(score)
            ordered = sorted(range(len(chunks)),
                             key=lambda i: score_by_idx.get(i, 0.0),
                             reverse=True)
            reranked = [chunks[i] for i in ordered]
            for pos, orig_idx in enumerate(ordered):
                reranked[pos].metadata['rerank_score'] = score_by_idx.get(orig_idx, 0.0)
            return reranked
        except Exception as e:
            logger.warning(f"Reranker unavailable ({e}); keeping original order.")
            return chunks

    @staticmethod
    def _diverse_order(fused: list[tuple[int, float]],
                       limit: int, max_per_source: int,
                       url_by_rid: dict[int, str]) -> list[tuple[int, float]]:
        """Rebalance a rank-ordered RRF list so no single source dominates the
        top-N, keeping the set source-diverse while preserving relevance.

        Walks the fused (already relevance-ranked) list in order and admits each
        hit unless its source URL has already contributed `max_per_source` hits,
        continuing to fill until `limit` is reached. The top-ranked hit is always
        admitted (its source can't be saturated yet), so the most relevant result
        is never demoted. Returns the full list when `limit <= 0` (no cap) or
        `max_per_source <= 0` (diversity off)."""
        if max_per_source <= 0 or limit <= 0:
            return fused[:limit] if limit > 0 else fused
        per_src: dict[str, int] = {}
        selected: list[tuple[int, float]] = []
        for rid, score in fused:
            if len(selected) >= limit:
                break
            src = url_by_rid.get(rid, '?')
            if per_src.get(src, 0) >= max_per_source:
                continue
            per_src[src] = per_src.get(src, 0) + 1
            selected.append((rid, score))
        return selected

    def _chrome_hashes(self, cursor: sqlite3.Cursor, texts: list[str]) -> dict[str, int]:
        """Map chunk-hash -> number of DISTINCT urls carrying that exact text.

        The signal is template replication: a navigation menu, accessibility
        statement or cookie banner is byte-identical across every page of a site,
        so its chunk hash shows up under many urls. Genuine content rarely
        repeats verbatim *within one site* — and when it does (a syndicated
        article), `indexer.near_dedup` remains the operator's tool for collapsing
        it. Nothing is deleted here: chrome is demoted at RECALL only, so the
        text stays in the vault and stays verifiable for `[V]`.
        """
        hashes = {hashlib.blake2b(t.encode("utf-8"), digest_size=32).hexdigest()
                  for t in texts if t}
        if not hashes:
            return {}
        out: dict[str, int] = {}
        try:
            for i in range(0, len(hashes), 500):
                batch = list(hashes)[i:i + 500]
                ph = ",".join("?" * len(batch))
                cursor.execute(
                    f"SELECT chunk_hash, COUNT(*) FROM chunk_urls "  # nosec B608
                    f"WHERE chunk_hash IN ({ph}) GROUP BY chunk_hash",
                    batch,
                )
                out.update(dict(cursor.fetchall()))
        except sqlite3.OperationalError:
            return {}
        return out

    def _split_chrome(self, cursor: sqlite3.Cursor, chunks: list[Chunk]) -> tuple[list[Chunk], list[Chunk]]:
        """Split a recalled set into (content, chrome), preserving order.

        A chunk is chrome when the same text was stored under at least
        `retrieval.chrome_min_urls` (default 3) distinct urls — the template-
        replication threshold. Chrome is moved to the tail rather than deleted,
        so a query whose ONLY matches are chrome still returns something (it is
        then topped up back into the set by the caller's limit).
        """
        if not chunks:
            return chunks, []
        min_urls = int(self.config.get('retrieval.chrome_min_urls', 3) or 0)
        if min_urls <= 0:
            return chunks, []
        counts = self._chrome_hashes(cursor, [c.text for c in chunks])
        if not counts:
            return chunks, []
        content: list[Chunk] = []
        chrome: list[Chunk] = []
        for c in chunks:
            h = hashlib.blake2b(c.text.encode("utf-8"), digest_size=32).hexdigest()
            n_urls = counts.get(h, 1)
            if n_urls >= min_urls:
                c.metadata['chrome'] = True
                c.metadata['chrome_urls'] = n_urls
                chrome.append(c)
            else:
                content.append(c)
        # Never hand back an all-chrome set: the caller asked for `limit` chunks
        # and chrome is still better than nothing (e.g. a one-page vault).
        if not content:
            return chrome, []
        return content, chrome

    def _search_hybrid(self, query: str, limit: int, domain: str | None,
                       max_per_source: int = 0) -> list[Chunk]:
        """Fuse FTS5 keyword ranks and vector-similarity ranks via Reciprocal
        Rank Fusion (RRF). Returns Chunks best matching the query.

        max_per_source > 0 caps how many chunks any single source URL may
        contribute to the returned set (see `_diverse_order`); the top-ranked
        hit is always kept regardless of source, so relevance stays first.
        Reads the FTS candidate pool in a SINGLE query (fetching the full rows
        once and stashing them by rowid) instead of a second rowid-IN round
        trip for the fast path and the fused result set."""
        if not query or not query.strip():
            return []
        if limit is None or limit <= 0:
            return []  # a request for zero chunks is honored on every path
        k = 60  # RRF constant
        # Scale the candidate pool with the requested limit so
        # `search --limit N > 60` (or a large research --recall) never
        # under-fills when the vault contains enough matching rows.
        fts_pool = max(limit, int(self.config.get('indexer.search_limit', 20) * 3))
        vec_pool = self.config.get('embeddings.top_k', 40)

        with self._db() as (_conn, cursor):
            # --- FTS candidate list: one query, rows stashed by rowid ---
            fts_match = self._fts_query(query)
            fts_where = "chunks_fts MATCH ?"
            fts_params: list[Any] = [fts_match]
            if domain:
                fts_where += " AND url LIKE ?"
                fts_params.append(f'%{domain}%')
            # A query with no FTS tokens (e.g. "*", operators only) still has
            # semantic content the embedding model can match: run the vector
            # scan alone instead of returning [].
            fts_rows: list[tuple[int, str]] = []
            # Rowids from the strict AND query (before any OR rescue): the
            # absolute keyword signal answer-first gates key on, since OR
            # hits are only topical, not all-term matches.
            and_rids: set[int] = set()
            row_by_id: dict[int, tuple[str, str, str, dict[str, Any]]] = {}
            if fts_match:
                sql = f"SELECT rowid, url, header_path, text, metadata_json FROM chunks_fts WHERE {fts_where} ORDER BY rank LIMIT ?"  # nosec B608
                cursor.execute(sql, (*fts_params, fts_pool))
                full_rows = cursor.fetchall()
                fts_rows = [(rid, url) for rid, url, _hp, _text, _mj in full_rows]
                and_rids = {rid for rid, _u in fts_rows}
                # Metadata is parsed ONCE here and shared by the fast path and
                # the fused result assembly.
                row_by_id = {rid: (url, hp, text, json.loads(mj))
                             for rid, url, hp, text, mj in full_rows}

            # --- FTS5 strong-signal fast path ---
            # When the FTS5 AND-match alone fills the requested result set, the
            # query is a strong keyword signal: skip the (more expensive) vector
            # scan entirely and return the FTS ranking directly. Tagged
            # retrieval='fts_fast' so downstream provenance is explicit.
            if (self.config.get('embeddings.fts_fast_path', True)
                    and len(fts_rows) >= limit):
                # Recency weighting must apply uniformly: without it, a 2-year-old
                # keyword match would rank identically to a fresh page even when
                # recency_half_life_days is configured. We reorder the FTS
                # candidates by recency decay — with the bm25 rank position as
                # the tie-breaker, so decay never discards relevance entirely.
                half_life = float(self.config.get('embeddings.recency_half_life_days', 0) or 0)
                ordered = list(fts_rows)
                if half_life > 0 and ordered:
                    now = time.time()
                    urls = list({u for _rid, u in ordered if u})
                    fetched_by_url = self._fetched_at_by_url(cursor, urls)

                    rank_by_rid = {rid: i for i, (rid, _u) in enumerate(ordered)}

                    def _decay(u: str) -> float:
                        fetched = fetched_by_url.get(u)
                        if not fetched:
                            return 1.0
                        age = max(0.0, (now - fetched) / 86400.0)
                        return 0.5 ** (age / half_life)

                    ordered.sort(
                        key=lambda t: (_decay(t[1]), -rank_by_rid[t[0]]),
                        reverse=True,
                    )
                # max_per_source is honored on the fast path too: the default
                # retrieval route must respect the research-recall diversity
                # cap exactly when FTS is strongest (fts_rows carry the rank
                # order, which is the relevance order for the cap walk).
                if max_per_source > 0:
                    per_src: dict[str, int] = {}
                    selected: list[tuple[int, str]] = []
                    for rid, u in ordered:
                        if len(selected) >= limit:
                            break
                        if per_src.get(u, 0) >= max_per_source:
                            continue
                        per_src[u] = per_src.get(u, 0) + 1
                        selected.append((rid, u))
                else:
                    selected = ordered[:limit]
                results: list[Chunk] = []
                for rid, src_url in selected:
                    _u, _hp, text, meta = row_by_id[rid]
                    meta['source_url'] = src_url
                    meta['chunk_id'] = rid
                    meta['retrieval'] = 'fts_fast'
                    meta['keyword_hit'] = True
                    meta['and_hit'] = True
                    meta['hybrid_score'] = None
                    # Confidence band is deliberately 'medium', not 'high':
                    # the vector scan was skipped, so semantic closeness is
                    # unverified. 'high' is reserved for hybrid hits that
                    # matched BOTH the keyword AND vector lists (see the
                    # confidence-band derivation below).
                    meta['confidence'] = 'medium'
                    results.append(Chunk(text=text, metadata=meta))
                # Template chrome outranks nothing on merit — demote it before
                # returning (see _split_chrome).
                content, chrome = self._split_chrome(cursor, results)
                merged_hits = (content + chrome)[:max(limit, 0)] if content else results
                self._stamp_corroboration(cursor, merged_hits)
                return merged_hits

            # --- OR-fallback for keyword-backed candidates ---
            # A long research question whose strict AND-match is empty (any one
            # absent term zeroes the whole AND) would otherwise fall through to
            # a pure-vector search, tagging every hit 'medium' because no FTS
            # keyword match exists to back a 'high'. Retry with an any-token OR
            # so the RRF set is keyword-backed again and confidence can spread.
            # The fallback only rescues genuinely topical queries: it requires
            # at least two distinct query tokens to match the corpus, so a
            # single coincidental token (e.g. one stray "marketplace" in an
            # otherwise off-topic query) does NOT fake a keyword-backed set.
            if not fts_rows and fts_match and ' AND ' in fts_match:
                # Distinct candidate tokens only: counting raw occurrences let
                # "zzz marketplace marketplace marketplace" pass the >=2 gate
                # on one coincidental word and fake a keyword-backed set.
                candidates = {
                    cleaned for tok in re.findall(r'\S+', query)
                    if (cleaned := re.sub(r'["()*^:\-]', ' ', tok).strip())
                }
                distinct = sum(1 for cand in candidates
                               if _token_matches(cursor, cand))
                if distinct >= 2:
                    or_match = self._fts_query(query, op="OR")
                    if or_match:
                        # The domain filter must apply here too: the AND
                        # query above is domain-scoped, and an unscoped OR
                        # rescue leaked off-domain rows into the fused set.
                        or_params: list[Any] = [or_match]
                        if domain:
                            or_params.append(f'%{domain}%')
                        cursor.execute(f"""
                            SELECT rowid, url, header_path, text, metadata_json
                            FROM chunks_fts
                            WHERE {fts_where}
                            ORDER BY rank
                            LIMIT ?
                        """, (*or_params, fts_pool))  # nosec B608
                        or_rows = cursor.fetchall()
                        if or_rows:
                            fts_rows = [(rid, url) for rid, url, _hp, _t, _m in or_rows]
                            row_by_id = {rid: (url, hp, text, json.loads(mj))
                                         for rid, url, hp, text, mj in or_rows}

            # --- vector candidate list (one numpy matmul over the whole table) ---
            scored: list[tuple[float, int, str]] = []
            if vec_pool > 0:
                qvec = self.embeddings.vectorize(query)
                scored = self._vector_scan(cursor, qvec, vec_pool, domain)

            # --- RRF fuse ---
            rrf: dict[int, float] = {}
            fts_rids: set[int] = set()
            for rank, (rid, _u) in enumerate(fts_rows):
                rrf[rid] = rrf.get(rid, 0.0) + 1.0 / (k + rank + 1)
                fts_rids.add(rid)
            vec_rids: set[int] = set()
            for rank, (_score, rid, _u) in enumerate(scored):
                rrf[rid] = rrf.get(rid, 0.0) + 1.0 / (k + rank + 1)
                vec_rids.add(rid)

            # URL per result, for source-diversity rebalancing and recency
            # weighting (built once, shared by both).
            url_by_rid: dict[int, str] = dict(fts_rows)
            url_by_rid.update({rid: u for _s, rid, u in scored})

            # --- Recency weighting ---
            # Optionally dampen stale hits: rrf *= 0.5 ** (age_days / half_life).
            # Half-life is 0 (disabled) by default.
            half_life = float(self.config.get('embeddings.recency_half_life_days', 0) or 0)
            if half_life > 0 and rrf:
                now = time.time()
                urls = list({u for u in url_by_rid.values() if u})
                fetched_by_url = self._fetched_at_by_url(cursor, urls)
                if fetched_by_url:
                    for rid, url in url_by_rid.items():
                        fetched = fetched_by_url.get(url)
                        if fetched:
                            age_days = max(0.0, (now - fetched) / 86400.0)
                            rrf[rid] *= 0.5 ** (age_days / half_life)

            if not rrf:
                return []

            fused = sorted(rrf.items(), key=lambda kv: kv[1], reverse=True)
            order = self._diverse_order(fused, limit, max_per_source, url_by_rid)
            ids = [rid for rid, _ in order]

            # --- Confidence bands ---
            # Confidence is derived from how strong the fused evidence is, not
            # just ratio-to-top (which stays ~0.9 even for weak queries because
            # RRF scores cluster). RRF scores are rank-bucketed, so on a
            # homogeneous vault the absolute fused scores cluster into one band
            # and leave every hit "medium" — the failure the set-relative mode
            # fixes. Two modes:
            #   "relative" (default): confidence is ordinal WITHIN the returned
            #      set. The top hit(s) that clearly clear the set's own tail are
            #      "high"; hits hugging the coincidence floor are "low"; the
            #      middle is "medium". A flat homogeneous recall set therefore
            #      produces a spread, not all-"medium". Only a keyword-backed
            #      set (a genuine FTS match near the top) can crown "high" —
            #      a pure-vector/off-topic set never does, matching verify's
            #      corpus-scaled coincidence-floor logic.
            #   "absolute" (legacy): old thresholds conf_high_abs/conf_low_abs
            #      on the raw fused score (matched both lists, or score above
            #      an absolute ceiling).
            conf_mode = str(self.config.get('embeddings.conf_mode', 'relative')).lower()
            conf_by_rid: dict[int, str] = {}
            if conf_mode == 'absolute':
                conf_high_abs = float(self.config.get('embeddings.conf_high_abs', 0.025))
                conf_low_abs = float(self.config.get('embeddings.conf_low_abs', 0.020))
                for rid, score in order:
                    matched_both = rid in fts_rids and rid in vec_rids
                    if matched_both or score >= conf_high_abs:
                        conf_by_rid[rid] = "high"
                    elif score >= conf_low_abs:
                        conf_by_rid[rid] = "medium"
                    else:
                        conf_by_rid[rid] = "low"
            elif order:
                n = len(order)
                top_score = order[0][1]
                tail_score = order[-1][1]
                spread = max(top_score - tail_score, 1e-9)
                # Keyword-backed: a real FTS match sits near the top. A set
                # whose top hits are vector-only (off-topic / keyword-free) can
                # never be "high".
                top_half = order[:max(1, (n + 1) // 2)]
                keyword_backed = any(rid in fts_rids for rid, _score in top_half)
                # Only the top ~20% of the set may be "high"; only the bottom
                # ~half (hugging the coincidence floor) may be "low".
                n_high = max(1, (n * 2) // 10 + (1 if n % 10 >= 5 else 0))
                n_low = max(1, n // 2)
                for idx, (rid, score) in enumerate(order):
                    matched_both = rid in fts_rids and rid in vec_rids
                    rel = (score - tail_score) / spread
                    if (matched_both and idx == 0) or (
                            keyword_backed and rel >= 0.66 and idx < n_high):
                        conf_by_rid[rid] = "high"
                    elif rel <= 0.10 and idx >= n_low:
                        conf_by_rid[rid] = "low"
                    else:
                        conf_by_rid[rid] = "medium"

            results: list[Chunk] = []
            if ids:
                # Fetch only the rows the single FTS query did not already
                # return (vector-only hits), then assemble in RRF order.
                missing = [rid for rid in ids if rid not in row_by_id]
                fetched_by_id: dict[int, tuple[str, str, str, dict[str, Any]]] = {}
                if missing:
                    placeholders = ",".join("?" * len(missing))
                    sql = f"SELECT rowid, url, header_path, text, metadata_json FROM chunks_fts WHERE rowid IN ({placeholders})"  # nosec B608
                    cursor.execute(sql, missing)
                    fetched_by_id = {rid: (url, hp, text, json.loads(mj))
                                     for rid, url, hp, text, mj in cursor.fetchall()}
                for rid in ids:
                    row = row_by_id.get(rid) or fetched_by_id.get(rid)
                    if row is None:
                        continue
                    url, _hp, text, meta = row
                    meta['hybrid_score'] = rrf.get(rid, 0.0)
                    meta['keyword_hit'] = rid in fts_rids
                    meta['and_hit'] = rid in and_rids
                    meta['confidence'] = conf_by_rid.get(rid, "low")
                    meta['source_url'] = url
                    meta['chunk_id'] = rid
                    meta['retrieval'] = 'hybrid'
                    results.append(Chunk(text=text, metadata=meta))
                self._stamp_corroboration(cursor, results)
            # Optional cross-encoder re-ranking of the final recalled set.
            if results and self.config.get('embeddings.reranker_model', ''):
                results = self._rerank(query, results)
            # Demote template chrome to the tail (never delete it — it stays
            # verifiable). Applied AFTER reranking so a cross-encoder cannot
            # promote a nav menu back above the page's actual content.
            content, chrome = self._split_chrome(cursor, results)
            return content + chrome if content else results

    def document_exists(self, url: str, ttl_seconds: int) -> bool:
        """Check if a document is in the vault and not expired."""
        with self._db() as (_conn, cursor):
            cursor.execute(
                "SELECT fetched_at FROM documents WHERE url = ? "
                "ORDER BY fetched_at DESC LIMIT 1",
                (url,)
            )
            row = cursor.fetchone()
        if not row:
            return False
        fetched_at = row[0]
        # ttl_seconds <= 0 means "never expire" (documented contract).
        if ttl_seconds <= 0:
            return True
        return (time.time() - fetched_at) < ttl_seconds

    def get_chunks_for_url(self, url: str) -> list[Chunk]:
        """Return every stored chunk for a URL (in insertion order)."""
        results: list[Chunk] = []
        with self._db() as (_conn, cursor):
            cursor.execute(
                "SELECT header_path, text, metadata_json FROM chunks_fts WHERE url = ?",
                (url,)
            )
            for header_path, text, meta_json in cursor.fetchall():
                meta = json.loads(meta_json)
                if "source_url" not in meta:
                    meta["source_url"] = url
                if header_path and "header_path" not in meta:
                    meta["header_path"] = header_path
                results.append(Chunk(text=text, metadata=meta))
        return results

# =============================================================================
# 5. NETWORK RESILIENCE CORE
# =============================================================================

# Task-local solver routing: a session's owning endpoint must never leak into
# a concurrently destroying coroutine (contextvars isolates each asyncio task).
_SOLVER_ROUTE: contextvars.ContextVar[dict[str, str | None] | None] = (
    contextvars.ContextVar("hoardcore_solver_route", default=None)
)

# Live NetworkFetchers (weak: an unreferenced fetcher drops out by itself).
# The shared aiohttp session intentionally outlives a single fetch, so the
# CLI's main() closes whatever is still open in a finally block so runs
# never end with an "Unclosed client session" warning.
_LIVE_FETCHERS: weakref.WeakSet[NetworkFetcher] = weakref.WeakSet()

# Daemon-thread executor for sync plugin calls: `wait_for` can
# abandon a hung sync plugin, but the default executor's non-daemon
# threads are joined at interpreter exit and would hang the process on
# the very plugin the timeout just gave up on. (ThreadPoolExecutor has
# no daemon switch on this Python, hence this minimal submit() pool.)
class _DaemonPluginExecutor(ThreadPoolExecutor):
    """ThreadPoolExecutor interface (for run_in_executor typing) whose
    submit() dispatches to our own daemon threads; the base pool's
    threads are never spawned because base submit() is never called."""

    def __init__(self, max_workers: int = 4):
        super().__init__(max_workers=1)
        self._work_q: queue.Queue = queue.Queue()
        for i in range(max_workers):
            threading.Thread(target=self._worker, daemon=True,
                             name=f"hoardcore-plugin-{i}").start()

    def _worker(self) -> None:
        while True:
            fn, args, fut = self._work_q.get()
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as e:  # surfaced via the future
                fut.set_exception(e)

    def submit(self, fn, *args, **kwargs) -> Future:
        fut: Future = Future()
        if kwargs:
            _orig = fn

            def _shim(*a, _kw=kwargs) -> Any:
                return _orig(*a, **_kw)

            fn = _shim
        self._work_q.put((fn, args, fut))
        return fut


_PLUGIN_EXECUTOR = _DaemonPluginExecutor(max_workers=4)


def _pdf_sniff(data: bytes) -> tuple[bool, bool]:
    """(is_pdf, has_eof) for a fetched body: `%PDF` magic within the first
    1,024 bytes (the spec permits leading junk), `%%EOF` in the last
    2,048. Completeness = EOF-terminated stream (never Content-Length,
    which aiohttp has already decompressed past)."""
    if not data or b"%PDF" not in data[:1024]:
        return False, False
    return True, b"%%EOF" in data[-2048:]


async def _read_body_capped(content: Any, cap: int) -> bytes | None:
    """Stream a response body to EOF under a hard cap (None past the cap).

    aiohttp's `StreamReader.read(n)` with n>0 returns only the first
    buffered chunk — using it for whole-body reads silently truncates
    slow-drip bodies (the PDF-collapse root cause). Consuming the
    iterator to EOF is the completeness proof."""
    buf = bytearray()
    async for chunk in content.iter_chunked(65536):
        buf.extend(chunk)
        if len(buf) > cap:
            return None
    return bytes(buf)


class _NoRedirectHandler(_HTTPRedirectHandler):
    """Refuse redirect replies instead of replaying a POST elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _solver_destroy_sync(sid: str, urls: tuple[str, ...]) -> bool:
    """Best-effort synchronous `sessions.destroy` for a weakref finalizer.

    Runs when a fetcher is dropped without `aclose()` and no event loop can be
    assumed. Tries each endpoint in order until one acknowledges; redirects
    are not followed (a solver POST must never be replayed off-host). Every
    failure is swallowed and the solver-side session self-expires upstream.
    """
    opener = _sync_build_opener(_NoRedirectHandler)
    for url in urls:
        try:
            req = _SyncRequest(  # nosec B310 - solver endpoints are operator-configured http(s)
                url,
                data=json.dumps({"cmd": "sessions.destroy",
                                 "session": sid}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST")
            with opener.open(req, timeout=5) as resp:  # nosec B310
                body = json.loads(resp.read().decode("utf-8", "ignore") or "{}")
                if body.get("status") == "ok":
                    return True
        except Exception as e:
            logger.debug(f"Solver finalizer destroy via {url} failed: {e}")
    return False


class NetworkFetcher:
    """Executes explicit strategy chain with pre-flight check."""

    # Hostnames that must never be fetched regardless of how they resolve:
    # cloud metadata endpoints are the classic SSRF prize. `.internal` /
    # `.local` are private-DNS TLDs for resolver search domains / mDNS.
    _SSRF_BLOCKED_HOSTS = frozenset({
        "metadata.google.internal", "metadata.google", "localhost",
    })

    def __init__(self, config: ConfigManager):
        self.config = config
        self._cookie_string = config.get('auth.cookie_string', '')
        self._solver_enabled = config.get('solver.enabled', False)
        self._solver_url = config.get('solver.url', 'http://localhost:8191/v1')
        self._solver_timeout = config.get('solver.solver_timeout', 60)
        # Additional solver endpoints: commands are tried in order, so a second
        # container doubles throughput on a challenge-protected bulk crawl and a
        # single dead endpoint degrades instead of failing the fetch. `url` is
        # ALWAYS the first candidate — `urls` only appends to it, never
        # replaces it, so an existing single-endpoint config keeps working.
        extra = str(config.get('solver.urls', '') or '')
        self._solver_urls: list[str] = []
        for candidate in [str(self._solver_url),
                          *[s.strip() for s in re.split(r'[,\s]+', extra)]]:
            if not candidate:
                continue
            # Solver payloads carry the auth cookie string: only ever POST
            # them to http(s) endpoints. A misconfigured non-HTTP entry is
            # ignored loudly instead of receiving credentials.
            _p = urlparse(candidate)
            if _p.scheme.lower() not in ("http", "https") or not _p.netloc:
                logger.warning(
                    f"Ignoring solver endpoint {candidate!r}: not an "
                    "http(s) URL.")
                continue
            if candidate not in self._solver_urls:
                self._solver_urls.append(candidate)
        # Reuse one browser session for the whole run (see _ensure_solver_session).
        self._solver_reuse = bool(config.get('solver.session_reuse', True))
        self._solver_session: str | None = None
        # the endpoint that CREATED the session. A session id is
        # only meaningful on its owning solver, so session-scoped commands
        # route there first instead of replaying the endpoint list.
        self._solver_session_url: str | None = None
        # True once creation has been acknowledged; a sid assigned before
        # the create await is tracked but not yet established,
        # so concurrent ensures still serialize on the create lock.
        self._solver_session_established = False
        # a destroy that was not acknowledged. The sid is kept
        # (not forgotten at swap time) so the next close retries it.
        self._solver_pending_destroy: tuple[str, str | None] | None = None
        # Overflow queue for multiple unacknowledged destroys (a primary slot
        # alone silently dropped a second sid on a cancelled create).
        self._solver_pending_destroy_extra: list[tuple[str, str | None]] = []
        self._solver_last_ok_url: str | None = None
        self._solver_last_tried_url: str | None = None
        # sid -> weakref.finalize handle. A registry, not a
        # single slot: a pending/unestablished sid and a newer live sid
        # can coexist, and each keeps its own dropped-fetcher net.
        self._solver_finalizers: dict[str, Any] = {}
        # Creation lock for the reused session (per running loop, recreated
        # when the loop changes): concurrent first-solves otherwise race.
        self._solver_create_lock: asyncio.Lock | None = None
        self._solver_create_loop: asyncio.AbstractEventLoop | None = None
        # Serializes request.get on the shared browser session: concurrent
        # navigations in one session can return another URL's body.
        self._solver_io_lock: asyncio.Lock | None = None
        self._solver_io_loop: asyncio.AbstractEventLoop | None = None
        self._curl_warned = False
        self._user_agent = config.get('general.user_agent', 'HoardCore/5.0')
        self._timeout = config.get('general.timeout_seconds', 30)
        self._enable_preflight = config.get('network.enable_preflight', True)
        # SSRF protection (network.ssrf_protection): refuse non-http(s) and
        # non-public fetch targets, and re-validate every redirect hop. Default
        # on; disable only on trusted isolated networks. (The literal default
        # here must match DEFAULT_CONFIG — a direct-constructed fetcher used to
        # silently disable the guard that the config default enables.)
        self._ssrf_protected = bool(config.get('network.ssrf_protection', True))
        # Hard cap on any single response body (network.max_body_bytes):
        # without it a hostile/broken server can OOM the process with an
        # unbounded body. Non-positive/malformed config falls back to 20 MB.
        try:
            self._max_body_bytes = int(config.get('network.max_body_bytes', 20000000))
        except (TypeError, ValueError):
            self._max_body_bytes = 20000000
        if self._max_body_bytes <= 0:
            self._max_body_bytes = 20000000
        # Shared aiohttp session (one per running event loop): pooled keep-alive
        # connections and the DNS cache survive across fetches instead of every
        # URL paying its own TLS handshake (a 500-URL crawl used to open 500).
        self._aio_session: aiohttp.ClientSession | None = None
        self._aio_session_loop: asyncio.AbstractEventLoop | None = None
        # Plugin fetchers (hoardcore.fetchers entry points), appended to the
        # strategy fallback chain. Signature: async fn(url) -> tuple or
        # None, or a plain callable returning (text|None, binary|None, ctype,
        # status).
        self.plugin_fetchers: dict[str, Any] = {}
        _LIVE_FETCHERS.add(self)

    async def aclose(self) -> None:
        """Release every network resource this fetcher holds (idempotent).

        Order matters: the reused FlareSolverr browser session is destroyed
        FIRST — it holds a headless Chromium context on the solver host
        (hundreds of MB of RSS) and lives SERVER-SIDE, so it outlives this
        process indefinitely unless explicitly destroyed via
        `sessions.destroy`. The shared aiohttp session is closed second. The
        CLI's main() runs every live fetcher through this in a finally block,
        so no exit path (normal, error, Ctrl-C) can leave a solver session
        hanging and bloating the container; library callers await this when
        done with the fetcher."""
        with suppress(Exception):
            await self.close_solver_session()
        session = self._aio_session
        self._aio_session = None
        self._aio_session_loop = None
        if session is not None and not session.closed:
            with suppress(Exception):
                await session.close()

    @staticmethod
    def _is_public_ip(ip_text: str) -> bool:
        """True if *ip_text* is a routable public address.

        `is_global` already excludes private, loopback, link-local (incl. the
        169.254.x.x cloud-metadata ranges), CGNAT 100.64.0.0/10, multicast,
        reserved and unspecified space. IPv4-mapped IPv6 addresses (the
        `::ffff:169.254.169.254` encoding trick) are normalized to their IPv4
        form first, because `is_global` on the mapped form can consult the
        wrong table.
        """
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ipaddress.ip_address(ip.ipv4_mapped)
        # Embedded-IPv4 forms: `is_global` alone trusts the OUTER address,
        # so an encoding whose payload is a private/metadata IPv4 slips
        # through — NAT64 well-known prefix 64:ff9b::/96 (and its ::a9fe:
        # short form) report global even when the embedded IPv4 is
        # 169.254.169.254, as does the deprecated IPv4-compatible ::/96.
        # 6to4/Teredo likewise carry an embedded IPv4. Any embedded
        # address must itself be public, whatever the outer form claims.
        embedded: list[ipaddress.IPv4Address] = []
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.sixtofour is not None:
                embedded.append(ip.sixtofour)
            if ip.teredo is not None:
                embedded.extend(ip.teredo)
            _int = int(ip)
            if (_int >> 32 == 0 and _int > 1  # ::/96 IPv4-compatible (not ::/::1)
                    or ip in ipaddress.IPv6Network("64:ff9b::/96")
                    # IPv4-translated ::ffff:0:0/96 (SIIT): the mapped
                    # check above covers ::ffff:a.b.c.d, NOT this prefix;
                    # the ffff:0000 low-64-high pattern is its sibling form.
                    or ip in ipaddress.IPv6Network("::ffff:0:0/96")
                    or ((_int >> 32) & 0xFFFFFFFF) == 0xFFFF0000):
                embedded.append(ipaddress.IPv4Address(_int & 0xFFFFFFFF))
            elif ip in ipaddress.IPv6Network("64:ff9b:1::/48"):
                # Local-use NAT64 carries the IPv4 in bits 48-80.
                embedded.append(ipaddress.IPv4Address((_int >> 48) & 0xFFFFFFFF))
            # ISATAP: 0000:5efe:a.b.c.d in the low 64 bits of any unicast
            # prefix — the embedded IPv4 must be public too.
            if (_int >> 32) & 0xFFFFFFFF == 0x00005EFE:
                embedded.append(ipaddress.IPv4Address(_int & 0xFFFFFFFF))
        return ip.is_global and all(
            NetworkFetcher._is_public_ip(str(e)) for e in embedded)

    @staticmethod
    def _validate_url_target_reason(url: str) -> str:
        """SSRF gate verdict for a fetch target: "ok" | "blocked" |
        "unresolvable". The split matters to callers: a security refusal
        is a hard error (SSRF_BLOCKED, CLI exit 2), while an unresolvable
        host is an ordinary fetch failure (FETCH_FAILED, exit 1 with a
        ledger entry) — both REFUSE the fetch (fail-closed: a DNS
        failure at check time proves nothing about where a later lookup
        lands), but they are not the same diagnosis.

        Every resolved address must be public (a host that resolves even
        ONE internal address is refused). DNS rebinding (public IP at
        check time, internal at fetch time) is the residual risk,
        mitigated here by validating the final URL after any redirect
        chain; full connection-time pinning is a server-mode hardening
        (not needed for the single-user CLI threat model).
        """
        try:
            parsed = urlparse(url)
        except ValueError:
            return "blocked"
        if (parsed.scheme or "").lower() not in ("http", "https"):
            return "blocked"
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return "blocked"
        # Trailing-dot FQDNs (`metadata.google.`, `a.internal.`) resolve to
        # the same host — strip the root dot BEFORE the blocklist/suffix
        # checks or the dot form sails past both.
        if host in NetworkFetcher._SSRF_BLOCKED_HOSTS:
            return "blocked"
        if host.endswith(".internal") or host.endswith(".local"):
            return "blocked"
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
        except (socket.gaierror, OSError):
            return "unresolvable"
        except (OverflowError, ValueError):
            return "blocked"
        if infos and all(NetworkFetcher._is_public_ip(str(info[4][0]))
                         for info in infos):
            return "ok"
        return "blocked"

    @staticmethod
    def validate_url_target(url: str) -> bool:
        """True only when the SSRF gate returns "ok" (see `_validate_url_target_reason`)."""
        return NetworkFetcher._validate_url_target_reason(url) == "ok"

    # Identity marker for `_ssrf_gate`: the unpatched validator's function
    # object. Test doubles replace `validate_url_target` on the class, which
    # breaks this identity and routes classification through the double.
    _real_validate_func = validate_url_target

    def _ssrf_gate(self, url: str) -> str:
        """One-lookup SSRF verdict honoring a replaced `validate_url_target`.

        Unpatched (the real gate): a single `_validate_url_target_reason`
        call decides both refusal and classification — classifying from a
        second DNS lookup could disagree with the first under a flapping
        resolver. Patched (test doubles): the double decides
        refusal; the reason function only classifies an already-refused
        target."""
        if type(self).validate_url_target is type(self)._real_validate_func:
            return self._validate_url_target_reason(url)
        if self.validate_url_target(url):
            return "ok"
        return ("unresolvable"
                if self._validate_url_target_reason(url) == "unresolvable"
                else "blocked")

    @staticmethod
    async def _fetch_validated_text(url: str, user_agent: str, timeout_s: int,
                                    max_bytes: int, validate: bool = True) -> str | None:
        """Fetch a small text body following redirects MANUALLY, validating
        every hop (mirror of `_fetch_aiohttp`). Returns the decoded text on
        HTTP 200, None otherwise. Used by the crawler legs (robots.txt,
        sitemaps), which previously followed redirects with aiohttp defaults
        and validated only the initial URL — a public -> internal 302 leaked
        the internal body into the crawl. The body is capped at `max_bytes`.
        """
        current = url
        for _ in range(6):
            if validate and not NetworkFetcher.validate_url_target(current):
                logger.warning(f"SSRF guard refused fetch hop: {current}")
                return None
            try:
                async with aiohttp.ClientSession() as session, session.get(
                    current, timeout=ClientTimeout(total=timeout_s),
                    headers={"User-Agent": user_agent}, allow_redirects=False,
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        location = resp.headers.get('Location')
                        if not location:
                            return None
                        try:
                            current = str(resp.url.join(URL(location)))
                        except ValueError:
                            return None
                        continue
                    if resp.status != 200:
                        return None
                    body = await _read_body_capped(resp.content, max_bytes)
                    if body is None:
                        logger.warning(
                            f"Response body exceeds {max_bytes} bytes at "
                            f"{current}; refusing.")
                        return None
                    return body.decode(getattr(resp, "charset", None) or "utf-8",
                                       errors="ignore")
            except Exception as e:
                logger.warning(f"Validated fetch failed ({current}): {e}")
                return None
        logger.warning(f"Validated fetch: redirect limit exceeded at {url}")
        return None

    @staticmethod
    def _cookies_allowed_for_hop(original_url: str, current_url: str) -> bool:
        """Auth cookies may ride a hop only to the ORIGINAL host over a
        scheme no weaker than the original: same host, and never an
        https -> http downgrade (which would send the cookie string in
        cleartext). Host comparison is case-insensitive."""
        orig = urlparse(original_url)
        cur = urlparse(current_url)
        return ((cur.hostname or "").lower() == (orig.hostname or "").lower()
                and not ((orig.scheme or "").lower() == "https"
                         and (cur.scheme or "").lower() != "https"))

    def _parse_cookies(self) -> dict[str, str]:
        cookies = {}
        if not self._cookie_string:
            return cookies
        for part in self._cookie_string.split(';'):
            part = part.strip()
            if '=' in part:
                key, val = part.split('=', 1)
                cookies[key.strip()] = val.strip()
        return cookies

    async def preflight(self, url: str) -> bool:
        """Cookie-gate a target before the fetch chain touches it.

        Returns True to proceed. Raises instead of returning False so callers
        can distinguish WHY the probe failed: a block/403/429/captcha means
        stale Cloudflare cookies (CF_COOKIE_EXPIRED), while any transport
        error is surfaced as PREFLIGHT_ERROR — never misdiagnosed as an
        expired cookie.
        """
        if not self._enable_preflight or not self._parse_cookies():
            return True
        if self._ssrf_protected:
            _gate = self._ssrf_gate(url)
            if _gate == "unresolvable":
                logger.warning(f"Preflight: unresolvable target {url}")
                raise RuntimeError("PREFLIGHT_ERROR")
            if _gate != "ok":
                # A SSRF block is a security refusal, NOT a Cloudflare
                # cookie expiry — propagate under its own marker.
                logger.warning(f"Preflight: SSRF guard refused target {url}")
                raise RuntimeError("SSRF_BLOCKED")

        try:
            async with aiohttp.ClientSession() as session, session.head(
                url,
                cookies=self._parse_cookies(),
                headers={'User-Agent': self._user_agent},
                timeout=ClientTimeout(total=5),
                allow_redirects=False
            ) as resp:
                blocked = resp.status in (403, 429)
                captcha_redirect = (
                    resp.status in (302, 303)
                    and 'captcha' in resp.headers.get('Location', '').lower()
                )
                if blocked or captcha_redirect:
                    raise RuntimeError("CF_COOKIE_EXPIRED")
                return True
        except RuntimeError:
            raise
        except Exception as e:
            # Fail CLOSED: if the preflight itself errors (DNS, TLS, transient
            # 5xx), abort the fetch rather than proceed — but under an honest
            # marker, because proceeding can hit Cloudflare with a request the
            # probe already rejected, and calling this "cookie expired" would
            # send the user debugging the wrong thing.
            logger.warning(f"Preflight check failed for {url}: {e}")
            raise RuntimeError("PREFLIGHT_ERROR") from e

    def _shared_session(self) -> aiohttp.ClientSession:
        """Return the fetcher's shared ClientSession for the running loop.

        Sessions are loop-bound: if the loop changed (a new asyncio.run), the
        old session's connector is closed best-effort and a fresh one is built.
        Tests that stub `_fetch_aiohttp` never reach this; tests that monkeypatch
        `aiohttp.ClientSession` flow through unchanged.
        """
        loop = asyncio.get_running_loop()
        if (self._aio_session is not None and not self._aio_session.closed
                and self._aio_session_loop is loop):
            return self._aio_session
        if self._aio_session is not None and self._aio_session_loop is not loop:
            # The previous loop is gone; close its connector synchronously (a
            # connector close is sync; the session's own close() is not).
            old_session = self._aio_session
            old_connector = old_session.connector
            if old_connector is not None:
                with suppress(Exception):
                    old_connector.close()
            with suppress(Exception):
                old_session.detach()
            self._aio_session = None
        connector = TCPConnector(limit=16, ttl_dns_cache=300,
                                 enable_cleanup_closed=True)
        self._aio_session = aiohttp.ClientSession(
            connector=connector, headers={'User-Agent': self._user_agent})
        self._aio_session_loop = loop
        return self._aio_session

    async def _fetch_aiohttp(self, url: str) -> tuple[str | None, bytes | None, str, int | None]:
        """Attempt 1: Standard aiohttp. Returns (text, binary, content_type, status).

        Redirects are followed MANUALLY (`allow_redirects=False` + resolving
        each `Location`) so every hop is re-validated against the SSRF gate
        before it is fetched — a redirect into a private/metadata address is
        refused instead of silently followed.
        """
        cookies = self._parse_cookies()
        timeout = ClientTimeout(total=self._timeout)

        try:
            session = self._shared_session()
            current = url
            for _ in range(6):  # initial request + up to 5 redirect hops
                if self._ssrf_protected and not self.validate_url_target(current):
                    logger.warning(f"aiohttp: SSRF guard refused target {current}")
                    return None, None, 'text/html', 403
                # Auth cookies are scoped to the original host AND scheme:
                # an open redirect must not leak cookie_string to a
                # third-party host, nor downgrade https -> http same-host
                # (cleartext) mid-chain.
                hop_cookies = (cookies if self._cookies_allowed_for_hop(url, current)
                               else {})
                async with session.get(
                    current, cookies=hop_cookies, timeout=timeout,
                    allow_redirects=False
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        location = resp.headers.get('Location')
                        if not location:
                            return None, None, '', resp.status
                        try:
                            current = str(resp.url.join(URL(location)))
                        except ValueError:
                            return None, None, '', resp.status
                        continue
                    content_type = resp.headers.get('Content-Type', 'text/plain').split(';')[0].strip()
                    if resp.status == 200:
                        body = await _read_body_capped(
                            resp.content, self._max_body_bytes)
                        if body is None:
                            logger.warning(
                                f"aiohttp: body exceeds max_body_bytes "
                                f"({self._max_body_bytes}); refusing.")
                            return None, None, content_type, 413
                        _is_pdf, _has_eof = _pdf_sniff(body)
                        if _is_pdf:
                            # PDF bytes are binary whatever the declared
                            # type says — never irreversibly text-decode.
                            return None, body, 'application/pdf', resp.status
                        if 'text' in content_type:
                            return (body.decode(getattr(resp, "charset", None) or "utf-8",
                                                errors="ignore"),
                                    None, content_type, resp.status)
                        return None, body, content_type, resp.status
                    elif resp.status == 403:
                        logger.warning("aiohttp: 403 Blocked.")
                        return None, None, content_type, resp.status
                    else:
                        logger.warning(f"aiohttp: Status {resp.status}")
                        return None, None, content_type, resp.status
            logger.warning("aiohttp: redirect limit exceeded")
            return None, None, '', None
        except Exception as e:
            logger.debug(f"aiohttp failed: {e}")
            return None, None, '', None

    async def _fetch_curl_cffi(self, url: str,
                               cookies_override: dict[str, str] | None = None
                               ) -> tuple[str | None, bytes | None, str, int | None]:
        """TLS-impersonating fetch leg, isolated in a subprocess.

        A native crash in curl_cffi is contained to the child and degrades to
        the next leg instead of aborting the CLI process. `cookies_override`
        carries solver-earned clearance cookies (cookie bounce for binaries
        the solver browser cannot return faithfully).
        """
        if not CURL_AVAILABLE:
            if not self._curl_warned:
                self._curl_warned = True
                print("Warning: curl_cffi not found. Advanced TLS "
                      "impersonation disabled.", file=sys.stderr)
            return None, None, '', None
        payload: dict[str, Any] = {
            "url": url,
            "cookies": (cookies_override if cookies_override is not None
                        else self._parse_cookies()),
            "headers": {'User-Agent': self._user_agent},
            "impersonate": "chrome120",
            "timeout": self._timeout,
            "max_bytes": self._max_body_bytes,
        }

        base_cookies = payload["cookies"]

        async def _once(current_url: str) -> dict[str, Any] | None:
            payload["url"] = current_url
            # Cookies scoped to the original host AND scheme, recomputed
            # per hop from the base set (never destructively mutated: a
            # chain that wandered off-host and came back regains cookies).
            payload["cookies"] = (base_cookies
                                  if self._cookies_allowed_for_hop(url, current_url)
                                  else {})

            def _run() -> subprocess.CompletedProcess[str]:
                return subprocess.run(  # nosec B603 - fixed interpreter/argv, no shell
                    [sys.executable, "-c", _CURL_CHILD],
                    input=json.dumps(payload), capture_output=True, text=True,
                    timeout=self._timeout + 10,
                )

            try:
                proc = await asyncio.to_thread(_run)
            except Exception as e:
                logger.warning(f"curl_cffi leg unavailable: {e}")
                return None
            if proc.returncode != 0:
                logger.warning(
                    f"curl_cffi leg exited {proc.returncode} "
                    f"({proc.stderr.strip()[:120]}); falling through")
                return None
            try:
                return json.loads(proc.stdout or "{}")
            except (TypeError, ValueError):
                logger.warning("curl_cffi leg returned no JSON; falling through")
                return None

        # Manual redirect following: every hop is SSRF-validated BEFORE the
        # child fetches it (the child itself no longer follows redirects).
        current = url
        for _hop in range(6):
            if self._ssrf_protected and not self.validate_url_target(current):
                logger.warning(f"curl_cffi: SSRF guard refused hop {current}")
                return None, None, 'text/html', 403
            data = await _once(current)
            if data is None:
                return None, None, '', None
            if data.get("error") == "BODY_TOO_LARGE":
                logger.warning(
                    f"curl_cffi: body exceeds max_body_bytes "
                    f"({self._max_body_bytes}); refusing.")
                return None, None, '', 413
            if data.get("error"):
                logger.debug(f"curl_cffi failed: {data['error']}")
                return None, None, '', None
            status = int(data.get("status") or 0)
            location = data.get("location")
            if status in (301, 302, 303, 307, 308) and location:
                try:
                    current = str(URL(current).join(URL(str(location))))
                except ValueError:
                    return None, None, '', status
                continue
            final_url = str(data.get("final_url") or current)
            if self._ssrf_protected and not self.validate_url_target(final_url):
                logger.warning(f"curl_cffi: SSRF guard refused final URL {final_url}")
                return None, None, 'text/html', 403
            content_type = str(data.get("content_type") or 'text/plain')
            text = data.get("text")
            binary = (base64.b64decode(data["binary_b64"])
                      if data.get("binary_b64") else None)
            if status == 200 and (text is not None or binary is not None):
                return text, binary, content_type, status
            if status == 403:
                logger.warning("curl_cffi: 403 Blocked.")
            elif status:
                logger.warning(f"curl_cffi: Status {status}")
            return None, None, content_type, status
        logger.warning("curl_cffi: redirect limit exceeded")
        return None, None, '', None

    async def _solver_cmd(self, payload: dict[str, Any],
                          timeout: ClientTimeout) -> dict[str, Any] | None:
        """POST one command to the solver endpoint; return its JSON body or None.

        Endpoint discipline:

        - Session-scoped commands route ONLY to the endpoint that created
          the session (`_solver_preferred_url` override for that sid, else
          the tracked owner); a sid sent to any other solver is meaningless. Stateless commands keep the full ordered fallback list.
        - Failover happens on connection errors (request never sent) — and,
          for `request.get`/`sessions.create`, on HTTP-error or error-status
          replies. Timeouts are AMBIGUOUS (the command may have executed):
          they never replay, because replaying `sessions.create` would
          strand a twin session with the same sid on a second server.
        - `sessions.create`/`sessions.destroy` never replay on a non-200
          reply; the caller decides (stateless fallback / pending-destroy
          retry) with the failure visible at warning level.
        """
        _cmd = str(payload.get("cmd") or "")
        urls = list(self._solver_urls)
        _owner = None
        _route = _SOLVER_ROUTE.get()
        if payload.get("session"):
            if _route and _route.get("sid") == payload.get("session"):
                _owner = _route.get("url")
            elif payload.get("session") == self._solver_session:
                _owner = self._solver_session_url
        if _owner is not None and payload.get("session"):
            # a session id is meaningless on any other solver —
            # route session-scoped commands ONLY to the owner. (Stateless
            # commands keep the full ordered fallback list.)
            urls = [_owner]
        _last_error_body: dict[str, Any] | None = None
        # Cap the solver's JSON envelope while streaming it in: a
        # `request.get` reply embeds the whole target body as a JSON
        # string, so resp.json() would materialize an unbounded body
        # before the max_body_bytes check in _fetch_flaresolverr ever
        # runs. The envelope allowance (cap at 1.5x + 1MB) covers JSON
        # escaping/headers on a body that itself sits AT the cap.
        _envelope_cap = int(self._max_body_bytes * 1.5) + 1_000_000
        for url in urls:
            self._solver_last_tried_url = url
            try:
                async with aiohttp.ClientSession() as session, session.post(
                    url, json=payload, timeout=timeout, allow_redirects=False
                ) as resp:
                    if resp.status != 200:
                        logger.warning(
                            f"FlareSolverr: {url} returned HTTP {resp.status}")
                        # An HTTP-error status from the session owner is an
                        # explicit error reply, NOT transport unreachability
                        # (data is None): never drop a reusable session on it.
                        if (_cmd in ("sessions.create", "sessions.destroy")
                                or _owner is not None):
                            return {"status": "error",
                                    "message": f"HTTP {resp.status} from {url}"}
                        continue
                    _content = getattr(resp, "content", None)
                    if _content is not None and hasattr(_content, "iter_chunked"):
                        _raw = await _read_body_capped(_content, _envelope_cap)
                        if _raw is None:
                            logger.warning(
                                f"FlareSolverr: reply from {url} exceeds the "
                                "solver envelope cap; refusing.")
                            return {"status": "error",
                                    "message": "BODY_TOO_LARGE"}
                        body = json.loads(_raw.decode("utf-8", "ignore"))
                    else:
                        body = await resp.json()
                    if _cmd == "sessions.create":
                        # Only create records the owner (a racing
                        # request.get must not overwrite the create verdict).
                        self._solver_last_ok_url = url
                    if _cmd == "sessions.create" \
                            and isinstance(body, dict) \
                            and body.get("status") != "ok" \
                            and url != urls[-1]:
                        logger.warning(
                            f"FlareSolverr: {url} returned "
                            f"status={body.get('status')!r} for "
                            "sessions.create; trying the next endpoint.")
                        _last_error_body = body
                        continue
                    return body
            except TimeoutError as e:
                # Ambiguous: the command may already have executed on this
                # endpoint. Never replay it on the next one.
                detail = str(e) or e.__class__.__name__
                logger.warning(
                    f"FlareSolverr: {url} timed out ({detail}); outcome "
                    "ambiguous, not replaying on another endpoint.")
                return {"status": "error",
                        "message": f"timeout from {url} (ambiguous)"}
            except Exception as e:
                detail = str(e) or e.__class__.__name__
                logger.warning(
                    f"FlareSolverr: {url} failed ({e.__class__.__name__}): {detail}")
                continue
        return _last_error_body

    def _solver_request_lock(self) -> asyncio.Lock:
        """Per-event-loop lock serializing request.get on the shared
        browser session (session reuse retained; concurrency is not)."""
        loop = asyncio.get_running_loop()
        if (self._solver_io_lock is None
                or self._solver_io_loop is not loop):
            self._solver_io_lock = asyncio.Lock()
            self._solver_io_loop = loop
        return self._solver_io_lock

    def _solver_create_lock_obj(self) -> asyncio.Lock:
        """Per-event-loop creation lock (shared by ensure and close so the
        pointer swap in close serializes against an in-flight create)."""
        loop = asyncio.get_running_loop()
        if (self._solver_create_lock is None
                or self._solver_create_loop is not loop):
            self._solver_create_lock = asyncio.Lock()
            self._solver_create_loop = loop
        return self._solver_create_lock

    def _track_solver_finalizer(self, sid: str,
                                url: str | None) -> None:
        """(Re)register the dropped-fetcher finalizer for *sid*
        (other sids' finalizers are untouched)."""
        self._untrack_solver_finalizer(sid)
        urls = ([url] if url else []) + [u for u in self._solver_urls
                                         if u != url]
        with suppress(Exception):
            self._solver_finalizers[sid] = weakref.finalize(
                self, _solver_destroy_sync, sid, tuple(urls))

    def _untrack_solver_finalizer(self, sid: str | None = None) -> None:
        """Detach *sid*'s finalizer (or all of them when *sid* is None)."""
        if sid is None:
            targets = list(self._solver_finalizers)
        else:
            targets = [sid] if sid in self._solver_finalizers else []
        for target in targets:
            with suppress(Exception):
                self._solver_finalizers.pop(target, None).detach()

    def _park_solver_destroy(self, sid: str, url: str | None) -> None:
        """Park an unacknowledged destroy without ever overwriting another."""
        known = {self._solver_pending_destroy[0]} if self._solver_pending_destroy else set()
        known.update(s for s, _ in self._solver_pending_destroy_extra)
        if sid in known:
            return
        if self._solver_pending_destroy is None:
            self._solver_pending_destroy = (sid, url)
        else:
            self._solver_pending_destroy_extra.append((sid, url))

    async def _destroy_solver_session(self, sid: str,
                                      preferred_url: str | None = None) -> bool:
        """Destroy *sid* on its owning endpoint; verify the reply.

        Returns True only on an acknowledged (`status == "ok"`) destroy.
        Failures log WARNING with sid + endpoint and return False so the
        caller can keep the sid for a later retry — best
        effort, but never silent."""
        # Task-local routing is scoped to THIS sid: concurrent destroys for
        # other sids cannot overwrite each other's owning endpoint.
        token = _SOLVER_ROUTE.set({"sid": sid, "url": preferred_url})
        try:
            data = await self._solver_cmd(
                {"cmd": "sessions.destroy", "session": sid},
                ClientTimeout(total=15))
        except Exception as e:  # _solver_cmd normally swallows; belt+braces
            logger.warning(
                f"FlareSolverr: sessions.destroy for {sid!r} failed "
                f"({e.__class__.__name__}): {e}; session may leak on the "
                "solver host.")
            return False
        finally:
            _SOLVER_ROUTE.reset(token)
        if data and data.get("status") == "ok":
            self._untrack_solver_finalizer(sid)
            return True
        logger.warning(
            f"FlareSolverr: sessions.destroy for {sid!r} via "
            f"{preferred_url or self._solver_session_url or self._solver_urls} "
            f"not acknowledged (status={None if data is None else data.get('status')!r} "
            f"message={None if data is None else data.get('message')!r}); "
            "session may leak on the solver host.")
        return False

    async def _ensure_solver_session(self) -> str | None:
        """Create (once) the browser session reused across a batch of solves.

        A FlareSolverr `request.get` without a session spins up a fresh browser
        context, so every URL re-pays the Cloudflare challenge from scratch —
        the ~50 s per-URL cost that made a 500-URL crawl a multi-hour job.
        Reusing one session keeps the clearance cookie (and the TLS fingerprint
        that earned it) alive across the batch, so only the first solve is slow.

        Returns the session id, or None when reuse is disabled or unsupported
        (the caller then solves statelessly, exactly as before).
        """
        if not self._solver_reuse:
            return None
        if self._solver_session is not None and (
                self._solver_session_established or self._solver_session == ""):
            return self._solver_session or None
        # Locked creation (per running loop, double-checked inside):
        # concurrent first-solves (parallel crawl workers) otherwise race
        # to create two sessions and lose one update.
        async with self._solver_create_lock_obj():
            if self._solver_session is not None and (
                    self._solver_session_established
                    or self._solver_session == ""):
                return self._solver_session or None
            # A cancelled earlier create left an unestablished sid tracked:
            # destroy it best-effort now instead of overwriting the handle
            # and stranding that server-side session.
            _prev = self._solver_session
            if _prev:
                _prev_url = self._solver_session_url
                if not await self._destroy_solver_session(_prev, _prev_url):
                    self._park_solver_destroy(_prev, _prev_url)
                    self._track_solver_finalizer(_prev, _prev_url)
                else:
                    self._untrack_solver_finalizer(_prev)
            # second-resolution ids collide across processes.
            sid = f"hc{int(time.time())}-{os.getpid()}-" \
                f"{secrets.token_hex(4)}"
            # assign BEFORE the await, so a cancellation during
            # create leaves a tracked sid (destroyable via close/finalizer)
            # instead of a server-side session with no local handle. The
            # established flag keeps concurrent ensures serializing on the
            # lock rather than racing a request at an uncreated session.
            self._solver_session = sid
            self._solver_session_url = None
            self._solver_session_established = False
            self._track_solver_finalizer(sid, None)
            timeout = ClientTimeout(total=self._solver_timeout + 10)
            data = await self._solver_cmd(
                {"cmd": "sessions.create", "session": sid,
                 "maxTimeout": self._solver_timeout * 1000},
                timeout,
            )
            if data and data.get("status") == "ok":
                self._solver_session_url = self._solver_last_ok_url
                self._solver_session_established = True
                self._track_solver_finalizer(sid, self._solver_session_url)
                logger.info(f"FlareSolverr: reusing browser session {sid!r} for "
                            "this run (challenge solved once).")
            else:
                # Stateless fallback: every solve pays the full challenge
                # again, but the fetch still works. the ""
                # sentinel is reset to None by close_solver_session, so a
                # later run/ensure can retry creation. An AMBIGUOUS timeout
                # may have created the session server-side: keep the sid
                # as pending-destroy (retried on close / finalizer) instead
                # of forgetting it.
                _ambiguous = bool(data and "ambiguous" in str(
                    data.get("message") or ""))
                self._solver_session = ""
                self._solver_session_url = None
                self._solver_session_established = False
                if _ambiguous:
                    _amb_url = self._solver_last_tried_url
                    self._park_solver_destroy(sid, _amb_url)
                    self._track_solver_finalizer(sid, _amb_url)
                else:
                    self._untrack_solver_finalizer(sid)
                logger.info("FlareSolverr: session reuse unavailable; solving "
                            "statelessly (slower on challenge-protected sites).")
            return self._solver_session or None

    async def close_solver_session(self) -> None:
        """Destroy the reused browser session, if one was created.

        the pointer swap happens under the create lock
        (a racing ensure cannot lose its new sid, and an in-flight create
        finishes first); the `""` failed-create sentinel resets to None
        so the next ensure retries; the sid moves to `_pending_destroy`
        BEFORE the network call and only clears on an acknowledged
        destroy — an unacknowledged destroy is WARNING-logged and a
        later close retries the same sid. One close drains BOTH a pending
        destroy and a live session (and the `""` sentinel) — pending and
        live can coexist after a rejection race."""
        while True:
            async with self._solver_create_lock_obj():
                if self._solver_pending_destroy is not None:
                    sid, url = self._solver_pending_destroy
                elif self._solver_pending_destroy_extra:
                    sid, url = self._solver_pending_destroy_extra.pop(0)
                    self._solver_pending_destroy = (sid, url)
                elif self._solver_session == "":
                    self._solver_session = None
                    self._solver_session_url = None
                    self._solver_session_established = False
                    return
                elif not self._solver_session:
                    return
                else:
                    sid, url = self._solver_session, self._solver_session_url
                    self._solver_pending_destroy = (sid, url)
                    self._solver_session = None
                    self._solver_session_url = None
                    self._solver_session_established = False
            if await self._destroy_solver_session(sid, url):
                if self._solver_pending_destroy == (sid, url):
                    self._solver_pending_destroy = None
                continue  # drain a coexisting live session / sentinel
            # Keep the pending sid for the next close, and make sure the
            # dropped-fetcher finalizer knows about it.
            self._solver_pending_destroy = (sid, url)
            self._track_solver_finalizer(sid, url)
            return

    async def _fetch_flaresolverr(self, url: str) -> tuple[str | None, bytes | None, str, int | None]:
        if not self._solver_enabled:
            return None, None, '', None

        sid = await self._ensure_solver_session()
        # Capture the owner NOW: by rejection time the tracked
        # url field may already belong to a newer session.
        _sid_url = self._solver_session_url if sid else None
        logger.info(f"FlareSolverr: Solving challenge{' (session)' if sid else ''}...")
        payload = {
            "cmd": "request.get",
            "url": url,
            "maxTimeout": self._solver_timeout * 1000,
            "userAgent": self._user_agent,
        }
        if sid:
            payload["session"] = sid
        if self._cookie_string:
            # FlareSolverr's request DTO takes cookies as a LIST of
            # {name, value} objects; sending the parsed dict shape made every
            # cookie-authenticated solve fail at the solver.
            payload["cookies"] = [
                {"name": k, "value": v} for k, v in self._parse_cookies().items()
            ]

        try:
            timeout = ClientTimeout(total=self._solver_timeout + 10)
            async with self._solver_request_lock():
                data = await self._solver_cmd(payload, timeout)
            if data is None and sid:
                # Owner unreachable (session-scoped commands no longer
                # fail over to a solver that never owned the sid): drop
                # identity-checked, park the sid as pending-destroy for
                # the next close, and retry this URL statelessly once on
                # the full endpoint list.
                logger.warning("FlareSolverr: owning endpoint unreachable "
                               "for this session; retrying statelessly.")
                if self._solver_session == sid:
                    self._solver_session = None
                    self._solver_session_url = None
                    self._solver_session_established = False
                self._park_solver_destroy(sid, _sid_url)
                stateless = {k: v for k, v in payload.items() if k != "session"}
                async with self._solver_request_lock():
                    data = await self._solver_cmd(stateless, timeout)
                if data is None:
                    return None, None, '', None
            elif data is None:
                return None, None, '', None
            if data.get("status") != "ok":
                message = str(data.get("message") or "")
                if message == "BODY_TOO_LARGE":
                    # Solver envelope cap tripped in _solver_cmd: the
                    # target body is past max_body_bytes by construction.
                    return None, None, 'text/html', 413
                # A stale/expired reused session must not poison the rest of the
                # batch: drop it and retry this URL statelessly exactly once.
                if sid and ("session" in message.lower()
                            or "not found" in message.lower()):
                    logger.warning("FlareSolverr: session rejected; retrying "
                                   "statelessly and dropping the session.")
                    # identity-checked clear (a newer session
                    # created meanwhile must survive) + one best-effort
                    # destroy of the captured sid BEFORE dropping the
                    # handle, so the server gets its chance to release the
                    # browser even when this process believes it is gone.
                    _old_sid, _old_url = sid, _sid_url
                    if self._solver_session == _old_sid:
                        self._solver_session = None
                        self._solver_session_url = None
                        self._solver_session_established = False
                    if not await self._destroy_solver_session(
                            _old_sid, _old_url):
                        # Pending coexists with a newer live session; the
                        # close loop drains every parked sid.
                        self._park_solver_destroy(_old_sid, _old_url)
                        self._track_solver_finalizer(_old_sid, _old_url)
                    stateless = {k: v for k, v in payload.items() if k != "session"}
                    async with self._solver_request_lock():
                        data = await self._solver_cmd(stateless, timeout)
                    if data is None or data.get("status") != "ok":
                        return None, None, '', None
                else:
                    logger.warning(
                        "FlareSolverr: solve failed — "
                        f"status={data.get('status')!r} "
                        f"message={data.get('message')!r}"
                    )
                    return None, None, '', None
            solution = data.get("solution", {})
            if solution.get("status") == 200:
                # FlareSolverr reports the post-redirect final URL; refuse
                # a chain that landed on an internal address.
                # Residual risk (documented): hops INSIDE the solver's
                # browser cannot be pre-validated — only the final URL is
                # checked here, so a public -> internal -> public chain
                # still makes the internal request inside the solver. The
                # content is refused, but the request itself is not
                # preventable from this side.
                final_url = str(solution.get('url') or url)
                if self._ssrf_protected and not self.validate_url_target(final_url):
                    logger.warning(f"FlareSolverr: SSRF guard refused final URL {final_url}")
                    return None, None, 'text/html', 403
                content_type = solution.get('headers', {}).get('Content-Type', 'text/html').split(';')[0]
                response = solution.get('response', '')
                if len(str(response).encode("utf-8", "ignore")) > self._max_body_bytes:
                    logger.warning(
                        f"FlareSolverr: body exceeds max_body_bytes "
                        f"({self._max_body_bytes}); refusing.")
                    return None, None, content_type, 413
                # Cross-attribution guard: the shared browser session must
                # have landed on the requested host (www-normalized). A
                # racing navigation can otherwise return ANOTHER URL's
                # body, which would be indexed under this URL.
                _req_host = (urlparse(url).hostname or "").lower().removeprefix("www.")
                _fin_host = (urlparse(final_url).hostname or "").lower().removeprefix("www.")
                if _fin_host != _req_host:
                    logger.warning(
                        f"FlareSolverr: solver landed on {_fin_host!r}, "
                        f"expected {_req_host!r} for {url}; refusing body")
                    return None, None, '', None
                if 'text' in content_type:
                    return response, None, content_type, int(solution.get('status', 200))
                # Non-text solver bodies arrive lossily decoded through
                # JSON text: never encode-and-pray. Only a complete PDF
                # (magic + EOF) is returned as binary; anything else is a
                # leg failure the chain can fall through from.
                _encoded = str(response).encode("utf-8", "ignore")
                _is_pdf, _has_eof = _pdf_sniff(_encoded)
                if _is_pdf and _has_eof:
                    return None, _encoded, 'application/pdf', int(solution.get('status', 200))
                # Cookie bounce: retry through curl_cffi carrying the
                # clearance cookies the solver just earned — the proper
                # way to fetch a CF-protected binary (PDF) the browser
                # leg cannot return faithfully.
                _solver_cookies: dict[str, str] = {}
                for _c in solution.get('cookies') or []:
                    if isinstance(_c, dict) and _c.get("name"):
                        _solver_cookies[str(_c["name"])] = str(
                            _c.get("value", ""))
                if _solver_cookies:
                    _bounced = await self._fetch_curl_cffi(
                        url, cookies_override={
                            **self._parse_cookies(), **_solver_cookies})
                    if _bounced[0] is not None or _bounced[1] is not None:
                        return _bounced
                logger.warning(
                    "FlareSolverr: non-text body is not a complete PDF; "
                    "refusing mangled binary")
                return None, None, content_type, None
            logger.warning(
                f"FlareSolverr: target site returned "
                f"HTTP {solution.get('status')!r} after solve"
            )
            return None, None, '', None
        except Exception as e:
            # Some client exceptions stringify empty (bare timeouts); always
            # include the class name so the log is never a blank message.
            detail = str(e) or e.__class__.__name__
            logger.error(f"FlareSolverr failed ({e.__class__.__name__}): {detail}")
            return None, None, '', None

    @staticmethod
    def _normalize_fetch(result: tuple[Any, ...]) -> tuple[Any, ...]:
        """Pad a fetch-strategy result to (text, binary, content_type, status).

        Strategy methods return the full 4-tuple; test doubles/older callers
        may return 3-tuples, which are padded with status=None.
        """
        r = tuple(result)
        if len(r) < 4:
            return r + (None,) * (4 - len(r))
        return r[:4]

    async def fetch(self, url: str, strategy: str) -> tuple[str | None, bytes | None, str, int | None]:
        """
        Execute the explicit strategy chain.
        Returns: (text, binary_data, content_type, status) where status is the
        final HTTP status (None if unknown) so the caller can refuse soft-404
        and other error bodies instead of indexing them as content.
        """
        logger.info(f"Fetching {url} with strategy: {strategy}")

        # SSRF entry gate: refuse non-http(s) / non-public targets before any
        # strategy or preflight touches them. Unresolvable hosts are
        # refused too, but classified as fetch failures (FETCH_FAILED), not
        # security refusals — a batch of dead hosts keeps its ledger and
        # exit-1 semantics instead of flattening into an SSRF hard error.
        if self._ssrf_protected:
            _gate = self._ssrf_gate(url)
            if _gate == "unresolvable":
                logger.warning(f"SSRF guard: unresolvable fetch target: {url}")
                raise RuntimeError("FETCH_FAILED")
            if _gate != "ok":
                logger.warning(f"SSRF guard refused fetch target: {url}")
                raise RuntimeError("SSRF_BLOCKED")

        # Preflight validation (raises CF_COOKIE_EXPIRED / PREFLIGHT_ERROR /
        # SSRF_BLOCKED with the specific cause).
        if self._enable_preflight and self._parse_cookies():
            await self.preflight(url)

        # Strategy dispatch
        text, binary, ctype, status = None, None, '', None

        def _usable(_text: str | None, _binary: bytes | None) -> bool:
            """Content is usable unless it is a TRUNCATED PDF (sniffed PDF
            magic without the EOF marker): such a body falls through to
            the next leg instead of being returned as a success."""
            if _binary:
                _is_pdf, _has_eof = _pdf_sniff(_binary)
                if _is_pdf and not _has_eof:
                    return False
            return _text is not None or _binary is not None

        if strategy == "fast":
            text, binary, ctype, status = self._normalize_fetch(
                await self._fetch_aiohttp(url))
            if _usable(text, binary):
                return text, binary, ctype, status
            raise RuntimeError("FETCH_FAILED")

        elif strategy == "balanced":
            # aiohttp and curl_cffi run CONCURRENTLY: when aiohttp is
            # anti-bot-blocked, we don't wait a full serialized round-trip for
            # curl_cffi to fail too — the first leg that returns content wins.
            # Both legs SSRF-validate independently, so concurrency changes no
            # security semantics. FlareSolverr stays a serialized terminal.
            aio, curl = await asyncio.gather(
                self._fetch_aiohttp(url), self._fetch_curl_cffi(url))
            text, binary, ctype, status = self._pick_fetch(aio, curl)
            if _usable(text, binary):
                return text, binary, ctype, status
            raise RuntimeError("FETCH_FAILED")

        elif strategy == "aggressive":
            aio, curl = await asyncio.gather(
                self._fetch_aiohttp(url), self._fetch_curl_cffi(url))
            text, binary, ctype, status = self._pick_fetch(aio, curl)
            if _usable(text, binary):
                return text, binary, ctype, status
            text, binary, ctype, status = self._normalize_fetch(
                await self._fetch_flaresolverr(url))
            if _usable(text, binary):
                return text, binary, ctype, status
            text, binary, ctype, status = self._normalize_fetch(
                await self._try_plugin_fetchers(url))
            if _usable(text, binary):
                return text, binary, ctype, status
            raise RuntimeError("FETCH_FAILED")

        raise RuntimeError("FETCH_FAILED")

    @staticmethod
    def _pick_fetch(aio, curl) -> tuple[str | None, bytes | None, str, int | None]:
        """Pick the first leg that produced content, preferring aiohttp on a tie
        (aiohttp's returned status is authoritative for soft-404 detection).
        Tolerates legacy 3-tuples from test doubles by padding status=None."""
        aio = NetworkFetcher._normalize_fetch(aio)
        curl = NetworkFetcher._normalize_fetch(curl)
        a_text, a_bin, _a_ctype, a_status = aio
        c_text, c_bin, _c_ctype, c_status = curl
        if (a_text is not None or a_bin is not None) and (
                c_text is not None or c_bin is not None):
            # PDF integrity beats tie rules: a complete PDF beats a
            # truncated one whatever the declared statuses say.
            _a_pdf = _pdf_sniff(a_bin) if a_bin else (False, False)
            _c_pdf = _pdf_sniff(c_bin) if c_bin else (False, False)
            if _a_pdf[0] and not _a_pdf[1] and not (_c_pdf[0] and not _c_pdf[1]):
                return curl
            if _c_pdf[0] and not _c_pdf[1] and not (_a_pdf[0] and not _a_pdf[1]):
                return aio
            # Both succeeded: prefer the one with a 200; a 404/soft-block from
            # one leg while the other returns 200 means the 200 is the truth.
            if a_status == 200:
                return aio
            if c_status == 200:
                return curl
            return aio  # tie: aiohttp is authoritative
        if a_text is not None or a_bin is not None:
            return aio
        return curl

    async def _try_plugin_fetchers(self, url: str) -> tuple[str | None, bytes | None, str, int | None]:
        """Try registered plugin fetchers in order.

        Returns an all-None tuple when every plugin either raised, returned
        None, or returned an all-None tuple — so the strategy chain can move
        on without confusing a None for a successful fetch.
        """
        # Plugin code is third-party: bound every call by the fetch
        # timeout and the body cap, exactly like a built-in leg. A
        # hanging plugin must not hang the chain, and an oversize plugin
        # body must not bypass max_body_bytes.
        _timeout = self._timeout or 30
        for name, fn in self.plugin_fetchers.items():
            try:
                if asyncio.iscoroutinefunction(fn):
                    out = await asyncio.wait_for(fn(url), timeout=_timeout)
                else:
                    # Sync callable: run off-loop (daemon executor) so the
                    # timeout can fire and a hung plugin cannot hang the
                    # chain — or interpreter exit.
                    out = await asyncio.wait_for(
                        asyncio.get_running_loop().run_in_executor(
                            _PLUGIN_EXECUTOR, fn, url),
                        timeout=_timeout)
                    if inspect.isawaitable(out):
                        out = await asyncio.wait_for(out, timeout=_timeout)
                if out is None:
                    continue
                text, binary, ctype, status = self._normalize_fetch(out)
                if binary is not None and len(binary) > self._max_body_bytes:
                    logger.warning(
                        f"Plugin fetcher '{name}' body exceeds "
                        f"max_body_bytes ({self._max_body_bytes}); refusing.")
                    continue
                if text is not None and len(
                        str(text).encode("utf-8", "ignore")) > self._max_body_bytes:
                    logger.warning(
                        f"Plugin fetcher '{name}' body exceeds "
                        f"max_body_bytes ({self._max_body_bytes}); refusing.")
                    continue
                if text is not None or binary is not None:
                    logger.info(f"Plugin fetcher '{name}' succeeded for {url}")
                    return text, binary, ctype, status
            except Exception as e:
                logger.warning(f"Plugin fetcher '{name}' failed for {url}: {e}")
        return None, None, 'text/html', None

# =============================================================================
# 6. DOCUMENT PARSERS (Universal)
# =============================================================================

class DocumentParser:
    """Parses HTML, PDF, DOCX, EPUB into markdown text."""

    # Lazy/optional binary parsers. Imported on first use so that HTML-only
    # usage works without the heavy PDF/DOCX/EPUB libraries installed.
    _fitz: Any = None
    _docx: Any = None
    _epub: Any = None
    _RapidOCR: Any = None
    _ocr_engine: Any = None
    _ocr_engine_ready = False
    # parsers.enable_pdf_ocr gates OCR of scanned PDF pages
    # even when rapidocr is installed (OCR is slow and expensive).
    ocr_enabled = True
    # Plugin parsers keyed by content type (hoardcore.parsers entry points).
    _plugin_parsers: dict[str, Any] = {}

    @classmethod
    def register_parser(cls, content_type: str, fn: Any) -> None:
        """Register a plugin parser for an (otherwise unknown) content type."""
        cls._plugin_parsers[content_type] = fn

    @classmethod
    def _import_binary_parsers(cls) -> None:
        global FITZ_AVAILABLE, DOCX_AVAILABLE, EPUB_AVAILABLE, RAPIDOCR_AVAILABLE, _BINARY_IMPORTED
        if _BINARY_IMPORTED:
            return
        _BINARY_IMPORTED = True
        try:
            import fitz  # type: ignore[import-not-found]  # PyMuPDF (optional)
            cls._fitz = fitz
            FITZ_AVAILABLE = True
        except ImportError:
            FITZ_AVAILABLE = False
            print("Warning: PyMuPDF (fitz) not installed. PDF parsing disabled.", file=sys.stderr)
        try:
            import docx  # type: ignore[import-not-found]  # python-docx (optional)
            cls._docx = docx
            DOCX_AVAILABLE = True
        except ImportError:
            DOCX_AVAILABLE = False
            print("Warning: python-docx not installed. DOCX parsing disabled.", file=sys.stderr)
        try:
            from ebooklib import epub  # type: ignore[import-not-found]  # ebooklib (optional)
            cls._epub = epub
            EPUB_AVAILABLE = True
        except ImportError:
            EPUB_AVAILABLE = False
            print("Warning: ebooklib not installed. EPUB parsing disabled.", file=sys.stderr)
        try:
            # optional PDF OCR fallback
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
            cls._RapidOCR = RapidOCR
            RAPIDOCR_AVAILABLE = True
        except ImportError:
            RAPIDOCR_AVAILABLE = False
            print("Warning: rapidocr_onnxruntime not installed. PDF OCR fallback disabled.", file=sys.stderr)

    @classmethod
    def _get_ocr_engine(cls) -> Any | None:
        """Return the shared RapidOCR engine (one instance, lazy) or None."""
        if not RAPIDOCR_AVAILABLE or not cls.ocr_enabled:
            return None
        if not cls._ocr_engine_ready:
            try:
                cls._ocr_engine = cls._RapidOCR()
            except Exception as e:
                logger.warning(f"Failed to initialise RapidOCR engine: {e}")
                cls._ocr_engine = None
            finally:
                cls._ocr_engine_ready = True
        return cls._ocr_engine

    @staticmethod
    def _ocr_page(page, dpi: int = 200) -> str:
        """OCR a single rendered page; returns extracted lines or '' if unavailable."""
        engine = DocumentParser._get_ocr_engine()
        if engine is None:
            return ""
        try:
            pix = page.get_pixmap(dpi=dpi)
            result = engine(pix.tobytes("png"))
            items = result[0] if isinstance(result, (list, tuple)) else result
            if not items:
                return ""
            lines = []
            for item in items:
                try:
                    box, text = item[0], item[1]
                    top = min(pt[1] for pt in box)
                    left = min(pt[0] for pt in box)
                except (TypeError, ValueError, IndexError):
                    top, left, text = 0, 0, ""
                text = str(text).strip()
                if text:
                    lines.append((top, left, text))
            lines.sort(key=lambda t: (int(t[0]) // 4, t[1]))
            return "\n".join(t[2] for t in lines)
        except Exception as e:
            logger.warning(f"OCR failed on a page: {e}")
            return ""

    @staticmethod
    async def parse_pdf(binary: bytes) -> tuple[str, dict[str, Any]]:
        """Extract text from PDF using PyMuPDF."""
        DocumentParser._import_binary_parsers()
        if not FITZ_AVAILABLE:
            return "", {"parser": "failed", "error": "PyMuPDF not installed"}
        try:
            doc = DocumentParser._fitz.open(stream=binary, filetype="pdf")
            try:
                text_parts = []
                ocr_pages = 0
                pages_failed = 0
                meta = {"page_count": doc.page_count, "parser": "pymupdf"}

                for page_num in range(doc.page_count):
                    try:
                        page = doc.load_page(page_num)
                        text = page.get_text()
                    except Exception as _page_err:
                        # Salvage: one bad page must not discard the whole
                        # document (previously a single exception -> "").
                        pages_failed += 1
                        logger.warning(
                            f"PDF page {page_num + 1} failed: {_page_err}")
                        continue
                    if text.strip():
                        text_parts.append(f"## Page {page_num + 1}\n\n{text.strip()}")
                        continue
                    # Scanned / image-only page: fall back to OCR when available.
                    ocr_text = DocumentParser._ocr_page(page)
                    if ocr_text:
                        text_parts.append(f"## Page {page_num + 1} (ocr)\n\n{ocr_text}")
                        ocr_pages += 1
                    else:
                        text_parts.append(f"## Page {page_num + 1} (ocr: no text extracted)\n\n")

                if pages_failed:
                    meta["pages_failed"] = pages_failed
                    meta["partial"] = True
                if ocr_pages:
                    meta["parser"] = "pymupdf+ocr"
                    meta["ocr_pages"] = ocr_pages
                full_text = "\n\n".join(text_parts)
                return full_text, meta
            finally:
                doc.close()
        except Exception as e:
            logger.error(f"PDF parsing failed: {e}")
            return "", {"parser": "failed", "error": str(e)}

    @staticmethod
    def _zip_declared_sizes(binary: bytes) -> dict[str, int] | None:
        """Map member name -> DECLARED uncompressed size for a zip archive,
        or None when *binary* is not a readable zip. Declared sizes are
        read from central-directory headers without decompressing a byte,
        so callers can refuse a zip-bomb before any parser touches it."""
        try:
            with zipfile.ZipFile(io.BytesIO(binary)) as zf:
                return {info.filename: info.file_size for info in zf.infolist()}
        except Exception:
            return None

    @staticmethod
    async def parse_docx(binary: bytes,
                         max_bytes: int = 20_000_000) -> tuple[str, dict[str, Any]]:
        """Extract text from DOCX.

        Zip-bomb guard (pre-decompression): python-docx would happily
        inflate a crafted `word/document.xml` far past the fetched-body
        cap, so the declared sizes of every XML/rels member — the parts
        a paragraph walk actually inflates — are checked against
        *max_bytes* (network.max_body_bytes at call sites) BEFORE the
        document is opened. Oversize is a loud parse failure, not a
        silent truncation."""
        DocumentParser._import_binary_parsers()
        if not DOCX_AVAILABLE:
            return "", {"parser": "failed", "error": "python-docx not installed"}
        _sizes = DocumentParser._zip_declared_sizes(binary)
        if _sizes is not None:
            _xml_total = sum(sz for name, sz in _sizes.items()
                             if name.endswith((".xml", ".rels")))
            _xml_max = max((sz for name, sz in _sizes.items()
                            if name.endswith((".xml", ".rels"))), default=0)
            if _xml_total > max_bytes or _xml_max > max_bytes:
                return "", {"parser": "failed",
                            "error": f"DOCX_TOO_LARGE: declared XML size "
                                     f"{_xml_total} exceeds "
                                     f"max_body_bytes ({max_bytes})"}
        try:
            doc = DocumentParser._docx.Document(io.BytesIO(binary))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            full_text = "\n\n".join(paragraphs)
            return full_text, {"parser": "python-docx", "paragraph_count": len(paragraphs)}
        except Exception as e:
            logger.error(f"DOCX parsing failed: {e}")
            return "", {"parser": "failed", "error": str(e)}

    @staticmethod
    async def parse_epub(binary: bytes,
                         max_bytes: int = 20_000_000) -> tuple[str, dict[str, Any]]:
        """Extract text from EPUB.

        Zip-bomb guards (pre-decompression, *max_bytes* =
        network.max_body_bytes): ebooklib inflates members during
        `read_epub`, so when the DECLARED size of the document members
        alone exceeds the cap the ebooklib path is skipped entirely and
        the zipfile fallback extracts what fits under a cumulative
        budget. Both paths check declared sizes before reading and keep
        a running total — a book of many sub-cap chapters is bounded in
        aggregate, not just per member."""
        DocumentParser._import_binary_parsers()
        _sizes = DocumentParser._zip_declared_sizes(binary) or {}
        _doc_suffixes = (".xhtml", ".html", ".htm")
        _doc_total = sum(sz for name, sz in _sizes.items()
                         if name.lower().endswith(_doc_suffixes))
        _total_declared = sum(_sizes.values())
        # ebooklib inflates EVERY member (images/fonts/OPF included) while
        # parsing, so a bomb hiding in a non-document member would sail
        # past the document-only budget: past 4x the cap of total declared
        # bytes, skip ebooklib entirely for the capped zipfile fallback
        # (which never inflates non-document members).
        if EPUB_AVAILABLE and _doc_total <= max_bytes \
                and _total_declared <= max_bytes * 4:
            try:
                # Use ebooklib to parse
                book = DocumentParser._epub.read_epub(io.BytesIO(binary))
                text_parts = []
                _extracted = 0
                for item in book.get_items():
                    if item.get_type() == 9:  # ITEM_DOCUMENT
                        # Pre-decompression size via the archive map
                        # (ebooklib item names are href-relative, so match
                        # on basename as well as full member name).
                        _fname = str(getattr(item, "file_name", "") or "")
                        _declared = _sizes.get(_fname)
                        if _declared is None:
                            _base = _fname.rsplit("/", 1)[-1]
                            _declared = next(
                                (sz for name, sz in _sizes.items()
                                 if name.rsplit("/", 1)[-1] == _base), 0)
                        if _declared > max_bytes:
                            continue
                        # Extract text from XHTML using regex
                        content = item.get_content().decode('utf-8', errors='ignore')
                        if len(content) > max_bytes:
                            continue
                        _extracted += len(content)
                        if _extracted > max_bytes:
                            continue
                        # Simple tag stripping
                        content = re.sub(r'<script[^>]*>.*?</script>', '', content, flags=re.DOTALL)
                        content = re.sub(r'<style[^>]*>.*?</style>', '', content, flags=re.DOTALL)
                        content = re.sub(r'<[^>]+>', ' ', content)
                        content = re.sub(r'\s+', ' ', content).strip()
                        if content:
                            text_parts.append(content)
                full_text = "\n\n".join(text_parts)
                return full_text, {"parser": "ebooklib", "section_count": len(text_parts)}
            except Exception as e:
                logger.error(f"EPUB parsing failed: {e}")
                # Fall through to zipfile fallback
        elif not EPUB_AVAILABLE:
            logger.error("EPUB parsing skipped: ebooklib not installed.")
        else:
            logger.info("EPUB declared member sizes exceed max_body_bytes; "
                        "using capped zipfile fallback.")
        # Fallback to zipfile (works without ebooklib)
        try:
            with zipfile.ZipFile(io.BytesIO(binary)) as zf:
                text_parts = []
                _extracted = 0
                for name in zf.namelist():
                    if name.lower().endswith(('.xhtml', '.html', '.htm')):
                        # Zip-bomb guards BEFORE reading: per-member
                        # declared size, plus a cumulative budget across
                        # members (many sub-cap chapters must not sum to
                        # an unbounded book).
                        _declared = zf.getinfo(name).file_size
                        if _declared > max_bytes:
                            continue
                        _extracted += _declared
                        if _extracted > max_bytes:
                            continue
                        content = zf.read(name).decode('utf-8', errors='ignore')
                        content = re.sub(r'<[^>]+>', ' ', content)
                        content = re.sub(r'\s+', ' ', content).strip()
                        if content:
                            text_parts.append(content)
                full_text = "\n\n".join(text_parts)
                return full_text, {"parser": "zipfile_fallback", "section_count": len(text_parts)}
        except Exception as e2:
            logger.error(f"EPUB fallback failed: {e2}")
            return "", {"parser": "failed", "error": str(e2)}

    @staticmethod
    async def clean_html(html: str, url: str) -> tuple[str, dict[str, Any]]:
        """Clean HTML, trafilatura-first with a readability fallback.

        Trafilatura alone produces quality extraction ~90% of the time and is
        cheaper, so readability is only spawned when trafilatura's yield is
        too small (< 100 chars) instead of always running both in parallel.
        """
        def _extract_trafilatura() -> str:
            return _trafilatura_mod().extract(
                html,
                url=url,
                include_comments=False,
                include_tables=True,
                output_format="markdown"
            ) or ""

        def _extract_readability() -> str | None:
            doc = _readability_document()(html)
            return doc.summary()

        try:
            traf_md = await asyncio.to_thread(_extract_trafilatura)
        except Exception as e:
            logger.warning(f"trafilatura extraction failed: {e}")
            traf_md = ""

        # Trafilatura-first: accept its output whenever it cleared the bar.
        if len(traf_md) > 100:
            return traf_md, {"parser": "trafilatura"}

        # Only a weak trafilatura yield pays for the readability pass.
        read_md = ""
        try:
            read_html = await asyncio.to_thread(_extract_readability)
            if read_html:
                # Rough conversion to markdown-ish text
                clean = re.sub(r'<script[^>]*>.*?</script>', '', read_html, flags=re.DOTALL | re.IGNORECASE)
                clean = re.sub(r'<style[^>]*>.*?</style>', '', clean, flags=re.DOTALL | re.IGNORECASE)
                for tag in ['div', 'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'tr']:
                    clean = re.sub(f'</{tag}>', '\n', clean, flags=re.IGNORECASE)
                clean = re.sub(r'<br\s*/?>', '\n', clean, flags=re.IGNORECASE)
                clean = re.sub(r'<[^>]+>', '', clean)
                import html as html_parser
                clean = html_parser.unescape(clean)
                lines = [line.strip() for line in clean.split('\n') if line.strip()]
                read_md = '\n\n'.join(lines)
        except Exception as e:
            logger.warning(f"readability extraction failed: {e}")

        if len(read_md) > 100:
            return read_md, {"parser": "readability"}

        # Fallback: strip everything
        body_match = re.search(r'<body[^>]*>(.*?)</body>', html, re.DOTALL | re.IGNORECASE)
        body = body_match.group(1) if body_match else html
        body = re.sub(r'<script[^>]*>.*?</script>', '', body, flags=re.DOTALL | re.IGNORECASE)
        body = re.sub(r'<style[^>]*>.*?</style>', '', body, flags=re.DOTALL | re.IGNORECASE)
        body = re.sub(r'<[^>]+>', ' ', body)
        body = re.sub(r'\s+', ' ', body).strip()
        return body, {"parser": "fallback"}

    @staticmethod
    async def parse_text(content: str, _url: str) -> tuple[str, dict[str, Any]]:
        """Parse a plain-text / markdown local file as-is (no HTML cleaning).

        Returns the raw text for the chunker (which applies `_tidy_markdown_text`
        itself), and tags the parser as "text" so downstream provenance can tell
        a raw-text source from an HTML/binary one.
        """
        return (content or "").strip(), {"parser": "text"}

    @staticmethod
    async def parse_binary(content_type: str, binary: bytes,
                           max_bytes: int = 20_000_000) -> tuple[str, dict[str, Any]]:
        """Route binary to appropriate parser based on content type.

        *max_bytes* (network.max_body_bytes at call sites) bounds DOCX/
        EPUB decompression; PDF has its own page-streaming extraction."""
        if content_type == 'application/pdf':
            return await DocumentParser.parse_pdf(binary)
        if content_type == ('application/vnd.openxmlformats-officedocument.'
                            'wordprocessingml.document'):
            return await DocumentParser.parse_docx(binary, max_bytes)
        if content_type == 'application/epub+zip':
            return await DocumentParser.parse_epub(binary, max_bytes)
        # Unknown binary: consult plugin parsers keyed by content type,
        # then try to decode as text.
        plugin = DocumentParser._plugin_parsers.get(content_type)
        if plugin is not None:
            try:
                text, meta = plugin(binary)
                return text, dict(meta or {})
            except Exception as e:
                logger.warning(f"Plugin parser {content_type!r} failed: {e}")
        try:
            text = binary.decode('utf-8', errors='ignore')
            return text, {"parser": "binary_as_text"}
        except Exception as e:
            # Surface the real error instead of a silent generic one.
            return "", {"parser": "unknown_binary", "error": f"Cannot parse: {e}"}

# =============================================================================
# 7. SEMANTIC CHUNKER
# =============================================================================

# CJK scripts (Chinese/Japanese/Korean incl. full-width/ideographic punctuation)
# tokenize much denser than Latin: ~1-1.5 chars per token vs ~4 for English.
# Used by the chunker so CJK-heavy docs don't get chunks 4x over budget.
_CJK_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\u31f0-\u31ff"
    r"\uac00-\ud7af\u3000-\u303f\uff00-\uffef]"
)


class SemanticChunker:
    """Splits text into semantic chunks respecting headers."""

    def __init__(self, config: ConfigManager):
        self.config = config
        self.max_tokens = config.get('chunking.max_tokens', 512)
        self.overlap_tokens = int(config.get('chunking.overlap_tokens', 0) or 0)
        self.strategy = config.get('chunking.strategy', 'heading')
        # Plugin chunkers (hoardcore.chunkers entry points), selected by
        # setting chunking.strategy = "plugin.<name>".
        self._plugins: dict[str, Any] = {}

    def register_plugin(self, name: str, fn: Any) -> None:
        """Register an entry-point chunker under *name*."""
        self._plugins[name] = fn

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        """CJK-aware token estimate.

        English ~= 4 chars/token; CJK scripts average ~1-1.5 chars per token,
        so a naive `len // 4` badly underestimates Chinese/Japanese/Korean
        chunks. CJK chars count a full token each — conservative, i.e. it
        over-estimates tokens and yields marginally *smaller* chunks, the safe
        failure direction for a chunker. Non-CJK chars keep the ~4 chars/token
        rule (which includes whitespace, as before).
        """
        if not text:
            return 0
        cjk = len(_CJK_RE.findall(text))
        return cjk + (len(text) - cjk) // 4

    @staticmethod
    def _overlap_tail(text: str, overlap_tokens: int) -> str:
        """Trailing slice of *text* worth ~overlap_tokens using the CJK model.

        Walks the text backwards accumulating tokens (1 per CJK char, 0.25 per
        other char) until the budget is spent, then returns that tail. The
        previous chunk's tail becomes the next chunk's opening so sentences
        split across the boundary stay laterally searchable/contextual.
        """
        if overlap_tokens <= 0 or not text:
            return ""
        budget = float(overlap_tokens)
        i = len(text)
        while i > 0 and budget > 0:
            i -= 1
            budget -= 1.0 if _CJK_RE.match(text[i]) else 0.25
        tail = text[i:].lstrip("\n")
        # Don't return a tail that is nothing but text itself re-pasted whole
        # when overlap budget exceeds the chunk length.
        return tail if len(tail) < len(text) else ""

    async def chunk(self, markdown: str, url: str, parser_meta: dict[str, Any]) -> list[Chunk]:
        # Whitespace-only input must take the explicit-empty path too: the
        # final fallback appends `markdown.strip()` and used to index an
        # empty-text chunk when only `not markdown` was guarded.
        if not markdown or not markdown.strip():
            return [Chunk(text="[Empty content]", metadata={"source": url, "empty": True})]

        # Tidy parser-emitted markdown markers (**bold**, *italic*, `code`) out
        # of the canonical text up front, so stored chunks read as clean prose
        # and match the verifier's normalized form.
        markdown = _tidy_markdown_text(markdown)

        # Plugin chunker: chunking.strategy = "plugin.<name>". On any
        # failure we fall through to the built-in pipeline rather than abort.
        if self.strategy.startswith("plugin."):
            name = self.strategy[len("plugin."):]
            fn = self._plugins.get(name)
            if fn is not None:
                try:
                    out = fn(markdown, url, parser_meta)
                    if asyncio.iscoroutine(out):
                        out = await out
                    if isinstance(out, (list, tuple)) and out and all(
                        isinstance(c, Chunk) for c in out
                    ):
                        return list(out)
                    logger.warning(
                        f"Plugin chunker '{name}' returned non-Chunk output; "
                        "falling back to built-in."
                    )
                except Exception as e:
                    logger.warning(f"Plugin chunker '{name}' failed ({e}); "
                                   "falling back to built-in.")

        # If source is a binary (PDF/DOCX), use paragraph strategy
        if parser_meta.get('parser') in ['pymupdf', 'pymupdf+ocr', 'python-docx', 'ebooklib']:
            strategy = "paragraph"
        else:
            strategy = self.strategy

        lines = markdown.split('\n')
        chunks = []
        current_chunk_lines = []
        header_stack = []  # (depth, title)

        def get_header_path() -> str:
            return " > ".join([h[1] for h in header_stack])

        def flush_chunk(carry_overlap: bool = False) -> None:
            nonlocal current_chunk_lines
            if not current_chunk_lines:
                return
            text = '\n'.join(current_chunk_lines).strip()
            if text:
                chunks.append(Chunk(
                    text=text,
                    metadata={
                        "source": url,
                        "header_path": get_header_path(),
                        "parser": parser_meta.get('parser', 'unknown')
                    }
                ))
            if carry_overlap and self.overlap_tokens > 0:
                # Sliding-window overlap: the token-capped flush hands
                # its trailing ~overlap_tokens ahead as the next chunk's head,
                # so a sentence broken at the boundary still begins in-context.
                tail = SemanticChunker._overlap_tail(text, self.overlap_tokens)
                current_chunk_lines = [line for line in tail.split('\n') if line] if tail else []
            else:
                current_chunk_lines = []

        for line in lines:
            stripped = line.strip()
            header_match = re.match(r'^(#{1,6})\s+(.*)$', stripped)

            if header_match and strategy == "heading":
                depth = len(header_match.group(1))
                title = header_match.group(2).strip()

                flush_chunk()

                while header_stack and header_stack[-1][0] >= depth:
                    header_stack.pop()
                header_stack.append((depth, title))
                current_chunk_lines.append(line)
                continue

            current_chunk_lines.append(line)

            if self._estimate_tokens('\n'.join(current_chunk_lines)) > self.max_tokens:
                flush_chunk(carry_overlap=True)

        flush_chunk()

        if not chunks:
            chunks.append(Chunk(
                text=markdown.strip(),
                metadata={"source": url, "header_path": "Root", "parser": parser_meta.get('parser', 'unknown')}
            ))

        return chunks

# =============================================================================
# 8. CRAWLER (Sitemap & Robots)
# =============================================================================

class CrawlerPlanner:
    """Parses robots.txt and sitemaps to discover URLs."""

    def __init__(self, config: ConfigManager):
        self.config = config
        self.respect_robots = config.get('crawler.respect_robots', True)
        self.sitemap_limit = config.get('crawler.sitemap_limit', 500)
        self._user_agent = config.get('general.user_agent', 'HoardCore/5.0')
        # Parsed robots.txt rules per netloc: list of (allow, pattern, regex).
        self._robots_rules: dict[str, list[tuple[bool, str, Any]]] = {}
        # robots.txt body per netloc (None = unreachable/404), fetched ONCE per
        # origin: a crawl used to download it twice — once for the sitemap
        # scan, once for the rules parse.
        self._robots_body: dict[str, str | None] = {}

    async def _fetch_robots_body(self, robots_url: str, netloc: str) -> str | None:
        """Fetch (and cache) the robots.txt body for one origin."""
        if netloc in self._robots_body:
            return self._robots_body[netloc]
        # Per-hop validated fetch (mirror of the aiohttp leg): a redirect
        # into a private/metadata address is refused, never followed.
        body = await NetworkFetcher._fetch_validated_text(
            robots_url, self._user_agent, 10,
            int(self.config.get('network.max_body_bytes', 20000000)),
            validate=bool(self.config.get('network.ssrf_protection', True)))
        self._robots_body[netloc] = body
        return body

    async def get_robots_urls(self, domain: str) -> list[str]:
        """Fetch robots.txt and extract sitemap URLs."""
        if not self.respect_robots:
            return []

        base_url = f"{domain}/robots.txt"
        netloc = urlparse(domain).netloc or domain
        text = await self._fetch_robots_body(base_url, netloc)
        if text:
            sitemap_urls = re.findall(r'^Sitemap:\s*(.+)$', text, re.MULTILINE | re.IGNORECASE)
            parsed = [url.strip() for url in sitemap_urls]
            if parsed:
                return parsed
            # robots.txt exists but declares no Sitemap directives;
            # probe the conventional location before giving up.
            logger.info(f"{base_url} had no Sitemap: directive; "
                        "falling back to /sitemap.xml.")

        # Fallback to default sitemap location
        return [f"{domain}/sitemap.xml"]

    async def fetch_robots_rules(self, url: str) -> None:
        """Download and parse the robots.txt rules for `url`'s origin.

        Stores Disallow/Allow prefixes (all user-agent groups merged — a
        deliberately conservative reading) keyed by netloc for `allowed()`.
        A missing/unreachable robots.txt leaves no entry, which `allowed()`
        treats as allow-all. Reuses the body already fetched for the sitemap
        scan when both run in the same crawl.
        """
        if not self.respect_robots:
            return
        parsed = urlparse(url)
        host_root = f"{parsed.scheme}://{parsed.netloc}"
        robots_url = f"{host_root}/robots.txt"
        body = await self._fetch_robots_body(robots_url, parsed.netloc)
        if body is None:
            return
        rules: list[tuple[bool, str, Any]] = []
        for raw in (body or "").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            key = key.strip().lower()
            value = value.strip()
            if key not in ("disallow", "allow") or not value:
                continue  # empty "Disallow:" means allow-all; nothing to store
            anchored = value.endswith("$")
            pat = value[:-1] if anchored else value
            rx_text = ".*".join(re.escape(p) for p in pat.split("*"))
            rules.append((key == "allow", value,
                          re.compile("^" + rx_text + ("$" if anchored else ""))))
        self._robots_rules[parsed.netloc] = rules

    def allowed(self, url: str) -> bool:
        """True if `url`'s path is permitted by the fetched robots.txt rules.

        Longest matching prefix wins (Google's rule); on equal length, Allow
        beats Disallow. No fetched rules -> allow.
        """
        if not self.respect_robots:
            return True
        rules = self._robots_rules.get(urlparse(url).netloc)
        if not rules:
            return True
        path = urlparse(url).path or "/"
        best_len = -1
        best_allow = True
        for allow, pattern, rx in rules:
            if rx.match(path) and (len(pattern) > best_len
                                   or (len(pattern) == best_len and allow)):
                best_len = len(pattern)
                best_allow = allow
        return best_allow

    @staticmethod
    def _parse_sitemap_xml(xml: str) -> tuple[Any, Any] | None:
        """Parse server-controlled sitemap XML with a hardened lxml parser.

        Returns (root, etree) or None when the payload is not well-formed XML;
        callers then fall back to a bounded regex scan.
        """
        try:
            import lxml.etree as _etree
            # Sitemap XML is server-controlled input: never resolve entities
            # or touch the network while parsing.
            _parser = _etree.XMLParser(resolve_entities=False,
                                       no_network=True, recover=False)
            return _etree.fromstring(xml.encode("utf-8"), parser=_parser), _etree
        except Exception:
            return None

    @classmethod
    def _extract_locs(cls, xml: str) -> list[str]:
        """Extract <loc> URLs from sitemap XML.

        Namespace-aware via lxml (a guaranteed dependency); falls back to a
        regex scan if the payload cannot be parsed as XML.
        """
        parsed = cls._parse_sitemap_xml(xml)
        if parsed is not None:
            root, etree = parsed
            # Fall through to the regex scan if iteration hits an exotic node.
            with suppress(Exception):
                locs: list[str] = []
                for el in root.iter():
                    # Comments/PIs have callable tags: skip non-element nodes.
                    if not isinstance(el.tag, str):
                        continue
                    if el.text and el.text.strip() and etree.QName(el).localname == "loc":
                        locs.append(el.text.strip())
                return locs
        return [
            loc.strip()
            for loc in re.findall(
                r"<loc[^>]*>\s*(.*?)\s*</loc>", xml, re.IGNORECASE | re.DOTALL
            )
        ]

    @classmethod
    def _is_sitemap_index(cls, xml: str) -> bool:
        """True when a sitemap payload is an *index* (a list of sitemaps) rather
        than a URL set.

        WordPress, Yoast and most CMS sitemap plugins emit
        `<sitemapindex><sitemap><loc>…</loc></sitemap></sitemapindex>` once the
        site exceeds 50k pages or 50MB — pointing at `post-sitemap.xml`,
        `page-sitemap.xml`, etc. A non-recursive crawler treats those child
        sitemaps as *pages*, fetches them, finds they are XML, discards them as
        junk, and reports a successful crawl that captured nothing. Detection is
        on the root element name, not on child extensions, so it also works for
        indexes whose children are extensionless URLs.
        """
        parsed = cls._parse_sitemap_xml(xml)
        if parsed is not None:
            root, etree = parsed
            return etree.QName(root).localname.lower() == "sitemapindex"
        return bool(re.search(r"<sitemapindex[\s>]", xml, re.IGNORECASE))

    async def parse_sitemap(self, sitemap_url: str) -> list[str]:
        """Parse sitemap XML and extract URLs, recursing into sitemap indexes.

        A `<sitemapindex>` is followed depth-first (bounded by
        `crawler.sitemap_index_depth`, default 3) and only the *leaf* URL sets
        are returned; the child sitemap URLs themselves are never handed to the
        fetcher as pages.
        """
        seen: set[str] = set()
        pages: list[str] = []
        frontier: list[tuple[str, int]] = [(sitemap_url, 0)]
        max_depth = int(self.config.get('crawler.sitemap_index_depth', 3) or 0)
        # Budgets enforced DURING expansion (previously only after it, so a
        # 10k-child index fetched every child before the page cap bit): once
        # the page budget is met, further sitemap fetches would be discarded
        # anyway; and total sitemap fetches are bounded regardless.
        page_limit = int(self.sitemap_limit or 0)
        max_sitemaps = max(500, 4 * (page_limit or 500))
        fetches = 0

        while frontier:
            if page_limit > 0 and len(pages) >= page_limit:
                break
            if fetches >= max_sitemaps:
                logger.warning(
                    f"Sitemap fetch budget ({max_sitemaps}) reached at "
                    f"{sitemap_url}; remaining children will not be fetched.")
                break
            fetches += 1
            current, depth = frontier.pop()
            if current in seen:
                continue
            seen.add(current)
            # Per-hop validated fetch (see _fetch_robots_body): redirect
            # hops into private space are refused before they are fetched.
            xml = await NetworkFetcher._fetch_validated_text(
                current, self._user_agent, 30,
                int(self.config.get('network.max_body_bytes', 20000000)),
                validate=bool(self.config.get('network.ssrf_protection', True)))
            if xml is None:
                continue

            if self._is_sitemap_index(xml):
                if depth >= max_depth:
                    logger.warning(
                        f"Sitemap index depth limit ({max_depth}) reached at "
                        f"{current}; its children will not be followed."
                    )
                    continue
                children = list(dict.fromkeys(self._extract_locs(xml)))
                logger.info(f"{current} is a sitemap index -> {len(children)} "
                            f"child sitemap(s); recursing (depth {depth + 1}).")
                frontier.extend((c, depth + 1) for c in children)
                continue

            pages.extend(self._extract_locs(xml))

        # Canonicalize BEFORE dedupe, so a page listed under a malformed
        # spelling (`/./projects/ulat/`) collapses onto its real URL
        # (`/projects/ulat/`) instead of being fetched as a second, bogus
        # "page" — or missed entirely when only the malformed form is listed.
        normalized = [self._normalize_url(u) for u in pages]
        repaired = sum(1 for a, b in zip(pages, normalized, strict=False) if a != b)
        if repaired:
            logger.info(
                "Canonicalized %d malformed sitemap URL(s) (e.g. a literal "
                "'/./' path segment) before fetching.", repaired,
            )
        # Drop URLs that can only ever be non-text, BEFORE they reach the
        # fetcher. WordPress sitemaps list every attachment (images, PDFs of
        # scans, fonts); fetching one to discover it is a JPEG wastes a full
        # round-trip — and against a Cloudflare site that is a serialized
        # FlareSolverr solve, i.e. ~50 s each. `binary_as_text` is still the
        # backstop for extensionless or mislabelled binaries.
        unique = list(dict.fromkeys(normalized))
        candidates = [u for u in unique if not self._is_binary_url(u)]
        if len(candidates) != len(unique):
            logger.info(
                "Skipped %d non-text sitemap URL(s) by extension before fetching.",
                len(unique) - len(candidates),
            )
        # Cap the page budget AFTER expanding indexes: a large index can fan out
        # to far more than sitemap_limit, and the limit is a crawl budget.
        return candidates[:self.sitemap_limit]

    # Extensions a browser fetches but a text vault can never use. Kept to types
    # that are unambiguously binary; anything ambiguous is left to the parser
    # and the `binary_as_text` backstop rather than guessed at here.
    _BINARY_EXTS = frozenset({
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svgz", ".ico",
        ".tif", ".tiff", ".heic", ".avif", ".psd", ".ai", ".eps",
        ".mp3", ".mp4", ".avi", ".mov", ".mkv", ".wav", ".webm", ".ogg",
        ".zip", ".tar", ".gz", ".rar", ".7z", ".dmg", ".iso",
        ".woff", ".woff2", ".ttf", ".otf", ".eot",
        ".exe", ".dll", ".so", ".dylib", ".bin", ".class", ".jar", ".apk",
    })

    @classmethod
    def _is_binary_url(cls, url: str) -> bool:
        """True when a URL's path ends in a known binary extension.

        Only the path is inspected (a query string like `?bwg=1` on a .jpg must
        not disguise it), and the extension is read case-insensitively.
        """
        try:
            path = urlparse(url).path or ""
        except ValueError:
            return False
        dot = path.rfind(".")
        slash = path.rfind("/")
        if dot <= slash:      # no extension, or the dot is part of a directory
            return False
        return path[dot:].lower() in cls._BINARY_EXTS

    @staticmethod
    def _normalize_url(url: str) -> str:
        """Canonicalize a discovered URL: strip the fragment, resolve `.`/`..`
        path segments, collapse duplicate slashes, and drop default ports.

        WordPress emits malformed locs like `https://e.test/./projects/ulat/`
        — a literal `/./` segment — for entries whose canonical form is
        `https://e.test/projects/ulat/`. Left alone, the canonical page is never
        discovered, so a crawl silently misses the real content while storing a
        URL nothing links to; and the same page listed under both spellings
        wastes a fetch (and, on a Cloudflare site, a serialized solver
        round-trip). Normalizing BEFORE dedupe fixes both.

        The query string is preserved byte-for-byte — a dot segment or a slash
        there may be meaningful. The fragment is dropped: it never reaches the
        server and would otherwise split one page into several.
        """
        if not url:
            return url
        url = url.strip()
        if not url:
            return url
        try:
            parts = urlparse(url)
        except ValueError:
            return url
        if not parts.scheme or not parts.netloc:
            return url            # not absolute; leave it for the caller
        segments = [s for s in (parts.path or "").split("/") if s not in ("", ".")]
        resolved: list[str] = []
        for seg in segments:
            if seg == "..":
                if resolved:
                    resolved.pop()
                continue
            resolved.append(seg)
        trailing = (parts.path or "").endswith("/")
        path = "/" + "/".join(resolved)
        if trailing and resolved and not path.endswith("/"):
            path += "/"
        if not resolved:
            path = "/"
        netloc = parts.netloc
        if (parts.scheme == "http" and netloc.endswith(":80")) or (
                parts.scheme == "https" and netloc.endswith(":443")):
            netloc = netloc.rsplit(":", 1)[0]
        return urlunparse(
            (parts.scheme, netloc, path, parts.params, parts.query, "")
        )

    async def discover_urls(self, url: str) -> list[str]:
        """Discover URLs for a given domain."""
        parsed = urlparse(url)
        domain = f"{parsed.scheme}://{parsed.netloc}"

        sitemap_urls = await self.get_robots_urls(domain)
        all_urls = []
        for sitemap_url in sitemap_urls:
            urls = await self.parse_sitemap(sitemap_url)
            all_urls.extend(urls)

        # Deduplicate
        return list(dict.fromkeys(all_urls))

# =============================================================================
# 9. WEB DISCOVERY (feed the crawler from a live search query)
# =============================================================================

@dataclass
class SearchResult:
    """One ranked discovery hit with its source URL and snippet."""

    title: str
    url: str


class WebSearchProvider:
    """Discovers URLs from a live web query.

    Queries the DuckDuckGo HTML endpoint through the SAME resilient fetch
    chain as the crawler (aiohttp -> curl_cffi -> FlareSolverr), with bounded
    retry + exponential backoff on transient failures and challenge-page
    detection. Plugin providers (hoardcore.providers entry points) form the
    fallback tail, so alternative engines can be added without touching the
    core. Returns candidate SearchResults for the orchestrator to feed into
    _ingest_many.
    """

    def __init__(self, config: ConfigManager, fetcher: NetworkFetcher):
        self.config = config
        self.fetcher = fetcher
        self.max_retries = int(config.get('discovery.max_retries', 2))
        self.backoff_base = float(config.get('discovery.backoff_seconds', 1.5))
        self.plugin_providers: dict[str, Any] = {}

    @staticmethod
    def _clean_title(raw: str) -> str:
        return re.sub(r"<[^>]+>", "", raw).strip()

    @staticmethod
    def _looks_like_challenge(text: str) -> bool:
        """True when a search-page body is an anti-bot block, not results.

        Providers serve these with HTTP 200 (e.g. a captcha interstitial) or
        alongside odd statuses, so a body sniff is the only reliable signal.
        Detected pages are never parsed as results and never retried against
        the same provider — an IP block won't heal in 1.5s.
        """
        head = text[:4000].lower()
        if "<title>captcha" in head:
            return True
        # DuckDuckGo anomaly/challenge interstitials carry this canonical self-link.
        return 'rel="canonical" href="https://duckduckgo.com/"' in head

    async def _fetch_with_backoff(self, url: str, strategy: str) -> str | None:
        """Fetch a search page, retrying transient failures with backoff.

        A detected challenge page raises SEARCH_BLOCKED immediately: an IP
        block cannot heal within the backoff window, so the caller escalates
        (or falls through to the next provider) without retrying.
        """
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                data = await self.fetcher.fetch(url, strategy)
                text = data[0] if data else None
                if text:
                    if self._looks_like_challenge(text):
                        # Hard block: escalate immediately (never retry).
                        raise RuntimeError("SEARCH_BLOCKED")
                    return text
                raise RuntimeError("empty search response")
            except Exception as e:  # transient: rate-limit, 5xx, timeout
                if isinstance(e, RuntimeError) and str(e) == "SEARCH_BLOCKED":
                    raise
                last_exc = e
                if attempt < self.max_retries:
                    delay = self.backoff_base * (2 ** attempt)
                    logger.warning(
                        f"Discovery attempt {attempt + 1}/{self.max_retries + 1} "
                        f"failed ({e}); retrying in {delay:.1f}s"
                    )
                    await asyncio.sleep(delay)
        logger.error(f"Discovery search failed after retries: {last_exc}")
        return None

    @staticmethod
    def _parse_duckduckgo(text: str, max_results: int) -> list[SearchResult]:
        results: list[SearchResult] = []
        for m in re.finditer(
            r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            text, re.IGNORECASE | re.DOTALL
        ):
            href, title_raw = m.group(1), m.group(2)
            target = href
            if "uddg=" in href:
                target = unquote(href.split("uddg=", 1)[1].split("&", 1)[0])
            if not target.startswith("http"):
                continue
            if is_ad_tracking_url(target):
                continue  # ad-redirect/tracker URLs are not search content
            results.append(SearchResult(
                title=WebSearchProvider._clean_title(title_raw),
                url=target
            ))
            if len(results) >= max_results:
                break
        return results

    @staticmethod
    def _parse_bing(text: str, max_results: int) -> list[SearchResult]:
        """Parse Bing HTML results (fallback provider for DuckDuckGo blocks)."""
        results: list[SearchResult] = []
        for m in re.finditer(
            r'<li class="b_algo".*?<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            text, re.IGNORECASE | re.DOTALL,
        ):
            href = _html_unescape(m.group(1))
            if "bing.com/ck/a" in href:
                u = parse_qs(urlparse(href).query).get("u", [""])[0]
                if u.startswith("a1"):
                    raw = u[2:]
                    raw += "=" * ((4 - len(raw) % 4) % 4)
                    try:
                        href = base64.urlsafe_b64decode(raw).decode("utf-8", "replace")
                    except Exception:
                        href = ""
            if not href.startswith("http") or is_ad_tracking_url(href):
                continue
            results.append(SearchResult(
                title=WebSearchProvider._clean_title(m.group(2)), url=href))
            if len(results) >= max_results:
                break
        return results

    async def _try_provider(self, url: str, strategy: str, max_results: int,
                            parser) -> list[SearchResult]:
        try:
            text = await self._fetch_with_backoff(url, strategy)
        except RuntimeError as e:
            if str(e) == "SEARCH_BLOCKED":
                logger.warning(
                    f"Discovery provider BLOCKED us (challenge page at {url}); "
                    "not retrying — trying fallback."
                )
            return []
        if not text:
            return []
        return parser(text, max_results)

    async def search(self, query: str, max_results: int = 10,
                     strategy: str = "aggressive") -> list[SearchResult]:
        # urlencode({"q": ...}) already emits "q=..."; the old f-string added
        # a second "?q=" prefix, so DuckDuckGo was searching for a query
        # literally starting with "q=" — it happened to degrade gracefully,
        # but the provider URL must be `?<encoded>`.
        q = urlencode({"q": query.strip()})
        # (label, url, parser) ordered by preference; plugin providers form
        # the fallback tail (see below).
        providers = [
            ("duckduckgo", f"https://html.duckduckgo.com/html/?{q}",
             self._parse_duckduckgo),
            ("bing", f"https://www.bing.com/search?{q}&count=20",
             self._parse_bing),
        ]

        for label, url, parser in providers:
            results = await self._try_provider(url, strategy, max_results, parser)
            if results:
                logger.info(f"Discovery provider '{label}' returned {len(results)} results.")
                return results
            logger.warning(f"Discovery provider '{label}' returned nothing; trying fallback.")

        # Plugin-provided discovery backends form the tail of the fallback
        # chain (built-ins first). A plugin provider is a callable
        # `search(query, max_results) -> list[SearchResult]`, optionally async.
        # Plugin providers are third-party code: bound them by the fetch
        # timeout and cap what they hand back (count + field sizes), so a
        # hanging or flooding provider cannot stall/starve discovery.
        _ptimeout = getattr(self.fetcher, "_timeout", None) or 30

        def _materialize(_res) -> list[Any]:
            # Bounded materialization: islice stops after
            # max_results items, so a lazy/infinite iterable cannot hang
            # discovery past the timeout that wraps this call.
            return [
                SearchResult(title=str(r.title)[:8192],
                             url=str(r.url)[:8192])
                for r in islice(iter(_res or []), max_results)
            ]

        for label, backend in self.plugin_providers.items():
            try:
                _loop = asyncio.get_running_loop()
                if asyncio.iscoroutinefunction(backend):
                    res = await asyncio.wait_for(
                        backend(query, max_results), timeout=_ptimeout)
                else:
                    res = await asyncio.wait_for(
                        _loop.run_in_executor(
                            _PLUGIN_EXECUTOR, backend, query, max_results),
                        timeout=_ptimeout)
                    if inspect.isawaitable(res):
                        res = await asyncio.wait_for(res, timeout=_ptimeout)
                results = await asyncio.wait_for(
                    _loop.run_in_executor(_PLUGIN_EXECUTOR, _materialize, res),
                    timeout=_ptimeout)
                if results:
                    logger.info(
                        f"Discovery plugin provider '{label}' returned "
                        f"{len(results)} results."
                    )
                    return results
                logger.warning(
                    f"Discovery plugin provider '{label}' returned nothing; "
                    "trying fallback."
                )
            except Exception as e:
                logger.warning(
                    f"Discovery plugin provider '{label}' failed ({e}); "
                    "trying fallback."
                )

        return []


# =============================================================================
# 10. EVENT BUS & PLUGIN SYSTEM
# =============================================================================


class EventBus:
    """Tiny publish/subscribe bus for lifecycle hooks.

    Handlers are best-effort: an exception in one never propagates into the
    ingest/search path that triggered it. Emitted events today:
      'document.ingested'   (url, version, chunks[, parallel])
      'chunk.embedded'      (chunk_hash, vector_dim)
      'discovery.completed' (query, urls)
      'search.completed'    (query, n_results[, domain])
    """

    def __init__(self) -> None:
        self._handlers: dict[str, list[Any]] = {}

    def on(self, event: str, handler: Any | None = None) -> Any:
        """Register *handler* for *event*; also usable as a decorator:
        ``@bus.on('document.ingested')``."""
        if handler is None:
            def _decorate(fn: Any) -> Any:
                self._handlers.setdefault(event, []).append(fn)
                return fn
            return _decorate
        self._handlers.setdefault(event, []).append(handler)
        return handler

    def emit(self, event: str, **kwargs: Any) -> None:
        for fn in self._handlers.get(event, []):
            try:
                fn(**kwargs)
            except Exception as e:
                logger.warning(f"Event handler '{event}' raised: {e}")


class PluginManager:
    """Discovers third-party plugins via importlib.metadata entry points.

    One group per extension point, following packaging's "Creating and
    discovering plugins" model (the same architecture virtualenv uses):

      hoardcore.parsers    -> binary parsers, keyed by content type
      hoardcore.fetchers   -> extra fetch strategies appended to the chain
      hoardcore.providers  -> extra discovery backends (fallback chain)
      hoardcore.chunkers   -> custom chunkers, selected by chunking.strategy

    An installed distribution advertises, e.g.::

        [project.entry-points."hoardcore.parsers"]
        myparser = "mylib:parser_entry"

    A broken plugin can never kill startup: every load()/registration is
    wrapped and logged. Entry points only resolve for *installed*
    distributions, so built-ins remain the fallback for repo-source runs.
    """

    GROUPS = ("hoardcore.parsers", "hoardcore.fetchers",
              "hoardcore.providers", "hoardcore.chunkers")

    def __init__(self, config: ConfigManager):
        self.config = config
        self.enabled = bool(config.get('plugins.enabled', True))
        self.parsers: dict[str, Any] = {}
        self.fetchers: dict[str, Any] = {}
        self.providers: dict[str, Any] = {}
        self.chunkers: dict[str, Any] = {}
        self._discovered = False

    def discover(self) -> PluginManager:
        if self._discovered:
            return self
        self._discovered = True
        if not self.enabled:
            return self
        targets = {
            "hoardcore.parsers": self.parsers,
            "hoardcore.fetchers": self.fetchers,
            "hoardcore.providers": self.providers,
            "hoardcore.chunkers": self.chunkers,
        }
        try:
            eps = importlib.metadata.entry_points()
            for group in self.GROUPS:
                try:
                    selected = eps.select(group=group)
                except (AttributeError, TypeError):
                    # Python < 3.10 returned a dict; keep the project 3.10+.
                    selected = eps.get(group, [])  # pyright: ignore[reportAttributeAccessIssue]
                for ep in selected:
                    try:
                        targets[group][ep.name] = ep.load()
                    except Exception as e:
                        logger.warning(
                            f"Plugin {ep.name} ({group}) failed to load: {e}"
                        )
        except Exception as e:
            logger.warning(f"Plugin discovery failed: {e}")
        total = sum(len(t) for t in targets.values())
        if total:
            counts = {g.split('.')[-1]: len(t)
                      for g, t in targets.items() if t}
            logger.info(f"Loaded plugin(s): {counts}")
        return self


# =============================================================================
# 11. MAIN ORCHESTRATOR
# =============================================================================

# Local ingestion (--action local): the only file types read from
# storage.local_dir, and only from that directory (containment enforced).
_LOCAL_EXTENSIONS = frozenset({".pdf", ".docx", ".epub", ".html", ".htm",
                               ".txt", ".md"})

class HoardCore:
    """Main entry point for scraping, crawling, and searching."""

    def __init__(self, vault_name: str | list[str] | tuple[str, ...] | None = None,
                 backfill: bool = True,
                 config_path: str | None = None):
        # Only pass an explicit path through: ConfigManager() with no arg
        # is the singleton default path (and test doubles stub it zero-arg).
        self.config = (ConfigManager(config_path) if config_path is not None
                       else ConfigManager())
        self.last_ingest_report: dict[str, Any] | None = None
        # URLs that junk/failed during discovery this run: demoted out of
        # later hunts' pools instead of re-occupying top slots every pass.
        self._discovery_negative: set[str] = set()
        # When True, human progress/report chatter goes to stderr so a
        # --json stdout document stays the ONLY thing on stdout.
        self.progress_to_stderr = False
        self.bus = EventBus()
        self.plugins = PluginManager(self.config).discover()

        # Cross-vault read: `vault_name` may be a comma/space list
        # ("career,negros_ai_jobs"). The FIRST vault is the primary
        # (self.vault): the only one that receives new ingest/discover/
        # research-write traffic. The rest are read-only companions used by
        # search/verify/audit (recall reads across all of them). A single
        # name or None behaves exactly as before.
        if isinstance(vault_name, str):
            names = [n for n in re.split(r"[,\s]+", vault_name.strip()) if n]
        elif isinstance(vault_name, (list, tuple)):
            names = [str(n).strip() for n in vault_name if str(n).strip()]
        else:
            names = []
        self.vault = VaultManager(self.config, names[0] if names else None,
                                  event_bus=self.bus,
                                  embeddings=EmbeddingsEngine(self.config),
                                  backfill=backfill)
        shared_engine = self.vault.embeddings
        # Companions are PHYSICALLY read-only (SQLite mode=ro for existing
        # vaults; an empty in-memory shell for missing ones — opening a
        # companion creates no files and can receive no content writes).
        self.vaults = [self.vault] + [
            VaultManager(self.config, n, event_bus=self.bus,
                         embeddings=shared_engine, backfill=False,
                         read_only=True)
            for n in names[1:]
        ]
        self.vault_name = self.vault.vault_name
        self.fetcher = NetworkFetcher(self.config)
        self.parser = DocumentParser()
        # parsers.enable_pdf_ocr gates OCR of scanned PDF pages.
        DocumentParser.ocr_enabled = bool(
            self.config.get('parsers.enable_pdf_ocr', True))
        self.chunker = SemanticChunker(self.config)
        self.crawler = CrawlerPlanner(self.config)
        self.discovery = WebSearchProvider(self.config, self.fetcher)
        self._register_plugins()
        self.save_binary = self.config.get('storage.save_binary', True)
        self.save_raw_html = self.config.get('storage.save_raw_html', False)

    def _progress_print(self, msg: str, **_ignored: Any) -> None:
        """Emit human progress chatter (research/solve stages). Routed to
        stderr when the caller asked for machine-readable stdout (--json),
        so JSON consumers only ever see the JSON document on stdout."""
        print(msg, file=sys.stderr if self.progress_to_stderr else sys.stdout,
              flush=True)

    def _register_plugins(self) -> None:
        """Wire discovered entry-point plugins into the pipeline.

        - parsers   -> DocumentParser keyed by content type
        - chunkers  -> SemanticChunker, selectable via chunking.strategy
        - providers -> WebSearchProvider fallback chain
        - fetchers  -> NetworkFetcher fallback chain
        All religiously failure-tolerant: a bad plugin degrades nothing.
        """
        # Parsers: accept either dict {content_type: fn} or a callable with a
        # .content_type attribute.
        for name, obj in self.plugins.parsers.items():
            try:
                if isinstance(obj, dict):
                    for ct, fn in obj.items():
                        DocumentParser.register_parser(str(ct), fn)
                elif callable(obj):
                    ct = getattr(obj, "content_type", None)
                    if ct:
                        DocumentParser.register_parser(str(ct), obj)
                else:
                    logger.warning(
                        f"Parser plugin {name}: expected a dict or a callable "
                        "with .content_type"
                    )
            except Exception as e:
                logger.warning(f"Parser plugin {name} failed to register: {e}")

        for name, fn in self.plugins.chunkers.items():
            try:
                self.chunker.register_plugin(name, fn)
            except Exception as e:
                logger.warning(f"Chunker plugin {name} failed to register: {e}")

        self.discovery.plugin_providers.update(self.plugins.providers)
        self.fetcher.plugin_fetchers.update(self.plugins.fetchers)

    # --- Local directory ingestion (--action local) -------------------------
    # Reads ONLY from storage.local_dir (default local_inputs/); any path that
    # resolves outside that directory is refused (mirrors write_artifact's
    # traversal guard). No network, no SSRF, no HTTP cache-TTL: freshness is
    # content-based (a file whose extracted content is unchanged since the last
    # ingest is skipped unless --force).

    def _local_dir_root(self) -> str:
        """Absolute, symlink-resolved root of the local ingestion directory."""
        return os.path.realpath(str(self.config.get('storage.local_dir', 'local_inputs')))

    def _local_url(self, relpath: str) -> str:
        """Synthetic provenance URL for a local file. The host is fixed to
        `local` so `documents.domain` is always "local" and the chunk carries a
        recognizable, human-readable address (`local://local/papers/x.pdf`)."""
        return f"local://local/{relpath}"

    def _local_guard(self, relpath: str) -> str:
        """Resolve `relpath` inside storage.local_dir, refusing escapes.

        Uses realpath (not abspath) so a symlink inside local_dir pointing at
        a file outside it — e.g. an `.txt` linking to /etc/passwd — resolves
        to its target and is refused, instead of being read through the link."""
        root = self._local_dir_root()
        abs_path = os.path.realpath(os.path.join(root, relpath))
        if abs_path != root and os.path.commonpath([root, abs_path]) != root:
            raise RuntimeError(
                f"LOCAL_PATH_REFUSED: {relpath!r} escapes "
                f"{self.config.get('storage.local_dir', 'local_inputs')}"
            )
        return abs_path

    def _local_files(self, relpath: str = ".") -> list[str]:
        """Every supported file under `relpath` of local_dir (sorted, recursive).

        Symlinks resolving outside the sandbox are skipped (os.walk itself does
        not follow directory symlinks; file symlinks are filtered explicitly).
        """
        root = self._local_dir_root()
        base = self._local_guard(relpath)
        if os.path.isfile(base):
            return [os.path.relpath(base, root)]
        if not os.path.isdir(base):
            raise RuntimeError(f"LOCAL_PATH_NOT_FOUND: {relpath!r}")
        files: list[str] = []
        for dirpath, _dirnames, filenames in os.walk(base):
            for name in sorted(filenames):
                if os.path.splitext(name)[1].lower() not in _LOCAL_EXTENSIONS:
                    continue
                full = os.path.join(dirpath, name)
                if not os.path.realpath(full).startswith(root + os.sep):
                    logger.warning(
                        f"local: skipping {os.path.relpath(full, root)} "
                        "(symlink escapes storage.local_dir)."
                    )
                    continue
                files.append(os.path.relpath(full, root))
        return files

    async def _process_local(self, relpath: str, force_refresh: bool = False) -> tuple[list[Chunk], dict[str, Any]]:
        """Index one local file into the primary vault, bypassing the network
        pipeline entirely (no fetch chain / SSRF / HTTP cache). Freshness is
        content-based: a file whose extracted content is unchanged since the
        last ingest is skipped unless `force_refresh`. Returns (chunks, meta);
        meta may carry `cached`, `junk`, or `error`."""
        try:
            abs_path = self._local_guard(relpath)
        except RuntimeError as e:
            return [], {"error": str(e)}
        if not os.path.isfile(abs_path):
            return [], {"error": f"LOCAL_FILE_NOT_FOUND: {relpath!r}"}
        ext = os.path.splitext(abs_path)[1].lower()
        if ext not in _LOCAL_EXTENSIONS:
            return [], {"error": f"LOCAL_UNSUPPORTED_EXT: {relpath!r}"}
        # parsers.enable_pdf/docx/epub gates apply to local ingestion too.
        ext_kind = {'.pdf': 'pdf', '.docx': 'docx', '.epub': 'epub'}.get(ext)
        if ext_kind and not self._parser_enabled(ext_kind):
            return [], {"error": f"LOCAL_PARSER_DISABLED: {relpath!r} "
                                 f"(parsers.enable_{ext_kind}=false)"}

        url = self._local_url(relpath)
        max_local = int(self.config.get('network.max_body_bytes', 20000000))
        try:
            with open(abs_path, "rb") as fh:
                data = fh.read(max_local + 1)
        except OSError as e:
            return [], {"error": f"LOCAL_READ_FAILED: {relpath!r}: {e}"}
        if len(data) > max_local:
            return [], {"error": f"LOCAL_TOO_LARGE: {relpath!r} exceeds "
                                f"network.max_body_bytes ({max_local})"}

        text = data.decode("utf-8", errors="ignore")
        parser_meta: dict[str, Any] = {
            "source_type": "local", "local_path": abs_path, "url": url,
        }
        try:
            if ext in (".html", ".htm"):
                markdown, html_meta = await DocumentParser.clean_html(text, url)
                parser_meta.update(html_meta)
                parser_meta["content_type"] = "text/html"
            elif ext == ".pdf":
                markdown, pdf_meta = await DocumentParser.parse_pdf(data)
                parser_meta.update(pdf_meta)
                parser_meta["content_type"] = "application/pdf"
            elif ext == ".docx":
                markdown, doc_meta = await DocumentParser.parse_docx(data, max_local)
                parser_meta.update(doc_meta)
                parser_meta["content_type"] = (
                    "application/vnd.openxmlformats-officedocument."
                    "wordprocessingml.document"
                )
            elif ext == ".epub":
                markdown, epub_meta = await DocumentParser.parse_epub(data, max_local)
                parser_meta.update(epub_meta)
                parser_meta["content_type"] = "application/epub+zip"
            else:  # .txt / .md
                markdown, _t = await DocumentParser.parse_text(text, url)
                parser_meta["content_type"] = "text/plain"
        except Exception as e:
            return [], {"error": f"LOCAL_PARSE_FAILED: {relpath!r}: {e}"}

        if not (markdown or "").strip():
            markdown = "[No extractable content found]"

        # Boilerplate detection applies to real HTML; raw text/markdown is
        # ingested as-authored (a short note is still evidence).
        if ext in (".html", ".htm"):
            junk = self._detect_junk(markdown, 0.5)
            if junk:
                logger.info(f"local: skipping {relpath} (junk: {junk}).")
                return [], {"junk": True, "junk_reason": junk}

        chunks = await self.chunker.chunk(markdown, url, parser_meta)
        # Content-hash basis matches the rest of the pipeline: a blake2b over the
        # joined chunk texts. Identical extracted content -> identical hash ->
        # no new WORM version is written unless --force.
        content_hash = hashlib.blake2b(
            "\n".join(c.text for c in chunks).encode("utf-8"),
            digest_size=32,
        ).hexdigest()
        if not force_refresh and content_hash == self.vault.latest_content_hash(url):
            logger.info(f"local: {relpath} unchanged (content-hash); skipping.")
            return [], {"cached": True, "url": url, "content_hash": content_hash}
        self.vault.ingest_chunks_parallel(url, chunks, parser_meta)
        logger.info(f"local: indexed {relpath} ({len(chunks)} chunks, ext={ext}).")
        return chunks, {**parser_meta, "content_hash": content_hash}

    async def local_ingest(self, relpath: str = ".", force_refresh: bool = False) -> list[dict[str, Any]]:
        """Index every supported local file under `relpath` of local_dir."""
        try:
            files = self._local_files(relpath)
        except RuntimeError as e:
            return [{"text": str(e), "metadata": {"error": str(e)}}]
        results: list[dict[str, Any]] = []
        for rel in files:
            chunks, meta = await self._process_local(rel, force_refresh)
            if meta.get("cached") or meta.get("junk"):
                continue
            if meta.get("error"):
                results.append({"text": str(meta["error"]), "metadata": meta})
            else:
                results.extend(c.to_dict() for c in chunks)
        return results

    def scan_local(self, relpath: str = ".") -> list[dict[str, Any]]:
        """Read-only listing of supported files under `relpath` of local_dir."""
        root = self._local_dir_root()
        try:
            files = self._local_files(relpath)
        except RuntimeError as e:
            return [{"error": str(e)}]
        entries: list[dict[str, Any]] = []
        for rel in files:
            try:
                st = os.stat(os.path.join(root, rel))
            except OSError:
                continue
            entries.append({
                "path": rel,
                "bytes": st.st_size,
                "modified": st.st_mtime,
            })
        return entries

    def export_vault_jsonl(self, vault: VaultManager, out_fh: Any) -> int:
        """Stream every chunk of *vault* to *out_fh* as JSON lines.

        One JSON object per chunk: {"text", "metadata"} (metadata carries
        source_url, header_path, chunk_id and whatever the ingest stamped).
        Bounded-memory (fetchmany batches) and vault-portable: the output is
        diffable, backupable, and consumable by other tooling without SQLite.
        Returns the chunk count written."""
        count = 0
        with vault._db() as (_conn, cursor):
            cursor.execute(
                "SELECT rowid, url, header_path, text, metadata_json "
                "FROM chunks_fts ORDER BY rowid"
            )
            while True:
                rows = cursor.fetchmany(500)
                if not rows:
                    break
                for rid, url, header_path, text, meta_json in rows:
                    try:
                        meta: dict[str, Any] = json.loads(meta_json) if meta_json else {}
                    except (TypeError, ValueError):
                        meta = {}
                    meta.setdefault("source_url", url)
                    meta.setdefault("chunk_id", rid)
                    if header_path:
                        meta.setdefault("header_path", header_path)
                    out_fh.write(json.dumps(
                        {"text": text, "metadata": meta},
                        ensure_ascii=False,
                    ) + "\n")
                    count += 1
        return count

    @property
    def artifacts_dir(self) -> str:
        """Directory for finished research deliverables (reports, syntheses, audits)."""
        return self.vault.artifacts_dir

    def _artifact_day_subdir(self) -> str:
        """Day-scoped artifacts subdirectory, e.g. artifacts/2026-08-10/.

        Used when storage.artifacts_by_day is enabled so finished deliverables
        are grouped by the day they were written instead of piling up flat in
        the artifacts root.
        """
        day = time.strftime("%Y-%m-%d")
        path = os.path.join(self.artifacts_dir, day)
        os.makedirs(path, exist_ok=True)
        return path

    def resolve_artifact_out(self, out_path: str | None) -> str:
        """Map an artifact target to its on-disk path honoring artifacts_by_day.

        When storage.artifacts_by_day is true, any path that targets the
        artifacts directory is re-scoped into the current-day subfolder; paths
        elsewhere (e.g. /tmp/scratch.md) are left untouched so callers keep
        full control of out-of-vault writes.
        """
        if not self.config.get('storage.artifacts_by_day', True):
            if out_path is None:
                base = os.path.join(self.artifacts_dir, "grounding_context.md")
                if not os.path.exists(base):
                    return base
                i = 2
                while os.path.exists(os.path.join(self.artifacts_dir,
                                                  f"grounding_context_{i}.md")):
                    i += 1
                return os.path.join(self.artifacts_dir, f"grounding_context_{i}.md")
            return out_path
        if out_path is None:
            # Default deliverables share one name; if today's file already
            # exists, suffix it so a second research run never clobbers the
            # first session's grounding context. Grounding contexts are working
            # instruments (not finished deliverables), so they live in a
            # subfolder of the day directory and never pollute the day folder
            # of syntheses/audits.
            sub = self.config.get('storage.grounding_subdir', 'grounding')
            gdir = os.path.join(self._artifact_day_subdir(), sub)
            base = os.path.join(gdir, "grounding_context.md")
            if not os.path.exists(base):
                return base
            i = 2
            while os.path.exists(os.path.join(gdir, f"grounding_context_{i}.md")):
                i += 1
            return os.path.join(gdir, f"grounding_context_{i}.md")
        artifacts_root = os.path.abspath(self.artifacts_dir) + os.sep
        if os.path.abspath(out_path).startswith(artifacts_root):
            return os.path.join(self._artifact_day_subdir(), os.path.basename(out_path))
        return out_path

    def write_artifact(self, filename: str, content: str) -> str:
        """Write a research deliverable into the artifacts directory.

        Returns the absolute path written. Raises if the filename would escape
        the artifacts directory. Honors storage.artifacts_by_day: files land in
        an artifacts/YYYY-MM-DD/ subfolder.
        """
        if os.path.basename(filename) != filename:
            raise ValueError(f"artifact filename must be a bare name, got {filename!r}")
        target = self.resolve_artifact_out(os.path.join(self.artifacts_dir, filename))
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(content)
        logger.info(f"Artifact written -> {target}")
        return target

    def organize_artifacts_by_day(self) -> list[str]:
        """Move flat artifacts/ files into per-day subfolders by mtime.

        One-time housekeeping for the artifacts-by-day feature: any deliverable
        living directly in the artifacts root is re-homed to
        artifacts/YYYY-MM-DD/ based on its file mtime. Only files (not
        directories) at the artifacts root are touched, and any day-subfolder
        names already present are skipped. Returns the list of new paths.

        Run when storage.artifacts_by_day is true; no-op otherwise.
        """
        if not self.config.get('storage.artifacts_by_day', True):
            return []
        root = self.artifacts_dir
        migrated: list[str] = []
        for name in sorted(os.listdir(root)):
            src = os.path.join(root, name)
            if not os.path.isfile(src):
                continue
            day = time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(src)))
            dest_dir = os.path.join(root, day)
            dest = os.path.join(dest_dir, name)
            if os.path.abspath(dest) == os.path.abspath(src):
                continue
            os.makedirs(dest_dir, exist_ok=True)
            if os.path.exists(dest):
                logger.warning(f"Migration: {dest} exists; skipping {src}.")
                continue
            os.replace(src, dest)
            migrated.append(dest)
            logger.info(f"Artifact organized -> {dest}")
        return migrated

    @staticmethod
    def citation_list(sources: list[str] | dict[str, str]) -> str:
        """Render a **Source Links / Citations** block for an artifact.

        Accepts either a list of source URLs or a ``{label: url}`` mapping. The
        block closes every artifact whose provenance tags use the ``[V#N]``
        convention (each number N resolves to the Nth entry here), so
        ``[V#3]`` -> ``[#3] <label> — <url>``.

        Returns a ready-to-append markdown string (leading + trailing newline
        included). Labels default to the bare URL when only a list is given.
        """
        if isinstance(sources, dict):
            items: list[tuple[str, str]] = list(sources.items())
        else:
            items = [(u, u) for u in sources]
        lines = ["\n## Source Links / Citations", ""]
        for i, (label, url) in enumerate(items, 1):
            lines.append(f"[#{i}] {label} — {url}")
        lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _drop_low_confidence(chunks: list[Chunk]) -> list[Chunk]:
        """EMIT hygiene: drop confidence='low' hits unless they are all we have
        (a lone low hit is still better than nothing). Keeps at least one chunk
        per distinct source, so a low-banded but authoritative primary source
        never vanishes entirely from the deliverable (stress-test regression:
        the IEA primary source was filtered out while blogs survived)."""
        strong = [c for c in chunks
                  if c.metadata.get('confidence') != 'low']
        if not strong:
            return chunks
        kept_sources = {
            c.metadata.get('source_url') or c.metadata.get('source') or '?'
            for c in strong
        }
        result = list(strong)
        for c in chunks:
            if c.metadata.get('confidence') != 'low':
                continue
            src = c.metadata.get('source_url') or c.metadata.get('source') or '?'
            if src not in kept_sources:
                result.append(c)
                kept_sources.add(src)
        return result

    def _search_across_vaults(self, query: str, limit: int = 20,
                             domain: str | None = None,
                             hybrid: bool | None = None,
                             max_per_source: int = 0) -> list[Chunk]:
        """Cross-vault hybrid recall over every named vault.

        Each vault's own `search_vault` already returns an RRF-fused ranking;
        those rankings are fused again via Reciprocal Rank Fusion so every vault
        contributes `1 / (k + rank + 1)`. Exact-duplicate text appearing in more
        than one vault is deduped (first vault wins) while its scores accumulate,
        confidence bands are recomputed set-relative over the fused set, and
        `max_per_source` is enforced globally (the top-ranked hit is always
        admitted). Every chunk is stamped with the vault that sourced it so
        provenance can be traced per `[V#N]`. A single-vault run short-circuits
        to the original `search_vault` path unchanged."""
        if len(self.vaults) <= 1:
            return self.vault.search_vault(query, limit, domain=domain,
                                           hybrid=hybrid, max_per_source=max_per_source)
        pool = max(limit, int(self.config.get('indexer.search_limit', 20)))
        k = 60  # RRF constant (matches _search_hybrid)
        score: dict[str, float] = {}
        results: dict[str, Chunk] = {}
        for vault in self.vaults:
            per = vault.search_vault(query, limit=pool, domain=domain,
                                     hybrid=hybrid, max_per_source=0)
            for rank, c in enumerate(per):
                text_norm = normalize_claim(c.text)
                if not text_norm:
                    continue
                key = hashlib.blake2b(text_norm.encode("utf-8"),
                                      digest_size=16).hexdigest()
                score[key] = score.get(key, 0.0) + 1.0 / (k + rank + 1)
                if key not in results:
                    c.metadata.setdefault("vault", vault.vault_name or "(default)")
                    results[key] = c

        keys = sorted(score, key=lambda k: score[k], reverse=True)
        if max_per_source > 0:
            selected: list[str] = []
            per_src: dict[str, int] = {}
            for key in keys:
                if len(selected) >= limit:
                    break
                src = results[key].metadata.get('source_url') or '?'
                if per_src.get(src, 0) >= max_per_source:
                    continue
                per_src[src] = per_src.get(src, 0) + 1
                selected.append(key)
            keys = selected[:limit]
        else:
            keys = keys[:limit]

        chunks = []
        for key in keys:
            c = results[key]
            c.metadata['hybrid_score'] = score[key]
            c.metadata['retrieval'] = 'cross_vault'
            chunks.append(c)

        # Set-relative confidence bands over the fused set — mirroring the
        # single-vault relative mode INCLUDING its keyword-backing gate: only
        # a set whose top half contains a genuine FTS match may crown 'high'
        # (a pure-vector/off-topic fused set stays medium, never high).
        n = len(chunks)
        if n:
            top, tail = score[keys[0]], score[keys[-1]]
            spread = max(top - tail, 1e-9)
            n_high = max(1, (n * 2) // 10 + (1 if n % 10 >= 5 else 0))
            n_low = max(1, n // 2)
            keyword_backed = any(
                results[key].metadata.get('keyword_hit') for key in keys[:max(1, (n + 1) // 2)]
            )
            for idx, key in enumerate(keys):
                rel = (score[key] - tail) / spread
                conf = "medium"
                if keyword_backed and rel >= 0.66 and idx < n_high:
                    conf = "high"
                elif rel <= 0.10 and idx >= n_low:
                    conf = "low"
                results[key].metadata['confidence'] = conf

        # Site-chrome demotion, resolved per source vault: a replicated nav block
        # must not outrank content just because the same template is present in
        # two of the pooled vaults. The ledger lives in each vault, so the counts
        # are fetched in ONE batched query per vault (not one query per chunk)
        # and the two groups are re-merged by the score they already carry.
        min_urls = int(self.config.get('retrieval.chrome_min_urls', 3) or 0)
        if min_urls > 0 and chunks:
            by_vault: dict[str, list[Chunk]] = {}
            for c in chunks:
                by_vault.setdefault(
                    c.metadata.get('vault') or '(default)', []).append(c)
            content: list[Chunk] = []
            chrome: list[Chunk] = []
            for vname, group in by_vault.items():
                target = next(
                    (v for v in self.vaults
                     if (v.vault_name or '(default)') == vname), None)
                counts: dict[str, int] = {}
                if target is not None:
                    try:
                        with target._db() as (_c, cur):
                            counts = target._chrome_hashes(
                                cur, [c.text for c in group])
                    except Exception as e:  # never fail recall over a hint
                        logger.debug(f"cross-vault chrome check skipped: {e}")
                        counts = {}
                for c in group:
                    h = hashlib.blake2b(c.text.encode("utf-8"),
                                        digest_size=32).hexdigest()
                    if counts.get(h, 1) >= min_urls:
                        c.metadata['chrome'] = True
                        chrome.append(c)
                    else:
                        content.append(c)
            if content:
                chunks = content + chrome
        return chunks

    async def research(self, question: str, out_path: str | None = None,
                       discover: int = 5, recall: int = 6,
                       strategy: str | None = None,
                       answer_first: bool | None = None,
                       keep_low: bool = False) -> str | None:
        """Agentic research workflow: DISCOVER -> INGEST -> RECALL -> EMIT.

        Live web-searches the question (via the configured discovery provider),
        ingests the top-ranked sources into the vault, hybrid-retrieves the best
        chunks, and writes a grounding-context file. Returns the path written,
        or None if nothing was retrieved.

        strategy: "fast", "balanced", or "aggressive"; defaults to
            network.default_strategy from config. Controls the fetch chain used
            for both discovery and ingestion (e.g. "aggressive" enables the
            FlareSolverr path for anti-bot-protected sources).

        answer_first: when True (config research.answer_first, default), the
            existing vault is queried BEFORE any discovery; if a high-confidence
            memory hit answers the question, live discovery is skipped entirely
            (Adaptive-RAG-style routing — most recurring questions need no new
            retrieval). Pass False to always run live discovery.
        """
        if strategy is None:
            strategy = str(self.config.get("network.default_strategy", "aggressive"))

        if answer_first is None:
            answer_first = bool(self.config.get('research.answer_first', True))

        # [0/ANSWER-FIRST] memory check before touching the web.
        # max_per_source keeps recall source-diverse (DeepResearch wants breadth,
        # not one rich page crowding out the rest); 0 disables it.
        max_per_source = int(self.config.get('research.max_per_source', 2) or 0)
        # research.filter_low gates low-confidence hits at EMIT: when false,
        # low-confidence hits are retained exactly as --keep-low does.
        apply_filter_low = bool(self.config.get('research.filter_low', True))
        raw_memory: list[Chunk] = self._search_across_vaults(
            question, limit=recall, domain=None, hybrid=True,
            max_per_source=max_per_source)
        memory_chunks = (raw_memory if (keep_low or not apply_filter_low)
                         else self._drop_low_confidence(raw_memory))
        # Absolute-signal gate: set-relative 'high' alone does not prove the
        # vault answers the question (the top hit of any keyword-backed set
        # is crowned 'high' by construction). Require an all-term AND hit
        # (and_hit) alongside it, so a coincidental OR/token overlap can no
        # longer silently skip live DISCOVER.
        answered = (answer_first and memory_chunks and any(
            c.metadata.get('confidence') == 'high' and c.metadata.get('and_hit')
            for c in memory_chunks))

        if answered:
            self._progress_print("\n[0/ANSWER-FIRST] memory answers the question; skipping DISCOVER")
            chunks: list[Chunk] = memory_chunks
            dropped_low: list[str] = ([] if keep_low else [
                c.metadata.get('source_url', '?')
                for c in raw_memory
                if c.metadata.get('confidence') == 'low' and c not in memory_chunks
            ])
        else:
            # --discover N controls the hunt breadth; --discover 0 is an
            # explicit "recall-only" run (never touch the web). Omitted
            # (None) falls back to the config default live discovery.
            if discover is not None and discover <= 0:
                logger.info("Skipping DISCOVER (--discover 0 = recall-only).")
            else:
                self._progress_print(f"\n[1/DISCOVER] searching web for: {question!r} (top {discover})")
                await self._discover_and_ingest(question, discover, strategy, force_refresh=False)

            self._progress_print(f"\n[2/RECALL] hybrid-retrieving top {recall} chunks")
            raw_chunks = self._search_across_vaults(
                question, limit=recall, domain=None, hybrid=True,
                max_per_source=max_per_source)
            chunks = raw_chunks if (keep_low or not apply_filter_low) \
                else self._drop_low_confidence(raw_chunks)
            # Track how many low-confidence hits filter_low actually removed, so
            # the grounding file explains the count honestly (chunks retained
            # for source preservation are NOT counted as dropped). No-op when
            # keep_low is set.
            dropped_low = ([] if keep_low else [
                c.metadata.get('source_url', '?')
                for c in raw_chunks
                if c.metadata.get('confidence') == 'low' and c not in chunks
            ])
            if not chunks:
                self._progress_print("  -> no chunks retrieved")
                return None

        out_path = self.resolve_artifact_out(out_path)
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

        self._progress_print("\n[3/EMIT] writing grounding context")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(f"# Grounding Context\n## Question\n{question}\n\n")
            if answered:
                f.write("> Answer-first recall: live DISCOVER was skipped "
                        "(existing high-confidence memory hit).\n\n")
            f.write(f"## Retrieved sources ({len(chunks)})\n\n")
            if dropped_low:
                f.write(f"> Note: `filter_low` (research.filter_low) dropped "
                        f"{len(dropped_low)} low-confidence hit(s) from the raw "
                        f"recall before EMIT; they are excluded below.\n\n")
            seen: set = set()
            for i, c in enumerate(chunks, 1):
                src = c.metadata.get("source_url", "?")
                seen.add(src)
                score = c.metadata.get("hybrid_score")
                score_s = f"{score:.4f}" if score is not None else "n/a"
                cid = c.metadata.get("chunk_id")
                cid_s = f" | chunk {cid}" if cid is not None else ""
                vault = c.metadata.get("vault", "")
                vault_s = f" | vault {vault}" if vault else ""
                f.write(f"### [{i}] {src}  (score {score_s} | {c.metadata.get('confidence', 'n/a')}{cid_s}{vault_s})\n")
                f.write(f"{c.text}\n\n")
            f.write(f"## Run budget\n- `--discover` {discover if discover is not None else '(config)'} | `--recall` {recall}\n\n")
            f.write(f"## Distinct sources in recall: {len(seen)}\n")
            for s in sorted(seen):
                f.write(f" - {s}\n")
            if dropped_low:
                f.write("## Low-confidence hits filtered at EMIT\n")
                for s in sorted(set(dropped_low)):
                    f.write(f" - {s}\n")
            f.write(self.citation_list(sorted(seen)))

        abs_path = os.path.abspath(out_path)
        self._progress_print(f"\n=== DONE. {len(chunks)} chunks, {len(seen)} sources -> {abs_path}")
        return abs_path

    # ------------------------------------------------------------------
    # The SIEGE Protocol (--action solve): open-ended / grand-challenge
    # tasks. The task is decomposed into independent attack fronts, every
    # front is hunted across siege passes, and the engine surfaces the three
    # things a solver actually needs: cross-front TENSIONS (sources that
    # disagree), CLAIMED BARRIERS (impossibility statements in the
    # literature), and BRIDGE EVIDENCE (chunks whose embedding sits near two
    # fronts at once — where cross-domain synthesis lives). Everything is
    # emitted into an audit-clean Attack Dossier; the reasoning itself stays
    # the calling agent's job (HoardCore is not an LLM host).
    # ------------------------------------------------------------------

    _TENSION_NUM_RE = re.compile(
        r"(\d[\d.,]*)\s*(%|wh/kg|wh|kwh|mw|gw|tw|nm|mm|cm|km|kg|mg|ms|minutes|hours|days|years|"
        r"usd|dollars|billion|million|trillion|°c|°f|k\b)",
        re.IGNORECASE,
    )
    _TENSION_STOP = frozenset(
        [
            "the",
            "and",
            "for",
            "that",
            "with",
            "this",
            "from",
            "are",
            "was",
            "were",
            "have",
            "has",
            "had",
            "not",
            "but",
            "all",
            "between",
            "across",
            "about",
            "into",
            "over",
            "under",
            "their",
            "there",
            "these",
            "those",
            "been",
            "being",
            "which",
            "where",
            "while",
            "than",
            "then",
            "when",
            "more",
            "most",
            "less",
            "least",
            "only",
            "same",
            "other",
            "such",
            "also",
            "very",
            "much",
            "many",
            "some",
            "each",
            "every",
            "both",
            "several",
            "using",
            "used",
            "uses",
            "based",
            "given",
            "shows",
            "show",
            "shown",
            "reported",
            "report",
            "according",
            "results",
            "result",
            "study",
            "studies",
            "paper",
            "papers",
            "source",
            "sources",
            "data",
            "value",
            "values",
            "level",
            "levels",
            "rate",
            "rates",
            "cost",
            "costs",
            "year",
            "years",
            "time",
            "times",
            "high",
            "low",
            "new",
            "old",
            "first",
            "second",
            "third",
            "however",
            "therefore",
            "thus",
            "hence",
            "since",
            "despite",
            "although",
            "though",
            "because",
            "within",
            "without",
            "during",
            "after",
            "before",
            "against",
            "among",
            "across"
        ]
    )

    @staticmethod
    def _distinctive_tokens(text: str, limit: int = 40) -> frozenset[str]:
        """Content tokens (len>3, minus stopwords) for tension comparison."""
        toks = [t for t in re.findall(r"[a-z][a-z0-9-]{3,}", text.lower())
                if t not in HoardCore._TENSION_STOP]
        return frozenset(list(dict.fromkeys(toks))[:limit])

    _TOPIC_STOP = frozenset(
        ["the", "and", "for", "that", "with", "this", "from", "are", "was",
         "were", "have", "has", "had", "not", "but", "all", "any", "can",
         "could", "how", "what", "why", "would", "should", "will", "into",
         "about", "over", "under", "their", "there", "these", "those", "been",
         "being", "which", "where", "while", "than", "then", "when", "more",
         "most", "less", "least", "only", "same", "other", "such", "also",
         "very", "much", "many", "some", "each", "every", "both", "several",
         "using", "used", "uses", "based", "given", "shows", "show", "shown",
         "city", "first", "make", "most", "way", "ways", "possible", "real",
         "become", "free", "across", "toward", "within", "without", "every"]
    )

    def _topic_anchors(self, question: str) -> set[str]:
        """Topic words that every recalled chunk must touch.

        Explicit --fronts can be generic ("vaccines, trials"), so the main
        question is the only reliable topic contract. `solve.topic_anchors`
        overrides extraction when the agent knows synonyms the text lacks.
        """
        configured = str(self.config.get('solve.topic_anchors', '') or '').strip()
        if configured:
            toks = re.findall(r"[a-z][a-z0-9]{2,}", configured.lower())
            return {t for t in toks if t not in self._TOPIC_STOP}
        toks = re.findall(r"[a-z][a-z0-9]{3,}", question.lower().replace("-", " "))
        return {t for t in toks if t not in self._TOPIC_STOP}

    _ENTITY_STOP = frozenset(
        ["how", "what", "why", "when", "where", "who", "which", "can",
         "could", "would", "should", "will", "the", "city", "grade", "school",
         "public", "elementary", "first", "best", "most", "new", "every",
         "there", "this", "that", "into", "from", "with", "about"]
    )

    def _entity_anchors(self, question: str) -> set[str]:
        """Place/entity words that must be present, not just topic words.

        A generic literacy paper can match `reading`, `school` and `grade`
        while having nothing to do with Bacolod. Capitalized words in the
        question are the cheapest reliable entity signal; `solve.required_anchors`
        overrides it when the agent knows additional local terms (e.g. DepEd).
        """
        configured = str(self.config.get('solve.required_anchors', '') or '').strip()
        if configured:
            toks = re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", configured)
            return {t.lower() for t in toks if t.lower() not in self._ENTITY_STOP}
        found = re.findall(r"\b([A-Z][a-z][A-Za-z'-]{1,})\b", question)
        return {t.lower() for t in found if t.lower() not in self._ENTITY_STOP}

    @staticmethod
    def _has_anchor(text: str, anchors: set[str]) -> bool:
        low = " ".join(text.lower().split())
        return any(re.search(r"\b" + re.escape(a) + r"\b", low) for a in anchors)

    def _relevance_score(self, chunk: Chunk, anchors: set[str],
                         front_tokens: frozenset[str]) -> int:
        text = " ".join(chunk.text.lower().split())
        anchor_hits = sum(1 for a in anchors
                          if re.search(r"\b" + re.escape(a) + r"\b", text))
        overlap = len(front_tokens & self._distinctive_tokens(chunk.text))
        return anchor_hits * 3 + overlap

    def _filter_front_relevant(self, chunks: list[Chunk], front_query: str,
                               anchors: set[str],
                               entity_anchors: set[str] | None = None
                               ) -> tuple[list[Chunk], dict[str, Any]]:
        """Drop recalled chunks that match front vocabulary but not the topic.

        Returns (kept, stats). Chunks stay in the vault; only the dossier is
        filtered. If a front would go empty, the single best-scoring chunk is
        kept with `fallback=True` so the front stays honestly OPEN rather than
        silently disappearing.
        """
        stats: dict[str, Any] = {
            "raw": len(chunks), "kept": 0, "dropped": 0, "fallback": False,
            "open": False, "entities_required": bool(entity_anchors),
            "drop_reasons": {}, "dropped_chunks": [],
            "fallback_candidates": 0, "fallback_best_score": None,
        }
        if not anchors or not chunks:
            stats["kept"] = len(chunks)
            return list(chunks), stats
        def _min_count(key: str, default: int) -> int:
            value = self.config.get(key, default)
            return default if value is None else int(value)

        min_anchors = max(1, _min_count('solve.topic_anchor_min', 1))
        min_entities = max(0, _min_count('solve.entity_anchor_min', 1))
        min_overlap = max(0, _min_count('solve.front_overlap_min', 1))
        entities = entity_anchors or set()
        front_tokens = (self._distinctive_tokens(front_query)
                        | frozenset(anchors) | frozenset(entities))
        kept: list[Chunk] = []
        for c in chunks:
            text = " ".join(c.text.lower().split())
            anchor_hits = sum(1 for a in anchors
                              if re.search(r"\b" + re.escape(a) + r"\b", text))
            entity_hits = sum(1 for e in entities
                              if re.search(r"\b" + re.escape(e) + r"\b", text))
            overlap = len(front_tokens & self._distinctive_tokens(c.text))
            reasons: list[str] = []
            if entities and entity_hits < min_entities:
                reasons.append("no_entity_anchor")
            if anchor_hits < min_anchors:
                reasons.append("no_topic_anchor")
            if overlap < min_overlap:
                reasons.append("low_front_overlap")
            if reasons:
                # Primary reason = first failing conjunct (entity →
                # anchor → overlap); full list kept per chunk.
                stats["drop_reasons"][reasons[0]] = (
                    stats["drop_reasons"].get(reasons[0], 0) + 1)
                stats["dropped_chunks"].append({
                    "source_url": c.metadata.get("source_url") or "?",
                    "reasons": reasons, "anchor_hits": anchor_hits,
                    "entity_hits": entity_hits, "overlap": overlap})
            else:
                kept.append(c)
        if not kept and bool(self.config.get('solve.relevance_fallback', True)):
            # A weak match must still touch the topic. Never resurrect a
            # high-overlap chunk from another disease just because it shares
            # generic words like "vaccine" or "clinical trial".
            anchored = [c for c in chunks if self._has_anchor(c.text, anchors)]
            if entities:
                anchored = [c for c in anchored if self._has_anchor(c.text, entities)]
            stats["fallback_candidates"] = len(anchored)
            if anchored:
                best = max(anchored, key=lambda c: self._relevance_score(
                    c, anchors | entities, front_tokens))
                kept = [best]
                stats["fallback"] = True
                stats["fallback_best_score"] = float(self._relevance_score(
                    best, anchors | entities, front_tokens))
        if not kept:
            stats["open"] = True
        stats["kept"] = len(kept)
        stats["dropped"] = len(chunks) - len(kept)
        return kept, stats

    @staticmethod
    def _sentence_spans(collapsed: str) -> list[tuple[int, str]]:
        """Sentence spans of collapsed text: (offset, sentence) split on
        [.!?] followed by whitespace/end — decimal-bearing sentences
        ('rose by 3.5 tonnes') stay whole because their period is not
        followed by whitespace."""
        spans: list[tuple[int, str]] = []
        start = 0
        for m in re.finditer(r"[.!?](?=\s|$)", collapsed):
            raw = collapsed[start:m.end()]
            sent = raw.strip()
            if sent:
                spans.append((start + (len(raw) - len(raw.lstrip())), sent))
            start = m.end()
        return spans

    @staticmethod
    def _dossier_fragment(text: str, start: int = 0, width: int = 240,
                          anchors: set[str] | None = None) -> str | None:
        """Labelled fallback fragment when no complete sentence exists:
        a contiguous word-boundary-trimmed window (still a verbatim
        substring of the collapsed chunk), never stitched or re-cased."""
        collapsed = " ".join(text.split())
        if start > 0:
            nxt = collapsed.find(" ", start)
            if nxt < 0:
                return None
            start = nxt + 1
        window = collapsed[start:start + width]
        cut = window.rfind(" ")
        if cut > 60:
            window = window[:cut]
        window = window.strip()
        # Advance to the first word starting with an allowed character.
        for i, ch in enumerate(window):
            if (ch.isupper() or ch.isdigit() or ch in "$₱") and (
                    i == 0 or window[i - 1] == " "):
                window = window[i:]
                break
        else:
            return None
        if len(window) < 40 or "#" in window or '"' in window \
                or "“" in window or "”" in window:
            return None
        if anchors and not any(
                re.search(r"\b" + re.escape(a) + r"\b", window.lower())
                for a in anchors):
            return None
        return window

    @staticmethod
    def _dossier_snippet(text: str, start: int = 0, width: int = 240) -> str:
        """A verbatim, quote-safe excerpt of stored text for the dossier.

        Must remain a substring of the stored chunk (verify/audit check it
        verbatim), so only trailing-whitespace trimming and nested-quote
        replacement are applied — an inner double quote would break the
        audit's quote attribution."""
        snippet = " ".join(text[start:start + width].split())
        cut = snippet.rfind(". ")
        if cut > 60:
            snippet = snippet[:cut + 1]
        return snippet.replace('"', "'").replace("\u201c", "'").replace("\u201d", "'").strip()

    @staticmethod
    def _dossier_quote(text: str, start: int = 0, width: int = 240) -> str | None:
        """Return one *complete sentence* safe to quote in a dossier.

        The old emitter sliced raw chunk windows, so dossiers were full of
        headings, mid-sentence fragments and figure captions: syntactically
        auditable, semantically useless. This insists on a sentence boundary,
        rejects layout markers and lowercase-only starts (a chunk that begins
        mid-word), and keeps the result a verbatim substring of the chunk.
        Returns None when the window has no usable sentence.
        """
        collapsed = " ".join(text.split())
        seg = collapsed[start:start + width]
        if not seg or "#" in seg[:16] or seg.lstrip().startswith(("?", "...", "- ")):
            return None
        for _off, sent in HoardCore._sentence_spans(seg):
            if len(sent) < 40:
                continue
            if "#" in sent or not sent[0].isupper():
                continue
            # A nested double-quoted phrase cannot be replaced without
            # breaking the verbatim chain (normalize folds curly vs straight
            # quotes but never single to double). Skip such sentences; there
            # is almost always another usable one in the same chunk.
            if '"' in sent or "\u201c" in sent or "\u201d" in sent:
                continue
            pos = seg.find(sent)
            before = seg[:pos].rstrip()
            if before and before[-1] not in ".!?":
                continue  # starts mid-sentence in this window
            return sent
        return None

    @staticmethod
    def _dossier_quotes(text: str, limit: int = 3,
                        window: int = 1200) -> list[str]:
        """Up to `limit` distinct, complete, audit-safe sentences from a chunk.

        The single-quote helper kept dossiers sound but starved them: 400+
        chunks often produced only four quote lines. This scans the whole
        chunk, scores sentences for informational content, drops reference
        stubs and markup, and returns the best few in original order. Every
        returned sentence remains a verbatim substring of the stored text.
        """
        collapsed = " ".join(text.split())
        seg = collapsed[:window]
        candidates: list[tuple[int, int, str]] = []
        for _off, sent in HoardCore._sentence_spans(seg):
            if len(sent) < 40:
                continue
            if "#" in sent or not sent[0].isupper():
                continue
            if '"' in sent or "\u201c" in sent or "\u201d" in sent:
                continue
            pos = seg.find(sent)
            before = seg[:pos].rstrip()
            if before and before[-1] not in ".!?":
                continue
            low = sent.lower()
            if any(marker in low for marker in ("<sup>", "http", "doi", "et al", "fig.", "table ")):
                continue
            tokens = re.findall(r"[a-z][a-z0-9-]{3,}", low)
            score = len(set(tokens))
            if 80 <= len(sent) <= 240:
                score += 2
            if re.search(r"\b(19|20)\d\d\b", sent):
                score -= 3  # citation stubs and dated reference titles
            candidates.append((pos, score, sent))
        candidates.sort(key=lambda item: (-item[1], item[0]))
        best = sorted(candidates[:limit], key=lambda item: item[0])
        return [s for _pos, _score, s in best]

    def _expand_fronts(self, question: str, fronts_arg: str | None) -> list[str]:
        """Explicit `--fronts "a; b; c"` queries, or the configured facets
        applied to the task ("<task> — <facet>") when the agent leaves the
        decomposition to the engine."""
        if fronts_arg:
            fronts = [f.strip() for f in fronts_arg.split(";") if f.strip()]
            if fronts:
                return fronts
        facets = [f.strip() for f in str(
            self.config.get('solve.facets', '')
            or DEFAULT_SOLVE_FACETS).split(',') if f.strip()]
        return [f"{question} — {facet}" for facet in facets] or [question]

    def _front_source_count(self, label: str) -> int:
        """Distinct sources already front-stamped `label` in the primary
        vault (the siege stock that survives across runs)."""
        urls: set[str] = set()
        with self.vault._db() as (_conn, cursor):
            rows = cursor.execute(
                "SELECT DISTINCT url, metadata_json FROM documents").fetchall()
        for url, mj in rows:
            try:
                meta = json.loads(mj) if mj else {}
            except (TypeError, ValueError):
                continue
            if meta.get("front") == label:
                urls.add(url)
        return len(urls)

    def _front_satisfied(self, front_query: str) -> bool:
        """True when recall already returns a usable hit for this front
        (SIEGE answer-first: a stocked front is not re-hunted)."""
        hits = self._search_across_vaults(front_query, limit=3, hybrid=True)
        # Absolute-signal rule at the SOLVE threshold: an all-term AND hit
        # at medium-or-better, not merely a set-relative band. Research is
        # stricter (high + and_hit) because it skips the whole hunt on one
        # hit; solve additionally requires >= saturation front-stamped
        # sources in the caller (solve_task), so a medium AND hit from the
        # fts_fast path is usable evidence here.
        return any(c.metadata.get('and_hit')
                   and c.metadata.get('confidence') in ('high', 'medium')
                   for c in hits)

    def _recall_front(self, fq: str, recall_n: int, max_per_source: int,
                      apply_filter_low: bool, keep_low: bool,
                      anchors: set[str],
                      entities: set[str]) -> tuple[list[Chunk], dict[str, Any]]:
        """The ONE recall path for a front (probe and final recall alike):
        hybrid search → filter_low → relevance gate → quotability count.

        Saturation must mean evidence, not just stored sources: stats gain
        `quotable_chunks`/`quotable_sources` (kept chunks yielding at least
        one complete dossier sentence) so answer-first, the pass loop, and
        the exit code all key on usable evidence."""
        raw = self._search_across_vaults(fq, limit=recall_n, hybrid=True,
                                         max_per_source=max_per_source)
        raw = (raw if (keep_low or not apply_filter_low)
               else self._drop_low_confidence(raw))
        kept, stats = self._filter_front_relevant(raw, fq, anchors, entities)
        quotable = [c for c in kept
                    if self._dossier_quotes(c.text)
                    or self._dossier_fragment(c.text, anchors=anchors or None)]
        stats["quotable_chunks"] = len(quotable)
        stats["quotable_sources"] = len(
            {c.metadata.get("source_url") or "?" for c in quotable})
        return kept, stats

    def _detect_barriers(self, chunks: list[Chunk],
                         limit: int = 10) -> list[dict[str, Any]]:
        """Recalled chunks containing a *claimed* barrier phrase, with the
        surrounding context. Claims, not verdicts — the dossier quotes them
        verbatim so the solver can weigh the authority behind each."""
        pats = [p.strip().lower() for p in str(
            self.config.get('solve.barrier_patterns', '')
            or DEFAULT_SOLVE_BARRIERS).split(',') if p.strip()]
        classes_on = bool(self.config.get('solve.barrier_classes', True))
        out: list[dict[str, Any]] = []
        for c in chunks:
            collapsed = " ".join(c.text.split())
            low = collapsed.lower()
            matched = False
            for p in pats:
                idx = low.find(p)
                if idx < 0:
                    continue
                out.append({
                    "pattern": p,
                    "snippet": self._dossier_snippet(
                        collapsed, max(0, idx - 60), 220),
                    "chunk": c,
                })
                matched = True
                break
            if not matched and classes_on:
                for cls_name, rx in _BARRIER_CLASSES:
                    m = rx.search(collapsed)
                    if not m:
                        continue
                    out.append({
                        "pattern": f"[{cls_name}] {m.group(0)}",
                        "class": cls_name,
                        "snippet": self._dossier_snippet(
                            collapsed, max(0, m.start() - 60), 220),
                        "chunk": c,
                    })
                    break
            if len(out) >= limit:
                break
        return out

    def _detect_tensions(self, by_front: dict[str, list[Chunk]],
                         limit: int = 12) -> list[dict[str, Any]]:
        """Cross-front numeric tensions: chunks from different fronts that
        share enough distinctive vocabulary AND disagree on a same-unit
        measurement. A deterministic heuristic — the dossier labels every
        tension 'verify before asserting', because shared tokens are not
        proof the two numbers describe the same quantity."""
        entries = [(f, c) for f, cs in by_front.items() for c in cs]
        # A 3-token overlap was mostly shared boilerplate ("billion", "years",
        # "growth") and produced confident-looking false positives. Five
        # distinct content tokens is a much better signal that two chunks are
        # actually discussing the same quantity.
        min_shared = max(3, int(self.config.get('solve.tension_min_shared', 5) or 5))
        out: list[dict[str, Any]] = []
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                (fa, ca), (fb, cb) = entries[i], entries[j]
                if fa == fb:
                    continue
                shared = (self._distinctive_tokens(ca.text)
                          & self._distinctive_tokens(cb.text))
                if len(shared) < min_shared:
                    continue
                def _vals(txt: str) -> dict[str, set[str]]:
                    d: dict[str, set[str]] = {}
                    for m in self._TENSION_NUM_RE.finditer(txt):
                        d.setdefault(m.group(2).lower(), set()).add(m.group(1))
                    return d

                va, vb = _vals(ca.text), _vals(cb.text)
                conflicts = [(u, x, y)
                             for u in sorted(set(va) & set(vb))
                             for x in sorted(va[u]) for y in sorted(vb[u])
                             if x != y]
                if not conflicts:
                    continue
                out.append({"fronts": (fa, fb),
                            "shared": sorted(shared)[:5],
                            "conflicts": conflicts[:3],
                            "chunk_a": ca, "chunk_b": cb})
                if len(out) >= limit:
                    return out
        return out

    def _detect_intra_tensions(self, by_front: dict[str, list[Chunk]],
                               limit: int = 12) -> list[dict[str, Any]]:
        """Same-source numeric tensions the cross-front detector cannot
        see: a target vs projection inside ONE chunk (or across chunks of
        ONE source), labelled as such — never presented as two sources
        disagreeing. A modal verb (target/project/remain below/goal) on
        at least one side is the false-positive guard against regional
        value lists and ranges."""
        modal = re.compile(
            r"\b(target|achiev\w*|project\w*|forecast\w*|remain below|goal)\b",
            re.I)
        min_shared = max(3, int(self.config.get('solve.tension_min_shared', 5) or 5))

        def _mentions(chunk: Chunk) -> list[tuple[str, str, str]]:
            collapsed = " ".join(chunk.text.split())
            out_m: list[tuple[str, str, str]] = []
            for _off, sent in self._sentence_spans(collapsed):
                for m in self._TENSION_NUM_RE.finditer(sent):
                    out_m.append((m.group(2).lower(), m.group(1), sent))
            return out_m

        out: list[dict[str, Any]] = []
        # Within-chunk: differing same-unit values with modal language.
        for label, chunks in by_front.items():
            for c in chunks:
                by_unit: dict[str, list[tuple[str, str]]] = {}
                for unit, val, sent in _mentions(c):
                    by_unit.setdefault(unit, []).append((val, sent))
                done = False
                for unit, items in by_unit.items():
                    if done:
                        break
                    if len({v for v, _s in items}) < 2:
                        continue
                    ordered = sorted(items)
                    for i in range(len(ordered)):
                        if done:
                            break
                        for j in range(i + 1, len(ordered)):
                            va_, sa = ordered[i]
                            vb_, sb = ordered[j]
                            if va_ == vb_:
                                continue
                            if not (modal.search(sa) or modal.search(sb)):
                                continue
                            shared = (self._distinctive_tokens(sa)
                                      & self._distinctive_tokens(sb))
                            # 2, not 3: hyphenated compounds count once
                            # ("self-sufficiency" is one token), and the
                            # modal requirement above is the real guard
                            # against value-list false positives.
                            if len(shared) < 2:
                                continue
                            out.append({
                                "fronts": (label, label),
                                "kind": "within-chunk target-vs-projection",
                                "shared": sorted(shared)[:5],
                                "conflicts": [(unit, va_, vb_)],
                                "chunk_a": c, "chunk_b": c,
                                "sentence_a": sa, "sentence_b": sb})
                            done = True
                            break
                if len(out) >= limit:
                    return out
        # Within-source: same URL across chunks (any fronts), stronger
        # shared-vocabulary requirement (the configured tension bar).
        by_url: dict[str, list[tuple[str, Chunk, str, str, str]]] = {}
        for label, chunks in by_front.items():
            for c in chunks:
                url = c.metadata.get("source_url") or "?"
                for unit, val, sent in _mentions(c):
                    by_url.setdefault(url, []).append((label, c, unit, val, sent))
        for _url, items in by_url.items():
            if len(out) >= limit:
                break
            units: dict[str, list[tuple[str, Chunk, str, str]]] = {}
            for label, c, unit, val, sent in items:
                units.setdefault(unit, []).append((label, c, val, sent))
            for unit, its in units.items():
                if len({v for _l, _c, v, _s in its}) < 2:
                    continue
                ordered = sorted(its, key=lambda t: (t[2], t[3]))
                hit = False
                for i in range(len(ordered)):
                    if hit:
                        break
                    for j in range(i + 1, len(ordered)):
                        la, ca, va_, sa = ordered[i]
                        lb, cb, vb_, sb = ordered[j]
                        if va_ == vb_ or ca is cb:
                            continue
                        if not (modal.search(sa) or modal.search(sb)):
                            continue
                        shared = (self._distinctive_tokens(sa)
                                  & self._distinctive_tokens(sb))
                        if len(shared) < min_shared:
                            continue
                        out.append({
                            "fronts": (la, lb),
                            "kind": "within-source",
                            "shared": sorted(shared)[:5],
                            "conflicts": [(unit, va_, vb_)],
                            "chunk_a": ca, "chunk_b": cb,
                            "sentence_a": sa, "sentence_b": sb})
                        hit = True
                        break
                if hit:
                    break
        return out[:limit]

    def _bridge_candidates(self, front_labels: list[str],
                           threshold: float, top_k: int,
                           diagnostics: dict[str, Any] | None = None
                           ) -> list[dict[str, Any]]:
        """Chunks whose embedding sits near >= 2 front centroids.

        This is the computational form of cross-domain synthesis: a chunk
        that is simultaneously close to two attack fronts carries the
        vocabulary/structure of both, which is exactly where a non-obvious
        bridge between literatures is most likely to hide (the
        frontier-synthesis stress test that motivated this protocol found
        its protocol this way — by juxtaposition, not by any single
        source stating it)."""
        if diagnostics is not None:
            diagnostics.update({"enabled": True, "reason": "ok",
                                "stamped_per_front": {}, "dim_skipped": 0,
                                "best_second_sim": None, "best_pair": None,
                                "near_miss_band": 0})
        if _np is None or not self.vault.embeddings.enabled:
            if diagnostics is not None:
                diagnostics.update({"enabled": False,
                                    "reason": "embeddings_unavailable"})
            return []
        expected = self.vault._vector_dim * self.vault.embeddings.bytes_per_dim
        fidx = {name: i for i, name in enumerate(front_labels)}
        with self.vault._db() as (_conn, cursor):
            cursor.execute(
                "SELECT v.vector, c.metadata_json, c.url, c.rowid, c.text "
                "FROM chunk_vectors v JOIN chunks_fts c ON c.rowid = v.chunk_rowid"
            )
            rows = cursor.fetchall()
        blobs: list[bytes] = []
        labels: list[int] = []
        meta: list[tuple[str, int, str]] = []
        _dim_skipped = 0
        for blob, mj, url, rid, text in rows:
            try:
                f = (json.loads(mj) or {}).get("front") if mj else None
            except (TypeError, ValueError):
                f = None
            if f not in fidx:
                continue
            if not blob or len(blob) != expected:
                _dim_skipped += 1
                continue
            blobs.append(blob)
            labels.append(fidx[f])
            meta.append((url, rid, text))
        if diagnostics is not None:
            diagnostics["dim_skipped"] = _dim_skipped
            diagnostics["stamped_per_front"] = {
                front_labels[i]: labels.count(i)
                for i in range(len(front_labels))}
        if len(set(labels)) < 2:
            if diagnostics is not None:
                diagnostics["reason"] = "insufficient_stamped_fronts"
            return []
        if self.vault.embeddings.bytes_per_dim == 1:
            arr = _np.frombuffer(b"".join(blobs), dtype=_np.int8).astype(_np.float32) / 127.0
        else:
            arr = _np.frombuffer(b"".join(blobs), dtype=_np.float32)
        try:
            mat = arr.reshape(-1, self.vault._vector_dim)
        except ValueError:
            return []
        norms = _np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        mat = mat / norms
        cent = _np.zeros((len(front_labels), mat.shape[1]), dtype=_np.float32)
        for i, lab in enumerate(labels):
            cent[lab] += mat[i]
        cn = _np.linalg.norm(cent, axis=1, keepdims=True)
        cn[cn == 0] = 1.0
        cent = cent / cn
        sims = mat @ cent.T  # (N, fronts)
        near_counts = (sims >= threshold).sum(axis=1)
        out: list[dict[str, Any]] = []
        for i in _np.argsort(-near_counts):
            if near_counts[i] < 2 or len(out) >= top_k:
                break
            top2 = _np.argsort(-sims[i])[:2]
            out.append({
                "url": meta[i][0], "rowid": meta[i][1], "text": meta[i][2],
                "fronts": [front_labels[j] for j in top2],
                "sims": [round(float(sims[i][j]), 2) for j in top2],
            })
        if diagnostics is not None:
            if sims.shape[1] >= 2 and sims.shape[0]:
                _second = _np.sort(sims, axis=1)[:, -2]
                _best = int(_np.argmax(_second))
                diagnostics["best_second_sim"] = round(float(_second[_best]), 4)
                diagnostics["best_pair"] = [
                    front_labels[j] for j in _np.argsort(-sims[_best])[:2]]
                diagnostics["near_miss_band"] = int(
                    ((_second >= threshold - 0.10)
                     & (near_counts < 2)).sum())
            diagnostics["reason"] = "ok" if out else "below_threshold"
        return out

    def _write_dossier(self, question: str, fronts: list[tuple[str, str]],
                       by_front: dict[str, list[Chunk]],
                       barriers: list[dict[str, Any]],
                       tensions: list[dict[str, Any]],
                       bridges: list[dict[str, Any]],
                       report: dict[str, Any], out_path: str | None) -> tuple[str, dict[str, int]]:
        """Emit the Attack Dossier (audit-clean by construction) and the
        citation map used to number its [V#N] tags. Returns (path, sources)."""
        if out_path:
            # A bare filename defaults into today's day folder; a path under
            # artifacts/ is day-foldered by resolve_artifact_out; anything
            # else (e.g. /tmp/x.md) is honored as asked.
            target = self.resolve_artifact_out(out_path)
            if (os.path.basename(target) == target
                    and not os.path.isabs(out_path)):
                target = os.path.join(self._artifact_day_subdir(), target)
        else:
            day = self._artifact_day_subdir()
            target = os.path.join(day, "attack_dossier.md")
            i = 2
            while os.path.exists(target):
                target = os.path.join(day, f"attack_dossier_{i}.md")
                i += 1
        out_path = target
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

        lines: list[str] = []
        cite: dict[str, int] = {}
        emitted_quotes: dict[str, str] = {}
        _emitted_counts: dict[str, int] = {"quotes": 0, "barriers": 0,
                                           "tensions": 0, "bridges": 0}

        def cite_of(chunk: Chunk) -> str:
            url = chunk.metadata.get('source_url') or '?'
            if url not in cite:
                # Integers, not strings: lexicographic sorting of "[V#10]"
                # before "[V#2]" used to mis-number the Source Links block.
                cite[url] = len(cite) + 1
            return f"[V#{cite[url]}]"

        def add_quote(snippet: str | None, chunk: Chunk,
                      suffix: str = "", front_label: str | None = None,
                      kind: str = "quotes") -> bool:
            """Append one deduplicated, verbatim quote line."""
            if not snippet:
                return False
            key = normalize_claim(snippet)
            if not key or key in emitted_quotes:
                return False
            emitted_quotes[key] = front_label or "earlier sections"
            _emitted_counts[kind] = _emitted_counts.get(kind, 0) + 1
            lines.append(f'"{snippet}" {cite_of(chunk)}{suffix}')
            return True

        lines.append(f"# Attack Dossier — {question}")
        lines.append("")
        lines.append("> Generated by the SIEGE Protocol (`--action solve`). "
                     "This dossier is grounding, not an answer: every quote "
                     "below is verbatim vault text with a machine-checkable "
                     "[V#N] chain; the solution is the solver's to write, "
                     "under the same provenance mandate.")
        lines.append("")

        lines.append("## The task")
        lines.append("")
        lines.append(question)
        lines.append("")

        lines.append("## Siege budget")
        lines.append("")
        lines.append(f"- Passes run: {report['passes_run']} (budget {report['passes_budget']})")
        lines.append(f"- Fronts: {len(fronts)}; sources per front per pass: "
                     f"{report['sources_per_front']}")
        for label, _fq in fronts:
            st = report["fronts"][label]
            _acct = (f"attempted {st.get('attempted', 0)}, indexed "
                     f"{st.get('indexed', 0)}, cached {st.get('cached', 0)}, "
                     f"junk {st.get('junk', 0)}, failed {st.get('failed', 0)}, "
                     f"elapsed {float(st.get('elapsed_s', 0.0)):.1f}s "
                     f"(post-retry ledger)")
            lines.append(f"- {label} hunted on pass(es) "
                         f"{','.join(str(p) for p in st['hunted']) or '(answer-first: skipped)'} "
                         f"— distinct sources: {st['sources']}; {_acct}")
        lines.append("")

        rel = report.get("relevance") or {}
        if rel:
            lines.append("## Relevance gate")
            lines.append("")
            lines.append(f"Topic anchors: {', '.join(report.get('topic_anchors') or []) or '(none)'}. "
                         f"Required entity anchors: {', '.join(report.get('entity_anchors') or []) or '(none)'}. "
                         "Recall is filtered before evidence is quoted; dropped chunks stay in the vault.")
            lines.append("")
            for label, _fq in fronts:
                st = rel.get(label) or {}
                _dr = st.get("drop_reasons") or {}
                _dr_txt = (f" dropped-by: entity={_dr.get('no_entity_anchor', 0)} "
                           f"anchor={_dr.get('no_topic_anchor', 0)} "
                           f"overlap={_dr.get('low_front_overlap', 0)}"
                           if _dr else "")
                lines.append(f"- {label}: {st.get('raw', 0)} recalled / "
                             f"{st.get('kept', 0)} kept ({st.get('quotable_chunks', 0)} quotable) / {st.get('dropped', 0)} dropped{_dr_txt}"
                             + (" (FALLBACK: kept best weak match)" if st.get('fallback') else ""))
            lines.append("")

        lines.append("## Front evidence")
        lines.append("")
        for label, fq in fronts:
            lines.append(f"### {label} — {fq}")
            lines.append("")
            chunks = by_front.get(label) or []
            if not chunks:
                lines.append("No evidence recalled for this front. It is an "
                             "OPEN FRONT: the hunt found nothing the vault can "
                             "support, so any claim here is [H] by construction.")
                lines.append("")
                continue
            _anchors = set(report.get('topic_anchors') or [])
            _quotable = 0
            _emitted_here = 0
            for c in chunks:
                conf = c.metadata.get('confidence', 'n/a')
                _snips = self._dossier_quotes(c.text)
                if _snips:
                    _quotable += 1
                else:
                    _frag = self._dossier_fragment(
                        c.text, anchors=_anchors or None)
                    if _frag:
                        _quotable += 1
                        if add_quote(_frag, c, suffix=f" (fragment, confidence: {conf})",
                                     front_label=label):
                            _emitted_here += 1
                        continue
                for snippet in _snips:
                    if add_quote(snippet, c, suffix=f" (confidence: {conf})",
                                 front_label=label):
                        _emitted_here += 1
            if _emitted_here == 0:
                if _quotable == 0:
                    lines.append(
                        f"Kept {len(chunks)} chunk(s) passed the relevance "
                        "gate but none yielded a complete quotable sentence "
                        "— OPEN for quoting; claims here are [H].")
                else:
                    lines.append(
                        "Kept chunk(s) are quotable but already quoted "
                        "under earlier fronts — no new verbatim evidence "
                        "for this front.")
            lines.append("")

        lines.append("## Claimed barriers")
        lines.append("")
        if barriers:
            lines.append("Barrier statements found verbatim in the literature. "
                         "Quote them exactly when weighing an approach; a "
                         "barrier claim is only as strong as its source and "
                         "its date.")
            lines.append("")
            _barrier_hits = 0
            for b in barriers:
                idx = " ".join(b["chunk"].text.split()).find(
                    " ".join(b["snippet"].split())[:60])
                snippet = self._dossier_quote(b["chunk"].text, max(0, idx))
                if not snippet:
                    snippet = self._dossier_fragment(
                        b["chunk"].text, max(0, idx - 60))
                if add_quote(snippet, b["chunk"],
                             suffix=f' (matched barrier phrase: "{b["pattern"]}")',
                             kind="barriers"):
                    _barrier_hits += 1
            if barriers and _barrier_hits == 0:
                lines.append(
                    f"{len(barriers)} barrier match(es) surfaced but none "
                    "was quotable.")
            lines.append("")
        else:
            lines.append("No barrier phrases surfaced in the recalled set — "
                         "not evidence of solvability, only that this hunt "
                         "did not surface any impossibility statement.")
            lines.append("")

        lines.append("## Cross-front tensions")
        lines.append("")
        if tensions:
            lines.append("Deterministic heuristic: chunks sharing distinctive "
                         "vocabulary but disagreeing on a same-unit "
                         "measurement (cross-front, within-source, or "
                         "within-chunk target-vs-projection — labelled per "
                         "item). VERIFY before asserting — shared tokens do "
                         "not prove the numbers describe the same quantity.")
            lines.append("")
            _tension_hits = 0
            for t in tensions:
                sa = t.get("sentence_a") or self._dossier_quote(
                    t["chunk_a"].text, width=180)
                sb = t.get("sentence_b") or self._dossier_quote(
                    t["chunk_b"].text, width=180)
                if not sa or not sb:
                    continue  # a fragment cannot carry a numeric conflict
                ka, kb = normalize_claim(sa), normalize_claim(sb)
                if not ka or not kb:
                    continue
                # Tensions re-emit their sentences even if front evidence
                # already quoted them (audit dedupes claim+source itself);
                # kinds are labelled so a within-source pair is never
                # presented as two sources disagreeing.
                emitted_quotes.setdefault(ka, "tensions")
                emitted_quotes.setdefault(kb, "tensions")
                _emitted_counts["tensions"] = (
                    _emitted_counts.get("tensions", 0) + 1)
                _tension_hits += 1
                vals = ", ".join(f"{u}: {na} vs {nb}"
                                 for u, na, nb in t["conflicts"])
                _kind_txt = f" [{t['kind']}]" if t.get("kind") else ""
                lines.append(f'"{sa}" {cite_of(t["chunk_a"])} versus "{sb}" '
                             f'{cite_of(t["chunk_b"])} — units in tension: {vals}{_kind_txt}.')
            if tensions and _tension_hits == 0:
                lines.append(
                    f"{len(tensions)} tension candidate(s) surfaced but "
                    "none was quotable.")
            lines.append("")
        else:
            lines.append("No cross-front numeric tensions detected in the "
                         "recalled set.")
            lines.append("")

        lines.append("## Bridge candidates")
        lines.append("")
        if bridges:
            lines.append("Chunks whose embedding sits near two attack fronts "
                         "at once — the likeliest raw material for a "
                         "cross-domain bridge no single source states.")
            lines.append("")
            for b in bridges:
                fs = " and ".join(b["fronts"])
                sims = " / ".join(str(s) for s in b["sims"])
                for snippet in self._dossier_quotes(b["text"], limit=1):
                    add_quote(snippet,
                              Chunk(text=b["text"],
                                    metadata={"source_url": b["url"]}),
                              suffix=f" (near fronts {fs}, cosine {sims})",
                              kind="bridges")
            lines.append("")
        else:
            _diag = report.get("bridges_diag") or {}
            _reason = _diag.get("reason")
            if _reason == "below_threshold":
                lines.append(
                    f"No chunk crossed the {_diag.get('threshold', 0.55)} "
                    f"centroid threshold to ≥2 fronts (best second-front "
                    f"cosine {_diag.get('best_second_sim')}, pair "
                    f"{_diag.get('best_pair')}; near-miss band "
                    f"{_diag.get('near_miss_band', 0)}). Widen fronts or "
                    "hunt more — [H], not evidence of absence.")
            elif _reason == "embeddings_unavailable":
                lines.append("No bridge candidates: embeddings unavailable "
                             "in this run ([H], not evidence).")
            elif _reason == "insufficient_stamped_fronts":
                lines.append(
                    "No bridge candidates: fewer than 2 fronts have "
                    f"stamped vectors (stamped per front: "
                    f"{_diag.get('stamped_per_front')}).")
            elif _diag.get("post_anchor_filter_dropped"):
                lines.append(
                    f"{_diag['post_anchor_filter_dropped']} bridge "
                    "candidate(s) crossed the threshold but were dropped "
                    "by the anchor filter.")
            else:
                lines.append("No bridge candidates crossed the centroid "
                             "threshold — widen fronts or hunt more before "
                             "concluding no bridge exists ([H], not evidence).")
            lines.append("")

        lines.append("## Solver brief")
        lines.append("")
        lines.append("1. Weigh the barrier claims first: an approach that "
                     "collides with a sourced barrier must argue around the "
                     "barrier or fail honestly.")
        lines.append("2. Resolve every cross-front tension before using "
                     "either number; cite the survivor verbatim.")
        lines.append("3. Bridge candidates are leads, not results — the "
                     "non-obvious synthesis step is yours, and it is [H] "
                     "until it has a falsification experiment.")
        lines.append("4. Write the attack plan into artifacts/ under the "
                     "provenance mandate, then `verify --claim-list`, "
                     "`lint --strict`, and `audit` it before presenting.")
        lines.append("")

        report["quotes_emitted"] = _emitted_counts.get("quotes", 0)
        report["barriers_emitted"] = _emitted_counts.get("barriers", 0)
        report["tensions_emitted"] = _emitted_counts.get("tensions", 0)
        report["bridges_emitted"] = _emitted_counts.get("bridges", 0)
        lines.append(self.citation_list(sorted(cite, key=lambda u: cite[u])))

        content = "\n".join(lines) + "\n"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
        return os.path.abspath(out_path), cite

    async def solve_task(self, question: str, fronts_arg: str | None = None,
                         passes: int | None = None, discover: int | None = None,
                         recall: int | None = None, strategy: str | None = None,
                         out_path: str | None = None, keep_low: bool = False,
                         answer_first: bool | None = None) -> dict[str, Any]:
        """The SIEGE Protocol: decompose, hunt every front, surface tensions /
        barriers / bridges, emit an Attack Dossier.

        Returns a report dict: {question, fronts, passes_run, passes_budget,
        sources_per_front, dossier_path, exit (0 saturated / 1 open fronts)}.
        """
        if strategy is None:
            strategy = str(self.config.get("network.default_strategy", "aggressive"))
        if answer_first is None:
            answer_first = bool(self.config.get('solve.answer_first', True))
        passes_budget = int(passes if passes is not None
                            else self.config.get('solve.passes', 2) or 1)
        sources_per_front = int(discover if discover and discover > 0
                                else self.config.get('solve.sources_per_front', 4) or 4)
        recall_n = int(recall if recall and recall > 0 else 6)
        max_per_source = int(self.config.get('research.max_per_source', 2) or 0)
        apply_filter_low = bool(self.config.get('research.filter_low', True))
        saturation = int(self.config.get('solve.saturation_min_sources', 3) or 3)

        front_defs = [(f"F{i}", fq)
                      for i, fq in enumerate(self._expand_fronts(question, fronts_arg), 1)]
        labels = [label for label, _fq in front_defs]
        anchors = self._topic_anchors(question)
        entities = self._entity_anchors(question)
        report: dict[str, Any] = {
            "question": question, "fronts": {}, "passes_run": 0,
            "passes_budget": passes_budget,
            "sources_per_front": sources_per_front,
            "relevance": {}, "topic_anchors": sorted(anchors),
            "entity_anchors": sorted(entities),
        }
        for label, fq in front_defs:
            report["fronts"][label] = {"query": fq, "sources": 0, "hunted": [],
                                       "attempted": 0, "indexed": 0,
                                       "cached": 0, "junk": 0, "failed": 0,
                                       "elapsed_s": 0.0, "quotable_chunks": 0}

        refinements = [r.strip() for r in str(
            self.config.get('solve.refinements', '')
            or DEFAULT_SOLVE_REFINEMENTS).split(',') if r.strip()]

        self._progress_print(f"\n⚔️  SIEGE: {len(front_defs)} fronts x {passes_budget} pass(es) "
              f"x {sources_per_front} sources/front", flush=True)
        for pass_no in range(1, max(1, passes_budget) + 1):
            report["passes_run"] = pass_no
            for label, fq in front_defs:
                st = report["fronts"][label]
                st["sources"] = self._front_source_count(label)
                if (answer_first and st["sources"] >= saturation
                        and self._front_satisfied(fq)
                        and self._recall_front(
                            fq, recall_n, max_per_source, apply_filter_low,
                            keep_low, anchors, entities)[1]
                        ["quotable_chunks"] >= 1):
                    self._progress_print(f"  [{label}] answer-first: vault already satisfies "
                          "this front; skipping hunt", flush=True)
                    continue
                hunt_q = fq
                if pass_no > 1 and refinements:
                    hunt_q = f"{fq} {refinements[(pass_no - 2) % len(refinements)]}"
                self._progress_print(f"  [{label}] hunting: {hunt_q!r}")
                _t0 = time.monotonic()
                await self._discover_and_ingest(
                    hunt_q, sources_per_front, strategy, force_refresh=False,
                    extra_meta={"front": label, "front_query": fq})
                st["elapsed_s"] = st.get("elapsed_s", 0.0) + (
                    time.monotonic() - _t0)
                _summ = ((self.last_ingest_report or {}).get("summary")
                         or {})
                st["attempted"] = st.get("attempted", 0) + sum(
                    int(_summ.get(k, 0) or 0) for k in
                    ("ingested", "cached", "skipped_junk", "failed"))
                st["indexed"] = st.get("indexed", 0) + int(
                    _summ.get("ingested", 0) or 0)
                st["cached"] = st.get("cached", 0) + int(
                    _summ.get("cached", 0) or 0)
                st["junk"] = st.get("junk", 0) + int(
                    _summ.get("skipped_junk", 0) or 0)
                st["failed"] = st.get("failed", 0) + int(
                    _summ.get("failed", 0) or 0)
                st["sources"] = self._front_source_count(label)
                st["hunted"].append(pass_no)
            for label, fq in front_defs:
                _st = report["fronts"][label]
                if _st["sources"] >= saturation:
                    _st["quotable_chunks"] = self._recall_front(
                        fq, recall_n, max_per_source, apply_filter_low,
                        keep_low, anchors, entities)[1]["quotable_chunks"]
                else:
                    _st["quotable_chunks"] = 0
            unsaturated = [label for label in labels
                           if report["fronts"][label]["sources"] < saturation
                           or report["fronts"][label].get(
                               "quotable_chunks", 0) < 1]
            if not unsaturated:
                self._progress_print("  every front is saturated; siege holds")
                break
            self._progress_print(f"  unsaturated fronts after pass {pass_no}: "
                  f"{', '.join(unsaturated)}", flush=True)

        # RECALL per front over every selected vault.
        by_front: dict[str, list[Chunk]] = {}
        for label, fq in front_defs:
            kept, rel_stats = self._recall_front(
                fq, recall_n, max_per_source, apply_filter_low, keep_low,
                anchors, entities)
            by_front[label] = kept
            report["relevance"][label] = rel_stats

        all_chunks = [c for cs in by_front.values() for c in cs]
        barriers = self._detect_barriers(all_chunks)
        tensions = (self._detect_tensions(by_front)
                    + self._detect_intra_tensions(by_front))[:12]
        bridge_k = int(self.config.get('solve.bridge_top_k', 8) or 8)
        bridge_t = float(self.config.get('solve.bridge_threshold', 0.55) or 0.55)
        _bridge_diag: dict[str, Any] = {}
        _bridges_raw = self._bridge_candidates(
            labels, bridge_t, bridge_k, diagnostics=_bridge_diag)
        bridges = [b for b in _bridges_raw
                   if self._has_anchor(b["text"], anchors)
                   and (not entities or self._has_anchor(b["text"], entities))]
        _bridge_diag["post_anchor_filter_dropped"] = (
            len(_bridges_raw) - len(bridges))
        _bridge_diag["threshold"] = bridge_t
        report["bridges_diag"] = _bridge_diag

        self._progress_print(f"\n[3/EMIT] Attack Dossier: {len(barriers)} barrier claim(s), "
              f"{len(tensions)} tension(s), {len(bridges)} bridge candidate(s)",
              flush=True)
        dossier_path, _cite = self._write_dossier(
            question, front_defs, by_front, barriers, tensions, bridges,
            report, out_path)

        report["dossier_path"] = dossier_path
        report["barriers"] = len(barriers)
        report["tensions"] = len(tensions)
        report["bridges"] = len(bridges)
        report["exit"] = 0 if all(
            report["fronts"][label]["sources"] >= saturation
            and report["relevance"].get(label, {}).get(
                "quotable_chunks", 0) >= 1
            for label in labels) else 1
        self._progress_print(f"\n=== SIEGE DONE. {len(front_defs)} fronts, {report['passes_run']} "
              f"pass(es) -> {dossier_path}", flush=True)
        return report

    def verify_claim(self, claim: str) -> str:
        """Programmatic adversarial-audit: confirm a claim against the vault(s).

        Checks the raw stored chunk text for the claim and reports whether it is
        supported. Returns one of:
          "verified"   - the claim (or a distinctive normalized substring of it)
                         appears verbatim in a stored chunk.
          "partial"    - the vault has strong FTS5 keyword support for the
                         claim, but no verbatim match.
          "unverified" - no vault support for the claim.

        With multiple vaults selected (`--vault a,b`), the verdict folds across
        them: VERIFIED if ANY vault verifies, else PARTIAL if any is partial,
        else UNVERIFIED — so a claim grounded in a companion vault audits clean
        (the RF-Tech cross-vault pain point).

        This makes the [V] honor-system tag machine-checkable: the caller can
        refuse to tag [V] unless this returns "verified".

        Comparison is strict but typography-blind (see `normalize_claim`):
        en/em dashes, smart quotes, NBSP and full-width Unicode are folded so a
        typesetter's dash choice never flips the verdict — while token identity
        ("400K" vs "400K+") and word order are still enforced.
        """
        if not claim or not claim.strip():
            return "unverified"
        best = "unverified"
        for vault in self.vaults:
            result = self._verify_against_vault(vault, claim)
            if result == "verified":
                return "verified"
            if result == "partial":
                best = "partial"
        return best

    def verify_claim_in_source(self, claim: str, url: str) -> bool:
        """True when a claim appears verbatim in the *cited source* only.

        `verify_claim` folds across the whole vault, so a tag can verify
        against source A while pointing at source B and still pass `audit`.
        The provenance chain promises quote -> source N, so the audit needs
        this stricter, source-scoped check. Typography folding is identical.
        """
        needle = normalize_claim(claim)
        if not needle or not url:
            return False
        def _chunks(v: VaultManager) -> list[Chunk]:
            try:
                return v.get_chunks_for_url(url)
            except Exception as e:  # a corrupt URL row must not crash an audit
                logger.debug("source-scoped verify skipped a vault: %s", e)
                return []

        for vault in self.vaults:
            for chunk in _chunks(vault):
                if needle in normalize_claim(chunk.text):
                    return True
        return False

    def _verify_against_vault(self, vault: VaultManager, claim: str) -> str:
        """Verify a claim against a single VaultManager (the shared per-vault
        logic behind `verify_claim`'s cross-vault fold)."""
        needle = normalize_claim(claim)
        with vault._db() as (conn, cursor):
            # Normalization-equivalent candidate probe (used only if the fast
            # LIKE/FTS shortlists miss): lets SQLite shortlist rows whose
            # NFKC/quote/dash-folded text equals the claim, without widening
            # the common-case scan. `normalize_claim` remains the verdict.
            conn.create_function("hc_norm", 1, normalize_claim)
            # Slide a 60-char window across the needle so a claim whose
            # *distinctive* portion is not its first 60 chars still matches
            # verbatim. Windows OVERLAP (step = window/2) so a distinctive
            # phrase straddling a boundary is never missed. Fragments are used
            # ONLY to shortlist candidates; the authoritative check below tests
            # the full needle against every shortlisted row exactly once
            # (normalize once per row, not once per fragment x row).
            step = 30
            window = 60
            fragments = [needle[i:i + window]
                         for i in range(0, max(1, len(needle) - window + 1), step)]
            # Candidate prefilter via the FTS tokenizer: unicode61 folds case
            # for ALL of Unicode, while SQL lower()/LIKE fold ASCII only — a
            # LIKE prefilter silently missed stored rows differing from the
            # claim by non-ASCII case (Éxito vs éxito), false-denying honest
            # verbatim claims. Each fragment tries an all-terms AND match
            # first (tight) and widens to OR only when AND finds nothing.
            seen_rids: set[int] = set()

            def _probe(match_expr: str | None) -> Iterator[tuple[int, str]]:
                # Streaming rows: candidates are confirmed as they stream
                # past, so a verified claim exits after the FIRST matching
                # row instead of materializing every candidate first.
                if not match_expr:
                    return
                try:
                    cursor.execute(
                        "SELECT rowid, text FROM chunks_fts "
                        "WHERE chunks_fts MATCH ?",
                        (match_expr,),
                    )
                except sqlite3.OperationalError:
                    return
                yield from cursor

            for fragment in fragments:
                if not fragment.strip():
                    continue
                # Candidate fetch: widened-LIKE scan UNION an indexed FTS
                # OR-probe. Neither source narrows the candidate set below
                # soundness: the OR-probe is a candidate SUPERSET (every
                # verbatim row carries all of the fragment's FTS tokens), and
                # the LIKE scan covers punctuation-only fragments. The Python
                # `normalize_claim` comparison below is the sole authority.
                shortlisted = False
                for variant in _width_like_fragments(fragment):
                    # Escape LIKE wildcards before widening typography to %;
                    # the fold class carries ASCII quote/dash TARGETS because
                    # LIKE runs against RAW stored text.
                    like_fragment = variant.replace("\\", "\\\\").replace(
                        "%", r"\%").replace("_", r"\_")
                    like_fragment = re.sub(
                        "[" + re.escape("\u0020\t\n\r\f\v-`'\u0022*"
                                        "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
                                        "\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f") + "]+",
                        "%", like_fragment)
                    cursor.execute(
                        "SELECT rowid, text FROM chunks_fts "
                        "WHERE lower(text) LIKE ? ESCAPE '\\'",
                        (f"%{like_fragment}%",)
                    )
                    for rid, raw in cursor:
                        shortlisted = True
                        if rid in seen_rids:
                            continue
                        seen_rids.add(rid)
                        if needle in normalize_claim(raw):
                            return "verified"
                for rid, raw in _probe(vault._fts_query(fragment, op="OR")):
                    shortlisted = True
                    if rid in seen_rids:
                        continue
                    seen_rids.add(rid)
                    if needle in normalize_claim(raw):
                        return "verified"
                if shortlisted:
                    continue
                # Completeness fallback: only when both fast probes shortlisted
                # zero rows (e.g. NFKC/quote/markdown variants no LIKE or
                # unicode61 token can reach), shortlist on the exact same
                # normalization the verdict uses. Typical denials already
                # shortlist rows here and never pay for the UDF scan.
                esc = (fragment.replace("\\", "\\\\")
                       .replace("%", r"\%").replace("_", r"\_"))
                cursor.execute(
                    "SELECT rowid, text FROM chunks_fts "
                    "WHERE hc_norm(text) LIKE ? ESCAPE '\\'",
                    (f"%{esc}%",)
                )
                for rid, raw in cursor:
                    if rid in seen_rids:
                        continue
                    seen_rids.add(rid)
                    if needle in normalize_claim(raw):
                        return "verified"
            # 1) Verbatim was checked above, streaming: each candidate was
            #    normalized exactly once as it streamed past (deduped by
            #    rowid across fragments), and the first hit returned at
            #    once. A claim composed entirely of common words on a
            #    large vault still walks every candidate — no LIMIT is
            #    applied, since truncating could deny a real match — but a
            #    present claim now exits at its first hit instead of after
            #    materializing the whole candidate set first.

        # 2) FTS5 keyword overlap: build a proper AND-of-phrases MATCH for the
        #    claim and measure the strength of the top hit. "Partial" is only
        #    reported when the top all-terms hit measurably beats the vault's
        #    coincidence floor — the best rank any single claim term achieves
        #    alone. Semantics are the same as an absolute-BM25 bar (co-
        #     occurrence of a few common stopwords is NOT evidence, A2) but
        #     corpus-size independent: raw FTS5 ranks are ~1e-6 on a small
        #     vault and ~-20 on a large one, so a fixed absolute cutoff like
        #     -2.0 is unreachable at small scale and trivially passed at
        #     scale. The margin below is relative to the single-term floor,
        #     so a fixed ratio of separation is always required.
        fts = vault._fts_query(claim)
        if fts:
            with vault._db() as (_conn, cursor):
                cursor.execute(
                    "SELECT rank FROM chunks_fts WHERE chunks_fts MATCH ? "
                    "ORDER BY rank LIMIT 1",
                    (fts,)
                )
                row = cursor.fetchone()
                if row is None:
                    return "unverified"  # no chunk matches every claim term
                top_all = row[0]
                # Coincidence floor: the least-negative best single-term rank.
                floor: float | None = None
                for single in fts.split(" AND "):
                    cursor.execute(
                        "SELECT rank FROM chunks_fts WHERE chunks_fts MATCH ? "
                        "ORDER BY rank LIMIT 1",
                        (single,)
                    )
                    sr = cursor.fetchone()
                    if sr is None:  # a claim term matches nothing anywhere
                        floor = None
                        break
                    floor = sr[0] if floor is None else max(floor, sr[0])
                if floor is not None:
                    # Margin is relative to the coincidence floor so it is
                    # corpus-size free: FTS5 ranks are ~1e-6 on a small vault
                    # and ~-20 on a large one, so a fixed absolute margin is
                    # either unattainable at scale or trivially passed.
                    margin = 0.15 * abs(floor)
                    if top_all <= floor - margin:
                        return "partial"
        return "unverified"

    def verify_hint(self, claim: str, recall: int = 5) -> str | None:
        """Coaching message for a non-verified claim: the nearest vault phrase.

        `verify` is exact-phrasing by design: on PARTIAL/UNVERIFIED the caller
        is expected to re-express the claim in the source's own words. This
        returns a ready-to-print hint showing the closest stored phrase (best
        fuzzy overlap versus the normalized claim, across every selected vault)
        plus a reformulation nudge, so the denial reads as an instruction
        instead of a dead-end. None when no vault has anything remotely similar.
        """
        if not claim or not claim.strip():
            return None
        needle = normalize_claim(claim)
        if not needle:
            return None
        best: tuple[float, str] | None = None  # (ratio, phrase)
        for vault in self.vaults:
            candidate = self._verify_hint_against(vault, claim, needle, recall)
            if candidate is not None and (best is None or candidate[0] > best[0]):
                best = candidate
        if best is None:
            return None
        ratio, phrase = best
        # Trim the normalized phrase to a tight window around the fuzzy match.
        m = SequenceMatcher(None, needle, phrase).find_longest_match(
            0, len(needle), 0, len(phrase))
        lo_full = max(0, m.b - 40)
        hi_full = min(len(phrase), m.b + m.size + 40)
        window = phrase[lo_full:hi_full]
        shown = (("…" if lo_full > 0 else "") + window +
                 ("…" if hi_full < len(phrase) else ""))
        matched = window[m.b - lo_full:m.b - lo_full + m.size] if m.size else ""
        return (
            f"  nearest vault phrase (overlap {ratio:.0%}):\n"
            f"    “{shown}”\n"
            f"  — reword your claim to match the source text exactly"
            + (f" (the vault writes {matched!r} here)" if matched and matched not in needle else "")
            + "\n  — then re-run this verify."
        )

    def _verify_hint_against(self, vault: VaultManager, claim: str,
                             needle: str, recall: int) -> tuple[float, str] | None:
        """Best (overlap_ratio, normalized_phrase) in a single VaultManager."""
        fts = vault._fts_query(claim)
        top: list[str] = []
        with vault._db() as (_conn, cursor):
            if fts:
                cursor.execute(
                    "SELECT text FROM chunks_fts WHERE chunks_fts MATCH ? "
                    "ORDER BY rank LIMIT ?",
                    (fts, recall),
                )
                top = [row[0] for row in cursor.fetchall()]
                # Also pull the oldest rows: a fresh spin-off vault may have
                # better prose in low-ranked chunks than the top FTS hit.
                cursor.execute(
                    "SELECT text FROM chunks_fts ORDER BY rowid LIMIT ?",
                    (recall,),
                )
                top.extend(row[0] for row in cursor.fetchall())
                # OR-relaxed rescue: long claims routinely produce ZERO AND
                # hits (every token must match), which left only the arbitrary
                # oldest-rows above as candidates — and hints that quoted
                # unrelated boilerplate. Union OR-ranked rows whenever the
                # strict pool is thin so the fuzzy probe sees topical text.
                or_q = vault._fts_query(claim, op="OR")
                if or_q and len(top) < recall * 2:
                    try:
                        cursor.execute(
                            "SELECT text FROM chunks_fts WHERE chunks_fts MATCH ? "
                            "ORDER BY rank LIMIT ?",
                            (or_q, recall * 3),
                        )
                        top.extend(row[0] for row in cursor.fetchall())
                    except sqlite3.OperationalError:
                        pass
        # Vector assist (opt-in via verify.hint_vector): when the keyword pool
        # is still thin, semantic recall can surface paraphrased sources that
        # share no claim tokens at all.
        cfg = getattr(self, "config", None)
        if cfg is not None and cfg.get("verify.hint_vector", False) and len(top) < 3:
            try:
                hybrid = vault._search_hybrid(claim, recall, None, 0)
                top.extend(c.text for c in hybrid)
            except Exception as e:  # pragma: no cover - best-effort assist
                logger.debug(f"hint vector assist skipped: {e}")
        seen: set[str] = set()
        pool: list[str] = []
        for raw in top:
            key = raw[:256]
            if raw and not raw.isspace() and key not in seen:
                seen.add(key)
                pool.append(raw)
        best: tuple[float, str] | None = None  # (ratio, phrase)
        for raw in pool:
            ratio, _start, size = _nearest_phrase_probe(raw, needle)
            if size == 0:
                continue
            phrase = normalize_claim(raw)
            best = (ratio, phrase) if best is None or ratio > best[0] else best
        return best

    def audit_artifact(self, path: str) -> dict[str, Any]:
        """Audit a synthesis artifact's `[V#N]` citation chain against the vault.

        For every `[V#N]` tag in the artifact, four links of the evidence chain
        are checked (the SIEGE stress test exposed the fourth as a gap — a
        claim can verify globally while pointing at the wrong source):

          1. VERBATIM  — the sentence containing the tag (or its longest inline
                         double-quoted passage) must `verify` as VERIFIED against
                         the vault. A bare `[V]` (no #N) is verified but not
                         mapping-checked. When several `[V#N]` tags share a
                         line, each is attributed to the double-quoted passage
                         ending nearest before it; a quote wrapped across two
                         physical lines is joined into one claim before
                         extraction. Non-verified claims carry a `hint` field
                         (the nearest stored vault phrase) so the author knows
                         how to reword them instead of guessing.
          2. MAPPED    — N must appear in the artifact's "Source Links /
                         Citations" block as `[#N] <url>`.
          3. INGESTED  — that cited URL must have chunks in the vault.
          4. IN SOURCE — the quoted claim must appear verbatim in the cited
                         source specifically, not merely somewhere in the
                         vault. Failure exits 2 with `not_in_source`.

        Returns a dict with: `claims` (list of {line, n, text, verdict, quote}),
        `unmapped` (referenced Ns with no Source Link), `not_ingested` (Ns whose
        URL has no vault chunks), verdict counts, and `accuracy`
        (verified / total, excluding neither — a partial counts against).
        """
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()

        source_block = self._extract_source_links(lines)

        tag_re = re.compile(r"\[(V|E|H)(?:#(\d+))?\]")
        claims: list[dict[str, Any]] = []
        verdicts: dict[str, str] = {}
        emitted: set[tuple[str, str | None]] = set()
        in_links = False
        # Authoring-smell warnings: a `[V#N]` on a line explicitly marked as
        # analysis (`[H]`/`[E]` appearing BEFORE the cite tag) is a strong
        # signal the tag was attached to paraphrase, not a verbatim quote —
        # the recurring live failure mode. Informational only (never changes
        # the exit code); it just calls out the likely fix so a 100% audit
        # needs no hunting.
        warnings: list[dict[str, Any]] = []
        for unit_text, ln_no in self._logical_lines(lines):
            if not unit_text.strip():
                continue
            if re.match(r"^#{1,6}\s", unit_text.lstrip()):
                # Mirror _extract_source_links: ANY heading resets the
                # links state — a later non-links heading ENDS the block
                # and claim scanning resumes, so tags after a mid-document
                # exact-links heading stay audited (they used to be
                # silently skipped forever while accuracy reported over
                # only the checked subset).
                in_links = self._is_links_heading(unit_text)
                if in_links:
                    continue
            elif in_links:
                continue
            # Skip backticked spans (e.g. a prose mention of the literal token
            # `` `[V]` ``) so narrative references are not audited as claims.
            scan = re.sub(r"`[^`]*`", " ", unit_text)
            # Clean heading/list markers but keep cite tags so each tag's
            # position maps to the same offsets as the quoted spans.
            cleaned0 = re.sub(r"^#+\s*", "", scan.strip())
            cleaned0 = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", "", cleaned0)
            cleaned0 = re.sub(r"\s+", " ", cleaned0).strip()
            # Authoring smell: does an [H]/[E] marker precede a [V#N] on this
            # line? If so, the [V#N] is likely riding on analysis prose. Run on
            # the RAW unit_text (backticks intact) because authors mark
            # `` `[H]` ``/`` `[E]` `` in backticks; stripping them first would
            # hide the very marker we are looking for.
            raw_first_vn = next(
                (m for m in tag_re.finditer(unit_text)
                 if m.group(1) == "V" and m.group(2) is not None),
                None)
            if raw_first_vn is not None and any(
                    m.group(1) in ("H", "E")
                    for m in tag_re.finditer(unit_text[:raw_first_vn.start()])):
                warnings.append({
                    "line": ln_no,
                    "type": "v_on_analysis_line",
                    "tag": raw_first_vn.group(0),
                })
            for m in tag_re.finditer(cleaned0):
                if m.group(1) != "V":
                    continue
                text_cand, is_quote = self._claim_text_for_tag(cleaned0, m.start())
                key = normalize_claim(text_cand)
                if not key:
                    continue
                # One claim row per (claim, source-tag) pair: a line carrying
                # two [V#N] tags is two chain links, but repeated tags of the
                # same N on one line must not double-count the claim.
                n = m.group(2)
                if (key, n) in emitted:
                    continue
                emitted.add((key, n))
                verdict = verdicts.get(key) or self.verify_claim(text_cand)
                verdicts[key] = verdict
                hint = None
                if verdict != "verified":
                    hint = self.verify_hint(text_cand, recall=5)
                claims.append({
                    "line": ln_no, "n": n,
                    "text": text_cand, "quote": is_quote,
                    "verdict": verdict, "hint": hint,
                    "source_verified": None,  # filled once links are mapped
                })

        used_n = sorted({c["n"] for c in claims if c["n"]})
        unmapped = [n for n in used_n if n not in source_block]
        not_ingested: list[tuple[str, str]] = []
        if not unmapped:
            for n in used_n:
                url = source_block[n]
                # INGESTED is read across every selected vault: with
                # `--vault a,b` a source living in a companion vault counts as
                # ingested (the profile-spans-two-vaults case).
                if not any(v.get_chunks_for_url(url) for v in self.vaults):
                    not_ingested.append((n, url))

        # SOURCE-SCOPED VERBATIM: a claim that verifies somewhere in the vault
        # but not in the source it cites is a broken chain. This closes the
        # gap the SIEGE stress test exposed (dossier tags verified globally
        # while pointing at the wrong Source Link).
        not_in_source: list[tuple[str, str, str]] = []
        for c in claims:
            n = c["n"]
            if not n or n in unmapped or n not in source_block:
                continue  # bare [V] has no source number to scope against
            url = source_block[n]
            ok = self.verify_claim_in_source(c["text"], url)
            c["source_verified"] = ok
            if not ok:
                not_in_source.append((n, url, c["text"][:72]))

        counts = {"verified": 0, "partial": 0, "unverified": 0}
        for c in claims:
            counts[c["verdict"]] = counts.get(c["verdict"], 0) + 1
        total = len(claims)
        return {
            "path": path, "claims": claims, "counts": counts,
            "total": total, "unmapped": unmapped, "used_n": used_n,
            "not_ingested": not_ingested, "not_in_source": not_in_source,
            "warnings": warnings,
            "accuracy": (counts["verified"] / total) if total else 0.0,
        }

    def lint_artifact(self, path: str, strict: bool = False) -> dict[str, Any]:
        """Static authoring checks for an artifact — no vault, no network.

        Catches the recurring `[V#N]` citation mistakes *before* the full
        audit runs: tags inside table cells, tags riding on analysis lines,
        sub-minimum quote spans, unmapped `[#N]` references, unclosed quotes,
        and unquoted tags on bullets. Severity: `error` findings always fail;
        `warning` findings fail only under `--strict`.

        Returns {path, findings, counts, strict}.
        """
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        source_block = self._extract_source_links(lines)
        findings: list[dict[str, Any]] = []

        def add(ln: int, severity: str, kind: str, message: str) -> None:
            findings.append({"line": ln, "severity": severity,
                             "type": kind, "message": message})

        used_n: set[str] = set()
        in_links = False
        for unit_text, ln_no in self._logical_lines(lines):
            if not unit_text.strip():
                continue
            if re.match(r"^#{1,6}\s", unit_text.lstrip()):
                # Same reset rule as audit/_extract_source_links: a later
                # non-links heading ends the block and linting resumes.
                in_links = self._is_links_heading(unit_text)
                if in_links:
                    continue
            elif in_links:
                continue
            is_table = unit_text.lstrip().startswith("|")
            is_bullet = bool(re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", unit_text))
            # Mask backticked spans with equal-length spaces so offsets stay in
            # raw `unit_text` coordinates: stripping backticks shifts every
            # later offset and hides an earlier [E]/[H] analysis marker.
            masked_tags = re.sub(r"`[^`]*`",
                                 lambda m: " " * len(m.group(0)), unit_text)
            raw_tags = list(re.finditer(
                r"\[(V)(?:#(\d+))?\](?!\()", masked_tags))
            if not raw_tags:
                continue
            if self._unclosed_quotes(unit_text):
                add(ln_no, "error", "unclosed_quotes",
                    "odd number of double quotes on a tagged line")
            scan = re.sub(r"`[^`]*`", " ", unit_text)
            cleaned0 = re.sub(r"^#+\s*", "", scan.strip())
            cleaned0 = re.sub(r"\s+", " ", cleaned0).strip()
            first_vn = next((m for m in raw_tags), None)
            analysis_before = any(
                m.group(0) in ("[E]", "[H]")
                for m in re.finditer(r"\[(E|H)\]", unit_text[:first_vn.start()])
            ) if first_vn else False
            for m in re.finditer(r"\[(V(?:#\d+)?)\]", cleaned0):
                tag = m.group(1)
                n_m = re.search(r"#(\d+)", tag)
                n = n_m.group(1) if n_m else None
                if n:
                    used_n.add(n)
                if is_table:
                    add(ln_no, "error", "tag_in_table",
                        f"[{tag}] sits in a table row — move the verbatim "
                        "quote + tag into body prose")
                elif is_bullet and '"' not in cleaned0[:m.start()]:
                    add(ln_no, "warning", "unquoted_tag_on_bullet",
                        f"[{tag}] on a bullet without a preceding verbatim "
                        'double-quoted span')
                if analysis_before:
                    sev = "error" if strict else "warning"
                    add(ln_no, sev, "v_on_analysis_line",
                        f"[{tag}] shares a line with earlier [E]/[H] markers "
                        "— likely riding on paraphrase")
                text_cand, is_quote = self._claim_text_for_tag(cleaned0, m.start())
                if is_quote and len(normalize_claim(text_cand)) < 24:
                    add(ln_no, "warning", "short_quote",
                        f"[{tag}] attributed quote is under the 24-char "
                        "audit minimum")

        unmapped = sorted(n for n in used_n if n not in source_block)
        for n in unmapped:
            add(0, "error", "unmapped_tag",
                f"[V#{n}] has no matching [# {n}] line in the Source Links block"
                .replace("[# ", "[#"))

        counts = {"error": 0, "warning": 0}
        for f in findings:
            counts[f["severity"]] = counts.get(f["severity"], 0) + 1
        return {"path": path, "findings": findings, "counts": counts,
                "strict": strict}

    # A "Source Links / Citations" block is a heading THAT IS that phrase, not any
    # heading that merely contains the word. The previous substring test
    # (`"citation" in heading`) ended claim scanning at a section titled e.g.
    # "Grounding techniques that raise citation quality", so an artifact *about*
    # citations had every claim after that heading silently skipped — while the
    # audit still reported 100% accuracy over the handful it did check.
    _LINKS_HEADING_RE = re.compile(
        r"^#{1,6}\s*(?:source\s+links?(?:\s*/\s*citations?)?"
        r"|citations?(?:\s*/\s*source\s+links?)?"
        r"|sources?)\s*[:\-–—]?\s*$",
        re.IGNORECASE,
    )

    @classmethod
    def _is_links_heading(cls, line: str) -> bool:
        """True when *line* is a heading introducing the Source Links block."""
        return bool(cls._LINKS_HEADING_RE.match(line.strip()))

    def _extract_source_links(self, lines: list[str]) -> dict[str, str]:
        """Map `[#N] url` entries in a markdown "Source Links / Citations" block.

        Tolerates both rendered forms of `citation_list`: a bare URL and a
        labeled entry (`[#N] Label — url`), by taking the text after the em
        dash when present, else the first token.
        """
        source_block: dict[str, str] = {}
        in_links = False
        for ln in lines:
            if re.match(r"^#{1,6}\s", ln):
                in_links = HoardCore._is_links_heading(ln)
                continue
            if in_links:
                m = re.match(r"\[\s*#\s*(\d+)\s*\](?::)?\s*(.+)", ln)
                if m:
                    rest = m.group(2).strip()
                    if "—" in rest:
                        url = rest.split("—")[-1].strip()
                    else:
                        url = rest.split()[0] if rest.split() else ""
                    source_block[m.group(1)] = url.rstrip(",;")
        return source_block

    @staticmethod
    def _unclosed_quotes(text: str) -> bool:
        """True when `text` ends inside an open double-quoted passage.

        Straight `"` toggles a quote (open on the first, close on the next);
        curly `“`/`”` open/close explicitly. Used to join a quote that is
        wrapped across physical lines into one logical audit unit.
        """
        depth = 0
        for ch in text:
            if ch == '“':
                depth += 1
            elif ch == '”':
                depth = max(0, depth - 1)
            elif ch == '"':
                if depth > 0:
                    depth -= 1
                else:
                    depth += 1
        return depth > 0

    @staticmethod
    def _logical_lines(lines: list[str]) -> list[tuple[str, int]]:
        """Group consecutive non-blank lines into logical units, continuing a
        unit while a double-quoted passage is still open across the line break.

        Returns `(joined_text, start_line)` pairs (1-based) so a quote that a
        markdown editor wraps over two physical lines is audited as one claim
        instead of two fragment lines. Headings, list bullets, and balanced
        single-line prose each stay their own unit.
        """
        out: list[tuple[str, int]] = []
        buf: list[str] = []
        start = 1
        for i, ln in enumerate(lines, 1):
            if not ln.strip():
                if buf:
                    out.append((" ".join(buf), start))
                    buf = []
                continue
            if not buf:
                start = i
            buf.append(ln.strip())
            if HoardCore._unclosed_quotes(" ".join(buf)):
                continue
            out.append((" ".join(buf), start))
            buf = []
        if buf:
            out.append((" ".join(buf), start))
        return out

    @staticmethod
    def _quotes_in(text: str) -> list[tuple[int, str]]:
        """Inline double-quoted spans as (char_offset, quote_text) pairs."""
        return [(m.start(1), m.group(1))
                for m in re.finditer(r'[“"]([^”"]+)[”"]', text)]

    @staticmethod
    def _clean_claim_line(line: str) -> str:
        """Strip markdown/cite-tag noise from an artifact line for claim text."""
        cleaned = re.sub(r"^#+\s*", "", line.strip())
        cleaned = re.sub(r"`[^`]*`", " ", cleaned)
        cleaned = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", "", cleaned)
        cleaned = re.sub(r"\[(?:V|E|H)(?:#\d+)?\]|\[CONTROL\]|\[INCOMPLETE[^\]]*\]",
                         "", cleaned)
        return re.sub(r"\s+", " ", cleaned).strip()

    @staticmethod
    def _claim_text_from_line(line: str) -> tuple[str, bool]:
        """Extract the auditable claim from an artifact line.

        Strips list/emphasis/cite-tag noise, then prefers the longest inline
        double-quoted passage (the verbatim burden an author signals by quoting)
        when it is long enough to be distinctive; otherwise the whole cleaned
        line is the claim. Returns (text, was_quoted).
        """
        cleaned = HoardCore._clean_claim_line(line)
        best = max([q for _, q in HoardCore._quotes_in(cleaned)],
                   key=len, default="")
        if best and len(normalize_claim(best)) >= 24:
            return best.strip(" \t.,;:!?’"), True
        return cleaned, False

    @staticmethod
    def _claim_text_for_tag(cleaned0: str, tag_pos: int) -> tuple[str, bool]:
        """Attribute the claim to the inline quote ending nearest before the
        tag (its own citation target) when that quote is distinctive; falls
        back to the whole line's longest quote / whole cleaned line.

        `cleaned0` is the line cleaned of heading/list markers with cite tags
        still present so `tag_pos` maps to the same offsets as `_quotes_in`.
        """
        spans = [(s + len(q), q) for s, q in HoardCore._quotes_in(cleaned0)
                 if s + len(q) <= tag_pos]
        nearest = max(spans, default=(0, ""))[1]
        if nearest and len(normalize_claim(nearest)) >= 24:
            return nearest.strip(" \t.,;:!?’"), True
        if spans:
            # A short quote precedes this tag: it IS this tag's (too-short)
            # target. Do not fall back to the longest quote anywhere in the
            # line — that may belong to a later tag or sit AFTER this one,
            # and would audit the wrong passage against this source.
            return HoardCore._clean_claim_line(cleaned0), False
        return HoardCore._claim_text_from_line(cleaned0)

    def _parser_enabled(self, kind: str) -> bool:
        """Config gate for binary parsers: parsers.enable_pdf/
        docx/epub can refuse heavy formats even when their libraries exist."""
        return bool(self.config.get(f'parsers.enable_{kind}', True))

    async def _process_document(self, url: str, strategy: str, force_refresh: bool,
                                extra_meta: dict[str, Any] | None = None) -> tuple[list[Chunk], dict[str, Any]]:
        """
        Core processing pipeline for a single URL.
        Returns (chunks, meta_overrides). `extra_meta` (e.g. the SIEGE front
        label) is merged into the document metadata so every stored chunk
        carries it and recall can group by front.
        """
        # Ad-redirect / tracking beacons are never content; don't fetch them.
        if is_ad_tracking_url(url):
            logger.warning(f"Skipping index of {url} (ad/tracking URL).")
            return [Chunk(
                text="",
                metadata={"source": url, "junk": True,
                          "junk_reason": "ad_tracking_url"}
            )], {"junk": True, "junk_reason": "ad_tracking_url"}

        # Check cache
        if not force_refresh and self.vault.document_exists(url, self.config.get('cache.ttl_seconds', 86400)):
            logger.info(f"Cache HIT for {url} (in vault). Skipping network.")
            # Return empty chunks, but indicate cache hit
            return [], {"cached": True, "url": url}

        # Fetch
        try:
            text, binary, content_type, status = await self.fetcher.fetch(url, strategy)
        except RuntimeError as e:
            error_msg = str(e)
            if error_msg == "CF_COOKIE_EXPIRED":
                return [Chunk(
                    text="CF_COOKIE_EXPIRED: Your Cloudflare cookie has expired. Update 'auth.cookie_string' in hoardcore.toml.",
                    metadata={"source": url, "error": True, "code": "CF_COOKIE_EXPIRED"}
                )], {"error": "CF_COOKIE_EXPIRED"}
            elif error_msg == "FETCH_FAILED":
                return [Chunk(
                    text=f"Network error: All strategies failed for {url}.",
                    metadata={"source": url, "error": True, "status": "network_blocked"}
                )], {"error": "FETCH_FAILED"}
            raise

        # Sniff-first routing: PDF magic beats the declared type (legs
        # already return sniffed PDFs as binary; a plugin/stub fetcher may
        # still hand us text/plain + PDF bytes, or worse, decoded text).
        _sniff_data = binary or (text.encode("utf-8", "ignore")
                                 if text else b"")
        _is_pdf, _has_eof = (_pdf_sniff(_sniff_data) if _sniff_data
                             else (False, False))
        _declared_ct = content_type
        if _is_pdf:
            content_type = 'application/pdf'
            if binary is None and text:
                binary = _sniff_data
                text = None

        # Binary persistence is deferred until every refusal gate below has
        # passed, so refused responses never leave orphaned files on disk.
        binary_path = None

        # parsers.enable_pdf/docx/epub gates: a disabled
        # parser turns the document into junk instead of parsing it anyway.
        kind = {'application/pdf': 'pdf',
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
                'application/epub+zip': 'epub'}.get(content_type)
        if kind and not self._parser_enabled(kind):
            logger.warning(f"Skipping index of {url} (parsers.enable_{kind}=false).")
            return [Chunk(text="", metadata={
                "source": url, "junk": True,
                "junk_reason": f"parser_disabled:{kind}"})], {
                "junk": True, "junk_reason": f"parser_disabled:{kind}"}

        # A body delivered alongside a 4xx/5xx status is an error page, not
        # content — refusing it keeps soft-404 bodies out of the vault.
        if status is not None and status >= 400:
            logger.warning(f"Skipping index of {url} (http_error_status={status}).")
            return [Chunk(
                text="",
                metadata={"source": url, "junk": True,
                          "junk_reason": f"http_error_status={status}"}
            )], {"junk": True, "junk_reason": f"http_error_status={status}"}

        # Truncated PDF (magic present, EOF marker missing): a distinct,
        # retryable failure — never silently parse the partial stream or
        # collapse it into generic empty_extraction junk.
        if _is_pdf and not _has_eof:
            logger.warning(
                f"Skipping index of {url} (truncated_pdf: missing EOF marker).")
            return [Chunk(
                text=f"Truncated PDF (missing EOF marker): {url}",
                metadata={"source": url, "error": True,
                          "code": "truncated_pdf"})], {"error": "truncated_pdf"}

        # Parse document
        markdown = ""
        parser_meta: dict[str, Any] = {"content_type": content_type}
        parser_meta["ctype_declared"] = _declared_ct
        parser_meta["body_bytes"] = len(_sniff_data)
        parser_meta["kind_sniffed"] = "pdf" if _is_pdf else None
        if _is_pdf:
            parser_meta["pdf_has_eof"] = _has_eof
        if extra_meta:
            parser_meta.update(extra_meta)

        if ('text/html' in content_type
                or 'application/xhtml+xml' in content_type
                or 'text/plain' in content_type):
            # xhtml+xml used to fall through to parse_binary -> binary_as_text,
            # indexing raw markup; it is HTML and takes the cleaning pipeline.
            if text is None and binary:
                text = binary.decode('utf-8', errors='ignore')
            if text:
                markdown, html_meta = await self.parser.clean_html(text, url)
                parser_meta.update(html_meta)
                parser_meta['source_type'] = 'html'
        elif binary:
            markdown, bin_meta = await self.parser.parse_binary(
                content_type, binary,
                getattr(self.fetcher, "_max_body_bytes", 20_000_000))
            parser_meta.update(bin_meta)
            parser_meta['source_type'] = 'binary'

        if not markdown:
            markdown = "[No extractable content found]"

        # Quality assessment
        original_len = len(text) if text else (len(binary) if binary else 1)
        quality_score = len(markdown) / max(original_len, 1)
        parser_meta['quality_score'] = min(quality_score, 1.0)
        parser_meta['quality_label'] = 'high' if quality_score > 0.3 else ('medium' if quality_score > 0.1 else 'low')

        # Junk detection: refuse to persist boilerplate / empty extraction.
        # These otherwise pollute the FTS vault with garbage that drowns real results.
        junk_reason = self._detect_junk(markdown, quality_score)
        if junk_reason == "empty_extraction":
            # Name the actual failure instead of the generic bucket: an
            # HTML shell served for a .pdf URL, or a parser error.
            if (urlparse(url).path.lower().endswith(".pdf")
                    and "text" in _declared_ct):
                junk_reason = "html_for_pdf"
            elif parser_meta.get("error"):
                junk_reason = f"parse_failed:{str(parser_meta['error'])[:60]}"
        if junk_reason:
            logger.warning(f"Skipping index of {url} (junk: {junk_reason}).")
            return [Chunk(
                text=markdown,
                metadata={
                    "source": url,
                    "header_path": "",
                    "junk": True,
                    "junk_reason": junk_reason,
                    "quality_score": parser_meta['quality_score'],
                    "parser": parser_meta.get('parser', 'unknown')
                }
            )], {**parser_meta, "junk": True, "junk_reason": junk_reason}

        # Persist the binary only for accepted content, after status,
        # truncated-PDF and junk refusal gates have all passed.
        if binary and self.save_binary and content_type not in ['text/html', 'text/plain']:
            binary_path = self.vault.save_binary(url, content_type, binary)
            parser_meta['binary_path'] = binary_path

        # Chunk
        chunks = await self.chunker.chunk(markdown, url, parser_meta)
        if extra_meta:
            # Front stamps (SIEGE) ride on EVERY stored chunk, so recall and
            # the bridge scan can group evidence by front.
            for c in chunks:
                c.metadata.update(extra_meta)

        # Save extracted text to disk
        self.vault.save_extracted_text(url, markdown, chunks, parser_meta)

        # Route through the parallel pipeline when enabled (large batches only).
        self.vault.ingest_chunks_parallel(url, chunks, parser_meta)

        return chunks, parser_meta

    @staticmethod
    def _binary_ratio(text: str) -> float:
        """Fraction of *text* that is neither printable nor whitespace.

        Decoded binary (a JPEG's EXIF header, a PNG chunk, a font table) decodes
        "successfully" with errors='ignore' into a string that is mostly control
        bytes. Every existing junk heuristic misses it because the quality ratio
        compares garbage to garbage and lands near 1.0. Character-class
        composition is the reliable signal: real prose — Latin or CJK — is
        almost entirely printable, while binary is not.
        """
        if not text:
            return 0.0
        bad = sum(1 for ch in text if not (ch.isprintable() or ch.isspace()))
        return bad / len(text)

    @staticmethod
    def _detect_junk(markdown: str, quality_score: float) -> str | None:
        """Return a reason string if extraction is boilerplate/empty, else None."""
        stripped = markdown.strip()

        # Explicit empty-marker produced by the parser pipeline.
        if not stripped or "[No extractable content found]" in stripped:
            return "empty_extraction"

        # Decoded binary, not text. Checked on a bounded sample for speed, and
        # on the whole body when it is small. A 10% control-char share is far
        # above any real document (prose and code sit well under 1%) and far
        # below any binary payload (typically 50%+).
        probe = stripped[:4000]
        if HoardCore._binary_ratio(probe) > 0.10:
            return "binary_as_text"

        # Generic block/redirect/captcha/consent pages masquerade as real content.
        boilerplate = [
            "Please click", "if you are not redirected",
            "are you having trouble accessing", "click here",
            "enable javascript", "robot check", "verify you are human",
            "cloudflare", "not a robot", "access denied",
            "the page you are looking for", "we couldn't find the page",
            "bad gateway", "404 not found", "the requested url was not found",
            # login / consent walls (extraction sees only the sign-in chrome)
            "agree & join", "new to linkedin", "join now", "create new account",
            "forgot your password", "log in to see", "sign in",
            "your web browser is not fully supported",
            "instagram from meta", "meta pay",
            "email o telepono", "mag-sign up", "mag-log in",
            "patakaran sa privacy", "log ng aktibidad",
        ]
        lower = stripped.lower()
        matched = [b for b in boilerplate if b in lower]
        # Very short extracted body is almost always a mis-hit.
        if quality_score < 0.02 and len(stripped) < 60:
            return "near_empty_extraction"

        # Transport-layer error bodies rendered at HTTP 200 (observed live:
        # Chromium/FlareSolverr stubs like "This page isn't working — HTTP
        # ERROR 429" and timed-out connection shells). These defeat the
        # quality_ratio heuristics because tiny body / tiny raw ≈ 1.0, so an
        # explicit marker check is the only reliable refusal. Length-bounded
        # so a legit article *quoting* an error string is never refused.
        transport_markers = (
            "this page isn't working", "this page isn’t working",
            "http error ", "took too long to respond",
            "err_timed_out", "err_connection_", "err_name_not_resolved",
            "gateway time-out", "service unavailable", "too many requests",
            "rate limited", "unexpected token", "failed to fetch",
        )
        if len(stripped) < 1200 and any(mk in lower for mk in transport_markers):
            return "transport_error"

        # One substring hit on a page with room to breathe can be a legit
        # short how-to that merely says "sign in" once; require a second
        # marker — or a tiny shell (<200 chars), which is chrome even with
        # a single marker — before refusing the page.
        if matched and len(stripped) < 600 and (
                len(matched) >= 2 or len(stripped) < 200):
            return f"boilerplate:{matched[0]}"

        # A low-quality flat list (e.g. a site's language-picker while logged
        # out) has no prose at all: many short lines, no sentence-like line.
        if quality_score < 0.15 and 60 <= len(stripped) < 4000:
            lines = [ln for ln in stripped.splitlines() if ln.strip()]
            if (len(lines) >= 12
                    and all(len(ln.split()) <= 3 for ln in lines)):
                return "chrome_shell:flat_list"

        # Some failures leave a low-score body that is still real (PDF ratio is naturally low);
        # rely on structural signals above, not raw length ratio alone.
        return None

    async def _scrape_single(self, url: str, strategy: str, force_refresh: bool) -> list[Chunk]:
        """Scrape a single URL."""
        chunks, meta = await self._process_document(url, strategy, force_refresh)
        # Per-URL ingest report, same shape _ingest_many publishes: the CLI
        # exit gate keys on last_ingest_report, so a failed single scrape
        # never exits 0.
        if meta.get('cached'):
            entry: dict[str, Any] = {"status": "cached", "chunks": None}
        elif meta.get('junk'):
            entry = {"status": "skipped_junk",
                     "reason": str(meta.get('junk_reason') or 'junk')}
        elif meta.get('error') or (chunks and chunks[0].metadata.get('error')):
            entry = {"status": "failed",
                     "reason": str(meta.get('error') or 'fetch_error')}
        else:
            entry = {"status": "ingested", "chunks": len(chunks)}
        self.last_ingest_report = {
            "urls": {url: entry},
            "summary": _summarize_ingest_ledger({url: entry}),
        }
        if meta.get('cached'):
            # Cache hit: the pipeline fetches nothing, so serve the vaulted
            # chunks back to the caller instead of an empty result.
            return self.vault.get_chunks_for_url(url)
        return chunks

    async def _crawl_domain(self, url: str, strategy: str, force_refresh: bool) -> list[Chunk]:
        """Crawl an entire domain using sitemap."""
        all_chunks = []
        discovered_urls = await self.crawler.discover_urls(url)

        if not discovered_urls:
            logger.warning(f"No URLs discovered for {url}. Falling back to single scrape.")
            return await self._scrape_single(url, strategy, force_refresh)

        logger.info(f"Discovered {len(discovered_urls)} URLs for crawling.")

        # Load robots.txt rules once for this origin, then gate every target.
        await self.crawler.fetch_robots_rules(url)

        # Use semaphore to limit parallel workers
        max_workers = max(1, self.config.get('crawler.parallel_workers', 5))
        semaphore = asyncio.Semaphore(max_workers)
        crawl_ledger: dict[str, str] = {}

        async def _crawl_one(single_url: str) -> list[Chunk]:
            async with semaphore:
                if not self.crawler.allowed(single_url):
                    logger.warning(f"crawl: robots.txt disallows {single_url}; skipping.")
                    crawl_ledger[single_url] = "robots_disallowed"
                    return []
                try:
                    chunks, meta = await self._process_document(single_url, strategy, force_refresh)
                    if meta.get('cached'):
                        # Cache hit: the pipeline fetched nothing, so serve the
                        # vaulted chunks back to the caller instead of
                        # silently reporting zero content for the URL.
                        cached = self.vault.get_chunks_for_url(single_url)
                        all_chunks.extend(cached)
                        crawl_ledger[single_url] = "cached"
                        return cached
                    if meta.get('junk'):
                        # A URL that resolved but yielded no content. Tracked so
                        # a crawl that "succeeded" while capturing nothing is
                        # reported as such instead of exiting 0 (the sitemap
                        # -index trap: child sitemaps fetched as pages, rejected
                        # as junk, crawl reported green).
                        crawl_ledger[single_url] = str(
                            meta.get('junk_reason') or 'junk')
                        return []
                    if chunks and not chunks[0].metadata.get('error'):
                        all_chunks.extend(chunks)
                        crawl_ledger[single_url] = "ok"
                        return chunks
                    crawl_ledger[single_url] = "empty"
                    return chunks
                except Exception as e:
                    logger.error(f"Failed to crawl {single_url}: {e}")
                    if str(e) == "SSRF_BLOCKED":
                        crawl_ledger[single_url] = "ssrf_blocked"
                    else:
                        crawl_ledger[single_url] = f"error:{e}"
                    return []

        tasks = [_crawl_one(u) for u in discovered_urls]
        await asyncio.gather(*tasks, return_exceptions=True)

        # Zero-content crawl is a FAILURE, not a quiet success. A crawl that
        # fetched N URLs and kept none of them almost always means the URL
        # discovery layer went wrong (sitemap index not recursed, all pages
        # junk, robots disallowing everything) — never report that as a pass.
        if discovered_urls and not all_chunks:
            reasons: dict[str, int] = {}
            for state in crawl_ledger.values():
                reasons[state] = reasons.get(state, 0) + 1
            logger.error(
                "Crawl produced NO content: %d URL(s) discovered, 0 indexed. "
                "Outcomes: %s. If every URL is a .xml or a sub-sitemap, the "
                "site serves a sitemap INDEX — check the crawl log for "
                "'is a sitemap index' lines.",
                len(discovered_urls), reasons or "(none recorded)",
            )
        else:
            logger.info(
                "Crawl complete: %d/%d URL(s) contributed content.",
                sum(1 for s in crawl_ledger.values() if s == "ok"),
                len(discovered_urls),
            )

        # Publish the same per-URL ingest report shape _ingest_many uses, so
        # the CLI exit gate can fail a zero-content crawl (and pass a partial
        # one) instead of falling through to exit 0.
        report_urls: dict[str, dict[str, Any]] = {}
        for u, state in crawl_ledger.items():
            if state == "ok":
                report_urls[u] = {"status": "ingested", "chunks": None}
            elif state == "cached":
                report_urls[u] = {"status": "cached", "chunks": None}
            elif state == "ssrf_blocked":
                report_urls[u] = {"status": "failed", "reason": "SSRF_BLOCKED",
                                  "security_refusal": True}
            elif state == "empty" or state.startswith("error:"):
                report_urls[u] = {"status": "failed", "reason": state}
            else:  # robots_disallowed and junk_reason verdicts
                report_urls[u] = {"status": "skipped_junk", "reason": state}
        self.last_ingest_report = {
            "urls": report_urls,
            "summary": _summarize_ingest_ledger(report_urls),
            "security_refusal": any(e.get("security_refusal")
                                    for e in report_urls.values()),
        }

        return all_chunks

    async def fetch(
        self,
        url: str,
        action: str = "scrape",
        strategy: str | None = None,
        query: str | None = None,
        force_refresh: bool = False,
        urls: list[str] | None = None,
        max_results: int = 0,
        mode: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        Public entry point.

        Args:
            url: Target URL or domain.
            action: "scrape", "crawl", "search", "ingest", or "discover".
            strategy: "fast", "balanced", or "aggressive".
            query: Required for "search" and "discover" actions.
            force_refresh: Ignore cache and re-fetch.
            urls: An explicit list of URLs to process in parallel, honored for
                "scrape", "crawl", and "ingest" (a placeholder `_` positional is
                never sent to the fetcher).
            max_results: For "discover", how many top results to ingest; for
                "search", the max chunks returned (falls back to config).
            mode: For "search", "fast" (FTS-only) or "hybrid" (vector+RRF). Note
                that with embeddings.fts_fast_path=true (default), "hybrid" can
                still return the FTS fast path when FTS5 alone fills the result
                set (hits tagged retrieval='fts_fast').

        Returns:
            List of dicts with "text" and "metadata" for the LLM.
        """
        if strategy is None:
            strategy = str(self.config.get('network.default_strategy', 'aggressive'))

        # Route actions
        if action == "search":
            if not query:
                return [{
                    "text": "Error: 'query' parameter required for action='search'.",
                    "metadata": {"error": True}
                }]
            limit = (max_results if max_results > 0
                     else self.config.get('indexer.search_limit', 20))
            domain = urlparse(url).netloc or None
            if domain is None and url and url != "_" and "://" not in url:
                # Scheme-less positional domain ("example.com"): urlparse
                # puts it in .path, leaving netloc empty and the search
                # silently unfiltered.
                host = url.split("/")[0].strip()
                if "." in host:
                    domain = host
            hybrid: bool | None = None
            if mode == 'fast':
                hybrid = False
            elif mode == 'hybrid':
                hybrid = True
            chunks = self._search_across_vaults(query, limit, domain=domain,
                                                hybrid=hybrid)
            self.bus.emit("search.completed", query=query,
                          n_results=len(chunks), domain=domain)
            return [c.to_dict() for c in chunks]

        elif action == "ingest":
            # Explicit URL list (comma/whitespace separated). Closes the
            # discovery gap by letting callers feed curated URLs directly.
            if not urls:
                return [{
                    "text": "Error: 'urls' parameter required for action='ingest'.",
                    "metadata": {"error": True}
                }]
            return await self._ingest_many(urls, strategy, force_refresh)

        elif action == "discover":
            # Live web discovery: query -> ranked URLs -> parallel ingest.
            # Closes the discovery gap WITHOUT an API key by going through the
            # same resilient fetch chain (incl. FlareSolverr) as the crawler.
            if not query:
                return [{
                    "text": "Error: 'query' parameter required for action='discover'.",
                    "metadata": {"error": True}
                }]
            return await self._discover_and_ingest(query, max_results, strategy, force_refresh)

        elif action == "crawl":
            if urls:
                return await self._ingest_many(urls, strategy, force_refresh)
            chunks = await self._crawl_domain(url, strategy, force_refresh)
            return [c.to_dict() for c in chunks if not c.metadata.get('error', False)]

        else:  # "scrape" (default)
            if urls:
                return await self._ingest_many(urls, strategy, force_refresh)
            chunks = await self._scrape_single(url, strategy, force_refresh)
            return [c.to_dict() for c in chunks]

    async def _ingest_many(self, urls: list[str], strategy: str, force_refresh: bool,
                           extra_meta: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Process an explicit list of URLs with a bounded-worker pool.

        Progress is streamed to stderr as each URL finishes. A Cloudflare-protected
        batch is slow by nature (every URL costs a serialized solver round-trip),
        so a silent run is indistinguishable from a hang — the caller must be able
        to see it working, and the ETA lets a supervisor decide when to intervene.
        """
        max_workers = max(1, self.config.get('crawler.parallel_workers', 5))
        semaphore = asyncio.Semaphore(max_workers)
        results: list[dict[str, Any]] = []
        ledger: dict[str, dict[str, Any]] = {}
        total = len(urls)
        started = time.time()
        done = 0
        phase = "first"

        def _progress(state: str, target: str, n_chunks: int | None = None) -> None:
            nonlocal done
            extra = f" ({n_chunks} chunks)" if n_chunks else ""
            if phase == "retry":
                # Retries re-report already-counted URLs; counting them again
                # overflowed the counter ([ingest 3/2]).
                print(f"[ingest retry] {state}: {target}{extra}",
                      file=sys.stderr, flush=True)
                return
            done += 1
            elapsed = max(1e-6, time.time() - started)
            rate = done / elapsed
            remaining = max(0, total - done)
            eta = int(remaining / rate) if rate > 0 else 0
            print(f"[ingest {done}/{total}] {state}: {target}{extra} "
                  f"— elapsed {int(elapsed)}s, ~{eta}s left", file=sys.stderr, flush=True)

        async def _ingest_one(target: str) -> None:
            async with semaphore:
                try:
                    chunks, meta = await self._process_document(
                        target, strategy, force_refresh, extra_meta=extra_meta)
                    if meta.get('cached'):
                        # Cache hit: the pipeline fetched nothing, so serve the
                        # vaulted chunks back to the caller instead of
                        # silently reporting zero content for the URL.
                        ledger[target] = {"status": "cached",
                                          "chunks": len(chunks) or None}
                        results.extend(
                            c.to_dict() for c in self.vault.get_chunks_for_url(target)
                        )
                        _progress("cached", target)
                        return
                    if meta.get('error'):
                        ledger[target] = {
                            "status": "failed",
                            "reason": str(meta.get('junk_reason')
                                          or meta.get('error') or 'fetch_error'),
                            # Materialized after the retry sweep so a retried
                            # URL yields ONE error entry (or none, on success),
                            # never a stale error dict beside real chunks.
                            "error_chunk": chunks[-1].to_dict() if chunks else None,
                        }
                        _progress("FAILED", target)
                        return
                    if meta.get('junk'):
                        ledger[target] = {
                            "status": "skipped_junk",
                            "reason": str(meta.get('junk_reason') or 'junk')}
                        _progress("junk", target)
                        return
                    ledger[target] = {"status": "ingested", "chunks": len(chunks)}
                    results.extend(c.to_dict() for c in chunks)
                    _progress("ok", target, len(chunks))
                except Exception as e:
                    logger.error(f"Failed to ingest {target}: {e}")
                    entry: dict[str, Any] = {
                        "status": "failed", "reason": str(e),
                        "error_chunk": {
                            "text": f"Error ingesting {target}: {e}",
                            "metadata": {"source": target, "error": True},
                        },
                    }
                    # Security refusals keep their identity through the batch
                    # so the CLI can exit 2 (documented hard-error code)
                    # instead of flattening them into a generic failure.
                    if str(e) in ("SSRF_BLOCKED", "PREFLIGHT_ERROR"):
                        entry["security_refusal"] = True
                    ledger[target] = entry
                    _progress("FAILED", target)


        await asyncio.gather(*[_ingest_one(u) for u in urls], return_exceptions=True)

        # One bounded retry sweep: transient network failures (FETCH_FAILED,
        # preflight errors) get exactly one second chance before being
        # reported as final. Junk skips are never retried — they are verdicts,
        # not faults.
        retry_targets = [u for u, e in ledger.items()
                         if e.get("status") == "failed"]
        if retry_targets:
            logger.info(f"Retrying {len(retry_targets)} failed ingest URL(s) once.")
            phase = "retry"
            await asyncio.gather(*[_ingest_one(u) for u in retry_targets],
                                 return_exceptions=True)
            for u in retry_targets:
                if ledger[u].get("status") != "failed":
                    ledger[u]["retried"] = True

        # Error chunks are appended once per failed URL, after retries settle.
        for entry in ledger.values():
            if entry.get("status") == "failed" and entry.get("error_chunk"):
                results.append(entry["error_chunk"])

        # Per-URL yield ledger: surfaced by the CLI so silent skips (junk,
        # empty extraction, fetch errors) are visible instead of a lone
        # "Returned N chunks" line.
        self.last_ingest_report = {
            "urls": ledger,
            "summary": _summarize_ingest_ledger(ledger),
            "security_refusal": any(e.get("security_refusal")
                                    for e in ledger.values()),
        }
        return results

    async def _discover_and_ingest(self, query: str, max_results: int,
                                   strategy: str, force_refresh: bool,
                                   extra_meta: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Run a live web search, then ingest the top-ranked URLs.

        Uses the free DuckDuckGo HTML provider through the existing
        fetch chain, so FlareSolverr is applied automatically when a search
        result is anti-bot protected. Returns the ingested chunks.
        """
        cfg_max = self.config.get('discovery.max_results', 10)
        cfg_top = self.config.get('discovery.top_rank', 6)
        # `--limit N` now means "ingest the top N results" (per docs); the
        # search pool only needs to be at least that large, so it never
        # shrinks below the configured default.
        ingest_n = max_results if max_results > 0 else cfg_top
        pool = max(cfg_max, ingest_n)

        results = await self.discovery.search(query, max_results=pool, strategy=strategy)
        if not results:
            self.bus.emit("discovery.completed", query=query, urls=[])
            return [{
                "text": f"No URLs discovered for query: {query!r}.",
                "metadata": {"source": "discovery", "error": True, "query": query}
            }]

        logger.info(f"Discovered {len(results)} URLs for query: {query!r}")
        self.bus.emit("discovery.completed", query=query,
                      urls=[r.url for r in results])

        # Ranked pool: dedupe by URL, drop this run's negative cache
        # (junk/failed verdicts from earlier hunts), demote configured
        # junk-hosts and sequence PDF-path results after plain HTML
        # (PDFs capped in the first wave — a first wave of four PDFs
        # starved fronts in the rice probe). Order is preserved within
        # each group; nothing is excluded outright.
        _neg = getattr(self, "_discovery_negative", None)
        if _neg is None:
            _neg = self._discovery_negative = set()
        _demote_hosts = [h.strip().lower() for h in str(
            self.config.get('discovery.demote_hosts',
                            'researchgate.net') or '').split(',')
            if h.strip()]

        def _demoted(u: str) -> bool:
            _host = (urlparse(u).hostname or "").lower()
            return any(_host == _h or _host.endswith("." + _h)
                       for _h in _demote_hosts)

        def _is_pdf_url(u: str) -> bool:
            return urlparse(u).path.lower().endswith(".pdf")

        _seen: set[str] = set()
        _pool: list[str] = []
        for r in results:
            if r.url not in _seen and r.url not in _neg:
                _seen.add(r.url)
                _pool.append(r.url)
        _plain = [u for u in _pool if not _demoted(u) and not _is_pdf_url(u)]
        _pdfs = [u for u in _pool if _is_pdf_url(u) and not _demoted(u)]
        _dem = [u for u in _pool if _demoted(u)]
        _pdf_cap = (ingest_n + 1) // 2
        ranked = _plain + _pdfs[:_pdf_cap] + _pdfs[_pdf_cap:] + _dem
        targets = ranked[:ingest_n]
        summary = [{
            "text": f"[discovery] top {len(targets)} URLs for {query!r}",
            "metadata": {
                "source": "discovery", "query": query,
                "candidates": [r.__dict__ for r in results]
            }
        }]

        ingested = await self._ingest_many(targets, strategy, force_refresh,
                                           extra_meta=extra_meta)
        if self.last_ingest_report is None:
            # No ledger published (stubbed ingest in tests): the wave
            # accounting below has nothing to key on — first wave stands.
            return summary + ingested
        # Wave backfill: replace failed/junk slots from the ranked pool
        # until ingest_n fresh ingests land (front hunts) or ingest_n
        # served (ingested+cached) land (plain discovery). Cache hits
        # earn no front stamp, so front hunts count fresh ingests only.
        _front_hunt = bool(extra_meta and extra_meta.get("front"))
        _summ0 = ((self.last_ingest_report or {}).get("summary") or {})
        _fresh = int(_summ0.get("ingested", 0) or 0)
        _served = _fresh + int(_summ0.get("cached", 0) or 0)
        for _u, _e in ((self.last_ingest_report or {}).get("urls")
                       or {}).items():
            if _e.get("status") in ("skipped_junk", "failed"):
                _neg.add(_u)
        _idx = len(targets)
        _waves = 0
        while _idx < len(ranked) and _waves < 3:
            _have = _fresh if _front_hunt else _served
            if _have >= ingest_n:
                break
            _next = ranked[_idx:_idx + (ingest_n - _have)]
            if not _next:
                break
            _idx += len(_next)
            _waves += 1
            _rep_before = self.last_ingest_report
            _more = await self._ingest_many(_next, strategy, force_refresh,
                                            extra_meta=extra_meta)
            ingested = ingested + _more
            if self.last_ingest_report is _rep_before:
                break  # stubbed ingest published no new ledger: stop
            _summ2 = ((self.last_ingest_report or {}).get("summary")
                      or {})
            _fresh += int(_summ2.get("ingested", 0) or 0)
            _served += (int(_summ2.get("ingested", 0) or 0)
                        + int(_summ2.get("cached", 0) or 0))
            for _u, _e in ((self.last_ingest_report or {}).get("urls")
                           or {}).items():
                if _e.get("status") in ("skipped_junk", "failed"):
                    _neg.add(_u)
        return summary + ingested



def _summarize_ingest_ledger(ledger: dict[str, dict[str, Any]]) -> dict[str, int]:
    """Count statuses across a per-URL ingest ledger."""
    summary = {"ingested": 0, "cached": 0, "skipped_junk": 0, "failed": 0}
    for entry in ledger.values():
        st = entry.get("status")
        if st in summary:
            summary[st] += 1
    return summary


# =============================================================================
# 12. CLI ENTRYPOINT
# =============================================================================

# --- Python API (module-level helpers) ---

OUTPUT_BRIEF_KEYS = ("ARTIFACT", "AUDIENCE", "DECISION", "FORMAT", "GATES")
OUTPUT_BRIEF_ALIASES = {"TYPE": "ARTIFACT", "OUTPUT": "ARTIFACT", "FOR": "AUDIENCE"}


def parse_output_brief(text: str) -> dict[str, str]:
    """Parse a one-shot output contract into its named fields.

    Accepts ``ARTIFACT: dossier; AUDIENCE: founder; DECISION: choose vendor``
    with semicolons or newlines. Unknown fields are ignored; aliases TYPE and
    OUTPUT map to ARTIFACT, FOR maps to AUDIENCE. The agent still decides
    whether a brief is clear enough; this helper only makes parsing exact.
    """
    brief: dict[str, str] = {}
    for part in re.split(r"[;\n]+", text or ""):
        if ":" not in part:
            continue
        key, value = part.split(":", 1)
        key = key.strip().upper()
        key = OUTPUT_BRIEF_ALIASES.get(key, key)
        if key in OUTPUT_BRIEF_KEYS and value.strip():
            brief[key] = value.strip()
    return brief


def output_brief_missing(brief: dict[str, str],
                         required: tuple[str, ...] = ("ARTIFACT", "AUDIENCE", "DECISION")) -> list[str]:
    """Return required output-contract fields the user has not specified."""
    return [key for key in required if not brief.get(key)]


def citation_list(sources: list[str] | dict[str, str]) -> str:
    """Module-level alias for the artifacts **Source Links / Citations** block.

    Accepts either a list of source URLs or a ``{label: url}`` mapping and
    renders the exact ``[#N] <label> — <url>`` lines every artifact should close
    with (the provenance tags use ``[V#N]``/``[E#N]`` -> ``[#N]``). This makes
    ``hoardcore.citation_list(urls)`` available at module level exactly as
    skill.md documents it, without constructing a manager.
    """
    return HoardCore.citation_list(sources)


def write_artifact(filename: str, content: str) -> str:
    """Module-level convenience for encoding a research deliverable into the
    day-sorted artifacts directory (``hoardcore.write_artifact`` per skill.md).

    Constructs a default HoardCore instance so the vault config (artifacts
    dir, day-sorting) is honored; returns the absolute path written.
    """
    return HoardCore().write_artifact(filename, content)


def organize_artifacts_by_day() -> list[str]:
    """Module-level convenience: move any legacy flat artifacts/ files into
    ``artifacts/YYYY-MM-DD/`` subfolders by mtime (``hoardcore.organize_artifacts_by_day``).
    """
    return HoardCore().organize_artifacts_by_day()

_EXAMPLES = (
    "\nCommon commands (new short form; the legacy form below still works):\n"
    "  hoardcore stats                      # vault summary\n"
    "  hoardcore search 'NLP datasets'      # search the vault\n"
    "  hoardcore research 'how does X work' # one DISCOVER→INGEST→RECALL→EMIT pass\n"
    "  hoardcore verify 'a verbatim claim'  # fact-check against the vault\n"
    "  hoardcore check                      # vault integrity\n"
    "  hoardcore scrape https://example.com # fetch one page\n"
    "\nExamples (supported `_ --action` form, alongside URL --action):\n"
    "  python hoardcore.py https://example.com --action scrape\n"
    "  python hoardcore.py https://docs.python.org --action crawl --strategy aggressive\n"
    "  python hoardcore.py https://arxiv.org/abs/2110.12345.pdf --action scrape\n"
    "  python hoardcore.py https://example.com --action search --query 'machine learning'\n"
    "  python hoardcore.py _ --action ingest --urls 'u1,u2,u3'\n"
    "  python hoardcore.py _ --action scrape --urls 'u1,u2'\n"
    "  python hoardcore.py _ --action discover --query 'negros renewable energy' --limit 5\n"
    "  python hoardcore.py _ --action research --query 'how does bokashi compost' --discover 5 --recall 6\n"
    "  python hoardcore.py _ --action research --query 'negros economy'  # grounding auto-files under artifacts/YYYY-MM-DD/grounding/; pass --out only inside artifacts/<day>/\n"
    "  python hoardcore.py _ --action research --query 'sleep research' --vault sleep\n"
    "  python hoardcore.py _ --action verify --claim 'the Epoch doubling time is 6 months'\n"
    "  python hoardcore.py _ --action verify --claim '500-2000 stars' --hint  # nearest-vault coaching\n"
    "  python hoardcore.py _ --action local --path docs/        # ingest local_inputs/docs/\n"
    "  python hoardcore.py _ --action local --list              # read-only scan of local_inputs/\n"
    "  python hoardcore.py _ --action research --vault career,negros_ai_jobs  # cross-vault read\n"
    "  python hoardcore.py _ --action check   # verify vault integrity\n"
    "  python hoardcore.py _ --action stats   # sources/chunks/vectors summary\n"
    "  python hoardcore.py _ --action export --out vault.jsonl  # JSONL vault dump\n"
    "  python hoardcore.py _ --action search --json --query 'x' # machine-readable\n"
)


_QUICKSTART = (
    "HoardCore - a local research vault for AI agents.\n"
    "\n"
    "Start here:\n"
    "  hoardcore stats                      # is the vault alive?\n"
    "  hoardcore scrape https://example.com # fetch one page into the vault\n"
    "  hoardcore search 'your query'        # find what you stored\n"
    "  hoardcore research 'your question'   # one DISCOVER→INGEST→RECALL→EMIT pass\n"
    "  hoardcore verify 'a claim'           # fact-check a sentence against the vault\n"
    "\n"
    "Run 'hoardcore --help' for all actions and flags.\n"
)

_ACTIONS = ("scrape", "crawl", "ingest", "search", "discover", "research",
            "solve", "verify", "check", "stats", "audit", "lint", "prune",
            "local", "export")

# First positional token of each action in the short form maps to the legacy
# flag that carries its value. Actions with no value need no mapping.
_ACTION_VALUE_FLAG = {
    "ingest": "--urls", "search": "--query", "discover": "--query",
    "research": "--query", "solve": "--query", "verify": "--claim",
    "audit": "--artifact", "lint": "--artifact", "local": "--path",
    "export": "--out",
}
_ACTION_NO_VALUE = {"check", "stats", "prune"}

_ACTION_EXAMPLE = {
    "scrape": "hoardcore scrape https://example.com",
    "crawl": "hoardcore crawl https://example.com",
    "ingest": "hoardcore ingest 'https://a.com,https://b.com'",
    "search": "hoardcore search 'your query'",
    "discover": "hoardcore discover 'your query'",
    "research": "hoardcore research 'your question'",
    "solve": "hoardcore solve 'your hard question'",
    "verify": "hoardcore verify 'a verbatim claim'",
    "audit": "hoardcore audit artifacts/report.md",
    "lint": "hoardcore lint artifacts/report.md",
    "local": "hoardcore local",
    "export": "hoardcore export backup.jsonl",
    "check": "hoardcore check",
    "stats": "hoardcore stats",
    "prune": "hoardcore prune",
}

_ACTION_HELP: dict[str, tuple[str, str, list[str], str]] = {
    "scrape": ("Fetch and index one URL (or an explicit --urls batch).",
               "URL or --urls",
               ["--urls", "--strategy", "--force", "--vault", "--json",
                "--config", "--preview-chars"],
               "0 ingested/cached · 1 nothing retrievable · 2 hard error"),
    "crawl": ("Ingest a whole site via sitemap/robots, or an explicit "
              "--urls batch.",
              "URL or --urls",
              ["--urls", "--strategy", "--force", "--vault", "--json",
               "--config", "--preview-chars"],
              "0 ingested/cached · 1 nothing retrievable · 2 hard error"),
    "ingest": ("Index explicit URLs into the primary vault.",
               "--urls",
               ["--urls", "--strategy", "--force", "--vault", "--json",
                "--config"],
               "0 ingested/cached · 1 nothing retrievable · 2 hard error"),
    "search": ("Query the vault (cross-vault with --vault a,b).",
               "--query",
               ["--query", "--mode", "--limit", "--vault", "--json",
                "--config"],
               "0 always (empty result is legal; read chunks)"),
    "discover": ("Live web search, then ingest top results (primary only).",
                 "--query",
                 ["--query", "--limit", "--strategy", "--vault", "--json",
                  "--config"],
                 "0 ≥1 ingested/cached · 1 zero results · 2 hard error"),
    "research": ("One DISCOVER→INGEST→RECALL→EMIT pass writing a "
                 "grounding file.",
                 "--query",
                 ["--query", "--discover", "--recall", "--out", "--vault",
                  "--no-answer-first", "--keep-low", "--strategy", "--json",
                  "--config"],
                 "0 grounding written · 1 nothing retrieved · 2 usage/hard error"),
    "solve": ("SIEGE Protocol: decomposed fronts hunted per pass; "
              "Attack Dossier out.",
              "--query",
              ["--query", "--fronts", "--passes", "--discover", "--recall",
               "--out", "--vault", "--no-answer-first", "--keep-low",
               "--strategy", "--json", "--config"],
              "0 all fronts saturated · 1 dossier with open fronts · 2 hard error"),
    "verify": ("Machine-check a claim verbatim against the vault(s).",
               "--claim / --claim-file / --claim-list",
               ["--claim", "--claim-file", "--claim-list", "--hint",
                "--recall", "--vault", "--json", "--config"],
               "0 VERIFIED · 1 PARTIAL · 2 UNVERIFIED/usage"),
    "check": ("Three-phase vault integrity check (counts, hashes, dims).",
              "—",
              ["--migrate", "--vault", "--json", "--config"],
              "0 pass · 1 fail"),
    "stats": ("Vault summary + confidence probe.",
              "—",
              ["--vault", "--json", "--config"],
              "0"),
    "audit": ("Audit an artifact's [V#N] chain: verbatim, mapped, "
              "ingested, in-source.",
              "--artifact",
              ["--artifact", "--vault", "--json", "--config"],
              "0 clean · 1 partial · 2 unverified/unmapped/zero claims"),
    "lint": ("Static pre-audit authoring checks (no vault queries).",
             "--artifact",
             ["--artifact", "--strict", "--json", "--config"],
             "0 clean · 1 strict warnings · 2 errors/usage"),
    "prune": ("Detect and optionally delete transport-error ghost sources "
              "(primary vault only).",
              "— (auto-detect) or --urls",
              ["--apply", "--urls", "--vault", "--json", "--config"],
              "0"),
    "local": ("Ingest files from storage.local_dir (no network).",
              "— (whole dir) or --path",
              ["--path", "--list", "--force", "--vault", "--json",
               "--config"],
              "0 ok · 2 per-file errors"),
    "export": ("Stream every vault chunk as JSONL (portability/backup).",
               "—",
               ["--out", "--vault", "--config"],
               "0"),
}

def _action_help_text(action: str | None) -> str:
    """Per-action help (interception layer over the one flat parser):
    global help for None/unknown, else purpose/required/own flags/exits."""
    parser = _build_parser()
    if action is None or action not in _ACTION_HELP:
        return parser.format_help()
    purpose, required, flags, exits = _ACTION_HELP[action]
    flag_help: dict[str, str] = {}
    for _act in parser._actions:
        for _opt in _act.option_strings:
            flag_help[_opt] = (_act.help or "").split("\n")[0]
    lines = [f"HoardCore — {action}", "", purpose,
             f"Required: {required}", "", "Flags:"]
    for _f in flags:
        lines.append(f"  {_f}  {flag_help.get(_f, '')}")
    lines += ["", f"Exit codes: {exits}",
              f"Example: {_ACTION_EXAMPLE.get(action, 'hoardcore --help')}"]
    return "\n".join(lines) + "\n"


class _CliExit(Exception):
    """Internal unwind for CLI exit codes: handlers raise, main()
    translates to sys.exit exactly once (single exit translator)."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def _cli_fail(args: argparse.Namespace, message: str,
              payload: dict[str, Any]) -> NoReturn:
    """Exit 2 on an agent-facing error path. Under --json, stdout carries
    exactly one JSON document (`action`/`error` + the action's own
    error-shaped payload) — never a prose-only gap where a machine
    consumer expects a document; otherwise the human stderr line."""
    if getattr(args, "json", False):
        print(json.dumps({"action": getattr(args, "action", None),
                          "error": message, **payload},
                         ensure_ascii=False))
    else:
        print(f"  ⚠️  {message}", file=sys.stderr)
    raise _CliExit(2)


def _verdict_exit(verdict: str) -> int:
    """CI exit code for a single verify verdict."""
    return 0 if verdict == "verified" else (1 if verdict == "partial" else 2)


def _tally_exit(tally: dict[str, int]) -> int:
    """CI exit code for a batch verify: worst verdict wins."""
    return 2 if tally["unverified"] else (1 if tally["partial"] else 0)


def _lint_exit(counts: dict[str, int], strict: bool) -> int:
    """CI exit code for lint: errors are 2, strict warnings are 1."""
    return 2 if counts.get("error") else (1 if strict and counts.get("warning") else 0)


def _audit_exit(counts: dict[str, int], bad_map: bool) -> int:
    """CI exit code for audit: citation-mapping failures are hard errors."""
    return 2 if (counts["unverified"] or bad_map) else (1 if counts["partial"] else 0)


def _usage_error(message: str, example: str, json_mode: bool = False,
                 action_name: str | None = None) -> NoReturn:
    """One consistent, actionable usage error (exit 2, no traceback).

    Under --json the ONLY stdout content is one JSON document (agents
    parse stdout programmatically; a prose-only error path breaks the
    contract), otherwise the human stderr lines."""
    if json_mode:
        print(json.dumps({"action": action_name, "error": message,
                          "try": example, "exit": 2}, ensure_ascii=False))
    else:
        print(f"  ⚠️  {message}", file=sys.stderr)
        print(f"  Try: {example}", file=sys.stderr)
    raise _CliExit(2)


_VALUED_FLAGS: set[str] | None = None


def _parser_valued_flags() -> set[str]:
    """Derive all value-taking CLI options from the parser (single source)."""
    global _VALUED_FLAGS
    if _VALUED_FLAGS is None:
        valued: set[str] = set()
        for act in _build_parser()._actions:
            if act.option_strings and act.nargs != 0 \
                    and not isinstance(act, argparse.BooleanOptionalAction):
                valued.update(act.option_strings)
        _VALUED_FLAGS = valued
    return _VALUED_FLAGS


def _first_positional_index(tokens: list[str], valued_flags: set[str]) -> int | None:
    """Index of the first positional token, skipping flags and their values."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in valued_flags:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return i
    return None


def _normalize_argv(argv: list[str]) -> list[str]:
    """Translate friendly action-first commands into the legacy parser shape.

    `hoardcore stats` -> `hoardcore _ --action stats`; `hoardcore search q`
    -> `hoardcore _ --action search --query q`. Supported legacy invocations (URL first,
    `_` placeholder, or `--action` anywhere) pass through untouched, so every
    existing script and the agent contract in skill.md keep working.
    """
    if not argv:
        return []
    # Flag-first globals (`hoardcore --json stats`, `--vault x search q`):
    # recognize every parser-valued flag before locating the action token.
    valued_flags = _parser_valued_flags()
    _expect_value = False
    _action_at: int | None = None
    for _i, _tok in enumerate(argv):
        if _expect_value:
            _expect_value = False
            continue
        if _tok in valued_flags:
            _expect_value = True
            continue
        if _tok.startswith("-"):
            continue
        if _tok.lower() in _ACTIONS:
            _action_at = _i
        break
    if _action_at:
        argv = [argv[_action_at]] + argv[:_action_at] + argv[_action_at + 1:]
    first = argv[0]
    if first.lower() == "help":
        _rest = list(argv[1:])
        if _rest and _rest[0].lower() in _ACTIONS:
            return ["_", "--action", _rest[0].lower(), "--help", *_rest[1:]]
        if _rest and not _rest[0].startswith("-"):
            _usage_error(f"unknown help topic {_rest[0]!r}",
                         "hoardcore --help",
                         json_mode="--json" in argv, action_name="unknown")
        return ["--help", *_rest]
    # URLs, domains, the '_' placeholder and flags are all legacy forms.
    if first == "_" or first.startswith("-") or "/" in first or "." in first:
        return list(argv)
    action = first.lower()
    if action not in _ACTIONS:
        guess = difflib.get_close_matches(action, _ACTIONS, n=1, cutoff=0.6)
        hint = f" (did you mean '{guess[0]}'?)" if guess else ""
        _usage_error(f"unknown command {first!r}{hint}", "hoardcore --help",
                     json_mode="--json" in argv, action_name="unknown")
    rest = list(argv[1:])
    if action in ("scrape", "crawl"):
        # An optional URL may follow the command; flags may come first.
        url_pos = _first_positional_index(rest, valued_flags)
        if url_pos is not None:
            return [rest.pop(url_pos), "--action", action, *rest]
        return ["_", "--action", action, *rest]
    value_pos = _first_positional_index(rest, valued_flags)
    if action in _ACTION_NO_VALUE:
        if value_pos is not None:
            _usage_error(
                f"action {action!r} takes no positional argument "
                f"{rest[value_pos]!r}",
                _ACTION_EXAMPLE.get(action, "hoardcore --help"),
                json_mode="--json" in argv, action_name=action)
        return ["_", "--action", action, *rest]
    # Collect the action's positional value even when flags precede or
    # interleave with it (`--json search "q"`, `search --vault v "q"`).
    value: list[str] = []
    tail: list[str] = []
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok in valued_flags:
            tail.extend(rest[i:i + 2])
            i += 2
            continue
        if tok.startswith("-"):
            tail.append(tok)
            i += 1
            continue
        value.append(tok)
        i += 1
        while i < len(rest) and not rest[i].startswith("-"):
            value.append(rest[i])
            i += 1
    out = ["_", "--action", action]
    if value:
        out += [_ACTION_VALUE_FLAG[action], " ".join(value)]
    return out + tail


def _slice_skill_text(text: str, names: list[str]) -> tuple[str | None, str | None]:
    """Slice skill.md by section names (slugs or unique slug tokens).

    Always includes the frontmatter and the Expected Behaviors section;
    requested sections follow in document order, de-duplicated, each with
    its subtree (until a heading of equal/higher level). Returns
    (text, None) or (None, first_unknown_name)."""
    lines = text.splitlines(True)
    heads: list[tuple[int, int, str]] = []
    for i, ln in enumerate(lines):
        m = re.match(r"^(#{1,6})\s+(.*\S)\s*$", ln)
        if m:
            heads.append((i, len(m.group(1)), m.group(2).strip()))

    def _slug(title: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")

    wanted: set[int] = set()
    for name in names:
        n = name.strip().lower()
        hits = [idx for idx, (_i, _lvl, title) in enumerate(heads)
                if _slug(title) == n or _slug(title).startswith(n + "-")
                or n in _slug(title).split("-")]
        if not hits:
            return None, name
        wanted.update(hits)
    for idx, (_i, _lvl, title) in enumerate(heads):
        if "expected behaviors" in title.lower():
            wanted.add(idx)
            break
    out: list[str] = []
    first_head = heads[0][0] if heads else len(lines)
    out.extend(lines[:first_head])
    for idx in sorted(wanted):
        li, lvl, _title = heads[idx]
        end = len(lines)
        j = idx + 1
        while j < len(heads):
            if heads[j][1] <= lvl:
                end = heads[j][0]
                break
            j += 1
            end = heads[j][0] if j < len(heads) else len(lines)
        out.extend(lines[li:end])
    return "".join(out), None


def _build_parser() -> argparse.ArgumentParser:
    """Argument parser for the hoardcore CLI: typed, --help, no silent
    typo tolerance. `url` is positional so legacy `hoardcore.py <URL>` calls,
    and the `_` placeholder for vault-only actions, keep working verbatim."""
    parser = argparse.ArgumentParser(
        prog="hoardcore",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_EXAMPLES,
        # Reject prefix abbreviations so a typo like `--recal` fails loudly
        # instead of silently matching --recall.
        allow_abbrev=False,
    )
    parser.add_argument(
        "url", nargs="?", default="_",
        help="Target URL or domain, or '_' for vault-only actions.",
    )
    parser.add_argument(
        "--action", choices=["scrape", "crawl", "search", "ingest",
                             "discover", "research", "solve", "verify", "check",
                             "stats", "audit", "lint", "prune",
                             "local", "export"],
        default="scrape", help="Action to run (default: scrape).",
    )
    parser.add_argument(
        "--strategy", choices=["fast", "balanced", "aggressive"], default=None,
        help="Fetch strategy (default: network.default_strategy).",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="With --action prune: actually delete (default is dry-run).",
    )
    parser.add_argument(
        "--strict", action="store_true",
        help="With --action lint: escalate warnings to failures.",
    )
    parser.add_argument(
        "--preview-chars", type=int, default=300, metavar="N",
        help="Characters shown per chunk in the CLI preview (0 = full text; "
             "default: 300).",
    )
    parser.add_argument(
        "--query", default=None, help="Search/research query."
    )
    parser.add_argument(
        "--claim", default=None,
        help="Claim to verify verbatim against the vault. Exact phrasing "
             "(typographic variants like en/em dashes and curly quotes are "
             "folded, but '%%' vs 'percent' are NOT). In shells, escape '$' as "
             "\\$ (bash expands $13 to empty) or use --claim-file.",
    )
    parser.add_argument(
        "--hint", action="store_true",
        help="With --action verify on a denied claim: print the nearest vault "
             "phrase so the claim can be reworded to the source's own words.",
    )
    parser.add_argument("--discover", type=int, default=None,
                        help="Sources to discover+ingest for research (0 = recall-only); sources per front for solve.")
    parser.add_argument("--recall", type=int, default=6,
                        help="Chunks to recall for research/solve; candidate depth for verify --hint.")
    parser.add_argument("--out", default=None, dest="out_path",
                        help="Artifact output path for research; with --action "
                             "export, the JSONL file to write (default: stdout).")
    parser.add_argument(
        "--json", action="store_true",
        help="Print machine-readable JSON instead of human output: one JSON "
             "document on stdout for JSON actions (search/scrape/crawl/ingest/"
             "discover, stats, verify, audit, lint, check, research, solve, "
             "prune, local); export streams JSONL by default. Error paths "
             "also emit one JSON error document; progress goes to stderr. "
             "Exit codes unchanged.",
    )
    parser.add_argument("--print-skill", action="store_true",
                        help="Print the agent operating manual (skill.md) "
                             "shipped with the package and exit.")
    parser.add_argument("--skill-section", action="append", default=None,
                        dest="skill_sections", metavar="NAME",
                        help="With --print-skill: print only the named "
                             "manual section(s) (slug or slug token, "
                             "repeatable). Frontmatter and Expected "
                             "Behaviors are always included.")
    parser.add_argument("--force", action="store_true",
                        help="Bypass the cache, re-fetch, and bypass local content-hash freshness.")
    parser.add_argument("--path", default=None, dest="local_path",
                        help="With --action local: relative path (file or "
                             "directory) inside storage.local_dir to process; "
                             "defaults to the whole local_dir.")
    parser.add_argument("--list", action="store_true", dest="list_only",
                        help="With --action local: list supported files under "
                             "--path without ingesting them.")
    parser.add_argument("--urls", default=None,
                        help="Comma/space-separated URL list for scrape/crawl/ingest/prune.")
    parser.add_argument("--limit", type=int, default=0,
                        help="Top results to ingest for discover; max chunks "
                             "for search. 0 = use the configured default "
                             "(NOT unlimited).")
    parser.add_argument("--vault", default=None, dest="vault_name",
                        help="Per-topic vault name, or comma list 'a,b,c': "
                             "the first is the write primary; the rest are "
                             "read-only companions fused for search/verify/"
                             "audit/hint/recall. Prune and check affect the "
                             "primary vault only.")
    parser.add_argument("--config", default=None, metavar="PATH",
                        help="Explicit config file (default: ./hoardcore.toml "
                             "or $HOARDCORE_CONFIG). A missing explicit "
                             "file is an error, never auto-created; "
                             "relative storage paths resolve against its "
                             "directory.")
    parser.add_argument("--migrate", action="store_true",
                        help="With --action check: rebuild vault at configured storage.page_size.")
    parser.add_argument("--mode", choices=["fast", "hybrid"], default=None,
                        help="Force search mode (FTS-only vs vector+RRF; hybrid may use the "
                              "fts_fast_path shortcut).")
    parser.add_argument(
        "--parallel", action=argparse.BooleanOptionalAction, default=None,
        help="Override threaded ingest for this run (on/off). Engages the "
             "parallel reader->embed->write pipeline for batches of 8+ chunks. "
             "Defaults to config indexer.parallel (true).",
    )
    parser.add_argument("--no-answer-first", action="store_true",
                        help="With --action research/solve: always run live "
                             "DISCOVER, even if the existing vault already has "
                             "a high-confidence answer.")
    parser.add_argument("--fronts", default=None,
                        help="With --action solve: semicolon-separated attack "
                             "fronts (sub-questions), e.g. \"mechanisms of X; "
                             "known barriers to X; benchmarks for X\". Omit to "
                             "use the configured [solve] facets.")
    parser.add_argument("--passes", type=int, default=None,
                        help="With --action solve: siege passes (each pass "
                             "re-hunts only unsaturated fronts). Default: "
                             "solve.passes (2).")
    parser.add_argument("--log-level", choices=["debug", "info", "warning",
                                                "error"], default=None,
                        help="Override the log verbosity for this run "
                             "(default: info).")
    parser.add_argument("--keep-low", action="store_true",
                        help="With --action research/solve: retain low-confidence hits "
                             "in the grounding context (skip filter_low) — for "
                             "exhaustive/deep hunts that want the full evidence tail.")
    parser.add_argument("--claim-file", default=None,
                        help="With --action verify: read the claim from this file "
                             "instead of --claim. Keeps characters like '$' intact "
                             "(bash would otherwise expand '$13' to empty).")
    parser.add_argument("--claim-list", default=None,
                        help="With --action verify: a file of claims, one per line "
                             "(blank and '#' lines skipped). Verifies each and prints "
                             "an aggregate citation-accuracy percentage. Mutually "
                             "exclusive with --claim/--claim-file.")
    parser.add_argument("--artifact", default=None,
                        help="With --action audit/lint: path to a synthesis artifact (.md). "
                             "Parses every [V#N] tag, verifies each claim verbatim "
                             "against the vault, checks that N maps to a Source Link, "
                             "and that the cited source itself contains the quoted claim.")
    return parser


async def _close_live_fetchers() -> None:
    """Release every live fetcher's network resources.

    Runs once per CLI exit (main()'s finally): destroys any reused
    FlareSolverr browser session (server-side headless Chromium that would
    otherwise bloat the container after the run) and closes shared aiohttp
    sessions. Idempotent; safe on empty registries and dead fetchers."""
    for fetcher in list(_LIVE_FETCHERS):
        with suppress(Exception):
            await fetcher.aclose()


async def main(argv: list[str] | None = None) -> None:
    """CLI entry point.

    Wraps the implementation in a safety net: any unexpected exception exits
    cleanly with a short message and code 2 instead of dumping a raw traceback
    (only KeyboardInterrupt and deliberate SystemExit pass through).
    """
    effective_argv = list(argv) if argv is not None else list(sys.argv[1:])
    try:
        await _main_impl(effective_argv)
    except KeyboardInterrupt:
        print("\n  ⚠️  interrupted", file=sys.stderr)
        sys.exit(130)
    except _CliExit as _cli_exit:
        sys.exit(_cli_exit.code)
    except SystemExit:
        raise
    except BrokenPipeError:
        # Downstream closed the pipe (e.g. `export | head -1`): the consumer
        # got what it wanted; not an error and not a traceback.
        with suppress(Exception):
            sys.stdout.close()
        sys.exit(0)
    except Exception as e:
        logger.exception("Unhandled error during %s", " ".join(effective_argv))
        if "--json" in effective_argv:
            # The --json contract covers error paths too: stdout must carry
            # exactly one JSON document even for an unhandled vault/model error.
            try:
                norm = _normalize_argv(effective_argv)
                action_name = next((t for t in norm if t in _ACTIONS), None)
            except Exception:
                action_name = None
            print(json.dumps({"action": action_name, "error": str(e),
                              "exit": 2}, ensure_ascii=False))
        else:
            print(f"  ⚠️  unexpected error: {e}", file=sys.stderr)
            print("  (run with --action check to inspect vault integrity; see "
                  "hoardcore_data/*/vault.db for details)", file=sys.stderr)
        sys.exit(2)
    finally:
        # Guaranteed release on EVERY exit path: destroy reused FlareSolverr
        # browser sessions (server-side, they outlive this process) and close
        # shared aiohttp sessions (SystemExit passes through).
        await _close_live_fetchers()


async def _action_research(args: argparse.Namespace,
                           scraper: HoardCore) -> None:
    """Run one DISCOVER→INGEST→RECALL→EMIT research pass and write grounding."""

    if not args.query:
        print("  ⚠️  --query required for --action research", file=sys.stderr)
        raise _CliExit(2)
    try:
        written = await scraper.research(args.query, out_path=args.out_path,
                                         discover=args.discover if args.discover is not None else 5, recall=args.recall,
                                         strategy=args.strategy,
                                         answer_first=not args.no_answer_first,
                                         keep_low=args.keep_low)
    finally:
        fetcher = getattr(scraper, "fetcher", None)
        if fetcher is not None:
            await fetcher.close_solver_session()
    # A path outside the artifacts dir is honoured as asked, but say so: it
    # is NOT day-foldered, and a later run's organize_artifacts_by_day will
    # re-home it, silently invalidating the path the caller is holding.
    if written and not os.path.abspath(written).startswith(
            os.path.abspath(scraper.artifacts_dir) + os.sep):
        print(f"  ⚠️  Artifact written OUTSIDE {scraper.artifacts_dir}/: "
              f"{os.path.abspath(written)}", file=sys.stderr)
        print("     It is not day-foldered, and a later run may move it into "
              "a day folder. Use a path inside the artifacts dir to keep it "
              "stable.", file=sys.stderr)
    if args.json:
        print(json.dumps({"action": "research", "written": bool(written),
                          "path": written}, ensure_ascii=False))
    raise _CliExit(0 if written else 1)

async def _action_solve(args: argparse.Namespace,
                        scraper: HoardCore) -> None:
    """Run the SIEGE Protocol across decomposed fronts and emit an Attack Dossier."""

    if not args.query:
        print("  ⚠️  --query required for --action solve", file=sys.stderr)
        raise _CliExit(2)
    try:
        report = await scraper.solve_task(
            args.query, fronts_arg=args.fronts, passes=args.passes,
            discover=args.discover, recall=args.recall, strategy=args.strategy,
            out_path=args.out_path, keep_low=args.keep_low,
            answer_first=not args.no_answer_first)
    finally:
        fetcher = getattr(scraper, "fetcher", None)
        if fetcher is not None:
            await fetcher.close_solver_session()
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    # Exit: 0 every front saturated; 1 dossier written but open fronts
    # remain (honest partial success); 2 = hard errors handled above.
    raise _CliExit(report["exit"])

def _action_verify(args: argparse.Namespace,
                 scraper: HoardCore) -> None:
    """Machine-check one claim or a claim list against the vault(s)."""

    claim = args.claim
    if args.claim_list and (args.claim or args.claim_file):
        _cli_fail(args, "--claim-list cannot be combined with "
                  "--claim/--claim-file",
                  {"mode": "claim_list", "total": 0, "accuracy": 0.0,
                   "tally": {"verified": 0, "partial": 0,
                             "unverified": 0}, "claims": []})
    if args.claim and args.claim_file:
        _cli_fail(args, "--claim cannot be combined with --claim-file",
                  {"mode": "claim", "verdict": "unverified"})
    if args.claim_list:
        try:
            with open(args.claim_list, encoding="utf-8") as cf:
                claims = [ln.strip() for ln in cf.read().splitlines()
                          if ln.strip() and not ln.strip().startswith("#")]
        except OSError as e:
            _cli_fail(args, f"cannot read --claim-list: {e}",
                      {"mode": "claim_list", "total": 0, "accuracy": 0.0,
                       "tally": {"verified": 0, "partial": 0,
                                 "unverified": 0}, "claims": []})
        if not claims:
            _cli_fail(args, "--claim-list contains no claims",
                      {"mode": "claim_list", "total": 0, "accuracy": 0.0,
                       "tally": {"verified": 0, "partial": 0,
                                 "unverified": 0}, "claims": []})
        tally: dict[str, int] = {"verified": 0, "partial": 0, "unverified": 0}
        if args.json:
            claims_out = []
            for c in claims:
                verdict = scraper.verify_claim(c)
                tally[verdict] = tally.get(verdict, 0) + 1
                claims_out.append({"claim": c, "verdict": verdict})
            total = len(claims)
            print(json.dumps({
                "mode": "claim_list",
                "total": total,
                "accuracy": tally["verified"] / total if total else 0.0,
                "tally": tally,
                "claims": claims_out,
            }, ensure_ascii=False))
            raise _CliExit(_tally_exit(tally))
        print(f"=== Batch verify: {len(claims)} claim(s) ===")
        for i, c in enumerate(claims, 1):
            result = scraper.verify_claim(c)
            tally[result] = tally.get(result, 0) + 1
            print(f"[{i:>3}] {result.upper():<11} {c}")
        total = len(claims)
        pct = 100.0 * tally["verified"] / total
        print(f"=== citation accuracy: {tally['verified']}/{total} = {pct:.1f}% "
              f"(verified {tally['verified']}, partial {tally['partial']}, "
              f"unverified {tally['unverified']}) ===")
        raise _CliExit(_tally_exit(tally))
    if args.claim_file:
        try:
            with open(args.claim_file, encoding="utf-8") as cf:
                claim = cf.read().strip()
        except OSError as e:
            _cli_fail(args, f"cannot read --claim-file: {e}",
                      {"mode": "claim", "verdict": "unverified"})
    if not claim:
        _cli_fail(args, "--claim (or --claim-file) required for --action verify",
                  {"mode": "claim", "verdict": "unverified"})
    result = scraper.verify_claim(claim)
    if args.json:
        hint = (scraper.verify_hint(claim, recall=args.recall or 5)
                if args.hint and result != "verified" else None)
        print(json.dumps({
            "mode": "claim",
            "claim": claim,
            "verdict": result,
            "hint": hint,
        }, ensure_ascii=False))
        raise _CliExit(_verdict_exit(result))
    print(f"VERIFY: {result.upper()}")
    print(f"claim: {claim}")
    # On denial, coach (--hint): show the nearest vault phrase so the agent
    # can re-express the claim in the source's own words and re-run (the
    # exact-phrasing contract), instead of dead-ending.
    if args.hint and result != "verified":
        hint = scraper.verify_hint(claim, recall=args.recall or 5)
        if hint:
            print(hint)
    # exit codes: 0=verified, 1=partial, 2=unverified (CI-wireable)
    raise _CliExit(_verdict_exit(result))

def _action_lint(args: argparse.Namespace,
                 scraper: HoardCore) -> None:
    """Run static pre-audit authoring checks on an artifact."""

    _lint_err_payload = {"path": args.artifact, "findings": [],
                         "counts": {"error": 1, "warning": 0},
                         "strict": bool(getattr(args, "strict", False))}
    if not args.artifact:
        _cli_fail(args, "--artifact PATH required for --action lint",
                  _lint_err_payload)
    if not os.path.exists(args.artifact):
        _cli_fail(args, f"artifact not found: {args.artifact}",
                  _lint_err_payload)
    report = scraper.lint_artifact(args.artifact, strict=bool(getattr(args, "strict", False)))
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        c = report["counts"]
        raise _CliExit(_lint_exit(c, report["strict"]))
    print(f"=== Lint: {report['path']} ===")
    for f in report["findings"]:
        print(f"  [{f['severity']:^7}] line {f['line']}: {f['type']} — {f['message']}")
    c = report["counts"]
    print(f"=== {c.get('error', 0)} error(s), {c.get('warning', 0)} warning(s) "
          f"(strict={'on' if report['strict'] else 'off'}) ===")
    raise _CliExit(_lint_exit(c, report["strict"]))

def _action_prune(args: argparse.Namespace,
                 scraper: HoardCore) -> None:
    """Detect and optionally delete transport-error ghost sources."""

    apply_changes = bool(getattr(args, "apply", False))
    prune_targets_input: list[str] = [
        u for u in re.split(r"[,\s]+", args.urls or "") if u
    ]
    json_mode = bool(getattr(args, "json", False))
    # Prune DELETES, so it applies to the primary vault only. Companion
    # vaults are read-only by contract — a multi-vault `prune --apply`
    # used to delete from companions a user reasonably believed safe.
    if len(scraper.vaults) > 1 and not json_mode:
        print(f"  ⚠️  prune applies to the primary vault only "
              f"({scraper.vault.vault_name or '(default)'}); "
              f"{len(scraper.vaults) - 1} read-only companion(s) skipped.")
    prune_payload: list[dict[str, Any]] = []
    vault = scraper.vault
    targets = list(prune_targets_input)
    if not prune_targets_input:
        found = vault.find_transport_error_sources()
        if not json_mode:
            print(f"=== {vault.vault_name or '(default)'}: "
                  f"{len(found)} transport-error source(s), "
                  f"{sum(found.values())} chunk(s) ===")
        targets = list(found)
    elif not json_mode:
        print(f"=== {vault.vault_name or '(default)'} ===")
    if not targets:
        if not json_mode:
            print("  nothing to prune.")
    else:
        report = vault.prune_urls(targets, dry_run=not apply_changes)
        mode = "PRUNED" if apply_changes else "DRY-RUN (use --apply)"
        for r in report:
            prune_payload.append({"vault": vault.vault_name, **r})
            if not json_mode and (r["total"] or not prune_targets_input):
                print(f"  [{mode}] {r['url']} — {r['total']} row(s)"
                      + (f", {r['deleted']} deleted" if r["deleted"] else ""))
    if json_mode:
        print(json.dumps({"action": "prune", "applied": apply_changes,
                          "entries": prune_payload}, ensure_ascii=False))
    raise _CliExit(0)

def _action_audit(args: argparse.Namespace,
                 scraper: HoardCore) -> None:
    """Audit every [V#N] claim in an artifact across verbatim/mapped/ingested/in-source."""

    _audit_err_payload: dict[str, Any] = {
        "path": args.artifact, "claims": [],
        "counts": {"verified": 0, "partial": 0, "unverified": 0},
        "total": 0, "accuracy": 0.0, "unmapped": [],
        "not_ingested": [], "not_in_source": [], "warnings": []}
    if not args.artifact:
        _cli_fail(args, "--artifact PATH required for --action audit",
                  _audit_err_payload)
    if not os.path.exists(args.artifact):
        _cli_fail(args, f"artifact not found: {args.artifact}",
                  _audit_err_payload)
    audit = scraper.audit_artifact(args.artifact)
    if audit["total"] == 0:
        # A vacuous pass (tagless artifact -> 0.0% over zero claims, all
        # checks ✓) would green a CI gate on nothing. Refuse it — under
        # --json as a full audit-shaped document plus the error field.
        _cli_fail(args, "no [V] claims found to audit — refusing a vacuous pass",
                  audit)
    if args.json:
        print(json.dumps(audit, ensure_ascii=False))
        bad_map = bool(audit["unmapped"] or audit["not_ingested"] or audit["not_in_source"])
        c = audit["counts"]
        raise _CliExit(_audit_exit(c, bad_map))
    print(f"=== Audit: {audit['path']} ===")
    print(f"Claim chain: {audit['total']} [V] tag(s) analyzed")
    for i, c in enumerate(audit["claims"], 1):
        src = f"[V#{c['n']}] " if c["n"] else "[V] "
        preview = (c["text"] if len(c["text"]) <= 72
                   else c["text"][:69] + "...")
        print(f"[{i:>3}] {c['verdict'].upper():<10} {src}{preview}")
        if c["verdict"] != "verified" and c.get("hint"):
            for hint_line in c["hint"].splitlines():
                print(f"      {hint_line.strip()}")
    total = audit["total"]
    acc = audit["accuracy"] * 100.0
    c = audit["counts"]
    print(f"=== citation accuracy: {c['verified']}/{total} = {acc:.1f}% "
          f"(verified {c['verified']}, partial {c['partial']}, "
          f"unverified {c['unverified']}) ===")
    if audit["unmapped"]:
        tags = ", ".join(f"[V#{n}]" for n in audit["unmapped"])
        print(f"  ✗ Source-link mapping MISSING for {tags}")
    else:
        print("  ✓ every [V#N] maps to a Source Link")
    if audit["not_ingested"]:
        for n, url in audit["not_ingested"]:
            print(f"  ✗ [V#{n}] cites {url} — no chunks in the vault")
    else:
        print("  ✓ every cited source has chunks in the vault")
    if audit["not_in_source"]:
        for n, url, preview in audit["not_in_source"]:
            print(f"  ✗ [V#{n}] claim not in cited source {url}: {preview[:60]}...")
    else:
        print("  ✓ every [V#N] quote is in its cited source")
    if audit.get("warnings"):
        for w in audit["warnings"]:
            print(f"  ⚠ line {w['line']}: {w['tag']} sits on an [H]/[E] "
                  f"analysis line — move the tag to the verbatim quote "
                  f"in the body, or demote the line to [E]")
    bad_map = bool(audit["unmapped"] or audit["not_ingested"] or audit["not_in_source"])
    raise _CliExit(_audit_exit(c, bad_map))

async def _action_local(args: argparse.Namespace,
                 scraper: HoardCore) -> None:
    """Ingest local files from storage.local_dir without network access."""

    local_dir = scraper.config.get('storage.local_dir', 'local_inputs')
    relpath = args.local_path or "."
    if args.list_only:
        entries = scraper.scan_local(relpath)
        errors = [e for e in entries if "error" in e]
        if args.json:
            print(json.dumps({"mode": "list", "entries": entries},
                             ensure_ascii=False))
            raise _CliExit(2 if errors else 0)
        print(f"=== Local scan: {local_dir}/ ({relpath}) ===")
        if errors:
            for e in errors:
                print(f"  ⚠️  {e['error']}", file=sys.stderr)
            raise _CliExit(2) from None
        if not entries:
            print(f"  (no supported files under {relpath!r})")
        for e in entries:
            print(f"  {e['path']}  ({e['bytes']} B)")
        raise _CliExit(0)
    if args.json:
        results = await scraper.local_ingest(relpath, force_refresh=args.force)
        print(json.dumps({"mode": "ingest", "results": results},
                         ensure_ascii=False))
    else:
        print(f"=== Local ingest: {local_dir}/ ({relpath}) ===")
        results = await scraper.local_ingest(relpath, force_refresh=args.force)
        print(f"✅ Done. Ingested {len(results)} chunks from local files.")
    # A cached/no-op run (nothing new to index) is a success, not a
    # failure; only per-file errors fail the gate.
    had_errors = any(r.get("metadata", {}).get("error") for r in results)
    raise _CliExit(2 if had_errors else 0)

def _action_check(args: argparse.Namespace,
                 scraper: HoardCore) -> None:
    """Verify vault integrity (counts, hashes, vector dims), optionally migrating page size."""

    migrate_result: str | None = None
    if args.migrate:
        migrate_result = scraper.vault.migrate_page_size()
    ok = scraper.vault.verify_vault()
    if args.json:
        print(json.dumps({"action": "check", "ok": ok,
                          "migrate": migrate_result}, ensure_ascii=False))
    elif args.migrate:
        _msg = {"migrated": f"migrated to {scraper.vault.page_size} bytes",
                "already": "already at target",
                "failed": "FAILED (see log)"}.get(
                    str(migrate_result), "FAILED (see log)")
        print(f"  🔧 Page size: {_msg}")
    raise _CliExit(0 if ok else 1)

def _action_stats(args: argparse.Namespace,
                 scraper: HoardCore) -> None:
    """Print vault summary and confidence probe."""

    if args.json:
        out_stats: list[dict[str, Any]] = []
        for vault in scraper.vaults:
            st = vault.stats()
            try:
                st["confidence_probe"] = vault.confidence_distribution()
            except Exception as e:
                logger.debug(f"confidence probe skipped: {e}")
                st["confidence_probe"] = None
            out_stats.append(st)
        print(json.dumps(out_stats, ensure_ascii=False))
        raise _CliExit(0)
    for vault in scraper.vaults:
        if len(scraper.vaults) > 1:
            print(f"\n  === {vault.vault_name or '(default)'} ===")
        st = vault.stats()
        print(f"  Vault:      {st['vault'] or '(default)'}")
        print(f"  Sources:    {st['sources']} distinct URLs")
        print(f"  Versions:   {st['doc_versions']} document rows")
        print(f"  Chunks:     {st['chunks']}")
        print(f"  Vectors:    {st['vectors']}")
        print(f"  Embedding:  {st['mode']}, dim {st['dim']}")
        print(f"  Conf mode:  {st['conf_mode']}")
        print(f"  Schema:     v{st['schema_version']} | page {st['page_size']} B")
        mb = st['db_bytes'] / (1024 * 1024)
        print(f"  DB size:    {mb:.1f} MiB")
        try:
            dist = vault.confidence_distribution()
            if any(dist.values()):
                print(f"  Conf probe: high {dist['high']} | medium {dist['medium']} | low {dist['low']} "
                      "(sampled, set-relative)")
        except Exception as e:
            logger.debug(f"confidence probe skipped: {e}")
    raise _CliExit(0)

def _action_export(args: argparse.Namespace,
                 scraper: HoardCore) -> None:
    """Stream every chunk of the named vaults as JSONL."""

    # Vault portability: stream every chunk of each selected vault as
    # JSONL ({"text", "metadata"}). --out writes a file; otherwise the
    # JSONL goes to stdout (multiple vaults are concatenated in order).
    if args.out_path:
        total = 0
        with open(args.out_path, "w", encoding="utf-8") as fh:
            for vault in scraper.vaults:
                total += scraper.export_vault_jsonl(vault, fh)
        print(f"✅ Exported {total} chunk(s) -> {os.path.abspath(args.out_path)}")
    else:
        for vault in scraper.vaults:
            scraper.export_vault_jsonl(vault, sys.stdout)
    raise _CliExit(0)

async def _action_fetch(args: argparse.Namespace, scraper: HoardCore,
                        url: str, urls: list[str] | None,
                        mode: str | None, max_results: int,
                        force_refresh: bool) -> None:
    """Run the scrape/crawl/ingest/discover family and gate on the ingest ledger."""

    try:
        try:
            result = await scraper.fetch(
                url, action=args.action, strategy=args.strategy,
                query=args.query, force_refresh=force_refresh,
                urls=urls,
                max_results=max_results, mode=mode
            )
        finally:
            # Release the reused FlareSolverr browser session (see
            # _ensure_solver_session) so a long run does not leave a browser
            # context holding memory on the solver host. Guarded because a
            # caller (or test double) may supply a scraper without a fetcher.
            fetcher = getattr(scraper, "fetcher", None)
            if fetcher is not None:
                await fetcher.close_solver_session()
    except RuntimeError as e:
        marker = str(e)
        if marker == "SSRF_BLOCKED":
            print("  ⛔ SSRF guard refused the target (private/LAN/loopback/"
                  "non-http URL).", file=sys.stderr)
            print("  Set network.ssrf_protection=false only for trusted internal "
                  "targets.", file=sys.stderr)
            raise _CliExit(2) from None
        elif marker == "CF_COOKIE_EXPIRED":
            print("  ☁️  Cloudflare challenge not cleared by the current cookie "
                  "string.", file=sys.stderr)
            print("  Update auth.cookie_string in hoardcore.toml (or raise "
                  "network.timeout_seconds) and retry.", file=sys.stderr)
            raise _CliExit(2) from None
        elif marker == "PREFLIGHT_ERROR":
            print("  ⚠️  Pre-flight probe failed (DNS / TLS / timeout) — fetch "
                  "aborted before the chain ran.", file=sys.stderr)
            print("  This is a network fault, NOT an expired cookie. Check "
                  "connectivity or raise network.timeout_seconds.", file=sys.stderr)
            raise _CliExit(2) from None
        elif marker == "FETCH_FAILED":
            print("  ⚠️  Fetch chain exhausted (aiohttp →" +
                  (" curl_cffi →" if CURL_AVAILABLE else "") +
                  " FlareSolverr).", file=sys.stderr)
            raise _CliExit(2) from None
        else:
            print(f"  ⚠️  {e}", file=sys.stderr)
            raise _CliExit(2) from None

    if args.json:
        # Machine-readable contract for agents: one JSON document, nothing else
        # on stdout. Ingest/discover runs include the per-URL ledger.
        payload: dict[str, Any] = {"action": args.action, "chunks": result}
        report = getattr(scraper, "last_ingest_report", None)
        if report:
            payload["ledger"] = report
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print("\n" + "=" * 80)
        print(f"✅ Done. Returned {len(result)} chunks.")

        # Preview
        preview_chars = max(0, int(getattr(args, "preview_chars", 300) or 0))
        _truncated = False
        for i, chunk in enumerate(result[:3]):
            print(f"\n--- CHUNK {i+1} ---")
            print(f"Metadata: {chunk['metadata']}")
            if preview_chars == 0:
                print(f"Preview: {chunk['text']}")
            else:
                _truncated = _truncated or len(chunk['text']) > preview_chars
                preview = (chunk['text'][:preview_chars] + "..."
                           if len(chunk['text']) > preview_chars else chunk['text'])
                print(f"Preview: {preview}")
        if _truncated:
            print(f"\n… truncated at {preview_chars} chars — pass "
                  "--preview-chars 0 or --json for full text")

        if len(result) > 3:
            print(f"\n... and {len(result) - 3} more chunks.")

        # Ingest yield ledger: make skips/failures impossible to miss.
        report = getattr(scraper, "last_ingest_report", None)
        if report:
            summ = report.get("summary", {})
            ledger_urls = report.get("urls", {})
            print("\n--- INGEST LEDGER ---")
            print(f"  ingested {summ.get('ingested', 0)} · cached {summ.get('cached', 0)} · "
                  f"skipped_junk {summ.get('skipped_junk', 0)} · failed {summ.get('failed', 0)}")
            for u, entry in ledger_urls.items():
                st = entry.get("status")
                if st == "ingested":
                    continue
                if st == "cached":
                    # Cache hits are healthy behavior, not warnings.
                    print(f"  · cached: {u}")
                    continue
                reason = entry.get("reason", "")
                print(f"  ⚠ {st}: {u}" + (f" ({reason})" if reason else ""))

    # Structured exit codes for the batch/network actions (0 = at least one
    # source ingested or served from cache; 1 = every URL failed or nothing
    # was retrievable; 2 = hard error, handled above). Search returns 0 even
    # for an empty result set — "no match" is a legal answer, visible in JSON.
    if args.action == "discover" and result and all(
            c.get("metadata", {}).get("error") for c in result):
        raise _CliExit(1)
    ingest_report = getattr(scraper, "last_ingest_report", None)
    if ingest_report and args.action in ("ingest", "discover", "scrape", "crawl"):
        if ingest_report.get("security_refusal"):
            print("  ⛔ SSRF/preflight guard refused at least one target "
                  "(see ledger).", file=sys.stderr)
            raise _CliExit(2) from None
        summ = ingest_report.get("summary", {})
        # Partial success is success: exit 0 when at least one source was
        # ingested or served from cache (the documented contract); 1 only
        # when nothing at all was retrievable.
        if not summ.get("ingested", 0) and not summ.get("cached", 0):
            raise _CliExit(1)
    raise _CliExit(0)


async def _main_impl(argv: list[str] | None = None) -> None:
    """Normalize argv, resolve global flags/errors, and dispatch to the selected action."""

    argv = _normalize_argv(list(argv) if argv is not None else list(sys.argv[1:]))
    if not argv:
        print(_QUICKSTART)
        raise _CliExit(0)
    _help_idx = next(
        (i for i, tok in enumerate(argv)
         if tok in ("-h", "--help")
         and (i == 0 or argv[i - 1] not in _parser_valued_flags())), None)
    if _help_idx is not None:
        _help_action = None
        if "--action" in argv:
            _hai = argv.index("--action")
            if _hai + 1 < len(argv) and argv[_hai + 1] in _ACTIONS:
                _help_action = argv[_hai + 1]
        print(_action_help_text(_help_action), end="")
        raise _CliExit(0)
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as _parse_exit:
        # Argparse failures (unknown flag, bad choice) exit 2 with usage on
        # stderr; under --json stdout must still carry exactly one JSON
        # document so agent consumers never face a prose-only error path.
        if _parse_exit.code == 2 and "--json" in argv:
            _act: str | None = None
            if "--action" in argv:
                _ai = argv.index("--action")
                if _ai + 1 < len(argv):
                    _act = argv[_ai + 1]
            if _act is None:
                _act = next((t for t in argv if t in _ACTIONS), None)
            print(json.dumps({"action": _act, "error": "invalid arguments",
                              "try": "hoardcore --help", "exit": 2},
                             ensure_ascii=False))
        raise
    if getattr(args, "print_skill", False) or getattr(args, "skill_sections", None):
        # skill.md ships with the package: next to this module in a source
        # checkout, and at <prefix>/share/hoardcore/skill.md when pip
        # installed (see [tool.setuptools.data-files] in pyproject.toml).
        # Print it verbatim (or the requested sections) and exit — handled
        # before required-input checks so the bare flag works.
        _here = os.path.dirname(os.path.abspath(__file__))
        _candidates = [
            os.path.join(_here, "skill.md"),
            os.path.join(sys.prefix, "share", "hoardcore", "skill.md"),
        ]
        _skill_text: str | None = None
        for _skill_path in _candidates:
            try:
                with open(_skill_path, encoding="utf-8") as _fh:
                    _skill_text = _fh.read()
                break
            except OSError:
                continue
        if _skill_text is None:
            print(f"  ⚠️  skill manual not found (looked in {_candidates}); "
                  "see https://github.com/jjjarder/HoardCore", file=sys.stderr)
            raise _CliExit(2)
        _requested = getattr(args, "skill_sections", None)
        if _requested:
            _sliced, _bad = _slice_skill_text(_skill_text, _requested)
            if _sliced is None:
                _usage_error(f"unknown skill section {_bad!r}",
                             "hoardcore --print-skill",
                             json_mode=bool(getattr(args, "json", False)),
                             action_name="print-skill")
            _skill_text = _sliced
        sys.stdout.write(_skill_text)
        raise _CliExit(0)
    # Required inputs are checked at the CLI boundary: the engine's own
    # error chunks are meant for library callers, not for humans at a shell.
    if args.action in ("search", "discover", "research", "solve") and not args.query:
        _usage_error(f"--query required for --action {args.action}",
                     _ACTION_EXAMPLE[args.action],
                     json_mode=bool(getattr(args, "json", False)),
                     action_name=args.action)
    if args.action in ("scrape", "crawl") and args.url == "_" and not args.urls:
        _usage_error(f"a URL or --urls required for --action {args.action}",
                     _ACTION_EXAMPLE[args.action],
                     json_mode=bool(getattr(args, "json", False)),
                     action_name=args.action)
    if args.action == "ingest":
        if not args.urls and args.url != "_":
            args.urls = args.url  # `hoardcore ingest URL` in legacy form
        if not args.urls:
            _usage_error("--urls (or a URL) required for --action ingest",
                         _ACTION_EXAMPLE["ingest"],
                         json_mode=bool(getattr(args, "json", False)),
                         action_name=args.action)
    if args.action in ("verify", "lint", "audit") and not (
            getattr(args, "claim", None) or getattr(args, "claim_file", None)
            or getattr(args, "claim_list", None) or getattr(args, "artifact", None)):
        need = "artifact" if args.action in ("lint", "audit") else "claim"
        _usage_error(f"--{need} required for --action {args.action}",
                     _ACTION_EXAMPLE[args.action],
                     json_mode=bool(getattr(args, "json", False)),
                     action_name=args.action)
    if args.log_level:
        level = getattr(logging, args.log_level.upper(), logging.INFO)
        logging.getLogger().setLevel(level)
        logger.setLevel(level)
    url = args.url
    action = args.action
    strategy = args.strategy
    force_refresh = args.force
    urls: list[str] | None = (
        [u for u in re.split(r'[,\s]+', args.urls.strip()) if u]
        if args.urls else None
    )
    max_results = args.limit
    out_path = args.out_path
    vault_name = args.vault_name
    mode = args.mode

    # --vault accepts a comma/space list ("career,negros_ai_jobs"); the first
    # name is the primary (write) vault and the rest are read-only companions.
    vault_names = ([n for n in re.split(r"[,\s]+", vault_name) if n]
                   if vault_name else None)
    for _vn in (vault_names or []):
        if not re.sub(r'[^A-Za-z0-9._-]+', '-', _vn).strip('.-'):
            _usage_error(f"invalid vault name: {_vn!r}",
                         "hoardcore --help",
                         json_mode=bool(getattr(args, "json", False)),
                         action_name=action)
    # Read-only actions must not mutate vaults/artifacts merely by opening
    # them: no backfills on the primary vault, no day-folder reorganization.
    _READ_ONLY_ACTIONS = {"search", "verify", "audit", "lint", "stats",
                          "check", "export"}
    if getattr(args, "config", None) and not os.path.exists(args.config):
        _cli_fail(args, f"--config file not found: {args.config}",
                  {"path": args.config})
    scraper = HoardCore(vault_names or None,
                        backfill=action not in _READ_ONLY_ACTIONS,
                        config_path=getattr(args, "config", None))
    # --parallel overrides config indexer.parallel for this run only (in-memory,
    # never written to hoardcore.toml). Read after engine construction so the
    # per-run override is authoritative.
    if args.parallel is not None:
        scraper.config._config.setdefault("indexer", {})["parallel"] = args.parallel
    # --json purity: research/solve progress chatter moves to stderr so the
    # JSON document is the only thing on stdout.
    if getattr(args, "json", False) and action in ("solve", "research"):
        scraper.progress_to_stderr = True
    # Machine-readable contract: with --json (or an export streamed to stdout)
    # the JSON is the ONLY stdout content — no banner, no vault preamble.
    # --log-level error also quiets the banner preamble (a print, not a log
    # record — the documented noise knob used to control only half the noise).
    quiet = (bool(getattr(args, "json", False))
             or (action == "export" and not out_path)
             or (args.log_level
                 and args.log_level.lower() in ("warning", "error"))
             or not getattr(sys.stdout, "isatty", lambda: False)())
    # Day-folder reorganization moves files: a write-side housekeeping step
    # that must never run underneath a read, so linting/auditing an artifact
    # always inspects the exact path it was handed.
    organized = ([] if action in _READ_ONLY_ACTIONS
                 else scraper.organize_artifacts_by_day())
    if not quiet:
        print(f"\n🚀 HoardCore v{__version__}: Action={action}, URL={url}, Strategy={strategy or 'default'}")
        if organized:
            print(f"   📂 Organized {len(organized)} artifact(s) into day folders")
        vaults = getattr(scraper, 'vaults', None) or [scraper.vault]
        vault_label = ", ".join(getattr(v, 'vault_name', None) or '(default)' for v in vaults)
        print(f"   📁 Vault: {scraper.vault.root_dir}/vault.db"
              + (f" + {len(vaults) - 1} read-only companion(s) [{vault_label}]"
                 if len(vaults) > 1 else "")
              + f" | 🏛 Artifacts: {scraper.artifacts_dir}/")
        if len(vaults) > 1:
            print(f"   ⚠️  Cross-vault recall pools {len(vaults)} vault(s) [{vault_label}] — "
                  "only combine one coherent context; drop off-topic hits at recall "
                  "(each chunk is tagged | vault <name>).")

    if action == "research":
        await _action_research(args, scraper)
    if action == "solve":
        await _action_solve(args, scraper)
    if action == "verify":
        _action_verify(args, scraper)
    if action == "lint":
        _action_lint(args, scraper)
    if action == "prune":
        _action_prune(args, scraper)
    if action == "audit":
        _action_audit(args, scraper)
    if action == "local":
        await _action_local(args, scraper)
    if action == "check":
        _action_check(args, scraper)
    if action == "stats":
        _action_stats(args, scraper)
    if action == "export":
        _action_export(args, scraper)
    await _action_fetch(args, scraper, url, urls, mode,
                        max_results, force_refresh)

if __name__ == "__main__":
    asyncio.run(main())
else:

    def cli_entry() -> None:
        """Synchronous console-script entry point (setuptools)."""
        asyncio.run(main())
