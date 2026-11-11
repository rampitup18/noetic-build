"""Fetcher tests. No real network: httpx.MockTransport fakes the server,
and sleep/clock are injected so tests run instantly."""

import httpx

from noetic import rawstore
from noetic.fetch import USER_AGENT, Fetcher

URL = "https://data.example.gov/permits.csv"


def make(tmp_path, handler, **kw):
    sleeps = []
    f = Fetcher(
        source="opendata_sa",
        city="san_antonio",
        root=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True),
        sleep=sleeps.append,
        clock=lambda: 0.0,
        **kw,
    )
    return f, sleeps


def test_success_stores_and_logs(tmp_path):
    f, _ = make(tmp_path, lambda r: httpx.Response(
        200, content=b"a,b\n", headers={"content-type": "text/csv"}))
    sha = f.fetch(URL, native_id="X1")
    assert rawstore.open_raw(sha, tmp_path) == b"a,b\n"
    [e] = rawstore.provenance(sha, tmp_path)
    assert (e["origin"], e["status"], e["content_type"], e["native_id"]) == (
        URL, 200, "text/csv", "X1")
    assert e["final_url"] is None


def test_404_logged_no_retry(tmp_path):
    calls = []
    def handler(r):
        calls.append(r)
        return httpx.Response(404)
    f, _ = make(tmp_path, handler)
    assert f.fetch(URL) is None
    assert len(calls) == 1
    [e] = list(rawstore.iter_manifest(tmp_path))
    assert e["sha256"] is None and e["status"] == 404


def test_retries_transient_then_succeeds(tmp_path):
    responses = iter([httpx.Response(503), httpx.Response(200, content=b"ok")])
    f, sleeps = make(tmp_path, lambda r: next(responses), backoff=5.0)
    sha = f.fetch(URL)
    assert sha is not None
    assert 5.0 in sleeps  # backed off once
    # only the success is logged, not the intermediate 503
    assert [e["status"] for e in rawstore.iter_manifest(tmp_path)] == [200]


def test_gives_up_after_max_attempts(tmp_path):
    calls = []
    def handler(r):
        calls.append(r)
        return httpx.Response(500)
    f, _ = make(tmp_path, handler, max_attempts=3)
    assert f.fetch(URL) is None
    assert len(calls) == 3
    [e] = list(rawstore.iter_manifest(tmp_path))
    assert "after 3 attempt(s)" in e["error"]


def test_network_error_logged(tmp_path):
    def handler(r):
        raise httpx.ConnectTimeout("timed out")
    f, _ = make(tmp_path, handler, max_attempts=2)
    assert f.fetch(URL) is None
    [e] = list(rawstore.iter_manifest(tmp_path))
    assert e["status"] is None and "ConnectTimeout" in e["error"]


def test_redirect_records_final_url(tmp_path):
    def handler(r):
        if r.url.path == "/permits.csv":
            return httpx.Response(302, headers={"location": "https://data.example.gov/v2/permits.csv"})
        return httpx.Response(200, content=b"x")
    f, _ = make(tmp_path, handler)
    sha = f.fetch(URL)
    [e] = rawstore.provenance(sha, tmp_path)
    assert e["origin"] == URL
    assert e["final_url"] == "https://data.example.gov/v2/permits.csv"


def test_rate_limit_same_host(tmp_path):
    f, sleeps = make(tmp_path, lambda r: httpx.Response(200, content=b"x"),
                     min_interval=2.0)
    f.fetch(URL)
    f.fetch("https://data.example.gov/other.csv")
    f.fetch("https://other-host.gov/a.csv")
    assert sleeps == [2.0]  # waited once, only for the repeat host


def test_default_user_agent_is_generic():
    f = Fetcher(source="s", city="c")
    assert f.client.headers["User-Agent"] == USER_AGENT
    assert "@" not in USER_AGENT
    f.close()
