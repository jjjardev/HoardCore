"""Lifecycle tests for FlareSolverr browser-session release.

A reused solver session holds a headless Chromium context ON THE SOLVER HOST
and lives server-side — it outlives the HoardCore process unless explicitly
destroyed via `sessions.destroy`. These tests pin the release contract:
`aclose()` destroys the session, and the CLI's central sweep reaches every
live fetcher on every exit path.
"""

import asyncio
import gc
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import hoardcore as hc
from tests.conftest import TempConfig


class _FakeSolverResp:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._data

    def __init__(self, data):
        self._data = data


class _RecordingSolver:
    """Stand-in for aiohttp.ClientSession that records solver commands."""

    def __init__(self, handler):
        self.handler = handler
        self.commands: list[dict] = []

    def __call__(self, *a, **k):
        outer = self

        class _S:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def post(self, url, json=None, timeout=None):  # noqa: A002
                outer.commands.append(dict(json or {}))
                return _FakeSolverResp(outer.handler(json or {}))

        return _S()


class _FakeHttpSession:
    """Minimal stand-in for the shared aiohttp session (closed flag)."""

    def __init__(self):
        self.closed = False
        self.close_calls = 0

    async def close(self):
        self.closed = True
        self.close_calls += 1


def _ok_handler(payload):
    cmd = payload.get("cmd")
    if cmd == "sessions.create":
        return {"status": "ok", "session": payload.get("session")}
    return {"status": "ok", "solution": {
        "status": 200, "url": payload.get("url", "https://e.test/p"),
        "headers": {"Content-Type": "text/html"}, "response": "solved"}}


def _solver_fetcher(tmp_path, overrides=None):
    cfg = {"solver.enabled": True}
    cfg.update(overrides or {})
    f = hc.NetworkFetcher(TempConfig(str(tmp_path), cfg))
    # Fake solver hosts (e.test) are unresolvable; fail-closed SSRF would
    # refuse the fake final URL before lifecycle assertions run. The gate
    # is pinned in tests/test_security_hardening.py.
    f._ssrf_protected = False
    return f


def test_aclose_destroys_solver_session_first(tmp_path, monkeypatch):
    """aclose() is the single release point: the server-side browser session
    is destroyed before the HTTP session is closed."""
    fake = _RecordingSolver(_ok_handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path)

    # A solve creates the reused session.
    asyncio.run(f._fetch_flaresolverr("https://e.test/p"))
    sid = f._solver_session
    assert sid, "a solve must create a reused session under session_reuse"

    # Attach a fake shared HTTP session so we can observe the release order.
    http = _FakeHttpSession()
    f._aio_session = http

    destroys: list[int] = []
    real_close = f.close_solver_session

    async def spy_close():
        destroys.append(http.close_calls)  # record position BEFORE http close
        await real_close()

    monkeypatch.setattr(f, "close_solver_session", spy_close)
    asyncio.run(f.aclose())

    assert [c.get("cmd") for c in fake.commands].count("sessions.destroy") == 1
    assert f._solver_session is None
    assert http.closed and http.close_calls == 1
    # Solver teardown happened while the HTTP session was still open.
    assert destroys == [0]


def test_aclose_is_idempotent(tmp_path, monkeypatch):
    fake = _RecordingSolver(_ok_handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path)
    f._solver_session = "hc-test"
    asyncio.run(f.aclose())
    asyncio.run(f.aclose())
    assert [c.get("cmd") for c in fake.commands].count("sessions.destroy") == 1


def test_session_reused_within_run_destroyed_at_release(tmp_path, monkeypatch):
    """The reuse contract: one sessions.create per run no matter how many
    solves; the destroy happens only at release (aclose), never mid-run."""
    fake = _RecordingSolver(_ok_handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path)
    for _ in range(3):
        text, _b, _c, status = asyncio.run(f._fetch_flaresolverr("https://e.test/p"))
        assert status == 200 and text == "solved"
    creates = [c for c in fake.commands if c.get("cmd") == "sessions.create"]
    assert len(creates) == 1
    assert [c.get("cmd") for c in fake.commands].count("sessions.destroy") == 0
    asyncio.run(f.aclose())
    assert [c.get("cmd") for c in fake.commands].count("sessions.destroy") == 1


def test_central_sweep_reaches_every_live_fetcher(tmp_path, monkeypatch):
    """main()'s finally delegates to _close_live_fetchers(): every registered
    fetcher's solver session is destroyed, whatever the exit path."""
    fake = _RecordingSolver(_ok_handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f1 = _solver_fetcher(tmp_path)
    f2 = _solver_fetcher(tmp_path)
    f1._solver_session = "hc-one"
    f2._solver_session = "hc-two"
    asyncio.run(hc._close_live_fetchers())
    destroyed = [c.get("session") for c in fake.commands
                 if c.get("cmd") == "sessions.destroy"]
    assert sorted(destroyed) == ["hc-one", "hc-two"]
    assert f1._solver_session is None and f2._solver_session is None


def test_sweep_tolerates_dead_fetchers_and_unreachable_solver(tmp_path):
    """A fetcher whose solver is gone (or already half-dead) must never turn
    the exit-path sweep into a crash."""
    f = _solver_fetcher(tmp_path)
    f._solver_session = "hc-gone"

    async def boom():
        raise RuntimeError("solver container stopped")

    f.close_solver_session = boom  # type: ignore[method-assign]
    asyncio.run(hc._close_live_fetchers())  # must not raise
    # And a fetcher with no session at all is a no-op.
    f2 = _solver_fetcher(tmp_path)
    f2._solver_session = None
    asyncio.run(hc._close_live_fetchers())


# ---------------------------------------------------------------------------
# HC-LC audit fixes (owner routing, verified/retryable destroy, races)
# ---------------------------------------------------------------------------

class _EndpointResp:
    def __init__(self, data, status=200):
        self._data = data
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._data


class _EndpointSolver:
    """Records (url, payload); handler may raise to simulate transport."""

    def __init__(self, handler):
        self.handler = handler
        self.commands: list[tuple[str, dict]] = []

    def __call__(self, *a, **k):
        outer = self

        class _S:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def post(self, url, json=None, timeout=None):  # noqa: A002
                outer.commands.append((url, dict(json or {})))
                result = outer.handler(url, json or {})
                status = 200
                if isinstance(result, tuple):
                    status, result = result
                return _EndpointResp(result, status)

        return _S()


def _ok(url, payload):
    if payload.get("cmd") == "sessions.create":
        return {"status": "ok", "session": payload.get("session")}
    if payload.get("cmd") == "sessions.destroy":
        return {"status": "ok"}
    return {"status": "ok", "solution": {
        "status": 200, "url": payload.get("url", "https://e.test/p"),
        "headers": {"Content-Type": "text/html"}, "response": "solved"}}


def test_lc01_session_commands_route_to_owning_endpoint(tmp_path, monkeypatch):
    primary, secondary = "http://primary.test/v1", "http://second.test/v1"

    def handler(url, payload):
        if url == primary:
            raise ConnectionRefusedError("primary down")
        return _ok(url, payload)

    fake = _EndpointSolver(handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path, {"solver.url": primary,
                                   "solver.urls": secondary})
    out = asyncio.run(f._fetch_flaresolverr("https://e.test/p"))
    assert out[0] == "solved"
    asyncio.run(f.close_solver_session())
    destroys = [u for u, c in fake.commands if c.get("cmd") == "sessions.destroy"]
    assert destroys == [secondary]
    gets = [u for u, c in fake.commands if c.get("cmd") == "request.get"]
    assert gets == [secondary]


def test_lc07_unacknowledged_destroy_warns_and_keeps_pending(tmp_path, monkeypatch, caplog):
    def handler(url, payload):
        if payload.get("cmd") == "sessions.destroy":
            return {"status": "error", "message": "no such session"}
        return _ok(url, payload)

    fake = _EndpointSolver(handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path)
    sid = asyncio.run(f._ensure_solver_session())
    with caplog.at_level(logging.WARNING, logger="hoardcore"):
        asyncio.run(f.close_solver_session())
    assert sid and sid in caplog.text and "not acknowledged" in caplog.text
    assert f._solver_pending_destroy == (sid, "http://localhost:8191/v1")


def test_lc08_failed_destroy_is_retried_by_next_close(tmp_path, monkeypatch):
    attempts = {"n": 0}

    def handler(url, payload):
        if payload.get("cmd") == "sessions.destroy":
            attempts["n"] += 1
            return {"status": "ok"} if attempts["n"] > 1 \
                else {"status": "error", "message": "busy"}
        return _ok(url, payload)

    fake = _EndpointSolver(handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path)
    asyncio.run(f._ensure_solver_session())
    asyncio.run(f.close_solver_session())
    assert attempts["n"] == 1 and f._solver_pending_destroy is not None
    asyncio.run(f.close_solver_session())
    assert attempts["n"] == 2 and f._solver_pending_destroy is None


def test_lc02_rejected_session_is_destroyed_before_stateless_retry(tmp_path, monkeypatch):
    def handler(url, payload):
        if payload.get("cmd") == "request.get" and payload.get("session"):
            return {"status": "error", "message": "Session not found"}
        return _ok(url, payload)

    fake = _EndpointSolver(handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path)
    sid = asyncio.run(f._ensure_solver_session())
    text, _b, _c, status = asyncio.run(f._fetch_flaresolverr("https://e.test/p"))
    assert status == 200 and text == "solved"
    cmds = [c.get("cmd") for _u, c in fake.commands]
    destroy_at = cmds.index("sessions.destroy")
    gets = [i for i, c in enumerate(fake.commands) if c[1].get("cmd") == "request.get"]
    assert fake.commands[destroy_at][1].get("session") == sid
    assert destroy_at < gets[1]  # destroy precedes the stateless retry


def test_lc03_rejection_clear_preserves_newer_session(tmp_path):
    f = _solver_fetcher(tmp_path)
    f._solver_session = "old-sid"
    f._solver_session_established = True
    commands = []

    async def fake_cmd(payload, timeout):
        commands.append(dict(payload))
        if payload.get("cmd") == "request.get" and payload.get("session"):
            # A racing task creates a fresh session while this rejection
            # is in flight (the IO lock was already released).
            f._solver_session = "new-sid"
            f._solver_session_established = True
            return {"status": "error", "message": "Session not found"}
        if payload.get("cmd") == "sessions.destroy":
            return {"status": "ok"}
        return {"status": "ok", "solution": {
            "status": 200, "url": payload.get("url", "https://e.test/p"),
            "headers": {"Content-Type": "text/html"}, "response": "solved"}}

    f._solver_cmd = fake_cmd  # type: ignore[method-assign]
    out = asyncio.run(f._fetch_flaresolverr("https://e.test/p"))
    assert out[0] == "solved"
    assert [c for c in commands if c.get("cmd") == "sessions.destroy"][0]["session"] == "old-sid"
    assert f._solver_session == "new-sid"


def test_lc11_create_timeout_is_not_replayed_on_next_endpoint(tmp_path, monkeypatch):
    primary, secondary = "http://primary.test/v1", "http://second.test/v1"

    def handler(url, payload):
        if url == primary and payload.get("cmd") == "sessions.create":
            raise TimeoutError("read timeout")
        return _ok(url, payload)

    fake = _EndpointSolver(handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path, {"solver.url": primary,
                                   "solver.urls": secondary})
    assert asyncio.run(f._ensure_solver_session()) is None
    creates = [u for u, c in fake.commands if c.get("cmd") == "sessions.create"]
    assert creates == [primary]
    # The ambiguous sid is parked pending-destroy (retried on close),
    # not forgotten (HC-LC-11 follow-up).
    sid = [c for _u, c in fake.commands
           if c.get("cmd") == "sessions.create"][0]["session"]
    assert f._solver_pending_destroy == (sid, primary)
    # And close now destroys it (handler serves destroy ok) + resets "".
    asyncio.run(f.close_solver_session())
    destroys = [c for _u, c in fake.commands if c.get("cmd") == "sessions.destroy"]
    assert [d["session"] for d in destroys] == [sid]
    assert f._solver_pending_destroy is None and f._solver_session is None


def test_lc06_failed_create_sentinel_resets_on_close(tmp_path, monkeypatch):
    state = {"fail": True}

    def handler(url, payload):
        if payload.get("cmd") == "sessions.create" and state["fail"]:
            return {"status": "error", "message": "solver busy"}
        return _ok(url, payload)

    fake = _EndpointSolver(handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path)
    assert asyncio.run(f._ensure_solver_session()) is None
    assert f._solver_session == ""
    asyncio.run(f.close_solver_session())
    assert f._solver_session is None
    state["fail"] = False
    assert asyncio.run(f._ensure_solver_session())


def test_lc05_session_ids_unique_within_same_second(tmp_path, monkeypatch):
    monkeypatch.setattr(hc.time, "time", lambda: 1_700_000_000)

    async def fake_cmd(payload, timeout):
        return {"status": "ok", "session": payload.get("session")}

    sids = set()
    for _ in range(2):
        f = _solver_fetcher(tmp_path)
        f._solver_cmd = fake_cmd  # type: ignore[method-assign]
        sids.add(asyncio.run(f._ensure_solver_session()))
    assert len(sids) == 2
    assert all(s.startswith("hc1700000000-") for s in sids)


def test_lc04_close_racing_ensure_destroys_the_new_session(tmp_path):
    f = _solver_fetcher(tmp_path)
    entered = asyncio.Event()
    release = asyncio.Event()
    destroyed = []

    async def fake_cmd(payload, timeout):
        if payload.get("cmd") == "sessions.create":
            entered.set()
            await release.wait()
            return {"status": "ok", "session": payload.get("session")}
        if payload.get("cmd") == "sessions.destroy":
            destroyed.append(payload.get("session"))
            return {"status": "ok"}
        return {"status": "ok"}

    f._solver_cmd = fake_cmd  # type: ignore[method-assign]

    async def _race():
        ensure_task = asyncio.create_task(f._ensure_solver_session())
        await entered.wait()
        sid = f._solver_session
        close_task = asyncio.create_task(f.close_solver_session())
        await asyncio.sleep(0)  # close blocks on the create lock
        release.set()
        await asyncio.gather(ensure_task, close_task)
        return sid

    sid = asyncio.run(_race())
    assert sid and destroyed == [sid]
    assert f._solver_session is None


def test_lc09_cancel_during_create_leaves_tracked_sid(tmp_path):
    f = _solver_fetcher(tmp_path)
    entered = asyncio.Event()
    destroyed = []

    async def fake_cmd(payload, timeout):
        if payload.get("cmd") == "sessions.create":
            entered.set()
            await asyncio.Event().wait()
            return {"status": "ok"}
        if payload.get("cmd") == "sessions.destroy":
            destroyed.append(payload.get("session"))
            return {"status": "ok"}
        return {"status": "ok"}

    f._solver_cmd = fake_cmd  # type: ignore[method-assign]

    async def _run():
        task = asyncio.create_task(f._ensure_solver_session())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return f._solver_session

    sid = asyncio.run(_run())
    assert sid  # assigned before the await: tracked, not lost
    assert not f._solver_session_established
    asyncio.run(f.close_solver_session())
    assert destroyed == [sid] and f._solver_session is None


def test_lc10_dropped_fetcher_finalizer_destroys_session(tmp_path):
    received = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received.append(json.loads(body or b"{}"))
            data = json.dumps({"status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        url = f"http://127.0.0.1:{port}/v1"
        # Closed fetcher: destroy via aclose path, finalizer detached.
        f1 = _solver_fetcher(tmp_path, {"solver.url": url})
        sid1 = asyncio.run(f1._ensure_solver_session())
        asyncio.run(f1.close_solver_session())
        del f1
        gc.collect()
        assert [r for r in received
                if r.get("cmd") == "sessions.destroy"] == [
            {"cmd": "sessions.destroy", "session": sid1}]
        # Dropped fetcher (no close): the finalizer destroys on GC.
        f2 = _solver_fetcher(tmp_path, {"solver.url": url})
        sid2 = asyncio.run(f2._ensure_solver_session())
        del f2
        gc.collect()
        destroys = [r["session"] for r in received
                    if r.get("cmd") == "sessions.destroy"]
        assert destroys == [sid1, sid2]
    finally:
        server.shutdown()


def test_lc01_owner_only_routing_recovers_statelessly(tmp_path, monkeypatch):
    """RG-10: session commands never leak to a non-owner endpoint; when
    the owner dies mid-session the solve retries statelessly instead."""
    primary, secondary = "http://primary.test/v1", "http://second.test/v1"

    def handler(url, payload):
        # Owner dies on the session-scoped solve itself (create worked).
        if url == primary and payload.get("cmd") == "request.get":
            raise ConnectionRefusedError("owner died")
        return _ok(url, payload)

    fake = _EndpointSolver(handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path, {"solver.url": primary,
                                   "solver.urls": secondary})
    text, _b, _c, status = asyncio.run(f._fetch_flaresolverr("https://e.test/p"))
    assert status == 200 and text == "solved"
    session_gets = [u for u, c in fake.commands
                    if c.get("cmd") == "request.get" and c.get("session")]
    assert session_gets == [primary]  # never offered to the secondary
    assert f._solver_session is None
    assert f._solver_pending_destroy is not None
    assert f._solver_pending_destroy[1] == primary


def test_lc11_create_http_error_not_replayed_but_error_status_fails_over(
        tmp_path, monkeypatch):
    primary, secondary = "http://primary.test/v1", "http://second.test/v1"

    def handler500(url, payload):
        if url == primary and payload.get("cmd") == "sessions.create":
            return (500, {"status": "error", "message": "boom"})
        return _ok(url, payload)

    fake = _EndpointSolver(handler500)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path, {"solver.url": primary,
                                   "solver.urls": secondary})
    assert asyncio.run(f._ensure_solver_session()) is None
    creates = [u for u, c in fake.commands if c.get("cmd") == "sessions.create"]
    assert creates == [primary]

    def handler_errstatus(url, payload):
        if url == primary and payload.get("cmd") == "sessions.create":
            return {"status": "error", "message": "busy"}
        return _ok(url, payload)

    fake2 = _EndpointSolver(handler_errstatus)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake2)
    f2 = _solver_fetcher(tmp_path, {"solver.url": primary,
                                    "solver.urls": secondary})
    sid = asyncio.run(f2._ensure_solver_session())
    assert sid and f2._solver_session_url == secondary
    creates2 = [u for u, c in fake2.commands if c.get("cmd") == "sessions.create"]
    assert creates2 == [primary, secondary]


def test_lc08_close_drains_pending_and_live_in_one_call(tmp_path, monkeypatch):
    """RG-12: pending-destroy and a live session coexist after a race;
    ONE close destroys both."""
    state = {"fail_destroy": True}

    def handler(url, payload):
        if payload.get("cmd") == "sessions.destroy" and state["fail_destroy"]:
            return {"status": "error", "message": "busy"}
        return _ok(url, payload)

    fake = _EndpointSolver(handler)
    monkeypatch.setattr(hc.aiohttp, "ClientSession", fake)
    f = _solver_fetcher(tmp_path)
    sid_a = asyncio.run(f._ensure_solver_session())
    asyncio.run(f.close_solver_session())  # destroy fails -> pending A
    assert f._solver_pending_destroy is not None
    # A racing task creates a fresh live session while A is pending.
    f._solver_session = "live-B"
    f._solver_session_established = True
    f._solver_session_url = "http://localhost:8191/v1"
    state["fail_destroy"] = False
    asyncio.run(f.close_solver_session())
    destroyed = [c["session"] for _u, c in fake.commands
                 if c.get("cmd") == "sessions.destroy"]
    assert destroyed[-2:] == [sid_a, "live-B"]
    assert f._solver_pending_destroy is None and f._solver_session is None


def test_lc09_cancel_then_reensure_destroys_abandoned_sid(tmp_path):
    """RG-13: re-ensuring after a cancelled create destroys the
    abandoned sid instead of silently overwriting its handle."""
    f = _solver_fetcher(tmp_path)
    entered = asyncio.Event()
    calls = {"create": 0}
    destroyed = []

    async def fake_cmd(payload, timeout):
        if payload.get("cmd") == "sessions.create":
            calls["create"] += 1
            if calls["create"] == 1:
                entered.set()
                await asyncio.Event().wait()
            return {"status": "ok", "session": payload.get("session")}
        if payload.get("cmd") == "sessions.destroy":
            destroyed.append(payload.get("session"))
            return {"status": "ok"}
        return {"status": "ok"}

    f._solver_cmd = fake_cmd  # type: ignore[method-assign]

    async def _run():
        task = asyncio.create_task(f._ensure_solver_session())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        old_sid = f._solver_session
        new_sid = await f._ensure_solver_session()
        return old_sid, new_sid

    old_sid, new_sid = asyncio.run(_run())
    assert old_sid and new_sid and old_sid != new_sid
    assert destroyed == [old_sid]
    assert f._solver_session == new_sid and f._solver_session_established
