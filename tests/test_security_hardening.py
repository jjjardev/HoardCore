"""Security-hardening regressions (TAM brownfield fix round, NET-01..06/08).

Each test pins one audit finding: a reproduced bypass must stay refused.
Findings carry their swarm ids so a failure names the contract item.
"""

import asyncio
import io
import json
import select
import socket
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import hoardcore as hc
from tests.conftest import TempConfig


def _public_dns(host, port, proto=0, *a, **k):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _dead_dns(host, port, proto=0, *a, **k):
    raise OSError("nxdomain")


# --- NET-01: trailing-dot blocklist bypass + fail-open unresolvable --------

def test_net01_trailing_dot_hosts_blocked_even_when_public(monkeypatch):
    monkeypatch.setattr(hc.socket, "getaddrinfo", _public_dns)
    assert not hc.NetworkFetcher.validate_url_target("https://metadata.google./")
    assert not hc.NetworkFetcher.validate_url_target("https://metadata.google/")
    assert not hc.NetworkFetcher.validate_url_target("https://a.internal./")
    assert not hc.NetworkFetcher.validate_url_target("https://localhost./")
    assert hc.NetworkFetcher.validate_url_target("https://example.com./")


def test_net01_unresolvable_host_refused_fail_closed(monkeypatch):
    monkeypatch.setattr(hc.socket, "getaddrinfo", _dead_dns)
    assert not hc.NetworkFetcher.validate_url_target("https://nonexistent.invalid/")
    assert not hc.NetworkFetcher.validate_url_target("http://metadata.google./")


def test_net01_public_host_still_allowed(monkeypatch):
    monkeypatch.setattr(hc.socket, "getaddrinfo", _public_dns)
    assert hc.NetworkFetcher.validate_url_target("https://example.com/page")


def test_net01_classification_uses_single_dns_lookup(tmp_path, monkeypatch):
    """AF-07: classification must come from the SAME lookup that refused —
    a flapping resolver must not flip SSRF_BLOCKED <-> FETCH_FAILED."""
    import pytest
    f = hc.NetworkFetcher(TempConfig(str(tmp_path)))
    calls = {"n": 0}

    def flap(host, port, proto=0, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                     ("169.254.169.254", port))]
        raise OSError("nxdomain")

    monkeypatch.setattr(hc.socket, "getaddrinfo", flap)
    with pytest.raises(RuntimeError, match="SSRF_BLOCKED"):
        asyncio.run(f.fetch("https://flap.test/", "fast"))
    assert calls["n"] == 1

    calls["n"] = 0

    def flap2(host, port, proto=0, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("nxdomain")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 ("169.254.169.254", port))]

    monkeypatch.setattr(hc.socket, "getaddrinfo", flap2)
    with pytest.raises(RuntimeError, match="FETCH_FAILED"):
        asyncio.run(f.fetch("https://flap.test/", "fast"))
    assert calls["n"] == 1


def test_net01_preflight_classification(tmp_path, monkeypatch):
    """RG-17: preflight maps dead DNS to PREFLIGHT_ERROR, blocked to SSRF."""
    import pytest
    cfg = TempConfig(str(tmp_path), {
        "auth.cookie_string": "sid=x", "network.enable_preflight": True})
    f = hc.NetworkFetcher(cfg)
    monkeypatch.setattr(hc.socket, "getaddrinfo", _dead_dns)
    with pytest.raises(RuntimeError, match="PREFLIGHT_ERROR"):
        asyncio.run(f.preflight("https://nonexistent.invalid/"))
    monkeypatch.setattr(hc.socket, "getaddrinfo", _public_dns)
    with pytest.raises(RuntimeError, match="SSRF_BLOCKED"):
        asyncio.run(f.preflight("https://metadata.google./"))


def test_net01_entry_classification_unresolvable_is_fetch_failure(tmp_path, monkeypatch):
    """Refused != SSRF_BLOCKED for dead DNS: the batch ledger/exit-1
    contract depends on unresolvable surfacing as FETCH_FAILED."""
    import pytest
    monkeypatch.setattr(hc.socket, "getaddrinfo", _dead_dns)
    f = hc.NetworkFetcher(TempConfig(str(tmp_path)))
    with pytest.raises(RuntimeError, match="FETCH_FAILED"):
        asyncio.run(f.fetch("https://nonexistent.invalid/", "fast"))
    with pytest.raises(RuntimeError, match="SSRF_BLOCKED"):
        asyncio.run(f.fetch("https://metadata.google./", "fast"))


# --- NET-02: embedded-IPv4 encodings ---------------------------------------

def test_net02_embedded_ipv4_private_forms_refused():
    is_pub = hc.NetworkFetcher._is_public_ip
    assert not is_pub("64:ff9b::a9fe:a9fe")          # NAT64 -> 169.254.169.254
    assert not is_pub("64:ff9b::7f00:0001")          # NAT64 -> 127.0.0.1
    assert not is_pub("::a9fe:a9fe")                 # IPv4-compatible ::/96
    assert not is_pub("::169.254.169.254")
    assert not is_pub("2002:a9fe:a9fe::")            # 6to4 -> metadata
    assert is_pub("64:ff9b::808:808")                # NAT64 -> 8.8.8.8
    assert is_pub("::808:808")                       # ::/96 -> 8.8.8.8
    assert is_pub("8.8.8.8")
    assert not is_pub("::ffff:169.254.169.254")      # pre-existing mapped guard
    # AF-01 (verification round): IPv4-translated forms.
    assert not is_pub("::ffff:0:a9fe:a9fe")
    assert not is_pub("::ffff:a9fe:a9fe")
    # AF-02: ISATAP embedding in a global unicast prefix.
    assert not is_pub("2606:4700:4700::5efe:a9fe:a9fe")
    assert is_pub("2606:4700:4700::5efe:808:808")
    # Teredo with a private XOR-obscured client; local-use NAT64 /48.
    assert not is_pub("2001:0:4136:e378:8000:63bf:3fff:fdd2")
    assert not is_pub("64:ff9b:1:a9fe:a9fe::")


# --- NET-03: cookie scope (host AND scheme) --------------------------------

def test_net03_cookie_hop_rules():
    allowed = hc.NetworkFetcher._cookies_allowed_for_hop
    assert allowed("https://ex.test/a", "https://ex.test/b")
    assert not allowed("https://ex.test/a", "http://ex.test/b")   # downgrade
    assert allowed("http://ex.test/a", "http://ex.test/b")
    assert not allowed("https://ex.test/a", "https://other.test/b")
    assert allowed("https://EX.test/a", "https://ex.test/b")     # case-fold host


def test_net03_curl_leg_recomputes_cookies_per_hop(tmp_path, monkeypatch):
    monkeypatch.setattr(hc, "CURL_AVAILABLE", True)
    monkeypatch.setattr(hc.NetworkFetcher, "validate_url_target",
                        staticmethod(lambda _u: True))
    seen_cookies = []
    replies = [
        {"status": 302, "location": "http://x.test/redir",
         "final_url": "https://x.test/", "content_type": "text/html",
         "text": None, "binary_b64": None},
        {"status": 302, "location": "https://x.test/final",
         "final_url": "http://x.test/redir", "content_type": "text/html",
         "text": None, "binary_b64": None},
        {"status": 200, "location": None, "final_url": "https://x.test/final",
         "content_type": "text/html", "text": "landed", "binary_b64": None},
    ]

    def fake_run(argv, input=None, **k):
        seen_cookies.append(dict(json.loads(input).get("cookies") or {}))
        out = replies.pop(0)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(out), stderr="")

    monkeypatch.setattr(hc.subprocess, "run", fake_run)
    cfg = TempConfig(str(tmp_path), {"auth.cookie_string": "sid=sekret"})
    f = hc.NetworkFetcher(cfg)
    out = asyncio.run(f._fetch_curl_cffi("https://x.test/start"))
    assert out[0] == "landed"
    assert seen_cookies[0] == {"sid": "sekret"}   # origin https: cookies ride
    assert seen_cookies[1] == {}                  # https->http downgrade: none
    assert seen_cookies[2] == {"sid": "sekret"}   # back on https origin: restored


# --- NET-04/05: archive decompression caps ---------------------------------

def _epub_bytes_two_chapters():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?>'
            '<container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            "<rootfiles><rootfile full-path=\"OEBPS/content.opf\" "
            'media-type="application/oebps-package+xml"/></rootfiles></container>')
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
            '<metadata><dc:title '
            'xmlns:dc="http://purl.org/dc/elements/1.1/">T</dc:title></metadata>'
            '<manifest>'
            '<item id="c1" href="chap1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="c2" href="chap2.xhtml" media-type="application/xhtml+xml"/>'
            '</manifest><spine><itemref idref="c1"/><itemref idref="c2"/></spine>'
            '</package>')
        zf.writestr("OEBPS/chap1.xhtml",
                    "<html><body><p>alphachapter content here</p></body></html>")
        zf.writestr("OEBPS/chap2.xhtml",
                    "<html><body><p>betachapter content here</p></body></html>")
    return buf.getvalue()


def test_net04_epub_cumulative_cap_skips_later_chapters():
    hc.DocumentParser._import_binary_parsers()
    # One chapter fits under the cap; both together do not.
    cap = len("<html><body><p>alphachapter content here</p></body></html>") + 5
    text, meta = asyncio.run(
        hc.DocumentParser.parse_epub(_epub_bytes_two_chapters(), cap))
    assert "alphachapter" in text
    assert "betachapter" not in text


def test_net04_epub_tiny_cap_extracts_nothing():
    text, _meta = asyncio.run(
        hc.DocumentParser.parse_epub(_epub_bytes_two_chapters(), 10))
    assert "alphachapter" not in text and "betachapter" not in text


def test_net05_docx_oversize_declared_xml_refused():
    import pytest
    docx = pytest.importorskip("docx")
    d = docx.Document()
    d.add_paragraph("quarterly harvest report")
    buf = io.BytesIO()
    d.save(buf)
    text, meta = asyncio.run(hc.DocumentParser.parse_docx(buf.getvalue(), 10))
    assert text == "" and meta.get("parser") == "failed"
    assert "DOCX_TOO_LARGE" in meta.get("error", "")
    # Same document under a sane cap parses (guard is not a blanket refusal).
    text, _meta = asyncio.run(hc.DocumentParser.parse_docx(buf.getvalue()))
    assert "harvest" in text


# --- NET-06: streamed caps in curl child + solver envelope ------------------

class _BodyHandler(BaseHTTPRequestHandler):
    body = b""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *a):
        pass


def _run_curl_child(body: bytes, max_bytes: int):
    _BodyHandler.body = body
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BodyHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        payload = {"url": f"http://127.0.0.1:{port}/p", "cookies": {},
                   "headers": {}, "timeout": 10, "max_bytes": max_bytes}
        proc = subprocess.run([sys.executable, "-c", hc._CURL_CHILD],
                              input=json.dumps(payload), capture_output=True,
                              text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)
    finally:
        server.shutdown()


def test_net06_curl_child_streams_and_refuses_oversize():
    out = _run_curl_child(b"x" * 5000, 1000)
    assert out.get("error") == "BODY_TOO_LARGE"
    out = _run_curl_child(b"hello streamed world", 1000)
    assert out.get("text") == "hello streamed world"


def test_net06_solver_envelope_capped_and_mapped_to_413(tmp_path, monkeypatch):
    cfg = TempConfig(str(tmp_path), {"solver.enabled": True,
                                     "network.max_body_bytes": 1000})
    f = hc.NetworkFetcher(cfg)

    # Envelope cap is 1.5*max_body + 1MB, so the payload must clear that
    # slack (a merely-over-body-cap reply is refused later, at 413, by
    # _fetch_flaresolverr's own check — also covered below).
    oversize = json.dumps({"status": "ok", "solution": {
        "status": 200, "response": "y" * 2_000_000}}).encode()

    class _Content:
        async def iter_chunked(self, _n=65536):
            yield oversize

    class _Resp:
        status = 200
        content = _Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(hc.aiohttp, "ClientSession", lambda *a, **k: _Session())
    data = asyncio.run(f._solver_cmd({"cmd": "request.get"}, hc.ClientTimeout(total=5)))
    assert data.get("message") == "BODY_TOO_LARGE"

    async def fake_cmd(payload, timeout):
        return {"status": "error", "message": "BODY_TOO_LARGE"}

    f._solver_cmd = fake_cmd  # type: ignore[method-assign]
    f._solver_session = ""
    out = asyncio.run(f._fetch_flaresolverr("https://t.test/x"))
    assert out[3] == 413


# --- NET-08: plugin fetchers/providers bounded ------------------------------

def test_net08_plugin_fetcher_timeout_and_cap(tmp_path):
    cfg = TempConfig(str(tmp_path), {"network.max_body_bytes": 1000,
                                     "general.timeout_seconds": 2})
    f = hc.NetworkFetcher(cfg)
    f._timeout = 0.05
    started = asyncio.Event()
    cancelled = {"n": 0}

    async def slow(url):
        started.set()
        try:
            await asyncio.Event().wait()  # hang until wait_for cancels us
        except asyncio.CancelledError:
            cancelled["n"] += 1
            raise
        return ("late", None, "text/html", 200)

    f.plugin_fetchers = {"slow": slow}
    out = asyncio.run(f._try_plugin_fetchers("https://x.test/"))
    assert out[0] is None and started.is_set() and cancelled["n"] == 1

    async def fat(url):
        return ("z" * 5000, None, "text/html", 200)

    f.plugin_fetchers = {"fat": fat}
    out = asyncio.run(f._try_plugin_fetchers("https://x.test/"))
    assert out[0] is None


def test_net08_plugin_provider_timeout_and_result_cap(tmp_path):
    cfg = TempConfig(str(tmp_path), {"discovery.max_retries": 0})

    class FakeFetcher:
        _timeout = 0.05

        async def fetch(self, url, strategy):
            return (None, None, "")

    p = hc.WebSearchProvider(cfg, FakeFetcher())
    started = asyncio.Event()
    cancelled = {"n": 0}

    async def slow(q, n):
        started.set()
        try:
            await asyncio.Event().wait()  # hang until wait_for cancels us
        except asyncio.CancelledError:
            cancelled["n"] += 1
            raise
        return []

    p.plugin_providers = {"slow": slow}
    assert asyncio.run(p.search("q", max_results=5)) == []
    assert started.is_set() and cancelled["n"] == 1

    async def fat(q, n):
        return [hc.SearchResult(title="t" * 9000, url="https://x.test/")
                for _ in range(100)]

    p.plugin_providers = {"fat": fat}
    res = asyncio.run(p.search("q", max_results=5))
    assert len(res) == 5
    assert all(len(r.title) <= 8192 for r in res)


def test_net08_provider_infinite_generator_is_bounded(tmp_path):
    """AF-05: a lazy/infinite iterable must not hang discovery — bounded
    materialization stops at max_results inside the timeout."""
    cfg = TempConfig(str(tmp_path), {"discovery.max_retries": 0})

    class FakeFetcher:
        _timeout = 0.2

        async def fetch(self, url, strategy):
            return (None, None, "")

    p = hc.WebSearchProvider(cfg, FakeFetcher())
    produced = {"n": 0}

    def gen(q, n):
        while True:
            produced["n"] += 1
            yield hc.SearchResult(title="x", url="https://x.test/")

    p.plugin_providers = {"gen": gen}
    res = asyncio.run(p.search("q", max_results=5))
    assert len(res) == 5
    assert produced["n"] == 5, "materialization must stop at max_results"


def test_net04_epub_total_declared_bomb_uses_capped_fallback():
    """AF-03: a huge non-document member must not be inflated by ebooklib;
    total declared size past 4x cap routes to the zipfile fallback."""
    hc.DocumentParser._import_binary_parsers()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("OEBPS/chap1.xhtml",
                    "<html><body><p>fallbackchapter text</p></body></html>")
        zf.writestr("OEBPS/big.png", b"\0" * 3000)
    text, meta = asyncio.run(hc.DocumentParser.parse_epub(buf.getvalue(), 100))
    assert "fallbackchapter" in text
    if hc.EPUB_AVAILABLE:
        assert meta.get("parser") == "zipfile_fallback"


def test_net06_curl_child_closes_oversize_stream_promptly():
    """AF-04: on oversize the child must CLOSE the stream, not drain a
    slow-drip body to its end (or the parent's kill timeout)."""
    child_done = threading.Event()
    client_closed = threading.Event()
    handler_done = threading.Event()

    class _DripHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", "4000")
            self.end_headers()
            try:
                self.wfile.write(b"x" * 2000)
                self.wfile.flush()
                # Hold the rest of the body until the child decides: no
                # wall-clock sleep, so a draining child cannot outrun a timer.
                child_done.wait(timeout=10)
                ready, _, _ = select.select([self.connection], [], [], 0.2)
                if ready and self.connection.recv(1, socket.MSG_PEEK) == b"":
                    client_closed.set()
            except (BrokenPipeError, ConnectionResetError, OSError):
                client_closed.set()
            finally:
                handler_done.set()

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _DripHandler)
    server.daemon_threads = True
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        payload = {"url": f"http://127.0.0.1:{port}/p", "cookies": {},
                   "headers": {}, "timeout": 10, "max_bytes": 1000}
        proc = subprocess.run([sys.executable, "-c", hc._CURL_CHILD],
                              input=json.dumps(payload), capture_output=True,
                              text=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)
        assert out.get("error") == "BODY_TOO_LARGE"
        child_done.set()
        handler_done.wait(timeout=2)
        assert client_closed.is_set(), \
            "child drained the drip instead of closing the oversize stream"
    finally:
        child_done.set()
        handler_done.wait(timeout=2)
        server.shutdown()


def test_net06_solver_envelope_end_to_end_413(tmp_path, monkeypatch):
    """RG-08: real _solver_cmd streaming + real _fetch_flaresolverr 413 on
    a body over max_body_bytes but under the envelope cap."""
    cfg = TempConfig(str(tmp_path), {"solver.enabled": True,
                                     "network.max_body_bytes": 1000})
    f = hc.NetworkFetcher(cfg)
    f._ssrf_protected = False

    def _resp_for(payload):
        if payload.get("cmd") == "sessions.create":
            return {"status": "ok", "session": payload.get("session")}
        return {"status": "ok", "solution": {
            "status": 200, "url": "https://t.test/x",
            "headers": {"Content-Type": "text/html"},
            "response": "y" * 5000}}

    class _Content:
        def __init__(self, data):
            self.data = data

        async def iter_chunked(self, _n=65536):
            yield self.data

    class _Resp:
        status = 200

        def __init__(self, payload):
            self.content = _Content(json.dumps(_resp_for(payload)).encode())

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, url, json=None, timeout=None, **kwargs):  # noqa: A002
            return _Resp(json or {})

    monkeypatch.setattr(hc.aiohttp, "ClientSession", lambda *a, **k: _Session())
    out = asyncio.run(f._fetch_flaresolverr("https://t.test/x"))
    assert out[3] == 413
