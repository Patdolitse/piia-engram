# Synthetic credential/body fixtures are assembled from parts; runtime values stay unchanged.
"""Dock activity page: a read-only, session-gated route over the local activity
record, plus static checks on the page that shows it.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("starlette")  # Dock GUI HTTP tests need the [ui] extra
from starlette.testclient import TestClient

import piia_engram.dock_ui as dock_ui
from piia_engram import activity
from piia_engram.core import Engram
from piia_engram.dock_ui.app import create_app
from piia_engram.dock_ui.contracts import dock_activity_payload

_TOKEN = ("activity" + "-token-xyz")
_PORT = 8731
_BASE = f"http://127.0.0.1:{_PORT}"
_STATIC = Path(dock_ui.__file__).parent / "static"
_HOSTILE = "<img src=x onerror=alert(1)>\"'&"


def _snap(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


@pytest.fixture()
def eng(tmp_path: Path, monkeypatch) -> Engram:
    monkeypatch.delenv("ENGRAM_ACTIVITY_LOG", raising=False)
    monkeypatch.delenv("ENGRAM_APPROVAL", raising=False)
    e = Engram(root=tmp_path / "store")
    lesson = e.add_lesson({"summary": "pin CI deps"})
    hostile = e.add_lesson({"summary": _HOSTILE})
    now = datetime.now(timezone.utc)
    rec = lambda event, **k: activity.record(event, data_dir=e.root, **k)  # noqa: E731
    assert rec("brief", client="claude_code", session_id="sess-private-1", project="alpha",
               counts={"lessons": 2}, now=now - timedelta(hours=3))
    assert rec("prompt_hint", client="codex", session_id="sess-private-2", project="alpha",
               counts={"items": 3}, items=[lesson["id"], hostile["id"], "unknown-id"],
               now=now - timedelta(hours=2))
    assert rec("tool_read", client="mcp", counts={"search_knowledge": 1}, now=now - timedelta(hours=1))
    assert rec("prompt_hint", client="cursor", counts={"items": 1}, now=now - timedelta(days=20))
    e.lesson_id = lesson["id"]
    e.hostile_id = hostile["id"]
    return e


@pytest.fixture()
def client(eng: Engram) -> TestClient:
    return TestClient(create_app(eng, auth_token=_TOKEN, port=_PORT), base_url=_BASE)


def _login(client: TestClient) -> None:
    assert client.post("/auth/exchange", json={"token": _TOKEN}).status_code == 200


class TestActivityPayload:
    def test_summary_events_and_titles(self, eng: Engram):
        payload = dock_activity_payload(Engram(root=eng.root, read_only=True))
        assert payload["ok"] is True and payload["read_only"] is True
        assert payload["language"] in {"zh", "en"}
        act = payload["activity"]
        assert act["days"] == 7
        assert act["summary"]["brief_sessions"] == 1
        assert act["summary"]["prompt_hints"] == 1
        assert act["summary"]["tool_reads"] == 1
        assert act["pending"] == 0
        assert [e["event"] for e in act["events"]] == ["tool_read", "prompt_hint", "brief"]
        hint = act["events"][1]
        assert hint["client"] == "codex" and hint["count"] == 3 and hint["project"] == "alpha"
        assert hint["items"] == [
            {"id": eng.lesson_id, "title": "pin CI deps", "kind": "lesson"},
            {"id": eng.hostile_id, "title": _HOSTILE, "kind": "lesson"},
            {"id": "unknown-id", "title": "", "kind": ""},
        ]

    def test_days_are_bounded(self, eng: Engram):
        ro = Engram(root=eng.root, read_only=True)
        assert dock_activity_payload(ro, days=30)["activity"]["summary"]["prompt_hints"] == 2
        assert dock_activity_payload(ro, days=100000)["activity"]["days"] == 90
        assert dock_activity_payload(ro, days=0)["activity"]["days"] == 1
        assert dock_activity_payload(ro, days="week")["activity"]["days"] == 7

    def test_is_zero_write(self, eng: Engram):
        before = _snap(eng.root)
        dock_activity_payload(Engram(root=eng.root, read_only=True))
        assert _snap(eng.root) == before


class TestActivityRoute:
    def test_requires_a_session(self, client: TestClient):
        resp = client.get("/api/dock-activity")
        assert resp.status_code == 401
        assert resp.json() == {"ok": False, "error": "unauthenticated"}
        assert resp.headers.get("cache-control") == "no-store"

    def test_rejects_foreign_host_even_with_a_session(self, eng: Engram):
        app = create_app(eng, auth_token=_TOKEN, port=_PORT)
        _login(TestClient(app, base_url=_BASE))
        evil = TestClient(app, base_url=f"http://evil.test:{_PORT}")
        resp = evil.get("/api/dock-activity")
        assert resp.status_code == 403
        assert "activity" not in resp.json()

    def test_returns_activity_with_no_store(self, client: TestClient, eng: Engram):
        _login(client)
        before = _snap(eng.root)
        resp = client.get("/api/dock-activity")
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("content-type", "").startswith("application/json")
        assert "access-control-allow-origin" not in resp.headers
        body = resp.json()
        assert body["ok"] is True
        assert set(body["activity"]) == {"days", "since", "until", "summary", "pending",
                                         "recording", "events_total", "events"}
        assert set(body["activity"]["events"][0]) == {"ts", "client", "event", "project",
                                                      "count", "counts", "items"}
        assert _snap(eng.root) == before

    def test_days_query(self, client: TestClient):
        _login(client)
        assert client.get("/api/dock-activity?days=30").json()["activity"]["summary"]["prompt_hints"] == 2
        assert client.get("/api/dock-activity?days=abc").json()["activity"]["days"] == 7

    def test_hostile_title_stays_data(self, client: TestClient):
        _login(client)
        resp = client.get("/api/dock-activity")
        titles = [i["title"] for e in resp.json()["activity"]["events"] for i in e["items"]]
        assert _HOSTILE in titles
        # JSON only: the markup never reaches the browser as an HTML document.
        assert "text/html" not in resp.headers.get("content-type", "")
        assert resp.headers["x-content-type-options"] == "nosniff"

    def test_leaks_no_path_and_no_session_id(self, client: TestClient, eng: Engram):
        _login(client)
        text = client.get("/api/dock-activity").text
        assert "sess-private" not in text
        assert str(eng.root) not in text and eng.root.as_posix() not in text
        assert "logs" not in text and ".jsonl" not in text

    def test_is_read_only_route(self, client: TestClient):
        _login(client)
        for method in ("post", "put", "delete", "patch"):
            assert getattr(client, method)("/api/dock-activity").status_code == 405


class TestActivityPage:
    html = (_STATIC / "index.html").read_text(encoding="utf-8")
    js = (_STATIC / "app.js").read_text(encoding="utf-8")
    css = (_STATIC / "app.css").read_text(encoding="utf-8")

    def _block(self) -> str:
        start = self.js.index("// --- activity view: begin")
        end = self.js.index("// --- activity view: end")
        assert start < end
        return self.js[start:end]

    def test_reads_are_counted_in_calls(self):
        block = self._block()
        assert 'count: function (n, name) { return n + (name === "tool_read" ? " 次" : " 条"); }' in block
        assert "T.count(actNumber(event.count), event.event)" in block

    def test_page_and_nav_exist(self):
        assert re.search(r'<a data-view="activity"[^>]*>活动 / Activity</a>', self.html)
        assert re.search(r'<section data-view="activity" class="view">', self.html)
        for element_id in ("activity-cards", "activity-timeline", "activity-days"):
            assert f'id="{element_id}"' in self.html

    def test_every_referenced_resource_is_local_and_present(self):
        refs = re.findall(r'(?:src|href)="([^"]+)"', self.html)
        assert refs
        for ref in refs:
            assert ref.startswith("/static/"), ref
            assert (_STATIC / ref[len("/static/"):]).is_file(), ref
        for text in (self.html, self.js, self.css):
            assert not re.search(r"https?://|@import|url\(", text)

    def test_block_reads_only_the_activity_route(self):
        block = self._block()
        assert '"/api/dock-activity' in block
        assert "post(" not in block and "fetch(" not in block

    def test_block_never_builds_markup_from_data(self):
        block = self._block()
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert sink not in block
        assert "textContent" in block

    def test_client_tags_and_brand_accent_are_styled(self):
        for name in ("claude_code", "codex", "cursor", "mcp", "other"):
            assert f".client-{name} " in self.css
        assert ".activity-card" in self.css and ".tl-row" in self.css
        colours = {re.search(r"\.client-%s \{[^}]*background: (#[0-9a-f]{6})" % n, self.css).group(1)
                   for n in ("claude_code", "codex", "cursor", "mcp", "other")}
        assert len(colours) == 5

    def test_both_languages_are_present(self):
        block = self._block()
        for text in ("提问提示", "Prompt hints", "待审", "To review", "piia-engram-review"):
            assert text in block
