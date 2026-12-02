"""Supabase calls ride out a short network blip without ever sending an insert twice."""

import httpx
import pytest

from app import db as dbmod


class FakeClient:
    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = 0

    def request(self, method, url, **kw):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return httpx.Response(200, json=[{"ok": True}], request=httpx.Request(method, url))


def make(errors, monkeypatch):
    monkeypatch.setattr(dbmod.time, "sleep", lambda s: None)
    d = dbmod.DB.__new__(dbmod.DB)
    d.base = "https://x.supabase.co/rest/v1"
    d.client = FakeClient(errors)
    return d


def connect_error():
    return httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known")


def test_a_dns_blip_that_clears_is_waited_out_even_for_an_insert(monkeypatch):
    d = make([connect_error(), connect_error()], monkeypatch)
    assert d.insert("t", {"a": 1}) == [{"ok": True}]
    assert d.client.calls == 3


def test_a_blip_that_lasts_gives_up_after_the_waits(monkeypatch):
    d = make([connect_error()] * 10, monkeypatch)
    with pytest.raises(dbmod.DBError, match="connection to Supabase failed"):
        d.select("t")
    assert d.client.calls == 1 + len(dbmod.CONNECT_WAITS)


def test_an_insert_is_not_resent_after_a_dropped_connection(monkeypatch):
    d = make([httpx.ReadError("dropped")], monkeypatch)
    with pytest.raises(dbmod.DBError):
        d.insert("t", {"a": 1})
    assert d.client.calls == 1


def test_a_read_is_resent_once_after_a_dropped_connection(monkeypatch):
    d = make([httpx.ReadError("dropped")], monkeypatch)
    assert d.select("t") == [{"ok": True}]
    assert d.client.calls == 2
