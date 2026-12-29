import logging
import os

import pytest

from collectors import rate_limit


@pytest.fixture(autouse=True)
def _unpaced_search_limiter(monkeypatch):
    """Tests mock the network, so the process-wide search limiter's real-time
    spacing would only make the suite slow. Its own behaviour is tested on
    separate instances in test_rate_limit.py."""
    monkeypatch.setattr(rate_limit.search_limiter, "_interval", 0)
    monkeypatch.setattr(rate_limit.search_limiter, "_times", [])
    from integrations import semantic_scholar
    for limiter in (semantic_scholar._keyed_limiter, semantic_scholar._shared_limiter):
        monkeypatch.setattr(limiter, "_interval", 0)
        monkeypatch.setattr(limiter, "_times", [])

    from integrations import openalex
    monkeypatch.setattr(openalex._mention_limiter, "_interval", 0)
    monkeypatch.setattr(openalex._mention_limiter, "_times", [])

    async def no_wait(seconds):
        pass
    monkeypatch.setattr(semantic_scholar, "_backoff", no_wait)


@pytest.fixture(autouse=True)
def _no_shared_index_downloads(monkeypatch):
    """Spack's recipe index and the E4S image list are downloaded once per
    run and cached per process; start every test with both empty so nothing
    reaches the network. Tests of the lookups set their own."""
    from collectors.ecosystem import collaboration
    from collectors.quality import accessibility
    monkeypatch.setattr(collaboration, "_spack_by_repo", {})
    monkeypatch.setattr(accessibility, "_e4s_specs", set())


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """Fail any test that reaches the real network. Collectors turn a
    transport error into COLLECTION_GAP, so a stray request would otherwise
    pass quietly (and slowly) instead of exposing a mock aimed at the wrong
    place."""
    import httpx
    attempts = []

    async def blocked(self, request):
        attempts.append(str(request.url))
        raise httpx.ConnectError("network disabled in tests", request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    yield
    assert not attempts, f"test attempted real network access: {attempts}"


@pytest.fixture(autouse=True)
def _fresh_tree_cache():
    """RepoTree.fetch caches per (platform, host, ref); tests reuse "o/r"."""
    from collectors.common import _clear_tree_cache
    _clear_tree_cache()
    yield
    _clear_tree_cache()


@pytest.fixture(autouse=True)
def _orchestrator_log_in_tmp(monkeypatch, tmp_path):
    """MetricsOrchestrator logs to config's logging.file, relative to the
    working directory, which is the repository when tests run. Put it in the
    test's tmp_path instead, and close the handler afterwards, so the suite
    leaves no orchestrator.log behind and later tests don't keep writing to it."""
    from orchestrator import MetricsOrchestrator

    load = MetricsOrchestrator._load_config

    def load_with_log_in_tmp(self, config_path):
        config = load(self, config_path)
        logging_config = config.get("logging") if isinstance(config, dict) else None
        if isinstance(logging_config, dict) and logging_config.get("file") and not os.path.isabs(logging_config["file"]):
            logging_config["file"] = str(tmp_path / logging_config["file"])
        return config

    monkeypatch.setattr(MetricsOrchestrator, "_load_config", load_with_log_in_tmp)
    root = logging.getLogger()
    before = list(root.handlers)
    yield
    for handler in list(root.handlers):
        if handler not in before:
            root.removeHandler(handler)
            handler.close()
