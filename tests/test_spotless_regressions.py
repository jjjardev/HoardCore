"""Focused regression tests for the CC1–CC13 defect fixes (AC-1).

Each test corresponds to exactly one row in spec/cc-regressions.md and fails on
baseline c86f367. Keep the 1:1 mapping intact when editing this file.
"""

import asyncio
import json
import sys

import pytest

import hoardcore as hc
from tests.conftest import TempConfig


def _core(cfg, vault):
    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = cfg
    inst.vault = vault
    inst.vaults = [vault]
    return inst


def test_cc1_refused_binary_not_persisted(tmp_path):
    cfg = TempConfig(str(tmp_path), overrides={"storage.save_binary": True})
    vault = hc.VaultManager(cfg)
    inst = _core(cfg, vault)
    inst.save_binary = True
    inst.parser = hc.DocumentParser()
    inst.chunker = hc.SemanticChunker(cfg)

    class FakeFetcher:
        async def fetch(self, _url, _strategy):
            return (None, b"%PDF-1.7\ntruncated", "application/pdf", 404)

    inst.fetcher = FakeFetcher()
    chunks, meta = asyncio.run(
        inst._process_document("https://e.test/refused.pdf", "fast", True))
    assert meta.get("junk") or meta.get("error")
    bin_dir = tmp_path / "e.test" / "binaries"
    assert not bin_dir.exists() or not list(bin_dir.iterdir())


def test_cc2_nfkc_fullwidth_verify(tmp_path):
    cfg = TempConfig(str(tmp_path))
    vault = hc.VaultManager(cfg)
    inst = _core(cfg, vault)
    corpus = [
        ("https://e.test/ascii", "The ABC DEF protocol is documented here."),
        ("https://e.test/wide", "The ＡＢＣ ＤＥＦ protocol is documented here."),
    ]
    for url, text in corpus:
        vault.index_document(url, [hc.Chunk(
            text=text, metadata={"header_path": "A", "source": url})], {})
    assert inst.verify_claim("The ＡＢＣ ＤＥＦ protocol is documented here.") == "verified"
    assert inst.verify_claim("The ABC DEF protocol is documented here.") == "verified"


def test_cc3_flag_first_positional_value():
    assert hc._normalize_argv(["--json", "search", "my query"]) == [
        "_", "--action", "search", "--query", "my query", "--json"]
    assert hc._normalize_argv(["--vault", "x", "search", "q"]) == [
        "_", "--action", "search", "--query", "q", "--vault", "x"]
    assert hc._normalize_argv(["--log-level", "error", "stats"]) == [
        "_", "--action", "stats", "--log-level", "error"]


def test_cc4_solver_destroy_concurrent_routing(tmp_path):
    cfg = TempConfig(str(tmp_path), overrides={"solver.enabled": True})
    f = hc.NetworkFetcher(cfg)
    entered = asyncio.Event()
    release = asyncio.Event()
    seen = []

    async def fake_cmd(payload, _timeout):
        sid = payload["session"]
        route = getattr(hc, "_SOLVER_ROUTE", None)
        seen.append((sid, route.get() if route is not None else None))
        entered.set()
        await release.wait()
        return {"status": "ok"}

    f._solver_cmd = fake_cmd  # type: ignore[method-assign]

    async def run():
        t1 = asyncio.create_task(f._destroy_solver_session("sidA", "http://a/v1"))
        await entered.wait()
        t2 = asyncio.create_task(f._destroy_solver_session("sidB", "http://b/v1"))
        await asyncio.sleep(0)
        release.set()
        assert await asyncio.gather(t1, t2) == [True, True]

    asyncio.run(run())
    by_sid = dict(seen)
    assert by_sid["sidA"] == {"sid": "sidA", "url": "http://a/v1"}
    assert by_sid["sidB"] == {"sid": "sidB", "url": "http://b/v1"}


def test_cc5_pending_destroy_chain(tmp_path):
    cfg = TempConfig(str(tmp_path), overrides={
        "solver.enabled": True, "solver.session_reuse": True})
    f = hc.NetworkFetcher(cfg)
    f._solver_pending_destroy = ("sid0", "http://primary:8191/v1")
    f._solver_session = "sid_prev"
    f._solver_session_url = "http://secondary:8191/v1"
    f._solver_session_established = False

    async def fake_cmd(payload, _timeout):
        if (payload.get("cmd") == "sessions.destroy"
                and payload.get("session") == "sid_prev"):
            return {"status": "error", "message": "not acknowledged"}
        return {"status": "ok", "solution": {"response": "ok", "status": 200}}

    f._solver_cmd = fake_cmd  # type: ignore[method-assign]
    asyncio.run(f._ensure_solver_session())
    assert f._solver_pending_destroy == ("sid0", "http://primary:8191/v1")
    assert ("sid_prev", "http://secondary:8191/v1") in f._solver_pending_destroy_extra
    assert "sid_prev" in f._solver_finalizers


def test_cc6_solver_owner_http_error_status(tmp_path, monkeypatch):
    cfg = TempConfig(str(tmp_path), overrides={
        "solver.enabled": True, "solver.session_reuse": True})
    f = hc.NetworkFetcher(cfg)
    owner = "http://owner:8191/v1"
    f._solver_urls = [owner]
    f._solver_session = "sid1"
    f._solver_session_url = owner
    f._solver_session_established = True
    f._ssrf_protected = False

    class FakeResp:
        def __init__(self, status):
            self.status = status
            self.content = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def json(self):
            if self.status != 200:
                return {"status": "error", "message": f"HTTP {self.status}"}
            return {"status": "ok", "solution": {
                "status": 200, "url": "https://public.test/page",
                "response": "<html>solved</html>"}}

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def post(self, _url, **kwargs):
            payload = kwargs.get("json") or {}
            # Owner returns an HTTP 500 for session-scoped requests but is
            # healthy for stateless ones: the error status must not be read
            # as transport unreachability and drop the reusable session.
            return FakeResp(500 if payload.get("session") else 200)

    monkeypatch.setattr(hc.aiohttp, "ClientSession", lambda: FakeSession())
    text, _body, _ct, status = asyncio.run(
        f._fetch_flaresolverr("https://public.test/page"))
    # The HTTP error status is reported as a solve failure, NOT conflated
    # with transport unreachability: the reusable session stays intact.
    assert text is None and status != 200
    assert f._solver_session == "sid1"
    assert f._solver_pending_destroy is None


def test_cc7_fts_pool_scales_with_limit(tmp_path):
    cfg = TempConfig(str(tmp_path), overrides={
        "embeddings.fts_fast_path": False,
        "indexer.search_limit": 20,
        "embeddings.top_k": 0,
    })
    vault = hc.VaultManager(cfg)
    for i in range(80):
        vault.index_document(f"https://e.test/p{i}", [hc.Chunk(
            text=f"topic alpha document number {i} with distinctive prose",
            metadata={"header_path": "A", "source": f"https://e.test/p{i}"})], {})
    hits = vault._search_hybrid("topic alpha", 70, None)
    assert len(hits) == 70


def test_cc8_empty_vault_name_refused(tmp_path):
    cfg = TempConfig(str(tmp_path))
    for bad in ("..", ".", "---"):
        with pytest.raises(ValueError, match="invalid vault name"):
            hc.VaultManager(cfg, vault_name=bad)


def test_cc9_unhandled_exception_json_error_doc(monkeypatch, capsys):
    def boom(*_args, **_kwargs):
        raise RuntimeError("corrupt vault")

    monkeypatch.setattr(hc, "_main_impl", boom)
    with pytest.raises(SystemExit) as exc:
        asyncio.run(hc.main(["--json", "stats"]))
    assert exc.value.code == 2
    docs = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert len(docs) == 1
    assert docs[0]["action"] == "stats" and docs[0]["exit"] == 2
    assert "corrupt vault" in docs[0]["error"]


def test_cc10_explicit_zero_entity_anchor_min(tmp_path):
    class Cfg:
        def get(self, key, default=None):
            return {"solve.topic_anchor_min": 1,
                    "solve.entity_anchor_min": 0,
                    "solve.front_overlap_min": 0}.get(key, default)

    inst = hc.HoardCore.__new__(hc.HoardCore)
    inst.config = Cfg()
    chunk = hc.Chunk(text="topic anchor appears in this distinctive front passage",
                     metadata={"header_path": "A"})
    kept, stats = inst._filter_front_relevant(
        [chunk], "front", {"topic"}, {"bacolod"})
    assert len(kept) == 1 and stats["dropped"] == 0


def test_cc11_lint_backtick_offset(tmp_path):
    inst = hc.HoardCore.__new__(hc.HoardCore)
    path = tmp_path / "a.md"
    path.write_text(
        '`code` [E] earlier note and "a verbatim quote long enough to pass" [V#1]\n\n'
        "## Source Links / Citations\n\n"
        "[#1] https://e.test/p\n",
        encoding="utf-8")
    report = inst.lint_artifact(str(path), strict=True)
    assert any(f["type"] == "v_on_analysis_line" for f in report["findings"])


def test_cc12_migration_updates_pool_page_size(tmp_path):
    cfg = TempConfig(str(tmp_path))
    vault = hc.VaultManager(cfg)
    assert vault.migrate_page_size(8192) == "migrated"
    assert vault._pool.page_size == 8192


def test_cc13_solver_cmd_no_redirects(tmp_path, monkeypatch):
    cfg = TempConfig(str(tmp_path), overrides={"solver.enabled": True})
    f = hc.NetworkFetcher(cfg)
    posted = []

    class FakeResp:
        status = 200
        content = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def json(self):
            return {"status": "ok"}

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def post(self, _url, **kwargs):
            posted.append(kwargs)
            return FakeResp()

    monkeypatch.setattr(hc.aiohttp, "ClientSession", lambda: FakeSession())
    result = asyncio.run(f._solver_cmd(
        {"cmd": "request.get", "cookies": [{"name": "cf_clearance", "value": "x"}]},
        hc.ClientTimeout(total=5)))
    assert result == {"status": "ok"}
    assert posted and posted[0].get("allow_redirects") is False


def test_refactor_audit_ac1_fullwidth_norm_probe(tmp_path):
    cfg = TempConfig(str(tmp_path))
    vault = hc.VaultManager(cfg)
    inst = _core(cfg, vault)
    for i, text in enumerate(("ＡＢＣ", "ＡＢＣ-１２３", "１２３ ４５６")):
        vault.index_document(f"https://e.test/w{i}", [hc.Chunk(
            text=text, metadata={"header_path": "A",
                                 "source": f"https://e.test/w{i}"})], {})
    for claim in ("ABC", "ABC-123", "123 456"):
        assert inst.verify_claim(claim) == "verified", claim


def test_refactor_audit_ac2_top_k_zero_disables_vector(tmp_path, monkeypatch):
    cfg = TempConfig(str(tmp_path), overrides={
        "embeddings.fts_fast_path": False, "embeddings.top_k": 0})
    vault = hc.VaultManager(cfg)
    for i in range(5):
        vault.index_document(f"https://e.test/p{i}", [hc.Chunk(
            text=f"topic alpha distinctive prose {i}",
            metadata={"header_path": "A", "source": f"https://e.test/p{i}"})], {})
    monkeypatch.setattr(vault.embeddings, "vectorize",
                        lambda _q: (_ for _ in ()).throw(AssertionError("vector leg ran")))
    hits = vault._search_hybrid("topic alpha", 5, None)
    assert len(hits) == 5


def test_refactor_audit_ac3_json_error_default_argv(monkeypatch, capsys):
    def boom(*_args, **_kwargs):
        raise RuntimeError("corrupt vault")

    monkeypatch.setattr(hc, "_main_impl", boom)
    monkeypatch.setattr(sys, "argv", ["hoardcore", "--json", "stats"])
    with pytest.raises(SystemExit) as exc:
        asyncio.run(hc.main())
    assert exc.value.code == 2
    docs = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert len(docs) == 1 and docs[0]["action"] == "stats" and docs[0]["exit"] == 2


def test_refactor_audit_ac4_sitemap_xml_comment():
    xml = ('<?xml version="1.0"?><urlset><!-- note -->'
           '<url><loc>https://e.test/a</loc></url></urlset>')
    assert hc.CrawlerPlanner._extract_locs(xml) == ["https://e.test/a"]
