(function () {
  "use strict";

  var memory = [];
  var playbooks = [];        // active playbooks for the Playbooks view (read-only v1)
  var selected = new Set();  // ids checked for bulk archive in the 记忆 view

  function csrf() { return sessionStorage.getItem("engram_dock_csrf") || ""; }

  function api(path) {
    return fetch(path, { headers: { "Accept": "application/json" }, credentials: "same-origin" })
      .then(function (r) { return r.json(); });
  }

  // Writes carry the CSRF synchronizer token (the browser adds the same-origin
  // Origin header). Returns {status, body}.
  function post(path, body) {
    return fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Engram-CSRF": csrf() },
      body: JSON.stringify(body || {})
    }).then(function (r) { return r.json().then(function (j) { return { status: r.status, body: j }; }); });
  }

  function kindLabel(k) { return k === "lesson" ? "经验" : k === "decision" ? "决策" : k; }

  function escapeHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function showView(name) {
    document.querySelectorAll("#nav a").forEach(function (a) {
      a.classList.toggle("active", a.dataset.view === name);
    });
    document.querySelectorAll(".view").forEach(function (s) {
      s.classList.toggle("active", s.dataset.view === name);
    });
    if (name === "trash") loadTrash();          // refresh archived list each time it's opened
    if (name === "playbooks") loadPlaybooks();  // load playbooks on first/each open
    if (name === "settings") loadSettings();    // load current language + status
    if (name === "rules") loadPermissions();    // load governance + permission profile
    if (name === "activity") loadActivity();    // what Engram delivered lately (read-only)
  }

  function renderMemory() {
    var q = (document.getElementById("memory-search").value || "").toLowerCase();
    var kind = document.getElementById("memory-kind").value;
    var rows = memory.filter(function (m) {
      if (kind !== "all" && m.kind !== kind) return false;
      if (q && (m.title || "").toLowerCase().indexOf(q) < 0 &&
        (m.copy || "").toLowerCase().indexOf(q) < 0) return false;
      return true;
    });
    var tb = document.querySelector("#memory-table tbody");
    tb.innerHTML = "";
    if (rows.length === 0) {
      tb.innerHTML = "<tr><td colspan='4' class='muted'>没有匹配的记忆</td></tr>";
      updateBulkBar();
      return;
    }
    rows.forEach(function (m) {
      var tr = document.createElement("tr");
      tr.innerHTML =
        "<td class='col-check'><input type='checkbox' class='row-check' data-id='" +
          escapeHtml(m.id) + "'" + (selected.has(m.id) ? " checked" : "") + "></td>" +
        "<td><span class='tag tag-" + m.kind + "'>" + kindLabel(m.kind) + "</span></td>" +
        "<td class='cell-title'>" + escapeHtml(m.title) + "</td>" +
        "<td>" + (m.tier ? "<span class='tier'>" + escapeHtml(m.tier) + "</span>" : "") + "</td>";
      var cb = tr.querySelector(".row-check");
      cb.onclick = function (e) { e.stopPropagation(); };  // don't open the detail panel
      cb.onchange = function () {
        if (cb.checked) selected.add(m.id); else selected.delete(m.id);
        updateBulkBar();
      };
      tr.onclick = function () { showDetail(m.id); };
      tb.appendChild(tr);
    });
    updateBulkBar();
  }

  // Bulk archive: the toolbar bar shows the count; one confirm archives them all.
  function updateBulkBar() {
    var bar = document.getElementById("memory-bulk");
    if (bar) {
      bar.hidden = selected.size === 0;
      var c = document.getElementById("bulk-count");
      if (c) c.textContent = "已选 " + selected.size + " 条";
    }
    var all = document.getElementById("memory-select-all");
    if (all) {
      var checks = document.querySelectorAll("#memory-table .row-check");
      all.checked = checks.length > 0 &&
        Array.prototype.every.call(checks, function (x) { return x.checked; });
    }
  }

  function onSelectAll() {
    var all = document.getElementById("memory-select-all");
    var checks = document.querySelectorAll("#memory-table .row-check");
    Array.prototype.forEach.call(checks, function (x) {
      x.checked = all.checked;
      var id = x.getAttribute("data-id");
      if (all.checked) selected.add(id); else selected.delete(id);
    });
    updateBulkBar();
  }

  function bulkArchive() {
    var ids = Array.from(selected);  // selected is a Set, not array-like
    if (ids.length === 0) return;
    if (!window.confirm("批量归档选中的 " + ids.length + " 条记忆？可在回收站恢复，不会删除。")) return;
    // sequential (not parallel) so concurrent writes don't contend on the store files
    ids.reduce(function (p, id) {
      return p.then(function () { return post("/api/dock-archive", { id: id }); });
    }, Promise.resolve()).then(function () {
      selected.clear();
      document.getElementById("detail").innerHTML =
        "<p class='muted'>已批量归档（可在回收站恢复）。</p>";
      return loadMemory();
    }).catch(function () { return loadMemory(); });
  }

  // 回收站: archived entries with one-click restore.
  function loadTrash() {
    var box = document.getElementById("trash-list");
    if (!box) return;
    box.innerHTML = "<div class='muted'>正在加载…</div>";
    api("/api/dock-archived").then(function (res) {
      if (!res || !res.ok) { box.innerHTML = "<div class='err'>读取回收站失败。</div>"; return; }
      var rows = res.results || [];
      if (rows.length === 0) { box.innerHTML = "<p class='muted'>回收站是空的。</p>"; return; }
      box.innerHTML = "";
      rows.forEach(function (m) {
        var row = document.createElement("div");
        row.className = "trash-row";
        row.innerHTML =
          "<span class='trash-meta'><span class='tag tag-" + m.kind + "'>" +
            kindLabel(m.kind) + "</span> " + escapeHtml(m.title) + "</span>" +
          "<button class='btn btn-primary trash-restore'>恢复</button>";
        row.querySelector(".trash-restore").onclick = function () { restoreItem(m.id); };
        box.appendChild(row);
      });
    }).catch(function () { box.innerHTML = "<div class='err'>读取回收站失败（网络）。</div>"; });
  }

  function restoreItem(id) {
    post("/api/dock-restore", { id: id }).then(function (res) {
      if (res.status === 200 && res.body.ok) {
        loadTrash();    // it's gone from the trash
        loadMemory();   // …and back in the active set
      } else {
        window.alert("恢复失败：" + (res.body.error || res.status));
      }
    }).catch(function () { window.alert("恢复失败（网络）"); });
  }

  // Playbooks (view-only v1): a separate per-id subsystem; read + display only.
  function scopeLabel(t) { return t === "project" ? "项目" : t === "shared" ? "共享" : "全局"; }

  function loadPlaybooks() {
    var tb = document.querySelector("#pb-table tbody");
    return api("/api/dock-playbooks").then(function (res) {
      playbooks = (res && res.results) || [];
      renderPlaybooks();
    }).catch(function () {
      if (tb) tb.innerHTML = "<tr><td colspan='4' class='muted'>读取 Playbook 失败</td></tr>";
    });
  }

  function renderPlaybooks() {
    var q = (document.getElementById("pb-search").value || "").toLowerCase();
    var rows = playbooks.filter(function (p) {
      if (!q) return true;
      return (p.title || "").toLowerCase().indexOf(q) >= 0 ||
        (p.description || "").toLowerCase().indexOf(q) >= 0 ||
        (p.domain || "").toLowerCase().indexOf(q) >= 0;
    });
    var tb = document.querySelector("#pb-table tbody");
    tb.innerHTML = "";
    if (rows.length === 0) {
      tb.innerHTML = "<tr><td colspan='4' class='muted'>还没有 Playbook（多用一会儿 Engram 会自动沉淀）</td></tr>";
      return;
    }
    rows.forEach(function (p) {
      var ver = (p.version == null ? 1 : p.version);
      var tr = document.createElement("tr");
      tr.innerHTML =
        "<td class='cell-title'>" + escapeHtml(p.title) + "</td>" +
        "<td>" + (p.domain ? "<span class='tier'>" + escapeHtml(p.domain) + "</span>" : "") + "</td>" +
        "<td><span class='tier'>" + scopeLabel(p.scope_type) +
          (p.project_count ? "·" + p.project_count : "") + "</span></td>" +
        "<td><span class='tier'>v" + escapeHtml(String(ver)) + "</span></td>";
      tr.onclick = function () { showPlaybook(p.id); };
      tb.appendChild(tr);
    });
  }

  function pbList(label, items) {
    if (!items || items.length === 0) return "";
    var lis = items.map(function (x) { return "<li>" + escapeHtml(x) + "</li>"; }).join("");
    return "<label>" + label + "</label><ul class='pb-ul'>" + lis + "</ul>";
  }

  function showPlaybook(id) {
    var p = playbooks.filter(function (x) { return x.id === id; })[0];
    var d = document.getElementById("pb-detail");
    if (!p) { d.innerHTML = "<p class='muted'>点一条 Playbook 查看完整步骤</p>"; return; }
    var ver = (p.version == null ? 1 : p.version);
    var html = "<h2>" + escapeHtml(p.title) + "</h2>" +
      "<div class='meta'>" + scopeLabel(p.scope_type) + " · v" + escapeHtml(String(ver)) +
      (p.domain ? " · " + escapeHtml(p.domain) : "") + "</div>";
    if (p.description) html += "<label>描述</label><div class='field'>" + escapeHtml(p.description) + "</div>";
    if (p.outcome) html += "<label>预期结果</label><div class='field'>" + escapeHtml(p.outcome) + "</div>";
    if (p.steps && p.steps.length) {
      var steps = p.steps.map(function (s) {
        var t = escapeHtml(s.action || "");
        if (s.detail) t += "<span class='pb-step-detail'>" + escapeHtml(s.detail) + "</span>";
        return "<li>" + t + "</li>";
      }).join("");
      html += "<label>步骤</label><ol class='pb-ol'>" + steps + "</ol>";
    }
    html += pbList("坑 / 注意", p.pitfalls);
    html += pbList("前置条件", p.preconditions);
    html += pbList("触发词", p.triggers);
    d.innerHTML = html;
  }

  function fieldLabels(kind) {
    return kind === "lesson"
      ? [["summary", "经验", 2], ["detail", "细节", 5]]
      : [["question", "问题", 2], ["choice", "选择", 2], ["reasoning", "理由", 4]];
  }

  function showDetail(id) {
    var m = memory.filter(function (x) { return x.id === id; })[0];
    var d = document.getElementById("detail");
    if (!m) { d.innerHTML = "<p class='muted'>点一条记忆查看详情</p>"; return; }
    var fields = m.fields || {};
    var html = "<div class='meta'>" + kindLabel(m.kind) + (m.tier ? " · " + escapeHtml(m.tier) : "") + "</div>";
    fieldLabels(m.kind).forEach(function (f) {
      html += "<label>" + f[1] + "</label><textarea data-field='" + f[0] + "' rows='" + f[2] + "'>" +
        escapeHtml(fields[f[0]] || "") + "</textarea>";
    });
    html += "<div class='detail-actions'>" +
      "<button id='save-btn' class='btn btn-primary'>保存</button>" +
      "<button id='archive-btn' class='btn btn-danger'>归档</button></div>" +
      "<div id='detail-msg' class='detail-msg'></div>";
    d.innerHTML = html;
    document.getElementById("save-btn").onclick = function () { saveDetail(id); };
    document.getElementById("archive-btn").onclick = function () { archiveItem(id); };
  }

  function detailMsg(text, ok) {
    var el = document.getElementById("detail-msg");
    if (el) { el.textContent = text; el.className = "detail-msg " + (ok ? "ok" : "err"); }
  }

  function saveDetail(id) {
    var updates = {};
    document.querySelectorAll("#detail textarea[data-field]").forEach(function (t) {
      updates[t.dataset.field] = t.value;
    });
    post("/api/dock-update", { id: id, updates: updates }).then(function (res) {
      if (res.status === 200 && res.body.ok) {
        loadMemory().then(function () { showDetail(id); detailMsg("已保存", true); });
      } else {
        detailMsg("保存失败：" + (res.body.error || res.status), false);
      }
    }).catch(function () { detailMsg("保存失败（网络）", false); });
  }

  function archiveItem(id) {
    if (!window.confirm("归档这条记忆？可在回收站恢复，不会删除。")) return;
    post("/api/dock-archive", { id: id }).then(function (res) {
      if (res.status === 200 && res.body.ok) {
        loadMemory().then(function () {
          document.getElementById("detail").innerHTML = "<p class='muted'>已归档（可在回收站恢复）。</p>";
        });
      } else {
        detailMsg("归档失败：" + (res.body.error || res.status), false);
      }
    }).catch(function () { detailMsg("归档失败（网络）", false); });
  }

  function cardHtml(label, n) {
    return "<div class='card'><div class='n'>" + n + "</div><div class='l'>" + label + "</div></div>";
  }

  function loadMemory() {
    return api("/api/dock-memory").then(function (res) {
      memory = (res && res.results) || [];
      var lessons = memory.filter(function (m) { return m.kind === "lesson"; }).length;
      var decisions = memory.filter(function (m) { return m.kind === "decision"; }).length;
      document.getElementById("overview-cards").innerHTML =
        cardHtml("经验", lessons) + cardHtml("决策", decisions) + cardHtml("活跃记忆", memory.length);
      renderMemory();
    }).catch(function () {
      document.getElementById("overview-cards").innerHTML =
        "<div class='card'><div class='l'>读取记忆失败，请重新运行 engram serve --ui</div></div>";
    });
  }

  function fmtBytes(n) {
    n = n || 0;
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    return (n / 1048576).toFixed(1) + " MB";
  }

  // 概览底部一行真实状态（版本/库内知识/存储/治理/最近会话）——零写、不含本地路径。
  function loadStatus() {
    var el = document.getElementById("overview-status");
    if (!el) return;
    api("/api/dock-status").then(function (res) {
      el.innerHTML = "";
      if (!res || !res.ok) return;
      var s = res.status || {}, k = s.knowledge || {}, st = s.storage || {}, ses = s.sessions || {};
      var parts = [
        "Engram v" + (s.version || ""),
        "库内 " + (k.total || 0) + " 条知识（已验证 " + (k.verified || 0) +
          (k.staging ? " · 待审 " + k.staging : "") + "）",
        "Playbook " + (k.playbooks || 0),
        "存储 " + (st.file_count || 0) + " 文件 / " + fmtBytes(st.bytes),
        "治理 " + (s.governance_enabled ? "已开" : "未开"),
      ];
      if (ses.latest_tool) parts.push("最近 " + ses.latest_tool);
      var main = document.createElement("div");
      main.textContent = parts.join("  ·  ");
      el.appendChild(main);
      if (s.warnings && s.warnings.length) {
        var w = document.createElement("div");
        w.className = "status-warn";
        w.textContent = "⚠ " + s.warnings.join("；");
        el.appendChild(w);
      }
    }).catch(function () { el.innerHTML = ""; });
  }

  // --- activity view: begin
  // Read-only page over the local activity record: what Engram delivered, when,
  // and to which client. Built with DOM nodes and textContent only, so nothing
  // that comes from the data is ever parsed as markup.
  var ACT_TEXT = {
    zh: {
      intro: "Engram 在这段时间送出的续接简报、提问提示，以及 AI 主动读取的次数。只统计送达；记录只在本机。",
      sessions: "有简报的会话", hints: "提问提示", reads: "AI 主动读取", pending: "待审",
      hintsSub: function (n) { return "涉及 " + n + " 个不同条目"; },
      pendingSub: "运行 piia-engram-review 打开审核窗口，或在终端用 engram review。批准过的条目才会被提示。",
      pendingUnknown: "—",
      empty: "这段时间没有活动记录。", off: "活动记录已关闭（ENGRAM_ACTIVITY_LOG）。",
      loading: "正在加载…", failed: "读取活动记录失败。", failedNet: "读取活动记录失败（网络）。",
      events: { brief: "续接简报", prompt_hint: "提问提示", tool_read: "AI 读取" },
      // A read is counted in calls, a brief or hint in entries.
      count: function (n, name) { return n + (name === "tool_read" ? " 次" : " 条"); },
      more: function (total, shown) { return "共 " + total + " 个事件，显示最近 " + shown + " 个。"; },
      open: "点开查看这条"
    },
    en: {
      intro: "Resume briefs and prompt hints Engram delivered in this period, and reads made by the AI. Deliveries only; the record stays on this machine.",
      sessions: "Sessions with a brief", hints: "Prompt hints", reads: "Reads by the AI", pending: "To review",
      hintsSub: function (n) { return n + (n === 1 ? " different entry" : " different entries"); },
      pendingSub: "Run piia-engram-review to open the review window, or use engram review in a terminal. Only approved entries are hinted.",
      pendingUnknown: "—",
      empty: "No activity recorded in this period.", off: "Activity recording is turned off (ENGRAM_ACTIVITY_LOG).",
      loading: "Loading…", failed: "Could not read the activity record.", failedNet: "Could not read the activity record (network).",
      events: { brief: "Resume brief", prompt_hint: "Prompt hint", tool_read: "Read by the AI" },
      count: function (n, name) { return String(n); },
      more: function (total, shown) { return total + " events in total, newest " + shown + " shown."; },
      open: "Open this entry"
    }
  };
  var ACT_CLIENTS = { claude_code: "Claude Code", codex: "Codex", cursor: "Cursor", mcp: "MCP", other: "other" };

  function actEl(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function actClear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function actNumber(value) { var n = Number(value); return isFinite(n) && n > 0 ? Math.floor(n) : 0; }

  function actTime(ts) {
    var d = new Date(ts);
    if (isNaN(d.getTime())) return String(ts || "");
    function two(n) { return (n < 10 ? "0" : "") + n; }
    return two(d.getMonth() + 1) + "-" + two(d.getDate()) + " " + two(d.getHours()) + ":" + two(d.getMinutes());
  }

  function actClientTag(name) {
    var known = Object.prototype.hasOwnProperty.call(ACT_CLIENTS, name);
    // Only a fixed set of class names is ever used; an unknown client keeps its
    // own name as text and takes the neutral style.
    return actEl("span", "client-tag client-" + (known ? name : "other"), known ? ACT_CLIENTS[name] : (name || "other"));
  }

  function actCard(label, value, sub, extraClass) {
    var card = actEl("div", "card activity-card" + (extraClass ? " " + extraClass : ""));
    card.appendChild(actEl("div", "n", value));
    card.appendChild(actEl("div", "l", label));
    if (sub) card.appendChild(actEl("div", "card-sub", sub));
    return card;
  }

  function actOpenEntry(item) {
    if (item.kind === "playbook") {
      showView("playbooks");
      loadPlaybooks().then(function () { showPlaybook(item.id); });
    } else {
      showView("memory");
      showDetail(item.id);
    }
  }

  function actCanOpen(item) {
    if (item.kind === "playbook") return true;
    return memory.some(function (m) { return m.id === item.id; });
  }

  function actItems(event, T) {
    var box = actEl("div", "tl-items");
    var items = event.items || [];
    if (items.length === 0) {
      var counts = event.counts || {};
      var parts = Object.keys(counts).sort().map(function (k) { return k + " " + actNumber(counts[k]); });
      if (parts.length === 0) return null;
      box.appendChild(actEl("span", "tl-plain", parts.join(" · ")));
      return box;
    }
    items.forEach(function (item) {
      var label = item.title || item.id || "";
      if (item.title && actCanOpen(item)) {
        var link = actEl("button", "tl-item tl-item-link", label);
        link.type = "button";
        link.title = T.open;
        link.onclick = function () { actOpenEntry(item); };
        box.appendChild(link);
      } else {
        box.appendChild(actEl("span", "tl-item", label));
      }
    });
    return box;
  }

  function renderActivity(res) {
    var T = ACT_TEXT[res.language === "en" ? "en" : "zh"];
    var act = res.activity || {}, s = act.summary || {};
    var intro = document.getElementById("activity-intro");
    if (intro) intro.textContent = T.intro;
    var cards = document.getElementById("activity-cards");
    actClear(cards);
    cards.appendChild(actCard(T.sessions, actNumber(s.brief_sessions)));
    cards.appendChild(actCard(T.hints, actNumber(s.prompt_hints), T.hintsSub(actNumber(s.hinted_items))));
    cards.appendChild(actCard(T.reads, actNumber(s.tool_reads)));
    var pending = typeof act.pending === "number" ? actNumber(act.pending) : T.pendingUnknown;
    cards.appendChild(actCard(T.pending, pending, T.pendingSub, "activity-card-review"));

    var line = document.getElementById("activity-timeline");
    actClear(line);
    var events = act.events || [];
    if (events.length === 0) {
      line.appendChild(actEl("p", "muted", T.empty));
      if (act.recording === false) line.appendChild(actEl("p", "muted", T.off));
      return;
    }
    events.forEach(function (event) {
      var row = actEl("div", "tl-row");
      var head = actEl("div", "tl-head");
      head.appendChild(actEl("span", "tl-time", actTime(event.ts)));
      head.appendChild(actClientTag(event.client));
      var names = T.events;
      head.appendChild(actEl("span", "tl-event",
        Object.prototype.hasOwnProperty.call(names, event.event) ? names[event.event] : event.event));
      head.appendChild(actEl("span", "tl-count", T.count(actNumber(event.count), event.event)));
      if (event.project) head.appendChild(actEl("span", "tl-project", event.project));
      row.appendChild(head);
      var items = actItems(event, T);
      if (items) row.appendChild(items);
      line.appendChild(row);
    });
    var total = actNumber(act.events_total);
    if (total > events.length) line.appendChild(actEl("p", "muted", T.more(total, events.length)));
  }

  function loadActivity() {
    var line = document.getElementById("activity-timeline");
    var pick = document.getElementById("activity-days");
    if (!line) return;
    var days = pick ? actNumber(pick.value) || 7 : 7;
    var wait = ACT_TEXT.zh;
    actClear(line);
    line.appendChild(actEl("p", "muted", wait.loading));
    api("/api/dock-activity?days=" + days).then(function (res) {
      if (!res || !res.ok) {
        actClear(line);
        line.appendChild(actEl("p", "err", wait.failed + " / " + ACT_TEXT.en.failed));
        return;
      }
      renderActivity(res);
    }).catch(function () {
      actClear(line);
      line.appendChild(actEl("p", "err", wait.failedNet + " / " + ACT_TEXT.en.failedNet));
    });
  }
  // --- activity view: end

  // 设置: language preference (a small write) + read-only governance/telemetry status.
  var settings = {};
  function loadSettings() {
    api("/api/dock-status").then(function (res) {
      settings = (res && res.ok && res.status) || {};
      renderSettings();
    }).catch(function () { settings = {}; renderSettings(); });
  }
  function renderSettings() {
    var s = settings, k = s.knowledge || {};
    var zhBtn = document.getElementById("lang-zh"), enBtn = document.getElementById("lang-en");
    if (zhBtn) zhBtn.className = "btn" + (s.language === "zh" ? " btn-primary" : "");
    if (enBtn) enBtn.className = "btn" + (s.language === "en" ? " btn-primary" : "");
    var st = document.getElementById("settings-status");
    if (st) {
      st.textContent = s.version
        ? "Engram v" + s.version + " · 库内 " + (k.total || 0) + " 条知识 · 治理 " +
          (s.governance_enabled ? "已开" : "未开") + " · 遥测 " +
          (s.telemetry_enabled ? "已开" : "未开（默认）")
        : "";
    }
  }
  function setLanguage(lang) {
    var msg = document.getElementById("settings-msg");
    post("/api/dock-set-lang", { lang: lang }).then(function (res) {
      if (res.status === 200 && res.body.ok) {
        if (msg) { msg.textContent = "已切换语言偏好"; msg.className = "detail-msg ok"; }
        loadSettings();
      } else if (msg) {
        msg.textContent = "切换失败：" + (res.body.error || res.status);
        msg.className = "detail-msg err";
      }
    }).catch(function () {
      if (msg) { msg.textContent = "切换失败（网络）"; msg.className = "detail-msg err"; }
    });
  }

  // 规则与权限: read-only governance + resolved permission profile.
  function loadPermissions() {
    var box = document.getElementById("rules-body");
    if (!box) return;
    box.innerHTML = "<div class='muted'>正在加载…</div>";
    api("/api/dock-permissions").then(function (res) {
      if (!res || !res.ok) { box.innerHTML = "<div class='err'>读取权限失败。</div>"; return; }
      var p = res.permissions || {};
      var rows = [
        ["治理 Governance", p.governance_enabled ? "已开启" : "未开启"],
        ["信任级别 Trust", p.trust_level || "—"],
        ["敏感度上限", p.max_sensitivity || "—"],
        ["写策略 Write policy", p.write_policy || "—"],
        ["已撤销 Revoked", p.revoked ? "是" : "否"],
      ];
      if (p.caller_role) rows.push(["调用方角色", p.caller_role]);
      if (p.workflow_stage) rows.push(["工作流阶段", p.workflow_stage]);
      var html = "<table class='rules-table'><tbody>";
      rows.forEach(function (r) {
        html += "<tr><th>" + escapeHtml(r[0]) + "</th><td>" + escapeHtml(r[1]) + "</td></tr>";
      });
      html += "</tbody></table>";
      if (p.note) html += "<p class='muted' style='margin-top:12px'>" + escapeHtml(p.note) + "</p>";
      box.innerHTML = html;
    }).catch(function () { box.innerHTML = "<div class='err'>读取权限失败（网络）。</div>"; });
  }

  // 接续 (the soul): one-click cross-tool context to paste into the AI tool you're using.
  function loadResume() {
    var out = document.getElementById("resume-out");
    out.hidden = false;
    out.innerHTML = "<div class='muted'>正在生成…</div>";
    api("/api/dock-resume").then(function (res) {
      if (res && res.ok) {
        var md = res.markdown || "（暂无可接续的上下文——多用一会儿 Engram 再来。）";
        out.innerHTML =
          "<div class='resume-actions'><button id='copy-btn' class='btn btn-primary'>复制到剪贴板</button>" +
          "<span id='copy-msg' class='copy-msg'></span></div><pre class='resume-md'></pre>";
        out.querySelector(".resume-md").textContent = md;
        document.getElementById("copy-btn").onclick = function () { copyResume(md); };
      } else {
        out.innerHTML = "<div class='err'>生成失败：" + escapeHtml((res && res.error) || "") + "</div>";
      }
    }).catch(function () { out.innerHTML = "<div class='err'>生成失败（网络）</div>"; });
  }

  function copyResume(md) {
    var msg = document.getElementById("copy-msg");
    function done(ok) { if (msg) { msg.textContent = ok ? "✓ 已复制，去粘贴吧" : "复制失败，请手动选中复制"; } }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(md).then(function () { done(true); }, function () { done(false); });
    } else { done(false); }
  }

  document.querySelectorAll("#nav a").forEach(function (a) {
    a.onclick = function () { showView(a.dataset.view); };
  });
  var rb = document.getElementById("resume-btn");
  if (rb) rb.onclick = loadResume;
  document.getElementById("memory-search").oninput = renderMemory;
  document.getElementById("memory-kind").onchange = renderMemory;
  var selAll = document.getElementById("memory-select-all");
  if (selAll) selAll.onchange = onSelectAll;
  var bulkBtn = document.getElementById("bulk-archive-btn");
  if (bulkBtn) bulkBtn.onclick = bulkArchive;
  var pbSearch = document.getElementById("pb-search");
  if (pbSearch) pbSearch.oninput = renderPlaybooks;
  var lz = document.getElementById("lang-zh");
  if (lz) lz.onclick = function () { setLanguage("zh"); };
  var actDays = document.getElementById("activity-days");
  if (actDays) actDays.onchange = loadActivity;
  var le = document.getElementById("lang-en");
  if (le) le.onclick = function () { setLanguage("en"); };

  loadMemory();
  loadStatus();
})();
