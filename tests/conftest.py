"""Shared fixtures and doubles for HoardCore tests: isolate the vault in a temp dir."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import hoardcore as hc  # noqa: E402

# Capture the real defaults factory at import time: several tests
# monkeypatch hc.ConfigManager with a zero-arg lambda, after which
# hc.ConfigManager._defaults no longer exists.
_REAL_CONFIG_DEFAULTS = hc.ConfigManager._defaults


class TempConfig:
    """Minimal stand-in for ConfigManager.

    Derives from the REAL defaults (single source: the shipped template
    via ConfigManager._defaults) with only the named test overrides
    below differing — tests/test_config_defaults.py pins the parity
    contract. Redirects vault/filesystem writes to the temp root.
    """

    def __init__(self, root: str, overrides: dict | None = None):
        self._root = root
        self._overrides = overrides or {}
        self._config = _REAL_CONFIG_DEFAULTS(None)
        self._config["general"].update(
            {"timeout_seconds": 10, "user_agent": "hctest"})
        self._config["network"].update(
            {"default_strategy": "fast", "enable_preflight": False})
        self._config["crawler"]["respect_robots"] = False
        self._config["storage"].update(
            {"root_dir": root, "save_binary": False, "save_raw_html": False})
        self._config["embeddings"].update(
            {"mode": "sparse", "dim": 64, "conf_low_abs": 0.013})
        self._config["indexer"]["parallel"] = False
        self._config["discovery"].update(
            {"max_retries": 1, "backoff_seconds": 0.05})

    def get(self, path: str, default=None):
        if path in self._overrides:
            return self._overrides[path]
        value = self._config
        for key in path.split("."):
            if isinstance(value, dict) and key in value:
                value = value[key]
            else:
                return default
        return value


class FakeResp:
    """aiohttp response stand-in shared by the suite: `text()` and a
    `content.read()` (the engine streams bodies via content.read for its
    size cap, so doubles must serve both shapes identically)."""

    def __init__(self, status=200, body="", headers=None):
        self.status = status
        self._body = body
        self.headers = (headers if headers is not None
                        else {"Content-Type": "text/html"})
        self.charset = "utf-8"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return self._body

    @property
    def content(self):
        body = (self._body.encode("utf-8") if isinstance(self._body, str)
                else self._body)

        class _Content:
            async def read(self, _n=-1):
                return body

            async def iter_chunked(self, _n: int = 65536):
                _step = _n or 65536
                for _i in range(0, len(body), _step):
                    yield body[_i:_i + _step]

        return _Content()


# --- TH3: shared config/CLI isolation helpers ------------------------------

def use_temp_config(tmp_path, monkeypatch, overrides: dict | None = None,
                    root=None) -> TempConfig:
    """Patch hc.ConfigManager to a TempConfig rooted in tmp_path; return cfg."""
    cfg = TempConfig(str(root if root is not None else tmp_path), overrides)
    monkeypatch.setattr(hc, "ConfigManager", lambda: cfg)
    return cfg


def make_core(tmp_path, monkeypatch, overrides: dict | None = None,
              names=None, local_inputs: bool = False):
    """Build a HoardCore wired to an isolated TempConfig.

    `names` selects named vaults; `local_inputs` creates a dedicated
    local_inputs dir and returns `(core, inputs)` instead of `core`.
    """
    overrides = dict(overrides or {})
    inputs = None
    if local_inputs:
        inputs = tmp_path / "inputs"
        inputs.mkdir(exist_ok=True)
        overrides.setdefault("storage.local_dir", str(inputs))
        overrides.setdefault("storage.root_dir", str(tmp_path / "data"))
    use_temp_config(tmp_path, monkeypatch, overrides)
    core = hc.HoardCore(list(names) if names is not None else None)
    return (core, inputs) if local_inputs else core


def make_local_core(tmp_path, monkeypatch, overrides=None):
    """HoardCore with an isolated root_dir and a dedicated local_inputs dir."""
    return make_core(tmp_path, monkeypatch, overrides, local_inputs=True)


def write_isolated_toml(tmp_path, extra: str = "") -> str:
    """Write a sparse, temp-rooted hoardcore.toml for CLI subprocesses.

    Keeps the child off the repo's (dense-mode, network-capable) config.
    """
    (tmp_path / "hoardcore.toml").write_text(
        f"[storage]\nroot_dir = '{tmp_path / 'data'}'\n\n"
        "[embeddings]\nenabled = true\nmode = 'sparse'\ndim = 64\n"
        "hybrid_search = true\n\n"
        "[network]\ndefault_strategy = 'fast'\nenable_preflight = false\n\n"
        f"{extra}",
        encoding="utf-8",
    )
    return str(tmp_path)


# --- TH4: canonical solver / aiohttp doubles -------------------------------

class FakeSolverResp:
    """aiohttp response stand-in for solver POSTs."""

    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._payload


def ok_solver_handler(_url, payload):
    """Successful solver response for any command."""
    cmd = payload.get("cmd")
    if cmd == "sessions.create":
        return {"status": "ok", "session": payload.get("session")}
    if cmd == "sessions.destroy":
        return {"status": "ok"}
    return {"status": "ok", "solution": {
        "status": 200, "url": payload.get("url", "https://e.test/p"),
        "headers": {"Content-Type": "text/html"}, "response": "solved"}}


class RecordingSolverSession:
    """Stand-in for aiohttp.ClientSession that records (url, payload) commands.

    `handler(url, payload)` may raise to simulate a transport failure or
    return `(status, payload)` to simulate an HTTP error reply.
    """

    def __init__(self, handler=None, endpoints=None):
        self.handler = handler or ok_solver_handler
        self.endpoints = endpoints
        self._records: list[tuple[str, dict]] = []

    @property
    def commands(self) -> list[tuple[str, dict]]:
        return self._records

    def __call__(self, *a, **k):
        outer = self

        class _S:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def post(self, url, json=None, timeout=None, **kwargs):  # noqa: A002
                payload = dict(json or {})
                outer._records.append((url, payload))
                result = outer.handler(url, payload)
                status = 200
                if isinstance(result, tuple):
                    status, result = result
                return FakeSolverResp(result, status)

        return _S()


class RecordingSolver(RecordingSolverSession):
    """Payload-only command view (`list[dict]`) for endpoint-agnostic tests."""

    @property
    def commands(self) -> list[dict]:
        return [payload for _url, payload in self._records]


class FakeHttpSession:
    """Minimal stand-in for the shared aiohttp session (closed flag)."""

    def __init__(self):
        self.closed = False
        self.close_calls = 0

    async def close(self):
        self.closed = True
        self.close_calls += 1


def make_solver_fetcher(tmp_path, overrides=None, *, session_id=None):
    """NetworkFetcher with solver enabled and SSRF gate off for fake hosts.

    Pass `session_id` to stub `_ensure_solver_session` for body-handling tests.
    """
    base = {
        "general.timeout_seconds": 10,
        "solver.enabled": True,
        "solver.url": "http://localhost:8191/v1",
        "solver.solver_timeout": 5,
        "network.ssrf_protection": False,
    }
    base.update(overrides or {})
    f = hc.NetworkFetcher(TempConfig(str(tmp_path), base))
    f._ssrf_protected = False
    if session_id is not None:
        async def fake_ensure():
            return session_id
        f._ensure_solver_session = fake_ensure  # type: ignore[method-assign]
    return f


def session_returning_bodies(bodies: dict):
    """aiohttp.ClientSession double serving `bodies` per URL."""
    class _Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def get(self, url, timeout=None, **kwargs):
            body = bodies.get(url)
            if body is None:
                return FakeResp(404, "")
            return FakeResp(200, body)
    return _Session


@pytest.fixture()
def allow_all_url_targets(monkeypatch):
    """TH1: scoped SSRF-gate bypass for tests that never touch the network."""
    monkeypatch.setattr(hc.NetworkFetcher, "validate_url_target",
                        staticmethod(lambda _u: True))


@pytest.fixture()
def vault(tmp_path):
    """A VaultManager isolated in a temp directory."""
    return hc.VaultManager(TempConfig(str(tmp_path)))


@pytest.fixture()
def make_chunk():
    def _make(text: str, header: str = "Root", url: str = "https://example.test/a") -> hc.Chunk:
        return hc.Chunk(text=text, metadata={"header_path": header, "source": url})
    return _make
