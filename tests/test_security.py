"""Sicherheitscheck aller Schnittstellen.

Läuft wie in Produktion (ENVIRONMENT=production, Cloudflare Access konfiguriert)
und prüft von außen: Was ohne Anmeldung erreichbar ist, was gesperrt sein muss,
dass gefälschte Anmeldungen nicht durchkommen und dass keine Dateien außerhalb
der vorgesehenen Ordner gelesen oder geschrieben werden können.
"""

import importlib
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

import jwt
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ADMIN_KEY = "test-admin-key-0123456789"
JWT_SECRET = "test-jwt-secret-0123456789"

# Die einzigen Schnittstellen, die ohne Anmeldung funktionieren dürfen.
PUBLIC_API = {"/api/chat", "/api/chat/flag", "/api/feedback/ueq-s"}


@pytest.fixture()
def app(tmp_path, monkeypatch):
    kb = tmp_path / "kb"
    shutil.copytree(ROOT / "knowledge_base", kb)
    env = {
        "ENVIRONMENT": "production",
        "WISDOM_KB_DIR": str(kb),
        "ADMIN_API_KEY": ADMIN_KEY,
        "JWT_SECRET": JWT_SECRET,
        "ANTHROPIC_API_KEY": "sk-test",
        "CF_ACCESS_TEAM_DOMAIN": "wiso-test",
        "CF_ACCESS_AUD": "aud-test",
        "DATABASE_URL": f"sqlite:///{tmp_path / 'test.db'}",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    for name in [m for m in sys.modules if m.startswith("backend.main") or m == "backend.routers.kb_editor"]:
        del sys.modules[name]
    main = importlib.import_module("backend.main")
    from fastapi.testclient import TestClient
    return main, TestClient(main.app), TestClient(main.app, headers={"x-admin-key": ADMIN_KEY})


def _routes(main):
    # Aus dem OpenAPI-Schema (in Produktion nicht ausgeliefert, intern aber vorhanden),
    # damit auch die Editor-Schnittstellen aus dem eingebundenen Router erfasst sind.
    for template, methods in main.app.openapi()["paths"].items():
        path = template.replace("{version_id}", "1").replace("{fid}", "1").replace("{session_id}", "x").replace("{path}", "index.html")
        for method in methods:
            yield method.upper(), template, path


def test_every_api_except_the_chat_needs_a_login(app):
    main, anon, _ = app
    checked, open_without_login = 0, set()
    for method, template, path in _routes(main):
        if not (template.startswith("/api/") or template.startswith("/internal")):
            continue
        r = anon.request(method, path, json={})
        if r.status_code != 401:
            open_without_login.add(template)
        checked += 1
    # Ohne Anmeldung erreichbar sind genau die drei Chat-Schnittstellen.
    assert open_without_login == PUBLIC_API
    assert checked >= 25  # Editor, Standardfragen, Review, Auswertungen, interner Bereich


@pytest.mark.parametrize("headers,cookies", [
    ({"x-admin-key": "falsch"}, {}),
    ({"x-admin-key": ADMIN_KEY[:-1]}, {}),
    ({"cf-access-jwt-assertion": "eyJhbGciOiJub25lIn0.eyJlbWFpbCI6ImFAYi5kZSJ9."}, {}),
    ({}, {"wiesel_admin_key": ADMIN_KEY}),  # roher Schlüssel als Cookie zählt nicht
    ({}, {"wiesel_admin_key": jwt.encode({"scope": "admin"}, "anderes-secret", algorithm="HS256")}),
    ({}, {"wiesel_admin_key": jwt.encode({"scope": "user", "exp": datetime.utcnow() + timedelta(hours=1)}, JWT_SECRET, algorithm="HS256")}),
    ({}, {"wiesel_admin_key": jwt.encode({"scope": "admin", "exp": datetime.utcnow() - timedelta(hours=1)}, JWT_SECRET, algorithm="HS256")}),
])
def test_forged_or_expired_logins_are_rejected(app, headers, cookies):
    main, _, _ = app
    from fastapi.testclient import TestClient
    c = TestClient(main.app, headers=headers, cookies=cookies)
    assert c.get("/api/kb/files").status_code == 401
    assert c.get("/internal/").status_code == 401


def test_valid_login_works_and_cookie_is_signed_not_the_key(app):
    main, _, admin = app
    assert admin.get("/api/kb/files").status_code == 200
    token = main._mint_admin_cookie("a@fau.de")
    assert ADMIN_KEY not in token
    from fastapi.testclient import TestClient
    c = TestClient(main.app, cookies={"wiesel_admin_key": token})
    assert c.get("/api/kb/files").status_code == 200


def test_key_in_url_is_disabled_in_production(app):
    _, anon, _ = app
    assert anon.get(f"/internal/?key={ADMIN_KEY}", follow_redirects=False).status_code == 404


@pytest.mark.parametrize("path", [
    "/static/docs/internal/knowledge-base.html",
    "/static//docs/internal/knowledge-base.html",
    "/static/docs/%69nternal/knowledge-base.html",
    "/static/docs/INTERNAL/knowledge-base.html",
    "/static/../.env",
    "/static/%2e%2e/.env",
    "/static/%2e%2e/main.py",
    "/internal/../main.py",
    "/internal/%2e%2e/%2e%2e/main.py",
    "/internal/knowledge-base.html",
    "/.env",
    "/backend/.env",
    "/knowledge_base/plattformen/campo.md",
    "/openapi.json",
    "/api/docs",
    "/api/wiki",
    "/api/logs/daily",
])
def test_internal_files_and_secrets_are_not_reachable_without_login(app, path):
    _, anon, _ = app
    r = anon.get(path)
    assert r.status_code in (400, 401, 404), f"{path}: {r.status_code}"
    assert "ADMIN_API_KEY" not in r.text and "sk-" not in r.text


@pytest.mark.parametrize("bad", [
    "../../backend/.env", "../main.py", "/etc/passwd", "..\\..\\backend\\.env",
    "_wisdom/../../x.md", "plattformen/../../../secret.md", "a.txt", "", "C:/Windows/win.ini",
])
def test_editor_cannot_read_or_write_outside_the_knowledge_base(app, bad):
    _, _, admin = app
    assert admin.get("/api/kb/file", params={"path": bad}).status_code in (400, 404)
    r = admin.put("/api/kb/file", json={"path": bad, "body": "# X\nlanger genug Text hier", "base_mtime": "0"})
    assert r.status_code in (400, 404, 409, 422)
    assert admin.delete("/api/kb/file", params={"path": bad}).status_code in (400, 404)


def test_public_chat_endpoints_reject_unknown_sessions_and_bad_input(app):
    _, anon, _ = app
    assert anon.post("/api/chat", json={"query": "Hallo", "session_id": "erfunden"}).status_code == 401
    assert anon.post("/api/chat", json={"query": "x" * 50_000, "session_id": "erfunden"}).status_code in (400, 413)
    assert anon.post("/api/chat/flag", json={"session_id": "erfunden"}).status_code == 401
    assert anon.post("/api/chat/flag", json={"session_id": "x", "tag": "<script>"}).status_code == 400
    assert anon.post("/api/feedback/ueq-s", json={"session_id": "x", "item_key": "drop table", "value": 3}).status_code == 400


def test_chat_sessions_have_unguessable_ids(app):
    _, anon, _ = app
    location = anon.get("/chat", follow_redirects=False).headers.get("location", "")
    import re
    sid = re.search(r"session_id=public_session_wisdom_\d{8}_\d{6}_([0-9a-f]+)", location)
    assert sid and len(sid.group(1)) >= 32


def test_spoofed_forwarded_for_does_not_bypass_rate_limits(app):
    main, _, _ = app
    from starlette.requests import Request
    req = Request({"type": "http", "headers": [(b"x-forwarded-for", b"1.2.3.4")], "client": ("127.0.0.1", 1)})
    assert main.client_ip(req) == "127.0.0.1"
    req = Request({"type": "http", "headers": [(b"cf-connecting-ip", b"5.6.7.8"), (b"x-forwarded-for", b"1.2.3.4")], "client": ("127.0.0.1", 1)})
    assert main.client_ip(req) == "5.6.7.8"


def test_health_reveals_no_secrets(app):
    _, anon, _ = app
    data = anon.get("/health").json()
    assert set(data) <= {"status", "timestamp", "db", "llm", "last_llm_success", "last_llm_error", "paused"}


def test_cors_does_not_allow_foreign_websites(app):
    _, anon, _ = app
    r = anon.options("/api/kb/files", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") != "https://evil.example"
    r = anon.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_pause_switch_answers_without_asking_claude(app, tmp_path):
    main, anon, _ = app
    from unittest.mock import patch
    location = anon.get("/chat", follow_redirects=False).headers["location"]
    import re
    sid = re.search(r"session_id=([^&]+)", location).group(1)
    kb = main.kb_store.kb_dir()
    (kb / ".pause").write_text("Gerade Wartung.", encoding="utf-8")
    with patch.object(main, "call_claude", side_effect=AssertionError("Claude darf nicht gefragt werden")):
        r = anon.post("/api/chat", json={"query": "Wann ist die Prüfungsanmeldung?", "session_id": sid})
    assert r.status_code == 200 and r.json()["response"] == "Gerade Wartung."
    assert anon.get("/health").json()["paused"] is True
    (kb / ".pause").write_text("\n", encoding="utf-8")
    assert main.pause_message() == main.PAUSE_DEFAULT_TEXT
    (kb / ".pause").unlink()
    assert anon.get("/health").json()["paused"] is False


def test_cross_site_admin_writes_are_blocked_but_own_pages_work(app):
    main, _, _ = app
    from fastapi.testclient import TestClient
    c = TestClient(main.app, cookies={"wiesel_admin_key": main._mint_admin_cookie("a@fau.de")})
    for site in ("same-site", "cross-site"):
        r = c.post("/api/kb/standardfragen/run", headers={"sec-fetch-site": site, "content-type": "text/plain"})
        assert r.status_code == 403, site
    r = c.post("/api/kb/check", headers={"origin": "https://evil.chatbot-wiso.de"}, json={"path": "a.md", "body": "x"})
    assert r.status_code == 403
    r = c.post("/api/kb/check", headers={"sec-fetch-site": "same-origin"}, json={"path": "a.md", "body": "# A\nText"})
    assert r.status_code == 200


def test_admin_cookie_is_strict_and_security_headers_are_set(app):
    main, anon, _ = app
    from starlette.responses import Response
    resp = Response()
    main._set_admin_cookie(resp, "a@fau.de")
    assert "samesite=strict" in resp.headers["set-cookie"].lower()
    h = anon.get("/health").headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "SAMEORIGIN"


def test_huge_date_ranges_are_rejected(app):
    _, _, admin = app
    assert admin.get("/api/usage/timeseries", params={"start": "1990-01-01", "end": "2026-12-01"}).status_code == 400
    assert admin.get("/api/reports/range", params={"start": "1990-01-01", "end": "2026-12-01"}).status_code == 400


@pytest.mark.parametrize("url", ["http://localhost:8001/internal/", "http://127.0.0.1/", "http://169.254.169.254/latest", "http://10.0.0.1/", "file:///etc/passwd", "ftp://x.de/"])
def test_link_checker_refuses_internal_addresses(app, url):
    main, _, admin = app
    assert main.kb_store.is_public_url(url) is False
    res = admin.post("/api/kb/links", json={"path": "a.md", "body": f"# A\n{url}"}).json()
    assert all(l["ok"] is None for l in res.get("links", []))


def test_fake_session_ids_do_not_fill_the_rate_limit_memory(app):
    main, anon, _ = app
    before = len(main._rate_buckets)
    for i in range(50):
        anon.post("/api/chat", json={"query": "x", "session_id": f"fake{i}"})
    assert len(main._rate_buckets) - before <= 2  # nur der Zähler pro IP
