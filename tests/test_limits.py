from types import SimpleNamespace

import pytest

from app import config
from app.limits import HOUR, UploadLimiter, client_address
from app.store import Store


def request(connection="10.0.0.1", forwarded=None):
    headers = {} if forwarded is None else {"x-forwarded-for": forwarded}
    return SimpleNamespace(client=SimpleNamespace(host=connection), headers=headers)


def test_limit_is_per_client_and_slides():
    limiter = UploadLimiter(per_hour=2)
    assert limiter.seconds_to_wait("a", now=0) == 0
    assert limiter.seconds_to_wait("a", now=100) == 0
    assert limiter.seconds_to_wait("a", now=200) == HOUR - 200 + 1
    assert limiter.seconds_to_wait("b", now=200) == 0
    assert limiter.seconds_to_wait("a", now=HOUR + 1) == 0  # the first upload has aged out, the second hasn't
    assert limiter.seconds_to_wait("a", now=HOUR + 2) > 0


def test_old_clients_are_forgotten():
    limiter = UploadLimiter(per_hour=2)
    for n in range(50):
        limiter.seconds_to_wait(f"client {n}", now=0)
    limiter.seconds_to_wait("new", now=HOUR + 1)
    assert list(limiter.times) == ["new"]


@pytest.mark.parametrize("hops, forwarded, expected", [
    (0, "1.1.1.1", "10.0.0.1"),  # no proxy configured: the header is ignored
    (1, "6.6.6.6, 2.2.2.2", "2.2.2.2"),  # 6.6.6.6 was sent by the caller
    (2, "6.6.6.6, 2.2.2.2, 3.3.3.3", "2.2.2.2"),
    (1, None, "unknown"),
    (1, "not an address", "unknown"),
    (1, "2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
])
def test_client_address(monkeypatch, hops, forwarded, expected):
    monkeypatch.setattr(config, "PROXY_HOPS", hops)
    assert client_address(request(forwarded=forwarded)) == expected


def test_daily_model_calls(tmp_path, monkeypatch):
    store = Store(tmp_path)
    monkeypatch.setattr("app.store.now", lambda: "2026-12-01T23:59:00+00:00")
    assert [store.spend_model_call(2) for _ in range(3)] == [True, True, False]
    assert Store(tmp_path).spend_model_call(2) is False  # a restart doesn't reset it
    monkeypatch.setattr("app.store.now", lambda: "2026-12-02T00:00:00+00:00")
    assert store.spend_model_call(2) is True
    assert store.spend_model_call(0) is False  # 0 switches the model off
