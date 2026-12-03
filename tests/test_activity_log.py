"""Local activity record: what Engram delivered to AI clients, kept on this machine."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

NOW = datetime(2026, 12, 3, 15, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("ENGRAM_ACTIVITY_LOG", raising=False)


@pytest.fixture
def activity():
    from piia_engram import activity as module

    return module


def _day_file(root: Path, day: str) -> Path:
    return root / "logs" / "activity" / f"{day}.jsonl"


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


# --- write / read round trip ---------------------------------------------------------


def test_record_then_read_round_trip(activity, tmp_path):
    assert activity.record(
        "prompt_hint", client="claude_code", session_id="s-1", project="demo",
        counts={"items": 2}, items=["a1", "b2"], data_dir=tmp_path, now=NOW,
    ) is True

    path = _day_file(tmp_path, "2026-12-03")
    lines = _lines(path)
    assert len(lines) == 1
    assert json.loads(lines[0]) == {
        "v": 1, "ts": "2026-12-03T15:00:00Z", "client": "claude_code", "event": "prompt_hint",
        "session": "s-1", "project": "demo", "counts": {"items": 2}, "items": ["a1", "b2"],
    }
    assert activity.read_events(data_dir=tmp_path) == [json.loads(lines[0])]


def test_defaults_and_unknown_event_and_client_round_trip(activity, tmp_path):
    assert activity.record("future_event", client="new_client", data_dir=tmp_path, now=NOW)
    assert activity.record("brief", client="", data_dir=tmp_path, now=NOW)
    first, second = activity.read_events(data_dir=tmp_path)
    assert (first["event"], first["client"]) == ("future_event", "new_client")
    assert first["session"] == "" and first["project"] == ""
    assert first["counts"] == {} and first["items"] == []
    assert second["client"] == "other"


def test_data_dir_defaults_to_engram_dir(activity, tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_DIR", str(tmp_path / "store"))
    assert activity.record("brief", client="codex", now=NOW)
    assert _day_file(tmp_path / "store", "2026-12-03").is_file()
    assert [e["client"] for e in activity.read_events()] == ["codex"]
    assert activity.activity_dir() == tmp_path / "store" / "logs" / "activity"


def test_aware_now_is_converted_to_utc_and_naive_is_utc(activity, tmp_path):
    plus8 = timezone(timedelta(hours=8))
    assert activity.record("brief", client="mcp", data_dir=tmp_path,
                           now=datetime(2026, 12, 4, 1, 30, 5, 999, tzinfo=plus8))
    assert activity.record("brief", client="mcp", data_dir=tmp_path,
                           now=datetime(2026, 12, 3, 18, 0, 0))
    assert [e["ts"] for e in activity.read_events(data_dir=tmp_path)] == [
        "2026-12-03T17:30:05Z", "2026-12-03T18:00:00Z"]
    assert not _day_file(tmp_path, "2026-12-04").exists()


def test_rejects_empty_event(activity, tmp_path):
    assert activity.record("", client="mcp", data_dir=tmp_path, now=NOW) is False
    assert activity.record("\n\t", client="mcp", data_dir=tmp_path, now=NOW) is False
    assert activity.record(None, client="mcp", data_dir=tmp_path, now=NOW) is False
    assert not (tmp_path / "logs").exists()


# --- tolerant reads --------------------------------------------------------------------


def test_read_skips_bad_lines_and_fills_missing_fields(activity, tmp_path):
    path = _day_file(tmp_path, "2026-12-03")
    path.parent.mkdir(parents=True)
    rows = [
        "not json at all",
        "",
        json.dumps(["a", "list"]),
        json.dumps({"ts": "2026-12-03T10:00:00Z"}),                      # no event
        json.dumps({"event": "brief"}),                                  # no ts
        json.dumps({"ts": "yesterday-ish", "event": "brief"}),           # bad ts
        json.dumps({"ts": "2026-12-03T10:00:05Z", "event": "brief"}),    # minimal
        json.dumps({"v": 7, "ts": "2026-12-03T10:00:01Z", "event": "later_kind", "client": 5,
                    "session": None, "counts": {"ok": 3, "neg": -1, "text": "x", "flag": True},
                    "items": ["i1", 9, "i1", "i2"], "extra": {"kept": 1}}),
        '{"ts": "2026-12-03T10:00:09Z", "event": "brief", "client": "codex"',  # torn line
    ]
    path.write_bytes(("\n".join(rows) + "\n").encode("utf-8") + b"\xff\xfe broken bytes\n")
    (path.parent / "notes.txt").write_text("ignored", encoding="utf-8")
    (path.parent / "2026-13-99.jsonl").write_text("{}\n", encoding="utf-8")

    events = activity.read_events(data_dir=tmp_path)
    assert events == [
        {"v": 7, "ts": "2026-12-03T10:00:01Z", "client": "", "event": "later_kind", "session": "",
         "project": "", "counts": {"ok": 3}, "items": ["i1", "i2"], "extra": {"kept": 1}},
        {"v": 1, "ts": "2026-12-03T10:00:05Z", "client": "", "event": "brief", "session": "",
         "project": "", "counts": {}, "items": []},
    ]


def test_reads_return_empty_when_nothing_exists(activity, tmp_path):
    missing = tmp_path / "nowhere"
    assert activity.read_events(data_dir=missing) == []
    summary = activity.session_summary("s", data_dir=missing, now=NOW)
    assert (summary["briefs"], summary["prompt_hints"], summary["hinted_items"],
            summary["tool_reads"]) == (0, 0, 0, 0)
    period = activity.period_summary(data_dir=missing, now=NOW)
    assert period["brief_sessions"] == 0 and period["by_client"] == {} and period["by_project"] == {}
    assert not missing.exists()  # reads never create anything


def test_reads_do_not_raise_on_unreadable_layout(activity, tmp_path):
    (tmp_path / "logs").write_text("a file where the directory should be", encoding="utf-8")
    assert activity.read_events(data_dir=tmp_path) == []
    assert activity.session_summary("s", data_dir=tmp_path, now=NOW)["briefs"] == 0
    assert activity.period_summary(data_dir=tmp_path, now=NOW)["events"] == 0


def test_unusable_time_bounds_return_nothing(activity, tmp_path):
    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW)
    assert activity.read_events(since="garbage", data_dir=tmp_path) == []
    assert activity.read_events(until=object(), data_dir=tmp_path) == []
    assert len(activity.read_events(data_dir=tmp_path)) == 1


# --- switch ----------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "False", "no", " No "])
def test_switch_off_values_write_nothing(activity, tmp_path, monkeypatch, value):
    monkeypatch.setenv("ENGRAM_ACTIVITY_LOG", value)
    assert activity.enabled() is False
    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW) is False
    assert not (tmp_path / "logs").exists()


@pytest.mark.parametrize("value", ["", "on", "1", "true", "anything"])
def test_switch_other_values_keep_recording(activity, tmp_path, monkeypatch, value):
    monkeypatch.setenv("ENGRAM_ACTIVITY_LOG", value)
    assert activity.enabled() is True
    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW) is True


def test_switch_off_still_reads_existing_records(activity, tmp_path, monkeypatch):
    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW)
    monkeypatch.setenv("ENGRAM_ACTIVITY_LOG", "off")
    assert len(activity.read_events(data_dir=tmp_path)) == 1


# --- concurrent appends ---------------------------------------------------------------

_WRITER = """
import sys
from datetime import datetime, timezone
from piia_engram import activity
root, worker, total = sys.argv[1], sys.argv[2], int(sys.argv[3])
now = datetime(2026, 12, 3, 15, 0, 0, tzinfo=timezone.utc)
ok = 0
for n in range(total):
    ok += bool(activity.record("prompt_hint", client="codex", session_id="w" + worker,
                               counts={"n": n}, items=["item-%s-%d" % (worker, n)] * 3 + ["pad" * 20],
                               data_dir=root, now=now))
sys.exit(0 if ok == total else 3)
"""


def _assert_complete(activity, root: Path, workers: int, per_worker: int) -> None:
    lines = _lines(_day_file(root, "2026-12-03"))
    assert len(lines) == workers * per_worker
    parsed = [json.loads(line) for line in lines]  # every line is one whole event
    seen = {(row["session"], row["counts"]["n"]) for row in parsed}
    assert seen == {(f"w{w}", n) for w in range(workers) for n in range(per_worker)}
    assert len(activity.read_events(data_dir=root)) == workers * per_worker


def test_concurrent_processes_append_whole_lines(activity, tmp_path):
    workers, per_worker = 4, 150
    env = {k: v for k, v in os.environ.items() if k != "ENGRAM_ACTIVITY_LOG"}
    src = str(Path(activity.__file__).resolve().parents[1])
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    procs = [subprocess.Popen([sys.executable, "-c", _WRITER, str(tmp_path), str(w), str(per_worker)],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
             for w in range(workers)]
    results = [(p.communicate(timeout=120), p.returncode) for p in procs]
    for (out, err), code in results:
        assert code == 0, err.decode("utf-8", "replace")[-2000:]
        assert out == b""
    _assert_complete(activity, tmp_path, workers, per_worker)


def test_concurrent_threads_append_whole_lines(activity, tmp_path):
    workers, per_worker = 8, 60
    failures: list[int] = []

    def write(worker: int) -> None:
        for n in range(per_worker):
            if not activity.record("prompt_hint", client="codex", session_id=f"w{worker}",
                                   counts={"n": n}, items=[f"i{n}"], data_dir=tmp_path, now=NOW):
                failures.append(worker)

    threads = [threading.Thread(target=write, args=(w,)) for w in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not any(thread.is_alive() for thread in threads)
    assert failures == []
    _assert_complete(activity, tmp_path, workers, per_worker)


# --- limits and cleaning -----------------------------------------------------------------


def test_line_stays_under_limit_and_items_are_deduped_and_capped(activity, tmp_path):
    items = [f"id-{n:04d}-" + "x" * 200 for n in range(500)]
    items = items[:3] + items[:3] + items[3:]
    counts = {f"tool_{n}": n for n in range(10)}
    assert activity.record("prompt_hint", client="codex", session_id="s" * 5000, project="p" * 5000,
                           counts=counts, items=items, data_dir=tmp_path, now=NOW)
    raw = _day_file(tmp_path, "2026-12-03").read_bytes()
    assert raw.endswith(b"\n") and raw.count(b"\n") == 1
    assert len(raw) <= activity.MAX_LINE_BYTES
    event = activity.read_events(data_dir=tmp_path)[0]
    assert event["counts"] == counts  # truncating items never touches counts
    assert 0 < len(event["items"]) <= activity.MAX_ITEMS
    assert len(set(event["items"])) == len(event["items"])
    assert all(len(item) <= activity.MAX_ID_CHARS for item in event["items"])
    assert event["items"][0] == items[0][:activity.MAX_ID_CHARS]
    assert len(event["session"]) == activity.MAX_TEXT_CHARS
    assert len(event["project"]) == activity.MAX_TEXT_CHARS


def test_item_count_is_capped_even_when_the_line_has_room(activity, tmp_path):
    items = [f"k{n}" for n in range(activity.MAX_ITEMS + 25)]
    assert activity.record("prompt_hint", client="codex", counts={"items": len(items)}, items=items,
                           data_dir=tmp_path, now=NOW)
    event = activity.read_events(data_dir=tmp_path)[0]
    assert event["items"] == items[:activity.MAX_ITEMS]
    assert event["counts"] == {"items": len(items)}


def test_worst_case_non_ascii_fields_still_fit(activity, tmp_path):
    wide = "\U0001F600"
    assert activity.record(wide * 500, client=wide * 500, session_id=wide * 500, project=wide * 500,
                           counts={wide * 500 + str(n): 10 ** 30 for n in range(200)},
                           items=[wide * 300 + str(n) for n in range(200)],
                           data_dir=tmp_path, now=NOW)
    raw = _day_file(tmp_path, "2026-12-03").read_bytes()
    assert raw.count(b"\n") == 1 and len(raw) <= activity.MAX_LINE_BYTES
    event = json.loads(raw.decode("utf-8"))
    assert event["session"] == wide * activity.MAX_TEXT_CHARS
    assert all(isinstance(v, int) and 0 <= v for v in event["counts"].values())


def test_counts_keep_only_non_negative_integers(activity, tmp_path):
    assert activity.record("tool_read", client="mcp", data_dir=tmp_path, now=NOW,
                           counts={"search_knowledge": 2, "zero": 0, "neg": -1, "float": 1.5,
                                   "flag": True, "text": "3", 7: 1, "": 4})
    assert activity.read_events(data_dir=tmp_path)[0]["counts"] == {"search_knowledge": 2, "zero": 0}


def test_items_accept_any_iterable_and_skip_non_strings(activity, tmp_path):
    assert activity.record("prompt_hint", client="codex", data_dir=tmp_path, now=NOW,
                           items=(value for value in ["a", 3, None, "", "a", "b"]))
    assert activity.record("prompt_hint", client="codex", data_dir=tmp_path, now=NOW, items="solo")
    first, second = activity.read_events(data_dir=tmp_path)
    assert first["items"] == ["a", "b"]
    assert second["items"] == ["solo"]


def test_control_characters_and_newlines_are_removed(activity, tmp_path):
    assert activity.record("pro\nmpt_\x00hint", client="co\rdex\x1b", session_id="s\n1 x\x7f",
                           project="de\tmo\x85" + chr(0x2028) + " 项目 ", counts={"to\nol": 1},
                           items=["a\n1", "b\x002"], data_dir=tmp_path, now=NOW)
    raw = _day_file(tmp_path, "2026-12-03").read_bytes()
    assert raw.count(b"\n") == 1
    event = json.loads(raw.decode("utf-8"))
    assert event["event"] == "prompt_hint" and event["client"] == "codex"
    assert event["session"] == "s1 x" and event["project"] == "demo 项目"
    assert event["counts"] == {"tool": 1} and event["items"] == ["a1", "b2"]


# --- days and time windows --------------------------------------------------------------


def _seed_days(activity, root: Path) -> None:
    for stamp in ("2026-12-01T23:59:59", "2026-12-02T00:00:00", "2026-12-02T12:00:00",
                  "2026-12-03T00:00:00", "2026-12-03T15:00:00"):
        moment = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)
        assert activity.record("brief", client="codex", session_id=stamp, data_dir=root, now=moment)


def test_events_land_in_utc_day_files_and_read_in_time_order(activity, tmp_path):
    _seed_days(activity, tmp_path)
    names = sorted(p.name for p in (tmp_path / "logs" / "activity").iterdir())
    assert names == ["2026-12-01.jsonl", "2026-12-02.jsonl", "2026-12-03.jsonl"]
    stamps = [e["ts"] for e in activity.read_events(data_dir=tmp_path)]
    assert stamps == sorted(stamps) and len(stamps) == 5


def test_since_and_until_are_inclusive_bounds(activity, tmp_path):
    _seed_days(activity, tmp_path)
    since = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)
    until = datetime(2026, 12, 3, 0, 0, 0, tzinfo=timezone.utc)
    got = [e["ts"] for e in activity.read_events(since=since, until=until, data_dir=tmp_path)]
    assert got == ["2026-12-02T00:00:00Z", "2026-12-02T12:00:00Z", "2026-12-03T00:00:00Z"]
    assert len(activity.read_events(since=until, data_dir=tmp_path)) == 2
    assert len(activity.read_events(until=since - timedelta(seconds=1), data_dir=tmp_path)) == 1
    by_text = activity.read_events(since="2026-12-02T12:00:00Z", until="2026-12-02T12:00:00Z",
                                   data_dir=tmp_path)
    assert [e["ts"] for e in by_text] == ["2026-12-02T12:00:00Z"]


def _spy_on_day_reads(activity, monkeypatch) -> list[str]:
    opened: list[str] = []
    original = activity._read_day

    def spy(path, *args, **kwargs):
        opened.append(Path(path).name)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(activity, "_read_day", spy)
    return opened


def test_read_opens_only_day_files_inside_the_window(activity, tmp_path, monkeypatch):
    _seed_days(activity, tmp_path)
    opened = _spy_on_day_reads(activity, monkeypatch)
    got = activity.read_events(since=datetime(2026, 12, 2, 6, tzinfo=timezone.utc),
                               until=datetime(2026, 12, 2, 18, tzinfo=timezone.utc), data_dir=tmp_path)
    assert opened == ["2026-12-02.jsonl"]
    assert [e["ts"] for e in got] == ["2026-12-02T12:00:00Z"]


def test_out_of_order_lines_are_returned_sorted(activity, tmp_path):
    path = _day_file(tmp_path, "2026-12-03")
    path.parent.mkdir(parents=True)
    rows = [{"ts": "2026-12-03T10:00:02Z", "event": "b"}, {"ts": "2026-12-03T10:00:01Z", "event": "a"},
            {"ts": "2026-12-03T10:00:02Z", "event": "c"}]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert [e["event"] for e in activity.read_events(data_dir=tmp_path)] == ["a", "b", "c"]


# --- summaries ---------------------------------------------------------------------------


def _seed_sessions(activity, root: Path) -> None:
    def put(event, minutes_ago, **kwargs):
        assert activity.record(event, data_dir=root, now=NOW - timedelta(minutes=minutes_ago), **kwargs)

    put("brief", 600, client="claude_code", session_id="s-1", project="alpha", counts={"lessons": 3})
    put("prompt_hint", 590, client="claude_code", session_id="s-1", project="alpha",
        counts={"items": 2}, items=["k1", "k2"])
    put("prompt_hint", 580, client="claude_code", session_id="s-1", project="alpha",
        counts={"items": 2}, items=["k2", "k3"])
    put("tool_read", 570, client="claude_code", session_id="s-1", project="alpha",
        counts={"search_knowledge": 2, "get_lessons": 1})
    put("tool_read", 560, client="mcp", session_id="s-1", project="alpha")
    put("future_event", 550, client="claude_code", session_id="s-1", project="alpha", items=["zz"])
    put("brief", 500, client="codex", session_id="s-2", project="beta")
    put("brief", 499, client="codex", session_id="s-2", project="beta")
    put("prompt_hint", 400, client="codex", session_id="s-2", project="beta", items=["k1", "k9"])
    put("brief", 300, client="codex", session_id="", project="")
    put("brief", 299, client="codex", session_id="", project="")
    put("brief", 60 * 24 * 3, client="cursor", session_id="s-old", project="alpha")
    put("prompt_hint", 60 * 24 * 8, client="cursor", session_id="s-ancient", project="alpha", items=["k7"])


def test_session_summary_counts_one_session(activity, tmp_path):
    _seed_sessions(activity, tmp_path)
    assert activity.session_summary("s-1", data_dir=tmp_path, now=NOW) == {
        "session": "s-1", "events": 6, "briefs": 1, "prompt_hints": 2, "hinted_items": 3,
        "tool_reads": 4, "tools": {"get_lessons": 1, "search_knowledge": 2},
        "first_ts": "2026-12-03T05:00:00Z", "last_ts": "2026-12-03T05:50:00Z",
    }
    second = activity.session_summary("s-2", data_dir=tmp_path, now=NOW)
    assert (second["briefs"], second["prompt_hints"], second["hinted_items"], second["tool_reads"]) == (2, 1, 2, 0)


def test_session_summary_ignores_other_and_empty_sessions(activity, tmp_path):
    _seed_sessions(activity, tmp_path)
    assert activity.session_summary("", data_dir=tmp_path, now=NOW)["events"] == 0
    assert activity.session_summary("s", data_dir=tmp_path, now=NOW)["events"] == 0  # no prefix match
    assert activity.session_summary(None, data_dir=tmp_path, now=NOW)["events"] == 0


def test_session_summary_reads_only_the_last_two_day_files(activity, tmp_path, monkeypatch):
    _seed_sessions(activity, tmp_path)
    assert activity.record("brief", client="codex", session_id="s-yday", data_dir=tmp_path,
                           now=NOW - timedelta(days=1))
    assert activity.session_summary("s-old", data_dir=tmp_path, now=NOW)["briefs"] == 0
    opened = _spy_on_day_reads(activity, monkeypatch)
    assert activity.session_summary("s-yday", data_dir=tmp_path, now=NOW)["briefs"] == 1
    assert sorted(opened) == ["2026-12-02.jsonl", "2026-12-03.jsonl"]


def test_session_summary_spans_midnight(activity, tmp_path):
    late = datetime(2026, 12, 2, 23, 59, 0, tzinfo=timezone.utc)
    assert activity.record("brief", client="codex", session_id="night", data_dir=tmp_path, now=late)
    assert activity.record("prompt_hint", client="codex", session_id="night", items=["a"],
                           data_dir=tmp_path, now=late + timedelta(minutes=5))
    summary = activity.session_summary("night", data_dir=tmp_path, now=late + timedelta(minutes=6))
    assert (summary["briefs"], summary["prompt_hints"], summary["hinted_items"]) == (1, 1, 1)


def test_session_summary_matches_ids_that_need_json_escaping(activity, tmp_path):
    session = 'quote"back\\slash 会话'
    assert activity.record("brief", client="codex", session_id=session, data_dir=tmp_path, now=NOW)
    assert activity.session_summary(session, data_dir=tmp_path, now=NOW)["briefs"] == 1


def test_period_summary_totals_and_breakdowns(activity, tmp_path):
    _seed_sessions(activity, tmp_path)
    period = activity.period_summary(days=7, data_dir=tmp_path, now=NOW)
    assert period["days"] == 7
    assert period["since"] == "2026-11-26T15:00:00Z" and period["until"] == "2026-12-03T15:00:00Z"
    totals = {k: period[k] for k in ("events", "brief_sessions", "briefs", "prompt_hints",
                                     "hinted_items", "tool_reads")}
    assert totals == {"events": 12, "brief_sessions": 5, "briefs": 6, "prompt_hints": 3,
                      "hinted_items": 4, "tool_reads": 4}
    assert period["tools"] == {"get_lessons": 1, "search_knowledge": 2}
    assert period["by_client"] == {
        "claude_code": {"events": 5, "brief_sessions": 1, "briefs": 1, "prompt_hints": 2,
                        "hinted_items": 3, "tool_reads": 3},
        "codex": {"events": 5, "brief_sessions": 3, "briefs": 4, "prompt_hints": 1,
                  "hinted_items": 2, "tool_reads": 0},
        "cursor": {"events": 1, "brief_sessions": 1, "briefs": 1, "prompt_hints": 0,
                   "hinted_items": 0, "tool_reads": 0},
        "mcp": {"events": 1, "brief_sessions": 0, "briefs": 0, "prompt_hints": 0,
                "hinted_items": 0, "tool_reads": 1},
    }
    assert period["by_project"] == {
        "alpha": {"events": 7, "brief_sessions": 2, "briefs": 2, "prompt_hints": 2,
                  "hinted_items": 3, "tool_reads": 4},
        "beta": {"events": 3, "brief_sessions": 1, "briefs": 2, "prompt_hints": 1,
                 "hinted_items": 2, "tool_reads": 0},
        "": {"events": 2, "brief_sessions": 2, "briefs": 2, "prompt_hints": 0,
             "hinted_items": 0, "tool_reads": 0},
    }


def test_period_summary_window_follows_days(activity, tmp_path):
    _seed_sessions(activity, tmp_path)
    one = activity.period_summary(days=1, data_dir=tmp_path, now=NOW)
    assert (one["brief_sessions"], one["prompt_hints"], one["hinted_items"]) == (4, 3, 4)
    wide = activity.period_summary(days=30, data_dir=tmp_path, now=NOW)
    assert (wide["brief_sessions"], wide["prompt_hints"], wide["hinted_items"]) == (5, 4, 5)
    assert activity.period_summary(days="x", data_dir=tmp_path, now=NOW)["days"] == 7
    assert activity.period_summary(days=0, data_dir=tmp_path, now=NOW)["days"] == 1


# --- retention -----------------------------------------------------------------------------


def test_old_day_files_are_removed_when_a_new_day_starts(activity, tmp_path):
    directory = tmp_path / "logs" / "activity"
    directory.mkdir(parents=True)
    keep_edge = (NOW - timedelta(days=activity.RETENTION_DAYS)).strftime("%Y-%m-%d")
    drop_edge = (NOW - timedelta(days=activity.RETENTION_DAYS + 1)).strftime("%Y-%m-%d")
    for name in (f"{keep_edge}.jsonl", f"{drop_edge}.jsonl", "2020-01-01.jsonl", "2026-12-02.jsonl",
                 "2020-01-01.txt", "2020-01-01.jsonl.bak", "keep-me.jsonl"):
        (directory / name).write_text("{}\n", encoding="utf-8")
    (directory / "2019-05-05.jsonl").mkdir()

    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW)
    assert sorted(p.name for p in directory.iterdir()) == sorted([
        f"{keep_edge}.jsonl", "2026-12-02.jsonl", "2026-12-03.jsonl", "2020-01-01.txt",
        "2020-01-01.jsonl.bak", "keep-me.jsonl", "2019-05-05.jsonl"])


def test_cleanup_runs_once_per_day_not_on_every_write(activity, tmp_path, monkeypatch):
    calls: list[str] = []
    original = activity._prune
    monkeypatch.setattr(activity, "_prune", lambda *a, **k: (calls.append("x"), original(*a, **k))[1])
    for _ in range(5):
        assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW)
    assert calls == ["x"]
    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW + timedelta(days=1))
    assert calls == ["x", "x"]


def test_cleanup_failure_does_not_block_the_write(activity, tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("cannot list")

    monkeypatch.setattr(activity.os, "scandir", boom)
    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW) is True
    monkeypatch.undo()
    assert len(activity.read_events(data_dir=tmp_path)) == 1


# --- failures stay quiet -------------------------------------------------------------------


def test_unwritable_location_returns_false_without_output(activity, tmp_path, capsys):
    (tmp_path / "logs").write_text("a file blocks the directory", encoding="utf-8")
    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW) is False
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_append_failure_returns_false_without_raising(activity, tmp_path, monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(activity, "_append", boom)
    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW) is False
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_unusable_now_returns_false(activity, tmp_path):
    assert activity.record("brief", client="codex", data_dir=tmp_path, now="not a time") is False
    assert activity.read_events(data_dir=tmp_path) == []


def test_nothing_is_printed_on_the_normal_path(activity, tmp_path, capsys):
    assert activity.record("brief", client="codex", session_id="s", data_dir=tmp_path, now=NOW)
    activity.read_events(data_dir=tmp_path)
    activity.session_summary("s", data_dir=tmp_path, now=NOW)
    activity.period_summary(data_dir=tmp_path, now=NOW)
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_malformed_arguments_are_tolerated(activity, tmp_path):
    assert activity.record("brief", client=object(), session_id=None, project=3.5,
                           counts="nope", items=42, data_dir=tmp_path, now=NOW) is True
    event = activity.read_events(data_dir=tmp_path)[0]
    assert event["client"] == "other" and event["session"] == "" and event["project"] == ""
    assert event["counts"] == {} and event["items"] == []


def test_session_summary_needs_the_session_field_to_match(activity, tmp_path):
    assert activity.record("prompt_hint", client="codex", session_id="someone-else", project="s-1",
                           items=["s-1"], counts={"s-1": 1}, data_dir=tmp_path, now=NOW)
    summary = activity.session_summary("s-1", data_dir=tmp_path, now=NOW)
    assert (summary["events"], summary["prompt_hints"], summary["hinted_items"]) == (0, 0, 0)


def test_generic_append_writes_exact_bytes_at_the_end(activity, tmp_path):
    path = tmp_path / "day.jsonl"
    activity._append_generic(path, b'{"n":1}\n')
    activity._append_generic(path, b'{"n":2}\n')
    assert path.read_bytes() == b'{"n":1}\n{"n":2}\n'


# --- data directory with a non-ASCII name ---------------------------------------------

_WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="the Windows append path")


def _fake_narrow_create_file(real):
    """``_winapi.CreateFile`` as it behaves where it takes the path in the system
    code page: a path outside ASCII cannot be opened."""
    def create(name, *rest):
        if not name.isascii():
            raise OSError(2, "cannot find the path")
        return real(name, *rest)

    return create


def test_record_under_a_non_ascii_data_dir_round_trips(activity, tmp_path):
    root = tmp_path / "数据目录 Engram"
    assert activity.record("brief", client="codex", session_id="s-1", items=["a1"],
                           data_dir=root, now=NOW) is True
    assert activity.record("prompt_hint", client="codex", session_id="s-1", data_dir=root, now=NOW)

    assert len(_lines(_day_file(root, "2026-12-03"))) == 2
    assert [event["event"] for event in activity.read_events(data_dir=root)] == ["brief", "prompt_hint"]


@_WINDOWS_ONLY
def test_windows_narrow_create_file_still_writes_under_a_non_ascii_data_dir(
        activity, tmp_path, monkeypatch):
    """The interpreter's own call cannot open the path there; the record is written anyway."""
    import _winapi

    monkeypatch.setattr(_winapi, "CreateFile", _fake_narrow_create_file(_winapi.CreateFile))
    monkeypatch.setattr(activity, "_narrow_create_file", lambda: True, raising=False)
    root = tmp_path / "数据目录"

    assert activity.record("brief", client="codex", session_id="s-1", data_dir=root, now=NOW) is True
    assert activity.record("brief", client="codex", session_id="s-2", data_dir=root, now=NOW) is True
    assert [event["session"] for event in activity.read_events(data_dir=root)] == ["s-1", "s-2"]


@_WINDOWS_ONLY
def test_windows_narrow_branch_does_not_use_the_interpreters_call(activity, tmp_path, monkeypatch):
    import _winapi

    def unused(*args):
        raise AssertionError("not used on this branch")

    monkeypatch.setattr(_winapi, "CreateFile", unused)
    monkeypatch.setattr(activity, "_narrow_create_file", lambda: True, raising=False)

    assert activity.record("brief", client="codex", data_dir=tmp_path / "ascii", now=NOW) is True
    assert activity.record("brief", client="codex", data_dir=tmp_path / "目录", now=NOW) is True


@_WINDOWS_ONLY
def test_windows_current_branch_keeps_the_interpreters_call(activity, tmp_path, monkeypatch):
    import _winapi

    opened: list[str] = []
    real = _winapi.CreateFile

    def spy(name, *rest):
        opened.append(name)
        return real(name, *rest)

    def unused(path):
        raise AssertionError("not used on this branch")

    monkeypatch.setattr(_winapi, "CreateFile", spy)
    monkeypatch.setattr(activity, "_narrow_create_file", lambda: False, raising=False)
    monkeypatch.setattr(activity, "_create_file_wide", unused, raising=False)

    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW) is True
    assert opened == [str(_day_file(tmp_path, "2026-12-03"))]


@_WINDOWS_ONLY
def test_windows_open_failure_is_not_retried_for_an_ascii_path(activity, tmp_path, monkeypatch):
    import _winapi

    def denied(*args):
        raise PermissionError(13, "denied")

    def unused(path):
        raise AssertionError("not used for an ASCII path")

    monkeypatch.setattr(_winapi, "CreateFile", denied)
    monkeypatch.setattr(activity, "_narrow_create_file", lambda: False, raising=False)
    monkeypatch.setattr(activity, "_create_file_wide", unused, raising=False)

    assert activity.record("brief", client="codex", data_dir=tmp_path, now=NOW) is False


@_WINDOWS_ONLY
def test_windows_wide_open_reports_a_path_it_cannot_open(activity, tmp_path):
    with pytest.raises(OSError):
        activity._create_file_wide(str(tmp_path / "没有" / "这个目录" / "day.jsonl"))


_NARROW_WRITER = """
import sys
from piia_engram import activity
activity._narrow_create_file = lambda: True
""" + _WRITER.replace("import sys\n", "", 1)


@_WINDOWS_ONLY
def test_windows_narrow_branch_concurrent_processes_append_whole_lines(activity, tmp_path):
    workers, per_worker = 4, 150
    root = tmp_path / "并发目录"
    env = {k: v for k, v in os.environ.items() if k != "ENGRAM_ACTIVITY_LOG"}
    src = str(Path(activity.__file__).resolve().parents[1])
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUTF8"] = "1"  # the directory name reaches the writers unchanged
    procs = [subprocess.Popen([sys.executable, "-c", _NARROW_WRITER, str(root), str(w),
                               str(per_worker)],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
             for w in range(workers)]
    results = [(p.communicate(timeout=120), p.returncode) for p in procs]
    for (out, err), code in results:
        assert code == 0, err.decode("utf-8", "replace")[-2000:]
        assert out == b""
    _assert_complete(activity, root, workers, per_worker)
