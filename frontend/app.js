/* ============================================================
   Deployr — frontend logic
   Talks to the Toolforge Manager API:
     GET  /                        → health + endpoint list
     GET  /api/config              → { username, tool_name, ssh_key, bastion_host }
     POST /api/config              → save global creds / active tool_name
     POST /api/test-connection     → { success, message }
     POST /api/deploy              → { success, logs:[{message,category}], url? }
     GET  /api/webservice/status   → { success, status }   (status is free text)
     POST /api/webservice/control  → { success, message, output?, error? }
   ============================================================ */

(() => {
  "use strict";

  // ── State ──────────────────────────────────────────────
  const LS = {
    theme: "deployr.theme",
  };

  const state = {
    tools: [],
    activeTool: null,      // tool_name currently set in backend config
    filter: "all",
    search: "",
    drawerToolId: null,
    apiOnline: true,
    addDraft: null,
    sshKeySource: null,
    sshKeyIsDeployr: false,
    githubTokenSource: null,
  };

  // ── Tiny DOM helpers ───────────────────────────────────
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  // ── API layer ──────────────────────────────────────────
  async function api(path, { method = "GET", body } = {}) {
    const res = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    const text = await res.text();
    let data;
    try { data = text ? JSON.parse(text) : {}; }
    catch (_) { data = { raw: text }; }
    if (!res.ok && data.success === undefined) {
      throw new Error(data.message || `HTTP ${res.status}`);
    }
    return data;
  }

  async function pingApi() {
    setPill("unknown", "Connecting…");
    try {
      // /api/config always returns JSON when the backend is up — and unlike "/",
      // it isn't shadowed when the UI is served same-origin.
      const data = await api("/api/config");
      if (data && typeof data === "object" && !("raw" in data)) {
        state.apiOnline = true;
        setPill("ok", "Connected");
        return true;
      }
      throw new Error("unexpected response");
    } catch (_) {
      state.apiOnline = false;
      setPill("down", "Offline");
      return false;
    }
  }
  function setPill(kind, label) {
    const pill = $("#apiStatus");
    pill.className = `api-pill api-pill--${kind}`;
    $(".api-pill__label", pill).textContent = label;
  }

  // Catalogue comes from the backend DB.
  async function loadToolsFromApi() {
    if (!state.apiOnline) return;
    try {
      const data = await api("/api/tools");
      if (Array.isArray(data.tools)) {
        state.tools = data.tools;
        renderTools();
      } else if (data.error) {
        toast("warn", "Catalogue unavailable", data.error);
      }
    } catch (e) {
      console.warn("tools load failed", e);
    }
  }

  function updateSetupBanner(cfg) {
    const configured = Boolean((cfg?.username || "").trim() && (cfg?.ssh_key || "").trim());
    const banner = $("#setupBanner");
    if (banner) banner.hidden = configured;
  }

  function renderSshKeyState(cfg) {
    state.sshKeySource = cfg?.ssh_key_source || null;
    state.sshKeyIsDeployr = Boolean(cfg?.ssh_key_is_deployr);
    const btn = $("#removeSshKeyBtn");
    const hint = $("#cfgSshHint");
    if (btn) btn.hidden = state.sshKeySource !== "config";
    if (hint) {
      if (state.sshKeySource === "env") {
        hint.innerHTML = "Loaded from the <code>TOOLFORGE_SSH_KEY</code> environment variable. Unset it in <code>.env</code> to remove it.";
      } else {
        hint.innerHTML = "Path to your local private key, or click <strong>Generate key</strong> to create an Ed25519 pair automatically.";
      }
    }
  }

  function renderGithubTokenState(cfg) {
    state.githubTokenSource = cfg?.github_token_source || null;
    const input = $("#cfgGithubToken");
    const btn = $("#removeTokenBtn");
    const hint = $("#cfgGithubHint");
    if (input) {
      input.value = "";
      input.placeholder = cfg?.has_github_token
        ? `Saved (${cfg.github_token_masked || "••••"}) — paste to replace`
        : "ghp_... (paste to set)";
    }
    if (btn) btn.hidden = state.githubTokenSource !== "config";
    if (hint) {
      if (state.githubTokenSource === "env") {
        hint.innerHTML = "Loaded from the <code>GITHUB_TOKEN</code> environment variable. Unset it in <code>.env</code> to remove it.";
      } else {
        hint.innerHTML = 'Only needed for <strong>Add Gunicorn PR</strong>. Create a classic PAT with <code>repo</code> scope at <a href="https://github.com/settings/tokens/new?scopes=repo&description=Deployr" target="_blank" rel="noopener">GitHub Tokens</a>.';
      }
    }
  }

  async function loadBackendConfig() {
    if (!state.apiOnline) return;
    try {
      const cfg = await api("/api/config");
      $("#cfgUsername").value = cfg.username || "";
      $("#cfgSshKey").value = cfg.ssh_key || "";
      $("#cfgBastion").value = cfg.bastion_host || "login.toolforge.org";
      renderSshKeyState(cfg);
      renderGithubTokenState(cfg);
      state.activeTool = cfg.tool_name || null;
      updateSetupBanner(cfg);
      renderTools();
      if (state.activeTool) refreshStatusByName(state.activeTool);
    } catch (e) {
      console.warn("config load failed", e);
    }
  }

  // Set a tool as the backend's active tool (so status/control target it)
  async function ensureActive(tool) {
    if (state.activeTool === tool.tool) return;
    await api("/api/config", { method: "POST", body: { tool_name: tool.tool } });
    state.activeTool = tool.tool;
    renderTools();
  }

  function parseStatus(text, success) {
    const s = (text || "").toLowerCase();
    if (s.includes("not running") || s.includes("is not") || s.includes("stopped") || s.includes("no webservice")) return "stopped";
    if (s.includes("running") || s.includes("up")) return "running";
    return success ? "running" : "unknown";
  }

  async function refreshStatusByName(name) {
    const tool = state.tools.find((t) => t.tool === name);
    if (tool) refreshStatus(tool, true);
  }

  const KNOWN_STATUSES = new Set(["running", "stopped", "deploying", "error", "unknown"]);

  async function refreshStatus(tool, silent = false) {
    if (!state.apiOnline) { if (!silent) toast("error", "API offline", "Set the backend URL in Settings."); return; }
    try {
      await ensureActive(tool);
      const data = await api("/api/webservice/status", {
        method: "POST",
        body: { tool_name: tool.tool },
      });
      // Use the clean mapped status from the components API when available,
      // fall back to string-matching for legacy text responses.
      tool.status = KNOWN_STATUSES.has(data.status) ? data.status : parseStatus(data.status, data.success);
      renderTools();
      if (state.drawerToolId === tool.id) {
        appendLog(`webservice status → ${tool.status}${data.raw_state ? ` (${data.raw_state})` : ""}`, "info");
        if (data.detail) appendLog(data.detail, "remote");
      }
      return data;
    } catch (e) {
      if (!silent) toast("error", "Status check failed", e.message);
      return null;
    }
  }

  const _pollTimers = new Map();
  function pollDeploymentStatus(tool) {
    if (_pollTimers.has(tool.id)) clearInterval(_pollTimers.get(tool.id));
    let attempts = 0;
    const maxAttempts = 60; // ~5 minutes at 5s interval
    const timer = setInterval(async () => {
      attempts += 1;
      const data = await refreshStatus(tool, true);
      if (!data) {
        if (attempts >= maxAttempts) { clearInterval(timer); _pollTimers.delete(tool.id); }
        return;
      }
      if (tool.status !== "deploying" || attempts >= maxAttempts) {
        clearInterval(timer);
        _pollTimers.delete(tool.id);
        if (tool.status === "running") {
          toast("ok", "Deployed", `${tool.name} is live!`);
        } else if (tool.status === "error") {
          toast("error", "Deploy failed", data.detail || "Check the console for details.");
        }
      }
    }, 5000);
    _pollTimers.set(tool.id, timer);
  }

  // ── Deploy ─────────────────────────────────────────────
  async function deploy(tool) {
    if (!state.apiOnline) { toast("error", "API offline", "Start the backend and set its URL in Settings."); return; }
    if (!tool.git_url) { toast("warn", "No source URL", "Add a git/archive URL in the Configuration tab."); return; }

    const btn = $("#deployBtn");
    const prev = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `${spinnerSvg()} Deploying…`;
    tool.status = "deploying";
    renderTools();
    clearConsole();
    $("#console").classList.add("deploying");
    setConsoleTitle(`deploying · ${tool.tool}`);
    appendLog(`$ deploy ${tool.repo} → tools.${tool.tool}`, "cmd");
    appendLog("starting deploy…", "info");

    try {
      const data = await api("/api/deploy", {
        method: "POST",
        body: {
          url: tool.git_url,
          git_url: tool.git_url,
          tool_name: tool.tool,
          branch: tool.branch || "main",
          runtime: tool.runtime || "python",
          entry_file: (tool.runtime || "python") === "python" ? (tool.entry_file || "app.py") : (tool.entry_file || ""),
          app_var_name: (tool.runtime || "python") === "python" ? (tool.app_var_name || "app") : (tool.app_var_name || ""),
          python_version: (tool.runtime || "python") === "python" ? (tool.python_version || "python3.11") : (tool.python_version || ""),
          component_type: tool.component_type || "continuous",
          start_command: tool.start_command || "",
          port: Number(tool.port) || 8000,
          schedule: tool.schedule || "",
        },
      });
      state.activeTool = tool.tool;
      const prBtn = $("#serverPrBtn");
      prBtn.hidden = !data.needs_server_pr;
      if (!prBtn.hidden) {
        const pkg = data.server_package || "gunicorn";
        prBtn.textContent = `Add ${pkg.charAt(0).toUpperCase() + pkg.slice(1)} PR`;
      }
      await streamLogs(data.logs || []);
      if (data.success) {
        tool.status = data.status === "pending" || data.status === "running" ? "deploying" : "running";
        tool.lastDeploy = new Date().toISOString();
        toast("ok", "Deployment started", `${tool.name} build triggered on Toolforge.`);
        if (data.url) appendLog(`★ ${data.url}`, "success");
        if (tool.status === "deploying") pollDeploymentStatus(tool);
      } else {
        tool.status = "error";
        toast("error", "Deploy failed", "See the console for details.");
      }
    } catch (e) {
      tool.status = "error";
      appendLog(`fatal: ${e.message}`, "error");
      toast("error", "Deploy failed", e.message);
    } finally {
      btn.disabled = false;
      btn.innerHTML = prev;
      $("#console").classList.remove("deploying");
      renderTools();
    }
  }

  async function streamLogs(logs) {
    for (const entry of logs) {
      appendLog(entry.message, entry.category || "info");
      // small delay for a live-tail feel, capped for long logs
      await sleep(logs.length > 40 ? 8 : 45);
    }
  }

  // ── Webservice control ─────────────────────────────────
  async function control(tool, action) {
    if (!state.apiOnline) { toast("error", "API offline", "Set the backend URL in Settings."); return; }
    setConsoleTitle(`${action} ${tool.tool}`);
    appendLog(`$ toolforge webservice ${action}`, "cmd");
    if (action !== "stop") tool.status = "deploying";
    renderTools();
    try {
      await ensureActive(tool);
      const data = await api("/api/webservice/control", {
        method: "POST",
        body: { action, type: tool.python_version || "python3.11" },
      });
      appendLog((data.output || data.message || data.error || "").trim(), data.success ? "info" : "error");
      if (data.success) {
        tool.status = action === "stop" ? "stopped" : "running";
        toast("ok", `Webservice ${action}`, data.message || "Done.");
      } else {
        tool.status = "error";
        toast("error", `${action} failed`, data.message || data.error || "Unknown error.");
      }
    } catch (e) {
      tool.status = "error";
      appendLog(`error: ${e.message}`, "error");
      toast("error", `${action} failed`, e.message);
    } finally {
      renderTools();
    }
  }

  // ── Rendering ──────────────────────────────────────────
  const STATUS_LABEL = { running: "Running", stopped: "Stopped", deploying: "Deploying", unknown: "Unknown", error: "Error" };

  function filteredTools() {
    const q = state.search.trim().toLowerCase();
    return state.tools.filter((t) => {
      const matchesFilter = state.filter === "all" || t.status === state.filter;
      const matchesSearch = !q ||
        t.name.toLowerCase().includes(q) ||
        t.repo.toLowerCase().includes(q) ||
        t.tool.toLowerCase().includes(q);
      return matchesFilter && matchesSearch;
    });
  }

  function renderTools() {
    const grid = $("#toolGrid");
    const list = filteredTools();
    grid.innerHTML = list.map((t, i) => cardHtml(t, i)).join("");
    const emptyEl = $("#emptyState");
    emptyEl.hidden = list.length > 0;
    if (list.length === 0) {
      emptyEl.textContent = state.tools.length === 0
        ? 'No tools yet. Click "Add tool" to get started.'
        : "No tools match your search.";
    }

    // stats over ALL tools (not filtered) — animated count-up
    const count = (s) => state.tools.filter((t) => t.status === s).length;
    setStat("#statTotal", state.tools.length);
    setStat("#statRunning", count("running"));
    setStat("#statStopped", count("stopped"));
    setStat("#statDeploying", count("deploying"));

    // wire card buttons
    $$(".js-deploy", grid).forEach((b) => b.addEventListener("click", (e) => {
      e.stopPropagation();
      const tool = byId(b.dataset.id);
      openDrawer(tool, "deploy");
      deploy(tool);
    }));
    $$(".js-manage", grid).forEach((b) => b.addEventListener("click", () => openDrawer(byId(b.dataset.id), "deploy")));
    $$(".card", grid).forEach((c) => c.addEventListener("click", () => openDrawer(byId(c.dataset.id), "deploy")));
    $$(".card__link", grid).forEach((a) => a.addEventListener("click", (e) => e.stopPropagation()));
  }

  function cardHtml(t, i = 0) {
    const isActive = state.activeTool && state.activeTool === t.tool;
    const st = t.status || "unknown";
    return `
      <article class="card ${isActive ? "card--active" : ""}" data-id="${t.id}" style="--i:${i}">
        <div class="card__top">
          <div class="card__title">
            <span class="card__name">
              ${escapeHtml(t.name)}
              ${t.live ? `<span class="tag tag--accent" title="Connected to backend">live</span>` : ""}
            </span>
            <span class="card__repo">${escapeHtml(t.repo)}</span>
          </div>
          <span class="badge badge--${st}"><span class="badge__dot"></span>${STATUS_LABEL[st]}</span>
        </div>
        <p class="card__desc">${escapeHtml(t.description || "")}</p>
        <div class="card__meta">
          ${t.language ? `<span class="tag">${escapeHtml(t.language)}</span>` : ""}
          <span class="tag">tools.${escapeHtml(t.tool)}</span>
          ${isActive ? `<span class="card__active-flag">active</span>` : ""}
        </div>
        <div class="card__footer">
          <a class="card__link" href="${escapeHtml(t.url)}" target="_blank" rel="noopener">
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
            ${prettyHost(t.url)}
          </a>
          <div class="card__actions">
            <button class="btn btn--quiet btn--sm js-manage" data-id="${t.id}">Manage</button>
            <button class="btn btn--primary btn--sm js-deploy" data-id="${t.id}">Deploy</button>
          </div>
        </div>
      </article>`;
  }

  // ── Drawer ─────────────────────────────────────────────
  function openDrawer(tool, tab = "deploy") {
    if (!tool) return;
    state.drawerToolId = tool.id;
    $("#drawerTitle").textContent = tool.name;
    $("#drawerSub").textContent = `${tool.repo} → tools.${tool.tool}`;
    fillConfigForm(tool);
    switchTab(tab);
    setConsoleTitle(`${tool.tool} console`);
    $("#overlay").hidden = false;
    const drawer = $("#drawer");
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
  }
  function closeDrawer() {
    const drawer = $("#drawer");
    drawer.classList.remove("open");
    drawer.setAttribute("aria-hidden", "true");
    $("#overlay").hidden = true;
    state.drawerToolId = null;
  }
  function currentTool() { return byId(state.drawerToolId); }

  function switchTab(tab) {
    $$(".drawer__tab").forEach((b) => b.classList.toggle("drawer__tab--active", b.dataset.tab === tab));
    $$(".drawer__panel").forEach((p) => (p.hidden = p.dataset.panel !== tab));
  }

  function togglePythonFields(runtime, containerSel) {
    const el = $(containerSel);
    if (el) el.hidden = (runtime || "python") !== "python";
  }

  function fillConfigForm(tool) {
    const f = $("#configForm");
    f.tool.value = "";
    f.git_url.value = tool.git_url || "";
    f.runtime.value = tool.runtime || "python";
    f.entry_file.value = tool.entry_file || "";
    f.app_var_name.value = tool.app_var_name || "";
    f.python_version.value = tool.python_version || (f.runtime.value === "python" ? "python3.11" : "");
    f.branch.value = tool.branch || "";
    f.component_type.value = tool.component_type || "continuous";
    f.port.value = tool.port || 8000;
    f.start_command.value = tool.start_command || "";
    f.schedule.value = tool.schedule || "";
    togglePythonFields(f.runtime.value, "#pythonFields");
    $("#scheduleField").hidden = f.component_type.value !== "scheduled";
    $("#yamlPreview").hidden = true;
    $("#yamlPreview").textContent = "";
    $("#serverPrBtn").hidden = true;
  }

  // ── Console ────────────────────────────────────────────
  function clearConsole() { $("#consoleBody").innerHTML = ""; }
  function setConsoleTitle(t) { $("#consoleTitle").textContent = t; }
  function appendLog(message, category = "info") {
    if (!message) return;
    const body = $("#consoleBody");
    const empty = $(".console__empty", body);
    if (empty) empty.remove();
    const line = document.createElement("span");
    line.className = `log-line log-${category}`;
    line.dataset.cat = catTag(category);
    line.textContent = message;
    body.appendChild(line);
    body.scrollTop = body.scrollHeight;
  }
  function catTag(c) {
    return ({ info: "›", remote: "⟫", success: "✔", error: "✖", warning: "!", cmd: "$" })[c] || "›";
  }

  // ── Toasts ─────────────────────────────────────────────
  function toast(kind, title, msg = "") {
    const wrap = $("#toasts");
    const el = document.createElement("div");
    el.className = `toast toast--${kind}`;
    el.innerHTML = `
      <span class="toast__icon">${toastIcon(kind)}</span>
      <div class="toast__body">
        <div class="toast__title">${escapeHtml(title)}</div>
        ${msg ? `<div class="toast__msg">${escapeHtml(msg)}</div>` : ""}
      </div>`;
    wrap.appendChild(el);
    setTimeout(() => {
      el.classList.add("hide");
      setTimeout(() => el.remove(), 220);
    }, 4200);
  }
  function toastIcon(kind) {
    const s = (d) => `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
    if (kind === "ok") return s(`<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>`);
    if (kind === "error") return s(`<circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>`);
    if (kind === "warn") return s(`<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>`);
    return s(`<circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/>`);
  }

  // ── Settings modal ─────────────────────────────────────
  function openSettings() {
    $("#pubKeyBox").hidden = true;
    $("#cfgPubKey").value = "";
    $("#settingsOverlay").hidden = false;
    $("#settingsModal").hidden = false;
  }
  function closeSettings() {
    $("#settingsOverlay").hidden = true;
    $("#settingsModal").hidden = true;
  }
  async function saveSettings() {
    const online = await pingApi();
    if (online) {
      const payload = {
        username: $("#cfgUsername").value.trim(),
        ssh_key: $("#cfgSshKey").value.trim(),
        bastion_host: $("#cfgBastion").value.trim() || "login.toolforge.org",
      };
      const ghToken = $("#cfgGithubToken").value.trim();
      if (ghToken) payload.github_token = ghToken;
      try {
        const res = await api("/api/config", { method: "POST", body: payload });
        if (!res.success) {
          toast("error", "Invalid configuration", res.message || "Could not save settings.");
          return;
        }
        if (res.config) {
          renderSshKeyState(res.config);
          renderGithubTokenState(res.config);
        }
        updateSetupBanner(res.config || payload);
        toast("ok", "Settings saved", "Connection details stored locally.");
      } catch (e) {
        toast("error", "Save failed", e.message);
        return;
      }
    } else {
      toast("warn", "Saved locally", "Backend not reachable at that URL yet.");
    }
    closeSettings();
  }

  // ── Animated stat count-up ─────────────────────────────
  function setStat(sel, target) {
    const el = $(sel);
    if (!el) return;
    const from = parseInt(el.dataset.count || "0", 10) || 0;
    if (from === target) { el.textContent = target; return; }
    el.dataset.count = target;
    const start = performance.now();
    const dur = 480;
    function step(now) {
      const p = Math.min(1, (now - start) / dur);
      const eased = 1 - Math.pow(1 - p, 3);
      el.textContent = Math.round(from + (target - from) * eased);
      if (p < 1 && el.dataset.count == String(target)) requestAnimationFrame(step);
      else el.textContent = target;
    }
    requestAnimationFrame(step);
  }

  // ── Add payload (paste repo → inspect → save) ──────────
  function openAdd() {
    $("#addUrl").value = "";
    $("#addTool").value = "";
    $("#addDetails").hidden = true;
    $("#addSave").disabled = true;
    state.addDraft = null;
    $("#addOverlay").hidden = false;
    $("#addModal").hidden = false;
    setTimeout(() => $("#addUrl").focus(), 50);
  }
  function closeAdd() { $("#addOverlay").hidden = true; $("#addModal").hidden = true; }

  async function inspectRepo() {
    if (!state.apiOnline) { toast("error", "No link", "Start the backend and set its URL in Config."); return; }
    const url = $("#addUrl").value.trim();
    if (!url) { toast("warn", "Paste a URL", "A git repo or archive URL is required."); return; }
    const btn = $("#inspectBtn");
    btn.disabled = true; const prev = btn.textContent; btn.textContent = "Inspecting…";
    try {
      const data = await api("/api/tools/inspect", { method: "POST", body: { url } });
      if (!data.success) throw new Error(data.message || "inspect failed");
      const t = data.tool;
      state.addDraft = t;
      const runtime = t.runtime || "python";
      const isPython = runtime === "python";
      $("#addName").value = t.name || "";
      $("#addTool").value = "";
      $("#addBranch").value = t.branch || "main";
      $("#addRuntime").value = runtime;
      $("#addPy").value = isPython ? (t.python_version || "python3.11") : (t.python_version || "");
      $("#addEntry").value = isPython ? (t.entry_file || "app.py") : (t.entry_file || "");
      $("#addAppVar").value = isPython ? (t.app_var_name || "app") : (t.app_var_name || "");
      $("#addStartCmd").value = t.start_command || "";
      $("#addPort").value = t.port || 8000;
      $("#addLang").value = t.language || "";
      $("#addDesc").value = t.description || "";
      togglePythonFields($("#addRuntime").value, "#addPythonFields");
      $("#addDetails").hidden = false;
      $("#addSave").disabled = false;
      toast("ok", "Repo inspected", `${t.repo} — review and add.`);
    } catch (e) {
      toast("error", "Inspect failed", e.message);
    } finally {
      btn.disabled = false; btn.textContent = prev;
    }
  }

  async function saveNewTool() {
    if (!state.addDraft) { toast("warn", "Inspect first", "Paste a URL and inspect it."); return; }
    const tool = $("#addTool").value.trim();
    if (!tool) { toast("warn", "Tool account required", "Enter a Tool account before adding."); $("#addTool").focus(); return; }
    const runtime = $("#addRuntime").value || "python";
    const isPython = runtime === "python";
    const payload = {
      git_url: state.addDraft.git_url,
      id: state.addDraft.id,
      repo: state.addDraft.repo,
      name: $("#addName").value.trim() || tool,
      tool,
      branch: $("#addBranch").value.trim() || "main",
      runtime,
      python_version: isPython ? $("#addPy").value : "",
      entry_file: isPython ? ($("#addEntry").value.trim() || "app.py") : "",
      app_var_name: isPython ? ($("#addAppVar").value.trim() || "app") : "",
      start_command: $("#addStartCmd").value.trim(),
      port: Number($("#addPort").value) || 8000,
      language: $("#addLang").value.trim(),
      description: $("#addDesc").value.trim(),
      url: `https://${tool}.toolforge.org/`,
      status: "unknown",
    };
    const btn = $("#addSave");
    btn.disabled = true; const prev = btn.textContent; btn.textContent = "Adding…";
    try {
      const data = await api("/api/tools", { method: "POST", body: payload });
      if (!data.success) throw new Error(data.message || "add failed");
      await loadToolsFromApi();
      closeAdd();
      toast("ok", "Payload added", `${data.tool.name} is in the catalogue.`);
      const added = byId(data.tool.id);
      if (added) openDrawer(added, "deploy");
    } catch (e) {
      toast("error", "Add failed", e.message);
    } finally {
      btn.disabled = false; btn.textContent = prev;
    }
  }

  async function deleteTool(tool) {
    if (!state.apiOnline) { toast("error", "No link", "Backend not reachable."); return; }
    if (!confirm(`Remove "${tool.name}" (tools.${tool.tool}) from the catalogue?`)) return;
    try {
      const data = await api(`/api/tools/${encodeURIComponent(tool.id)}`, { method: "DELETE" });
      if (!data.success) throw new Error(data.message || "delete failed");
      closeDrawer();
      await loadToolsFromApi();
      toast("ok", "Payload removed", `${tool.name} deleted.`);
    } catch (e) {
      toast("error", "Remove failed", e.message);
    }
  }

  // ── Utilities ──────────────────────────────────────────
  function byId(id) { return state.tools.find((t) => t.id === id); }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  function escapeHtml(s) { return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
  function prettyHost(url) { try { return new URL(url).host; } catch { return url || ""; } }
  function spinnerSvg() {
    return `<svg class="spin" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M21 12a9 9 0 1 1-6.22-8.56"/></svg>`;
  }

  // ── Theme ──────────────────────────────────────────────
  function initTheme() {
    // Codex is light-first; honor a saved override (or system dark preference).
    const saved = localStorage.getItem(LS.theme);
    if (saved) document.documentElement.dataset.theme = saved;
    else if (window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches)
      document.documentElement.dataset.theme = "dark";
    else document.documentElement.dataset.theme = "light";
  }
  function toggleTheme() {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem(LS.theme, next);
  }

  // ── Event wiring ───────────────────────────────────────
  function wire() {
    $("#themeToggle").addEventListener("click", toggleTheme);
    $("#settingsBtn").addEventListener("click", openSettings);
    $("#setupBannerBtn") && $("#setupBannerBtn").addEventListener("click", openSettings);
    $("#settingsClose").addEventListener("click", closeSettings);
    $("#settingsOverlay").addEventListener("click", closeSettings);
    $("#saveSettingsBtn").addEventListener("click", saveSettings);
    $("#genSshKeyBtn").addEventListener("click", async () => {
      if (!(await pingApi())) { toast("error", "API offline", "Backend not reachable."); return; }
      const btn = $("#genSshKeyBtn");
      btn.disabled = true; const prev = btn.textContent; btn.textContent = "Generating…";
      try {
        const data = await api("/api/config/generate-ssh-key", {
          method: "POST",
          body: { ssh_key: $("#cfgSshKey").value.trim() },
        });
        if (!data.success) throw new Error(data.message || "Key generation failed");
        $("#cfgSshKey").value = data.ssh_key;
        $("#cfgPubKey").value = data.public_key;
        $("#pubKeyBox").hidden = false;
        if (data.config) renderSshKeyState(data.config);
        updateSetupBanner(data.config || { username: $("#cfgUsername").value.trim(), ssh_key: data.ssh_key });
        toast(
          "ok",
          data.already_exists ? "Existing key loaded" : "SSH key pair generated",
          "Copy the public key below and add it to Wikitech."
        );
      } catch (e) {
        toast("error", "Key generation failed", e.message);
      } finally {
        btn.disabled = false; btn.textContent = prev;
      }
    });
    $("#copyPubKeyBtn").addEventListener("click", async () => {
      const pub = $("#cfgPubKey").value;
      if (!pub) return;
      try {
        await navigator.clipboard.writeText(pub);
        toast("ok", "Copied", "Public key copied to clipboard.");
      } catch (_) {
        $("#cfgPubKey").select();
        toast("info", "Select & copy", "Press Ctrl+C to copy the public key.");
      }
    });
    $("#testConnBtn").addEventListener("click", async () => {
      if (!(await pingApi())) { toast("error", "API offline", "Backend not reachable."); return; }
      const btn = $("#testConnBtn");
      btn.disabled = true; const prev = btn.textContent; btn.textContent = "Testing…";
      try {
        const data = await api("/api/test-connection", {
          method: "POST",
          body: {
            username: $("#cfgUsername").value.trim(),
            ssh_key: $("#cfgSshKey").value.trim(),
            bastion_host: $("#cfgBastion").value.trim() || "login.toolforge.org",
          },
        });
        toast(data.success ? "ok" : "error", data.success ? "Connection OK" : "Connection failed", data.message);
      } catch (e) { toast("error", "Connection failed", e.message); }
      finally { btn.disabled = false; btn.textContent = prev; }
    });
    $("#pingBtn") && $("#pingBtn").addEventListener("click", pingApi);

    $("#drawerClose").addEventListener("click", closeDrawer);
    $("#overlay").addEventListener("click", closeDrawer);
    $$(".drawer__tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));

    $("#deployBtn").addEventListener("click", () => { const t = currentTool(); if (t) deploy(t); });
    $("#refreshStatusBtn").addEventListener("click", () => { const t = currentTool(); if (t) refreshStatus(t); });
    $("#consoleClear").addEventListener("click", clearConsole);
    $$("[data-control]").forEach((b) => b.addEventListener("click", () => {
      const t = currentTool(); if (t) control(t, b.dataset.control);
    }));

    // Add-payload modal
    $("#addBtn").addEventListener("click", openAdd);
    $("#addClose").addEventListener("click", closeAdd);
    $("#addCancel").addEventListener("click", closeAdd);
    $("#addOverlay").addEventListener("click", closeAdd);
    $("#inspectBtn").addEventListener("click", inspectRepo);
    $("#addUrl").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); inspectRepo(); } });
    $("#addSave").addEventListener("click", saveNewTool);
    $("#removeBtn").addEventListener("click", () => { const t = currentTool(); if (t) deleteTool(t); });

    $("#setActiveBtn").addEventListener("click", async () => {
      const t = currentTool(); if (!t) return;
      if (!state.apiOnline) { toast("error", "API offline", "Set the backend URL in Settings."); return; }
      try { await ensureActive(t); toast("ok", "Active tool set", `tools.${t.tool} is now the deploy target.`); }
      catch (e) { toast("error", "Failed", e.message); }
    });

    $("#addRuntime").addEventListener("change", (e) => {
      togglePythonFields(e.target.value, "#addPythonFields");
    });

    $("#configForm").runtime.addEventListener("change", (e) => {
      togglePythonFields(e.target.value, "#pythonFields");
    });

    $("#configForm").component_type.addEventListener("change", (e) => {
      $("#scheduleField").hidden = e.target.value !== "scheduled";
    });

    $("#previewYamlBtn").addEventListener("click", async () => {
      if (!state.apiOnline) { toast("error", "API offline", "Backend not reachable."); return; }
      const f = $("#configForm");
      try {
        const data = await api("/api/components/preview-yaml", {
          method: "POST",
          body: {
            git_url: f.git_url.value.trim(),
            branch: f.branch.value.trim() || "main",
            runtime: f.runtime.value,
            entry_file: f.runtime.value === "python" ? (f.entry_file.value.trim() || "app.py") : "",
            app_var_name: f.runtime.value === "python" ? (f.app_var_name.value.trim() || "app") : "",
            component_type: f.component_type.value,
            port: Number(f.port.value) || 8000,
            start_command: f.start_command.value.trim(),
            schedule: f.schedule.value.trim(),
          },
        });
        if (!data.success) throw new Error(data.message || "Preview failed");
        const pre = $("#yamlPreview");
        pre.textContent = data.yaml;
        pre.hidden = false;
      } catch (e) {
        toast("error", "Preview failed", e.message);
      }
    });

    $("#serverPrBtn").addEventListener("click", async () => {
      const t = currentTool(); if (!t) return;
      if (!state.apiOnline) { toast("error", "API offline", "Backend not reachable."); return; }
      const btn = $("#serverPrBtn");
      btn.disabled = true; const prev = btn.textContent; btn.textContent = "Creating PR…";
      try {
        const data = await api("/api/components/server-pr", {
          method: "POST",
          body: {
            git_url: t.git_url,
            runtime: t.runtime || "python",
            entry_file: (t.runtime || "python") === "python" ? (t.entry_file || "app.py") : "",
            app_var_name: (t.runtime || "python") === "python" ? (t.app_var_name || "app") : "",
            port: Number(t.port) || 8000,
            start_command: t.start_command || "",
          },
        });
        if (!data.success) {
          if (data.needs_github_token) {
            toast("warn", "GitHub token required", "Add your GitHub token in Settings, then retry.");
            openSettings();
            setTimeout(() => $("#cfgGithubToken").focus(), 50);
            return;
          }
          throw new Error(data.error || data.message || "PR creation failed");
        }
        if (data.pr_url) {
          appendLog(`✔ Server PR created: ${data.pr_url}`, "success");
          toast("ok", "PR created", data.pr_url);
        } else {
          toast("ok", "Already configured", data.message || "HTTP server package already present.");
        }
      } catch (e) {
        toast("error", "PR failed", e.message);
      } finally {
        btn.disabled = false; btn.textContent = prev;
      }
    });

    $("#configForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const t = currentTool(); if (!t) return;
      const f = e.target;
      t.tool = f.tool.value.trim();
      if (!t.tool) {
        toast("warn", "Tool account required", "Enter a Tool account before saving.");
        f.tool.focus();
        return;
      }
      t.git_url = f.git_url.value.trim();
      t.runtime = f.runtime.value;
      const isPython = t.runtime === "python";
      t.entry_file = isPython ? f.entry_file.value.trim() : "";
      t.app_var_name = isPython ? f.app_var_name.value.trim() : "";
      t.python_version = isPython ? f.python_version.value : "";
      t.branch = f.branch.value.trim();
      t.component_type = f.component_type.value;
      t.port = Number(f.port.value) || 8000;
      t.start_command = f.start_command.value.trim();
      t.schedule = f.schedule.value.trim();
      if (state.apiOnline) {
        try {
          await api("/api/tools", {
            method: "POST",
            body: {
              id: t.id,
              name: t.name,
              tool: t.tool,
              git_url: t.git_url,
              runtime: t.runtime,
              entry_file: t.entry_file,
              app_var_name: t.app_var_name,
              python_version: t.python_version,
              branch: t.branch,
              component_type: t.component_type,
              port: t.port,
              start_command: t.start_command,
              schedule: t.schedule,
            },
          });
        } catch (err) {
          console.warn("DB tool save failed", err);
        }
      }
      $("#drawerSub").textContent = `${t.repo} → tools.${t.tool}`;
      renderTools();
      toast("ok", "Configuration saved", `${t.name} updated.`);
    });

    $("#searchInput").addEventListener("input", (e) => { state.search = e.target.value; renderTools(); });
    $$("#filters .chip").forEach((c) => c.addEventListener("click", () => {
      $$("#filters .chip").forEach((x) => x.classList.remove("chip--active"));
      c.classList.add("chip--active");
      state.filter = c.dataset.filter;
      renderTools();
    }));

    // Remove SSH key dialog
    const syncSshRemoveControls = () => {
      const mode = ($('input[name="sshRemoveMode"]:checked') || {}).value || "unlink";
      const isDelete = mode === "delete";
      const needsExternalAck = isDelete && !state.sshKeyIsDeployr;
      $("#sshExternalWarn").hidden = !needsExternalAck;
      $("#sshWikitechNote").hidden = !isDelete;
      const confirmBtn = $("#sshRemoveConfirm");
      confirmBtn.disabled = needsExternalAck && !$("#sshExternalAck").checked;
      confirmBtn.textContent = isDelete ? "Unlink & delete files" : "Unlink key";
      confirmBtn.className = isDelete ? "btn btn--destructive" : "btn btn--primary";
    };
    const openSshRemove = () => {
      const keyPath = $("#cfgSshKey").value.trim();
      $("#sshRemovePath").textContent = keyPath;
      $("#sshDeletePrivPath").textContent = keyPath;
      $("#sshDeletePubPath").textContent = `${keyPath}.pub`;
      const unlinkRadio = $('input[name="sshRemoveMode"][value="unlink"]');
      if (unlinkRadio) unlinkRadio.checked = true;
      $("#sshExternalAck").checked = false;
      syncSshRemoveControls();
      $("#sshRemoveOverlay").hidden = false;
      $("#sshRemoveModal").hidden = false;
    };
    const closeSshRemove = () => {
      $("#sshRemoveOverlay").hidden = true;
      $("#sshRemoveModal").hidden = true;
    };

    $("#removeSshKeyBtn").addEventListener("click", openSshRemove);
    $("#sshRemoveClose").addEventListener("click", closeSshRemove);
    $("#sshRemoveCancel").addEventListener("click", closeSshRemove);
    $("#sshRemoveOverlay").addEventListener("click", closeSshRemove);
    $$('input[name="sshRemoveMode"]').forEach((r) => r.addEventListener("change", syncSshRemoveControls));
    $("#sshExternalAck").addEventListener("change", syncSshRemoveControls);
    $("#sshRemoveConfirm").addEventListener("click", async () => {
      const mode = ($('input[name="sshRemoveMode"]:checked') || {}).value || "unlink";
      const deleteFiles = mode === "delete";
      const confirmExternal = $("#sshExternalAck").checked;
      const btn = $("#sshRemoveConfirm");
      btn.disabled = true;
      try {
        const res = await api("/api/config/ssh-key", {
          method: "DELETE",
          body: { delete_files: deleteFiles, confirm_external_delete: confirmExternal },
        });
        if (!res.success) {
          toast("error", "Remove failed", res.message || "Could not remove SSH key.");
          return;
        }
        $("#cfgSshKey").value = res.config?.ssh_key || "";
        $("#pubKeyBox").hidden = true;
        $("#cfgPubKey").value = "";
        if (res.config) {
          renderSshKeyState(res.config);
          updateSetupBanner(res.config);
        }
        closeSshRemove();
        toast(res.warning ? "warn" : "ok", deleteFiles ? "SSH key deleted" : "SSH key unlinked", res.warning || res.message);
      } catch (e) {
        toast("error", "Remove failed", e.message);
      } finally {
        syncSshRemoveControls();
      }
    });

    // Remove GitHub token dialog
    const openTokenRemove = () => {
      $("#tokenRemoveOverlay").hidden = false;
      $("#tokenRemoveModal").hidden = false;
    };
    const closeTokenRemove = () => {
      $("#tokenRemoveOverlay").hidden = true;
      $("#tokenRemoveModal").hidden = true;
    };

    $("#removeTokenBtn").addEventListener("click", openTokenRemove);
    $("#tokenRemoveClose").addEventListener("click", closeTokenRemove);
    $("#tokenRemoveCancel").addEventListener("click", closeTokenRemove);
    $("#tokenRemoveOverlay").addEventListener("click", closeTokenRemove);
    $("#tokenRemoveConfirm").addEventListener("click", async () => {
      const btn = $("#tokenRemoveConfirm");
      btn.disabled = true;
      try {
        const res = await api("/api/config/github-token", { method: "DELETE" });
        if (!res.success) {
          toast("error", "Remove failed", res.message || "Could not remove GitHub token.");
          return;
        }
        if (res.config) renderGithubTokenState(res.config);
        closeTokenRemove();
        toast(res.warning ? "warn" : "ok", "GitHub token removed", res.warning || res.message);
      } catch (e) {
        toast("error", "Remove failed", e.message);
      } finally {
        btn.disabled = false;
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { closeSshRemove(); closeTokenRemove(); closeDrawer(); closeSettings(); closeAdd(); }
    });
  }

  // ── Boot ───────────────────────────────────────────────
  async function init() {
    initTheme();
    wire();
    renderTools();
    await pingApi();
    await loadToolsFromApi();
    await loadBackendConfig();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
