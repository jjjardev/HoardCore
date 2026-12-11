"""Regression tests for the 2026-12 fix round (TAM audit findings):

- SSRF: crawler-leg redirects are validated per hop before fetching.
- Retrieval: the OR fallback honours the domain filter; hits carry an
  absolute `and_hit` signal (ALL-term match) distinct from set-relative
  confidence.
- `--json` purity: progress chatter can be routed to stderr.
- Local ingest: bodies over network.max_body_bytes are refused.
- Prune: `--apply` never deletes from read-only companion vaults.
"""

import asyncio

import pytest

import hoardcore as hc
from tests.conftest import TempConfig

# --------------------------------------------------------------------------
# SSRF redirect legs
# --------------------------------------------------------------------------

def test_fetch_validated_text_refuses_redirect_hop_before_fetching(monkeypatch):
    """A public -> internal 302 must be refused at the hop boundary: the
    internal URL is classified (and rejected) WITHOUT being fetched."""
    fetched: list[str] = []

    class _Resp:
        def __init__(self, url):
            self.status = 302
            self.headers = {"Location": "https://internal.test/secret"}
            from yarl import URL
            self.url = URL(url)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, url, **kwargs):
            fetched.append(url)
            return _Resp(url)

    monkeypatch.setattr(hc.aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(
        hc.NetworkFetcher, "validate_url_target",
        staticmethod(lambda u: "internal" not in u))

    out = asyncio.run(hc.NetworkFetcher._fetch_validated_text(
        "https://pub.test/robots.txt", "ua", 10, 10000, validate=True))
    assert out is None
    assert fetched == ["https://pub.test/robots.txt"]


# --------------------------------------------------------------------------
# and_hit metadata + domain-scoped OR fallback
# --------------------------------------------------------------------------

def _vault_with_docs(tmp_path, docs):
    vault = hc.VaultManager(TempConfig(str(tmp_path)))
    for url, text in docs:
        vault.index_document(url, [hc.Chunk(
            text=text, metadata={"header_path": "H", "source": url})], {})
    return vault


def test_and_hit_distinguishes_all_term_from_or_rescue(tmp_path):
    vault = _vault_with_docs(tmp_path, [
        ("https://good.test/a",
         "alpha beta gamma delta epsilon zeta eta theta iota kappa"),
    ])
    exact = vault.search_vault("alpha beta gamma", limit=5, hybrid=True)
    assert exact and exact[0].metadata.get("and_hit") is True

    rescued = vault.search_vault("alpha beta zzzabsenttoken", limit=5,
                                 hybrid=True)
    assert rescued
    assert all(h.metadata.get("and_hit") is False for h in rescued)


def test_domain_filter_applies_to_or_fallback(tmp_path):
    vault = _vault_with_docs(tmp_path, [
        ("https://good.test/a",
         "alpha beta gamma delta epsilon zeta eta theta iota kappa"),
        ("https://other.test/b",
         "alpha beta gamma delta epsilon zeta eta theta lambda sigma"),
    ])
    hits = vault.search_vault("alpha beta zzzabsenttoken", limit=5,
                              domain="good.test", hybrid=True)
    assert hits
    assert all("good.test" in (h.metadata.get("source_url") or "")
               for h in hits)


# --------------------------------------------------------------------------
# --json progress routing
# --------------------------------------------------------------------------

def test_progress_print_routes_to_stderr_when_requested(tmp_path, monkeypatch,
                                                       capsys):
    cfg = TempConfig(str(tmp_path))
    monkeypatch.setattr(hc, "ConfigManager", lambda: cfg)
    scraper = hc.HoardCore()
    scraper._progress_print("stdout chatter")
    assert "stdout chatter" in capsys.readouterr().out
    scraper.progress_to_stderr = True
    scraper._progress_print("stderr chatter")
    captured = capsys.readouterr()
    assert "stderr chatter" in captured.err
    assert "stderr chatter" not in captured.out


# --------------------------------------------------------------------------
# Local body cap
# --------------------------------------------------------------------------

def test_local_oversized_file_refused(tmp_path, monkeypatch):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "big.txt").write_text("x" * 500, encoding="utf-8")
    cfg = TempConfig(str(tmp_path), overrides={
        "storage.local_dir": str(inputs),
        "storage.root_dir": str(tmp_path / "data"),
        "network.max_body_bytes": 100,
    })
    monkeypatch.setattr(hc, "ConfigManager", lambda: cfg)
    scraper = hc.HoardCore()
    results = asyncio.run(scraper.local_ingest("big.txt"))
    errors = [r.get("metadata", {}).get("error", "") for r in results]
    assert any("LOCAL_TOO_LARGE" in e for e in errors)


# --------------------------------------------------------------------------
# Prune never deletes from companions
# --------------------------------------------------------------------------

def test_prune_apply_skips_companion_vaults(tmp_path):
    from tests.test_cli import _run

    root = tmp_path / "data"
    root.mkdir()
    cfg = TempConfig(str(root))
    companion = hc.VaultManager(cfg, "compb")
    companion.index_document(
        "https://ghost.test/x",
        [hc.Chunk(text="transport error ghost chunk body text here",
                  metadata={"header_path": "H",
                            "source": "https://ghost.test/x"})], {})
    assert companion.get_chunks_for_url("https://ghost.test/x")

    (tmp_path / "hoardcore.toml").write_text(
        f"[storage]\nroot_dir = '{root}'\n\n"
        "[embeddings]\nenabled = true\nmode = 'sparse'\ndim = 64\n"
        "hybrid_search = true\n\n"
        "[network]\ndefault_strategy = 'fast'\nenable_preflight = false\n",
        encoding="utf-8")
    res = _run("_", "--action", "prune", "--apply",
               "--urls", "https://ghost.test/x",
               "--vault", "primaryx,compb", cwd=str(tmp_path))
    assert res.returncode == 0, res.stdout + res.stderr
    assert "primary vault only" in res.stdout
    # The companion (read-only by contract) keeps its chunks untouched.
    assert companion.get_chunks_for_url("https://ghost.test/x")


# --------------------------------------------------------------------------
# Read-only opens do not backfill
# --------------------------------------------------------------------------

def test_read_only_vault_open_skips_backfill(tmp_path):
    cfg = TempConfig(str(tmp_path))
    seed = hc.VaultManager(cfg)
    seed.index_document(
        "https://e.test/p",
        [hc.Chunk(text="some chunk body for backfill gating test",
                  metadata={"header_path": "H",
                            "source": "https://e.test/p"})], {})
    with seed._db() as (conn, cur):
        cur.execute("DELETE FROM chunk_urls")
        cur.execute("DELETE FROM vault_meta "
                    "WHERE key = 'chunk_urls_backfilled'")
        conn.commit()
    # A read-only open (backfill=False, as CLI read actions now use) must
    # leave the wiped ledger wiped: opening is not a write.
    hc.VaultManager(cfg, backfill=False)
    with seed._db() as (_conn, cur):
        n = cur.execute("SELECT COUNT(*) FROM chunk_urls").fetchone()[0]
    assert n == 0
    # And a normal open still heals it.
    hc.VaultManager(cfg)
    with seed._db() as (_conn, cur):
        n = cur.execute("SELECT COUNT(*) FROM chunk_urls").fetchone()[0]
    assert n == 1


# --------------------------------------------------------------------------
# Claim attribution: a short quote before the tag must not fall back to a
# longer quote sitting AFTER the tag (wrong-passage auditing)
# --------------------------------------------------------------------------

def test_claim_text_for_tag_ignores_quote_after_tag():
    line = '"short" [V#1] "a much longer unrelated quoted passage follows"'
    pos = line.index("[V#1]")
    text, was_quoted = hc.HoardCore._claim_text_for_tag(line, pos)
    assert was_quoted is False
    assert text != "a much longer unrelated quoted passage follows"


def test_claim_text_for_tag_uses_nearest_distinctive_quote():
    line = '"a sufficiently long verbatim passage for attribution" [V#1] tail'
    pos = line.index("[V#1]")
    text, was_quoted = hc.HoardCore._claim_text_for_tag(line, pos)
    assert was_quoted is True
    assert "sufficiently long verbatim passage" in text


# --------------------------------------------------------------------------
# Solver: single session creation under concurrency; endpoint validation
# --------------------------------------------------------------------------

def test_solver_session_created_once_under_concurrency(tmp_path, monkeypatch):
    cfg = TempConfig(str(tmp_path), overrides={
        "solver.enabled": True, "solver.url": "http://localhost:8191/v1"})
    fetcher = hc.NetworkFetcher(cfg)
    creates = {"n": 0}

    async def fake_cmd(payload, timeout):
        if payload.get("cmd") == "sessions.create":
            creates["n"] += 1
            await asyncio.sleep(0)  # force interleaving of the gather
            return {"status": "ok"}
        return {"status": "ok"}

    fetcher._solver_cmd = fake_cmd

    async def _gather_all():
        return await asyncio.gather(*[
            fetcher._ensure_solver_session() for _ in range(5)])

    sids = asyncio.run(_gather_all())
    assert creates["n"] == 1
    assert len(set(sids)) == 1 and sids[0]


def test_solver_urls_reject_non_http_endpoints(tmp_path):
    cfg = TempConfig(str(tmp_path), overrides={
        "solver.enabled": True,
        "solver.url": "http://localhost:8191/v1",
        "solver.urls": "file:///etc/passwd, https://solver2.test/v1, ftp://x.test",
    })
    fetcher = hc.NetworkFetcher(cfg)
    assert fetcher._solver_urls == [
        "http://localhost:8191/v1", "https://solver2.test/v1"]


# --------------------------------------------------------------------------
# Broken pipe on piped export: consumer closed early is not an error
# --------------------------------------------------------------------------

def test_export_broken_pipe_exits_zero(tmp_path, monkeypatch):
    import sys

    cfg = TempConfig(str(tmp_path))
    monkeypatch.setattr(hc, "ConfigManager", lambda: cfg)

    class _FakeOut:
        def write(self, _s):
            raise BrokenPipeError("closed")

        def flush(self):
            pass

    monkeypatch.setattr(sys, "stdout", _FakeOut())
    with pytest.raises(SystemExit) as ei:
        asyncio.run(hc.main(["_", "--action", "export"]))
    assert ei.value.code == 0


# --------------------------------------------------------------------------
# Corroboration via the stamped chunk_urls ledger (fast path)
# --------------------------------------------------------------------------

def test_corroboration_counts_via_stamped_ledger(tmp_path):
    vault = hc.VaultManager(TempConfig(str(tmp_path)))
    text = "identical corroboration probe body text for stamp path"
    for i in range(2):
        vault.index_document(
            f"https://e.test/c{i}",
            [hc.Chunk(text=text, metadata={
                "header_path": "H", "source": f"https://e.test/c{i}"})], {})
    with vault._db() as (conn, cur):
        cur.execute(
            "INSERT OR REPLACE INTO vault_meta (key, value) "
            "VALUES ('chunk_urls_backfilled', '1')")
        conn.commit()
    hits = vault.search_vault("corroboration probe", limit=5, hybrid=True)
    assert hits
    assert all(h.metadata.get("corroborated") == 2 for h in hits)


# --------------------------------------------------------------------------
# Answer-first thresholds: research is high+and_hit; solve is medium+/and_hit
# (plus the caller's saturation source count) — pinned so the manual and
# the gates cannot drift apart again
# --------------------------------------------------------------------------

def _front_scraper(tmp_path, monkeypatch, hits):
    cfg = TempConfig(str(tmp_path))
    monkeypatch.setattr(hc, "ConfigManager", lambda: cfg)
    scraper = hc.HoardCore()
    scraper._search_across_vaults = lambda *a, **k: hits  # type: ignore[method-assign]
    return scraper


def test_front_satisfied_accepts_medium_and_hit_only(tmp_path, monkeypatch):
    def _hit(conf, and_hit):
        return [hc.Chunk(text="body", metadata={
            "confidence": conf, "and_hit": and_hit,
            "source_url": "https://x.test/a"})]

    s = _front_scraper(tmp_path, monkeypatch, _hit("medium", True))
    assert s._front_satisfied("q") is True
    s2 = _front_scraper(tmp_path, monkeypatch, _hit("medium", False))
    assert s2._front_satisfied("q") is False
    s3 = _front_scraper(tmp_path, monkeypatch, _hit("low", True))
    assert s3._front_satisfied("q") is False


def test_research_medium_and_hit_does_not_skip_discovery(tmp_path, monkeypatch):
    hits = [hc.Chunk(text="remembered body text", metadata={
        "confidence": "medium", "and_hit": True,
        "source_url": "https://x.test/a"})]
    s = _front_scraper(tmp_path, monkeypatch, hits)
    hunts = {"n": 0}

    async def fake_discover(*a, **k):
        hunts["n"] += 1
        return []

    s._discover_and_ingest = fake_discover  # type: ignore[method-assign]
    out = asyncio.run(s.research(
        "some question", out_path=str(tmp_path / "g.md"),
        discover=2, recall=3, answer_first=True))
    assert hunts["n"] == 1  # medium+and_hit must NOT skip research DISCOVER
    assert out is not None


# --------------------------------------------------------------------------
# PDF completeness: streamed reads, sniffing, leg preference, solver guard
# --------------------------------------------------------------------------

def test_read_body_capped_streams_to_eof():
    body = b"x" * 50009

    class _SlowContent:
        async def iter_chunked(self, _n=65536):
            for i in range(0, len(body), 4000):
                yield body[i:i + 4000]

    assert asyncio.run(hc._read_body_capped(_SlowContent(), 200001)) == body
    assert asyncio.run(hc._read_body_capped(_SlowContent(), 10000)) is None


def test_pdf_sniff_helper():
    complete = b"%PDF-1.4\nbody\n%%EOF"
    assert hc._pdf_sniff(complete) == (True, True)
    assert hc._pdf_sniff(complete[:10]) == (True, False)
    assert hc._pdf_sniff(b"<html>nope</html>") == (False, False)
    assert hc._pdf_sniff(b"") == (False, False)


def test_pick_fetch_prefers_complete_pdf():
    complete = b"%PDF-1.4\nbody\n%%EOF"
    truncated = b"%PDF-1.4\npartial"
    aio = (None, truncated, "application/pdf", 200)
    curl = (None, complete, "application/pdf", 200)
    assert hc.NetworkFetcher._pick_fetch(aio, curl) is curl
    assert hc.NetworkFetcher._pick_fetch(curl, aio) is curl


def _solver_fetcher(tmp_path):
    cfg = TempConfig(str(tmp_path), overrides={
        "solver.enabled": True, "solver.url": "http://localhost:8191/v1"})
    fetcher = hc.NetworkFetcher(cfg)

    async def fake_ensure():
        return "sid123"

    fetcher._ensure_solver_session = fake_ensure  # type: ignore[method-assign]
    # Fake solver hosts (t.test) are unresolvable and the SSRF gate is
    # fail-closed; these tests pin solver-body handling, not the gate.
    fetcher._ssrf_protected = False
    return fetcher


def test_solver_url_mismatch_refused(tmp_path):
    fetcher = _solver_fetcher(tmp_path)

    async def fake_cmd(payload, timeout):
        return {"status": "ok", "solution": {
            "status": 200, "url": "https://other.test/x",
            "headers": {"Content-Type": "text/html"},
            "response": "<html>wrong page</html>"}}

    fetcher._solver_cmd = fake_cmd  # type: ignore[method-assign]
    text, binary, _ct, _st = asyncio.run(
        fetcher._fetch_flaresolverr("https://t.test/x"))
    assert text is None and binary is None


def test_solver_binary_only_complete_pdf_accepted(tmp_path):
    fetcher = _solver_fetcher(tmp_path)

    def _run_with(response):
        async def fake_cmd(payload, timeout):
            return {"status": "ok", "solution": {
                "status": 200, "url": "https://t.test/x.pdf",
                "headers": {"Content-Type": "application/pdf"},
                "response": response}}
        fetcher._solver_cmd = fake_cmd  # type: ignore[method-assign]
        return asyncio.run(fetcher._fetch_flaresolverr("https://t.test/x.pdf"))

    _t, binary, _ct, _st = _run_with("%PDF-1.4\nbody\n%%EOF")
    assert binary is not None and binary.startswith(b"%PDF")
    _t, binary, _ct, _st = _run_with("%PDF-1.4 truncated no eof")
    assert binary is None


def _pdf_bytes(text="alphabeta gamma delta"):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    return doc.tobytes()


def test_scrape_truncated_pdf_is_failed_not_junk(tmp_path, monkeypatch):
    s = _front_scraper(tmp_path, monkeypatch, [])
    truncated = _pdf_bytes()[:400]
    if hc._pdf_sniff(truncated) != (True, False):
        pytest.skip("fixture slice unexpectedly complete")

    async def fake_fetch(url, strategy):
        return None, truncated, "application/pdf", 200

    s.fetcher.fetch = fake_fetch  # type: ignore[method-assign]
    out = asyncio.run(s.fetch("https://x.test/doc.pdf", action="scrape"))
    assert out and out[0]["metadata"].get("error") is True
    assert s.last_ingest_report["summary"]["failed"] == 1


def test_sniffed_pdf_with_text_content_type_parses(tmp_path, monkeypatch):
    s = _front_scraper(tmp_path, monkeypatch, [])
    pdf = _pdf_bytes("sniffed pdf body alpha")

    async def fake_fetch(url, strategy):
        return None, pdf, "text/plain", 200

    s.fetcher.fetch = fake_fetch  # type: ignore[method-assign]
    out = asyncio.run(s.fetch("https://x.test/doc.pdf", action="scrape"))
    assert any("sniffed pdf body" in c["text"] for c in out)


# --------------------------------------------------------------------------
# SIEGE detectors: barrier classes, intra tensions, quoter, diagnostics
# --------------------------------------------------------------------------

def test_barrier_classes_catch_prose_shortfall(tmp_path, monkeypatch):
    s = _front_scraper(tmp_path, monkeypatch, [])
    chunk = hc.Chunk(
        text="However, despite these gains, the rice self-sufficiency "
             "ratio is projected to remain below 87% in the coming decade.",
        metadata={})
    out = s._detect_barriers([chunk])
    assert out and out[0]["pattern"].startswith("[projection-shortfall]")
    clean = hc.Chunk(text="The harvest report will be published next week "
                          "with provincial breakdowns included.",
                     metadata={})
    assert s._detect_barriers([clean]) == []


def test_intra_tension_target_vs_projection(tmp_path, monkeypatch):
    s = _front_scraper(tmp_path, monkeypatch, [])
    text = ("Previous analysis focused on irrigation conversion targets "
            "to achieve 98% rice self-sufficiency in the coming decade. "
            "However, despite these gains, the rice self-sufficiency "
            "ratio is projected to remain below 87% under adverse "
            "climate impacts on yields.")
    chunk = hc.Chunk(text=text, metadata={"source_url": "https://x.test/a"})
    out = s._detect_intra_tensions({"F1": [chunk]})
    assert len(out) == 1
    assert out[0]["kind"] == "within-chunk target-vs-projection"
    assert out[0]["conflicts"] == [("%", "87", "98")]


def test_dossier_quotes_decimal_sentence_stays_whole(tmp_path, monkeypatch):
    s = _front_scraper(tmp_path, monkeypatch, [])
    text = ("Rice yields rose by 3.5 tonnes per hectare across the "
            "province during the dry season. Irrigation coverage also "
            "expanded in the same period according to the report.")
    quotes = s._dossier_quotes(text)
    assert quotes and "3.5 tonnes" in quotes[0]


def test_recall_front_reports_entity_drop_reason(tmp_path, monkeypatch):
    hit = hc.Chunk(text="Rice yields rose sharply during the dry season.",
                   metadata={"source_url": "https://x.test/a"})
    s = _front_scraper(tmp_path, monkeypatch, [hit])
    kept, stats = s._recall_front("rice yields philippines", 5, 0,
                                  True, False, {"rice"}, {"philippines"})
    assert kept == []
    assert stats["drop_reasons"] == {"no_entity_anchor": 1}
    assert stats["quotable_chunks"] == 0


def test_bridge_diagnostics_embeddings_unavailable(tmp_path, monkeypatch):
    cfg = TempConfig(str(tmp_path),
                     overrides={"embeddings.enabled": False})
    monkeypatch.setattr(hc, "ConfigManager", lambda: cfg)
    s = hc.HoardCore()
    diag: dict = {}
    out = s._bridge_candidates(["F1", "F2"], 0.55, 8, diagnostics=diag)
    assert out == []
    assert diag["reason"] == "embeddings_unavailable"


# --------------------------------------------------------------------------
# Discovery ranking + wave backfill + negative cache
# --------------------------------------------------------------------------

def test_discover_wave_backfill_and_negative_cache(tmp_path, monkeypatch):
    s = _front_scraper(tmp_path, monkeypatch, [])
    urls = ["https://a.test/1.pdf", "https://www.researchgate.net/x",
            "https://b.test/2", "https://c.test/3", "https://d.test/4",
            "https://e.test/5"]
    results = [hc.SearchResult(title=u, url=u) for u in urls]

    async def fake_search(q, max_results=10, strategy=None):
        return results

    s.discovery.search = fake_search  # type: ignore[method-assign]
    waves: list[list[str]] = []

    async def fake_ingest_many(targets, strategy, force_refresh,
                               extra_meta=None):
        waves.append(list(targets))
        ledger = {}
        for u in targets:
            st = ("skipped_junk" if "c.test" in u
                  else "cached" if "d.test" in u else "ingested")
            ledger[u] = {"status": st}
        s.last_ingest_report = {
            "urls": ledger,
            "summary": hc._summarize_ingest_ledger(ledger)}
        return [{"text": "x", "metadata": {"source_url": u}}
                for u in targets if ledger[u]["status"] == "ingested"]

    s._ingest_many = fake_ingest_many  # type: ignore[method-assign]
    asyncio.run(s._discover_and_ingest(
        "q", 3, "fast", False, extra_meta={"front": "F1"}))
    assert waves[0] == ["https://b.test/2", "https://c.test/3",
                        "https://d.test/4"]
    assert waves[1] == ["https://e.test/5", "https://a.test/1.pdf"]

    waves.clear()
    asyncio.run(s._discover_and_ingest(
        "q", 3, "fast", False, extra_meta={"front": "F1"}))
    assert all("c.test" not in u for wave in waves for u in wave)


def test_solver_binary_cookie_bounce(tmp_path):
    fetcher = _solver_fetcher(tmp_path)
    pdf = b"%PDF-1.4\nbody\n%%EOF"
    seen: dict = {}

    async def fake_curl(url, cookies_override=None):
        seen["cookies"] = cookies_override
        return None, pdf, "application/pdf", 200

    async def fake_cmd(payload, timeout):
        return {"status": "ok", "solution": {
            "status": 200, "url": "https://t.test/x.pdf",
            "headers": {"Content-Type": "application/pdf"},
            "response": "not-a-real-pdf-body",
            "cookies": [{"name": "cf_clearance", "value": "tok123"}]}}

    fetcher._fetch_curl_cffi = fake_curl  # type: ignore[method-assign]
    fetcher._solver_cmd = fake_cmd  # type: ignore[method-assign]
    _t, binary, _ct, _st = asyncio.run(
        fetcher._fetch_flaresolverr("https://t.test/x.pdf"))
    assert binary == pdf
    assert seen["cookies"]["cf_clearance"] == "tok123"
