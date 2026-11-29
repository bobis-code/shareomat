# -*- coding: utf-8 -*-
"""Web access without Ingress (concept 14.3, ADR-0024): bind address, plain HTTP only locally, via HA
Ingress or from listed addresses, and a strict Content-Security-Policy on HTML pages."""

from __future__ import annotations

import pytest
import yaml

from shareomat.config import DEFAULT_WEB_BIND, load_runtime_config
from shareomat.web import login
from shareomat.web.server import WebServer
from tests.test_addon_runtime_config import _generate, addon  # noqa: F401  (addon is a fixture)
from tests.test_auth import Browser, _setup_admin, server  # noqa: F401  (server is a fixture)

LAN = {"X-Forwarded-For": "192.0.2.50"}


def _config(tmp_path, web: dict | None = None, environ: dict | None = None):
    path = tmp_path / "leg_config.yaml"
    raw = {"paths": {"inbox": "/tmp/inbox", "archive": "/tmp/archive", "reports": "/tmp/reports", "state": "/tmp/state"}}
    if web:
        raw["web"] = web
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return load_runtime_config(path, environ=environ or {}).web


# ── configuration ───────────────────────────────────────────────────────────


def test_standalone_listens_only_on_this_computer_by_default(tmp_path):
    web = _config(tmp_path)
    assert web.bind == DEFAULT_WEB_BIND == "127.0.0.1"
    assert web.http_clients == []
    assert WebServer()._bind == "127.0.0.1"


def test_bind_and_http_clients_from_file_and_environment(tmp_path):
    web = _config(tmp_path, {"bind": "0.0.0.0", "http_clients": ["172.17.0.1", "10.1.0.0/16"]})
    assert (web.bind, web.http_clients) == ("0.0.0.0", ["172.17.0.1", "10.1.0.0/16"])
    web = _config(tmp_path, {"bind": "127.0.0.1"},
                  {"SHAREOMAT_WEB_BIND": "0.0.0.0", "SHAREOMAT_WEB_HTTP_CLIENTS": "172.29.99.1, 10.2.0.0/24"})
    assert (web.bind, web.http_clients) == ("0.0.0.0", ["172.29.99.1", "10.2.0.0/24"])     # environment wins


@pytest.mark.parametrize("web", [{"bind": "localhost:80"}, {"http_clients": ["mein-rechner"]}])
def test_a_typo_stops_the_start_visibly(tmp_path, web):
    with pytest.raises(ValueError):
        _config(tmp_path, web)


def test_the_addon_listens_for_ingress_and_trusts_the_ha_network(addon):
    web = _generate(addon)["web"]
    assert (web["bind"], web["http_clients"]) == ("0.0.0.0", ["172.30.32.0/23"])
    assert 'export SHAREOMAT_WEB_BIND="0.0.0.0"' in addon.ENV_OUTPUT.read_text(encoding="utf-8")


# ── plain HTTP ──────────────────────────────────────────────────────────────


def test_login_over_plain_http_from_the_network_is_refused(server):
    _setup_admin(server)
    server["runtime"].web.trusted_proxies.append("127.0.0.1")       # a proxy that serves plain HTTP to the LAN
    try:
        status, _, html = Browser(server["port"]).get("/login", headers=LAN)
        assert status == 403 and "Nur über HTTPS" in html and "192.0.2.50" in html
        assert 'name="password"' not in html
        status, _, _ = Browser(server["port"]).post("/login", {"username": "admin", "password": "x"}, headers=LAN)
        assert status == 403
    finally:
        server["runtime"].web.trusted_proxies.clear()


def test_an_existing_session_is_not_used_over_plain_http_from_the_network(server):
    admin = _setup_admin(server)
    assert admin.get("/account")[0] == 200                           # this computer: fine
    server["runtime"].web.trusted_proxies.append("127.0.0.1")
    try:
        status, _, html = admin.get("/account", headers=LAN)
        assert status == 403 and "Nur über HTTPS" in html
        assert admin.get("/account", headers={**LAN, "X-Forwarded-Proto": "https"})[0] == 200
    finally:
        server["runtime"].web.trusted_proxies.clear()


def test_listed_addresses_and_ha_ingress_may_use_plain_http(server, monkeypatch):
    _setup_admin(server)
    server["runtime"].web.trusted_proxies.append("127.0.0.1")
    try:
        server["runtime"].web.http_clients.append("192.0.2.0/24")
        assert Browser(server["port"]).get("/login", headers=LAN)[0] == 200
        server["runtime"].web.http_clients.clear()
        assert Browser(server["port"]).get("/login", headers=LAN)[0] == 403
    finally:
        server["runtime"].web.trusted_proxies.clear()
    monkeypatch.setattr(login, "HA_SUPERVISOR_IP", "127.0.0.1")      # the test client plays HA Ingress
    assert Browser(server["port"]).get("/login", headers=LAN)[0] == 200


# ── security headers ────────────────────────────────────────────────────────


def test_html_pages_get_a_strict_policy_other_responses_only_frame_ancestors(server):
    _setup_admin(server)
    _, headers, _ = Browser(server["port"]).get("/login")
    policy = headers["Content-Security-Policy"]
    for part in ("default-src 'self'", "object-src 'none'", "base-uri 'self'", "form-action 'self'",
                 "frame-ancestors 'self'"):
        assert part in policy
    assert headers["X-Frame-Options"] == "SAMEORIGIN"
    assert headers["X-Content-Type-Options"] == "nosniff"
    _, headers, _ = Browser(server["port"]).get("/static/app.css")
    assert headers["Content-Security-Policy"] == "frame-ancestors 'self'"
