(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  let currentState = null;
  let busyTunnel = false;
  let drawerExpanded = false;
  let activeTab = "diag";
  let pendingLaunchAction = null;
  let toastTimer = null;

  const STATE_LABELS = {
    disconnected: "直连隧道未启动",
    connecting: "正在建立 SSH 隧道...",
    connected: "VPS 直连隧道运行中",
    reconnecting: "隧道断线，正在自动重连...",
    error: "隧道连接异常",
  };

  function hasApi() {
    return Boolean(window.pywebview && window.pywebview.api);
  }

  function showToast(message, tone = "info", duration = 2600) {
    const el = $("toast");
    el.textContent = message;
    el.className = `toast ${tone}`;
    el.classList.remove("hidden");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), duration);
  }

  function showPrompt(message, onConfirm) {
    pendingLaunchAction = onConfirm;
    $("prompt-text").textContent = message;
    $("prompt-banner").classList.remove("hidden");
  }

  function hidePrompt() {
    pendingLaunchAction = null;
    $("prompt-banner").classList.add("hidden");
  }

  function formatUptime(sec) {
    if (!sec || sec <= 0) return "";
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
    if (m > 0) return `${m}m ${String(s).padStart(2, "0")}s`;
    return `${s}s`;
  }

  function setDrawerExpanded(expanded) {
    drawerExpanded = Boolean(expanded);
    const drawer = $("drawer");
    const body = $("drawer-body");
    const toggle = $("btn-drawer-toggle");
    drawer.classList.toggle("expanded", drawerExpanded);
    body.classList.toggle("hidden", !drawerExpanded);
    toggle.setAttribute("aria-expanded", String(drawerExpanded));
    document.body.classList.toggle("drawer-open", drawerExpanded);
  }

  function setActiveTab(tab) {
    activeTab = tab;
    $("tab-btn-diag").classList.toggle("active", tab === "diag");
    $("tab-btn-logs").classList.toggle("active", tab === "logs");
    $("pane-diag").classList.toggle("active", tab === "diag");
    $("pane-logs").classList.toggle("active", tab === "logs");
    $("btn-clear-logs").classList.toggle("hidden", tab !== "logs");
  }

  function renderState(state) {
    if (!state) return;
    currentState = state;

    // Header metadata
    $("vps-node").textContent = state.vps.server_label;
    $("vps-alias").textContent = state.vps.alias || "等待配置";
    $("vps-location").textContent = state.vps.location;

    // Tunnel Hero Status
    const t = state.tunnel;
    const tState = t.state || "disconnected";
    $("tunnel-orb").className = `status-orb ${tState}`;
    $("tunnel-title").textContent = STATE_LABELS[tState] || tState;

    const subParts = [];
    if (t.running && t.pid) subParts.push(`PID ${t.pid}`);
    if (t.running && t.uptime_sec > 0) subParts.push(`已运行 ${formatUptime(t.uptime_sec)}`);
    if (!t.running && tState === "disconnected") subParts.push(state.vps.configured ? "点击右侧「启动隧道」即可建链" : "首次使用？请点击右上角「设置」。");
    if (tState === "reconnecting" && t.reconnect_attempt) {
      subParts.push(`第 ${t.reconnect_attempt} 次重试`);
    }
    $("tunnel-sub").textContent = subParts.join(" · ");

    const errEl = $("tunnel-error");
    if (t.last_error || state.vps.settings_error) {
      errEl.textContent = t.last_error || state.vps.settings_error;
      errEl.title = errEl.textContent;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }

    $("toggle-autoreconnect").checked = Boolean(t.auto_reconnect);

    // Primary Toggle Button & Reconnect Button
    const toggleBtn = $("btn-toggle-tunnel");
    const toggleLbl = $("btn-toggle-label");
    const spinner = $("tunnel-spinner");
    const reconnectBtn = $("btn-reconnect");

    const transitioning = busyTunnel || tState === "connecting";
    spinner.classList.toggle("hidden", !transitioning);
    toggleBtn.disabled = transitioning;

    if (t.running || tState === "reconnecting") {
      toggleBtn.classList.add("danger-mode");
      toggleLbl.textContent = "断开隧道";
      reconnectBtn.disabled = transitioning;
    } else {
      toggleBtn.classList.remove("danger-mode");
      toggleLbl.textContent = transitioning ? "连接中..." : state.vps.configured ? "启动隧道" : "连接设置";
      reconnectBtn.disabled = true;
    }

    // RTT Metric
    const rttEl = $("metric-rtt");
    if (typeof state.vps.rtt_ms === "number") {
      rttEl.textContent = `${state.vps.rtt_ms} ms`;
      rttEl.className = `metric-value mono ${state.vps.rtt_ms <= 120 ? "good" : "warn"}`;
    } else {
      rttEl.textContent = "-- ms";
      rttEl.className = "metric-value mono";
    }

    // Exit IP Badge
    const exitBadge = $("exit-badge");
    const exitText = $("exit-badge-text");
    const exitIpEl = $("exit-badge-ip");
    const refreshBtn = $("btn-refresh-exit");

    refreshBtn.classList.toggle("spinning", Boolean(state.exit_checking));
    if (state.exit_checking) {
      exitBadge.className = "exit-badge checking";
      exitText.textContent = "正在核验出口 IP...";
      exitIpEl.textContent = "";
      exitBadge.title = `正在经 ${state.apps.socks_url} 检测真实出口 IP`;
    } else {
      const ex = state.exit_ip || {};
      exitBadge.className = `exit-badge ${ex.status || "offline"}`;
      exitText.textContent = ex.badge || "隧道未连接";
      exitIpEl.textContent = ex.ip ? `(${ex.ip})` : "";
      exitBadge.title = ex.message || "";
    }

    // Port Capsules
    const portWrap = $("port-pills");
    if (Array.isArray(state.ports) && state.ports.length > 0) {
      portWrap.innerHTML = "";
      for (const p of state.ports) {
        const span = document.createElement("span");
        let cls = "port-pill";
        let tip = `${p.label} → ${p.remote_desc}`;
        if (p.external_conflict) {
          cls += " conflict";
          const owner = p.owner_pid ? `PID ${p.owner_pid}${p.owner_name ? " " + p.owner_name : ""}` : "外部进程";
          tip += `（外部占用：${owner}）`;
        } else if (p.listening) {
          cls += " up";
          tip += "（监听中）";
        } else {
          tip += "（未监听）";
        }
        span.className = cls;
        span.title = tip;
        span.innerHTML = `<i class="pill-dot"></i>${escapeHtml(p.label)}`;
        portWrap.appendChild(span);
      }
    }

    // App metadata
    const gem = state.apps.gemini;
    const ag = state.apps.antigravity;
    const codexDesk = state.apps.codex_desktop;
    const browser = state.apps.browser;
    const iso = state.isolation;
    const {paths} = state;
    const mp = state.apps.magpie;
    $("magpie-meta").textContent = `${new URL(mp.web_url).host} Web · ${new URL(mp.api_url).host} API`;
    $("btn-copy-api").dataset.copy = mp.api_url;
    $("btn-copy-api-v1").dataset.copy = mp.api_v1_url;
    $("btn-copy-agy-cmd").dataset.copy = paths.agy_cmd;
    $("btn-copy-agy-cmd").title = paths.agy_cmd;
    $("btn-copy-codex-magpie").dataset.copy = paths.codex_cmd;
    $("btn-copy-codex-magpie").title = paths.codex_cmd;

    if (gem && gem.installed) {
      const ver = gem.version ? `原生 v${gem.version}` : "已安装";
      const runTag = gem.running ? " · 运行中" : "";
      $("gemini-meta").textContent = `${ver}${runTag} · 推荐独立 App 窗口`;
      $("btn-launch-gemini-native").disabled = false;
    } else {
      $("gemini-meta").textContent = "未检测到原生桌面端 · 可用独立 App 窗口";
      $("btn-launch-gemini-native").disabled = true;
    }
    $("btn-launch-gemini-app").disabled = !browser;

    if (ag && ag.installed) {
      const ver = ag.version ? `v${ag.version}` : "已安装";
      const runTag = ag.running ? " · 运行中（需先退出以生效）" : " · 未运行（就绪）";
      $("antigravity-meta").textContent = `${ver}${runTag}`;
      $("btn-launch-antigravity").disabled = false;
    } else {
      $("antigravity-meta").textContent = "未检测到 Antigravity.exe";
      $("btn-launch-antigravity").disabled = true;
    }

    if (codexDesk) {
      $("btn-launch-codex").disabled = false;
      const runTip = codexDesk.running ? "（运行中）" : "";
      $("btn-launch-codex").title =
        codexDesk.launch_mode === "msix_alias"
          ? `通过 MSIX 别名启动${runTip}：Chromium UI 走 ${state.apps.socks_port}，子进程跟随系统代理`
          : `通过 AppsFolder 启动${runTip}：跟随 Windows 系统代理`;
    }

    // Isolation status pills (Codex card + bottom isolation health strip)
    if (iso) {
      const off = iso.codex_official || {};
      const mag = iso.codex_magpie || {};
      const ccs = iso.cc_switch || {};

      const miniOff = $("pill-codex-official");
      miniOff.className = `iso-mini-pill ${off.ok ? "ok" : "warn"}`;
      miniOff.title = `${paths.codex_official} · ${off.detail || ""}`;
      miniOff.innerHTML = `<i class="pill-dot"></i>${escapeHtml(off.ok ? "官方目录就绪" : "官方目录待检查")}`;

      const miniMag = $("pill-codex-magpie");
      miniMag.className = `iso-mini-pill ${mag.ok ? "ok" : "warn"}`;
      miniMag.title = `${paths.codex_magpie} · ${mag.detail || ""}`;
      miniMag.innerHTML = `<i class="pill-dot"></i>${escapeHtml(mag.ok ? "Magpie 隔离就绪" : "Magpie 隔离待检查")}`;

      const stripOff = $("iso-pill-official");
      stripOff.className = `iso-pill ${off.status || (off.ok ? "ok" : "warn")}`;
      stripOff.title = miniOff.title;
      stripOff.innerHTML = `<i class="pill-dot"></i>${escapeHtml(off.ok ? "Codex 官方态" : "Codex 官方态待检查")}`;

      const stripMag = $("iso-pill-magpie");
      stripMag.className = `iso-pill ${mag.status || (mag.ok ? "ok" : "warn")}`;
      stripMag.title = miniMag.title;
      const magSuffix = mag.ok ? (mag.auth_configured ? "已检测到认证文件" : "未检测到认证文件") : "配置异常";
      stripMag.innerHTML = `<i class="pill-dot"></i>${escapeHtml(`Magpie 隔离（${magSuffix}）`)}`;

      const stripCcs = $("iso-pill-ccswitch");
      stripCcs.className = `iso-pill ${ccs.status || (ccs.ok ? "ok" : "warn")}`;
      stripCcs.title = ccs.detail || "";
      stripCcs.innerHTML = `<i class="pill-dot"></i>${escapeHtml(ccs.ok ? "CC Switch 未接管" : "CC Switch 需核查")}`;
    }

    if (browser) {
      $("browser-meta").textContent = `已自动探测：${browser.name}`;
      $("btn-browser-gemini").disabled = false;
      $("btn-browser-chatgpt").disabled = false;
      $("btn-browser-blank").disabled = false;
    } else {
      $("browser-meta").textContent = "未检测到 Chrome / Edge";
      $("btn-browser-gemini").disabled = true;
      $("btn-browser-chatgpt").disabled = true;
      $("btn-browser-blank").disabled = true;
    }

    // Diagnostics
    const diagRunning = Boolean(state.diagnostics && state.diagnostics.running);
    const lastDiag = state.diagnostics && state.diagnostics.last;
    $("diag-spinner").classList.toggle("hidden", !diagRunning);
    $("diag-icon").classList.toggle("hidden", diagRunning);
    $("btn-run-diag").disabled = diagRunning;
    $("btn-diag-label").textContent = diagRunning ? "自检中..." : "一键全面自检";

    const summaryEl = $("drawer-summary");
    if (diagRunning) {
      summaryEl.textContent = "正在并行检测 8 项指标...";
      summaryEl.className = "drawer-summary";
    } else if (lastDiag) {
      summaryEl.textContent = `上次自检 ${lastDiag.passed}/${lastDiag.total} 通过 · ${lastDiag.timestamp} (${lastDiag.duration_ms} ms)`;
      summaryEl.className = `drawer-summary ${lastDiag.ok ? "ok" : "warn"}`;
      renderDiagnostics(lastDiag);
    }

    // Logs
    renderLogs(state.logs || []);
  }

  function renderDiagnostics(report) {
    const list = $("diag-list");
    if (!report || !Array.isArray(report.items)) return;
    list.innerHTML = report.items
      .map(
        (item) => `
        <div class="diag-row">
          <div class="diag-row-left">
            <span class="diag-dot ${escapeHtml(item.status || (item.ok ? "ok" : "error"))}"></span>
            <span class="diag-name">${escapeHtml(item.label || item.id)}</span>
          </div>
          <span class="diag-detail" title="${escapeHtml(item.detail || "")}">${escapeHtml(item.detail || "")}</span>
        </div>`
      )
      .join("");
  }

  function renderLogs(logs) {
    $("log-count").textContent = String(logs.length);
    const list = $("log-list");
    if (logs.length === 0) {
      list.innerHTML = `<div class="empty-hint">暂无运行日志</div>`;
      return;
    }
    const wasBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 24;
    list.innerHTML = logs
      .map(
        (entry) => `
        <div class="log-row">
          <span class="log-time">[${escapeHtml(entry.time)}]</span>
          <span class="log-lvl ${escapeHtml(entry.level)}">${escapeHtml(entry.level)}</span>
          <span class="log-msg">${escapeHtml(entry.message)}</span>
        </div>`
      )
      .join("");
    if (wasBottom) {
      list.scrollTop = list.scrollHeight;
    }
  }

  function escapeHtml(str) {
    return String(str)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  async function refreshState() {
    if (!hasApi()) return;
    try {
      const state = await window.pywebview.api.get_state();
      renderState(state);
    } catch (err) {
      console.error("get_state failed", err);
    }
  }

  async function handleToggleTunnel() {
    if (currentState && !currentState.vps.configured) {
      await openSettings();
      return;
    }
    if (!hasApi() || busyTunnel) return;
    busyTunnel = true;
    hidePrompt();
    const isUp = currentState && (currentState.tunnel.running || currentState.tunnel.state === "reconnecting");
    renderState(currentState);
    try {
      const res = isUp
        ? await window.pywebview.api.stop_tunnel()
        : await window.pywebview.api.start_tunnel();
      if (res && res.ok) {
        showToast(res.message || (isUp ? "隧道已断开" : "隧道已连接"), "ok");
      } else {
        showToast((res && res.message) || "操作失败", "err", 4200);
      }
    } finally {
      busyTunnel = false;
      await refreshState();
    }
  }

  async function handleReconnect() {
    if (!hasApi() || busyTunnel) return;
    busyTunnel = true;
    renderState(currentState);
    try {
      const res = await window.pywebview.api.restart_tunnel();
      showToast(res && res.message ? res.message : "重连完成", res && res.ok ? "ok" : "err", 3600);
    } finally {
      busyTunnel = false;
      await refreshState();
    }
  }

  async function handleLaunchGemini(mode = "app_window", autoStart = false) {
    if (!hasApi()) return;
    const res = await window.pywebview.api.launch_gemini(autoStart, mode);
    if (res && res.needs_tunnel) {
      const targetName = mode === "app_window" ? "VPS 出口 Gemini App 窗口" : "原生 Gemini 桌面端";
      showPrompt(`VPS 直连隧道未开启，是否立即启动隧道并打开${targetName}？`, () =>
        handleLaunchGemini(mode, true)
      );
      return;
    }
    if (res && res.ok) {
      showToast(res.warning || res.message, res.warning ? "warn" : "ok", res.warning ? 5200 : 2800);
    } else {
      showToast((res && res.message) || "启动 Gemini 失败", "err", 3800);
    }
    await refreshState();
  }

  async function handleLaunchAntigravity(autoStart = false) {
    if (!hasApi()) return;
    const res = await window.pywebview.api.launch_antigravity(autoStart);
    if (res && res.needs_tunnel) {
      showPrompt("VPS 直连隧道未开启，是否立即启动隧道并打开 Antigravity 桌面端？", () =>
        handleLaunchAntigravity(true)
      );
      return;
    }
    if (res && res.ok) {
      showToast(res.warning || res.message, res.warning ? "warn" : "ok", res.warning ? 5200 : 2800);
    } else {
      showToast((res && res.message) || "启动 Antigravity 失败", "err", 3800);
    }
    await refreshState();
  }

  async function handleLaunchCodexDesktop(autoStart = false) {
    if (!hasApi()) return;
    const res = await window.pywebview.api.launch_codex_desktop(autoStart);
    if (res && res.needs_tunnel) {
      showPrompt("VPS 直连隧道未开启，是否立即启动隧道并打开 Codex 桌面端（Skydive）？", () =>
        handleLaunchCodexDesktop(true)
      );
      return;
    }
    if (res && res.ok) {
      showToast(res.warning || res.message, res.warning ? "warn" : "ok", res.warning ? 5600 : 2800);
    } else {
      showToast((res && res.message) || "启动 Codex 桌面端失败", "err", 3800);
    }
    await refreshState();
  }

  async function handleLaunchBrowser(target, autoStart = false) {
    if (!hasApi()) return;
    const res = await window.pywebview.api.launch_browser(target, autoStart);
    if (res && res.needs_tunnel) {
      showPrompt("VPS 直连隧道未开启，是否立即启动隧道并打开独立 VPS 出口浏览器？", () =>
        handleLaunchBrowser(target, true)
      );
      return;
    }
    if (res && res.ok) {
      showToast(res.message, "ok");
    } else {
      showToast((res && res.message) || "启动浏览器失败", "err", 3800);
    }
    await refreshState();
  }

  async function handleCopyButton(btn, label) {
    const text = btn.getAttribute("data-copy");
    if (!text) return;
    let ok = false;
    if (hasApi()) {
      const res = await window.pywebview.api.copy_text(text, label);
      ok = Boolean(res && res.ok);
    }
    if (!ok && navigator.clipboard) {
      try {
        await navigator.clipboard.writeText(text);
        ok = true;
      } catch (_) {}
    }
    if (ok) {
      const originalLabel = btn.getAttribute("data-label") || btn.textContent;
      btn.classList.add("copied");
      btn.textContent = "已复制";
      showToast(`已复制 ${text}`, "ok", 2000);
      if (btn._copyResetTimer) {
        clearTimeout(btn._copyResetTimer);
      }
      btn._copyResetTimer = setTimeout(() => {
        btn.classList.remove("copied");
        btn.textContent = originalLabel;
        btn._copyResetTimer = null;
      }, 1500);
    } else {
      showToast("复制失败", "err");
    }
  }

  async function handleRunDiagnostics() {
    if (!hasApi()) return;
    setDrawerExpanded(true);
    setActiveTab("diag");
    const res = await window.pywebview.api.run_diagnostics();
    if (res && res.report) {
      const r = res.report;
      showToast(
        `自检完成：${r.passed}/${r.total} 项通过`,
        r.ok ? "ok" : "warn",
        3000
      );
    }
    await refreshState();
  }

  // Hook called by Python backend via evaluate_js
  window.__onPanelEvent = (evt) => {
    if (evt && evt.event === "diag_start") {
      setDrawerExpanded(true);
      setActiveTab("diag");
    }
    refreshState();
  };

  window.__openDiagnosticsDrawer = () => {
    setDrawerExpanded(true);
    setActiveTab("diag");
  };

  async function openSettings() {
    if (!hasApi()) return;
    const dialog = $("settings-dialog");
    try {
      const settings = await window.pywebview.api.get_settings();
      if (dialog.open) return;
      const form = $("settings-form");
      for (const input of form.querySelectorAll("input[name]")) {
        input.value = settings.config[input.name] ?? "";
      }
      $("settings-error").textContent = settings.error || "";
      dialog.showModal();
    } catch (_) {
      showToast("无法打开设置", "err");
    }
  }

  async function submitSettings(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const dialog = $("settings-dialog");
    const error = $("settings-error");
    const save = $("settings-save");
    const cancel = $("settings-cancel");
    if (!hasApi() || save.disabled) return;
    save.disabled = cancel.disabled = true;
    error.textContent = "";
    try {
      const values = {};
      for (const input of form.querySelectorAll("input[name]")) {
        values[input.name] = input.type === "number" ? input.valueAsNumber : input.value;
      }
      const res = await window.pywebview.api.save_settings(values);
      if (res.ok) {
        dialog.close();
        showToast(res.message, res.needs_reconnect ? "warn" : "ok", 6500);
        await refreshState();
      } else {
        error.textContent = res.message;
      }
    } catch (_) {
      error.textContent = "保存失败，请重试。";
    } finally {
      save.disabled = cancel.disabled = false;
    }
  }

  function bindEvents() {
    $("btn-settings").addEventListener("click", openSettings);
    $("settings-cancel").addEventListener("click", () => $("settings-dialog").close());
    $("settings-dialog").addEventListener("cancel", (event) => {
      if ($("settings-save").disabled) event.preventDefault();
    });
    $("settings-form").addEventListener("submit", submitSettings);
    $("btn-toggle-tunnel").addEventListener("click", handleToggleTunnel);
    $("btn-reconnect").addEventListener("click", handleReconnect);
    $("toggle-autoreconnect").addEventListener("change", async (e) => {
      if (!hasApi()) return;
      await window.pywebview.api.set_auto_reconnect(e.target.checked);
      showToast(e.target.checked ? "已开启断线自动重连" : "已关闭断线自动重连", "info", 1800);
    });

    $("btn-refresh-exit").addEventListener("click", async () => {
      if (!hasApi()) return;
      await window.pywebview.api.refresh_exit_ip(true);
      await refreshState();
    });

    $("btn-launch-gemini-app").addEventListener("click", () => handleLaunchGemini("app_window", false));
    $("btn-launch-gemini-native").addEventListener("click", () => handleLaunchGemini("native", false));
    $("btn-launch-antigravity").addEventListener("click", () => handleLaunchAntigravity(false));
    $("btn-copy-agy-cmd").addEventListener("click", (e) => handleCopyButton(e.currentTarget, "agy-proxy.cmd 路径"));
    $("btn-launch-codex").addEventListener("click", () => handleLaunchCodexDesktop(false));
    $("btn-copy-codex-magpie").addEventListener("click", (e) => handleCopyButton(e.currentTarget, "codex-magpie.cmd 路径"));
    $("btn-browser-gemini").addEventListener("click", () => handleLaunchBrowser("gemini", false));
    $("btn-browser-chatgpt").addEventListener("click", () => handleLaunchBrowser("chatgpt", false));
    $("btn-browser-blank").addEventListener("click", () => handleLaunchBrowser("blank", false));

    $("btn-refresh-isolation").addEventListener("click", async () => {
      if (!hasApi()) return;
      const res = await window.pywebview.api.refresh_isolation();
      const summary = res && res.isolation ? res.isolation.summary : "隔离核验完成";
      showToast(summary, res && res.ok ? "ok" : "warn", 3000);
      await refreshState();
    });

    $("btn-magpie-web").addEventListener("click", async () => {
      if (!hasApi()) return;
      const res = await window.pywebview.api.open_magpie_web();
      showToast((res && res.message) || "已打开 Magpie Web", res && res.ok ? "ok" : "err");
    });

    $("btn-copy-api").addEventListener("click", (e) => handleCopyButton(e.currentTarget, "Magpie API"));
    $("btn-copy-api-v1").addEventListener("click", (e) => handleCopyButton(e.currentTarget, "Magpie API /v1"));

    $("btn-drawer-toggle").addEventListener("click", () => setDrawerExpanded(!drawerExpanded));
    $("tab-btn-diag").addEventListener("click", () => setActiveTab("diag"));
    $("tab-btn-logs").addEventListener("click", () => setActiveTab("logs"));
    $("btn-run-diag").addEventListener("click", handleRunDiagnostics);

    $("btn-clear-logs").addEventListener("click", async () => {
      if (!hasApi()) return;
      await window.pywebview.api.clear_logs();
      await refreshState();
    });

    $("btn-minimize-tray").addEventListener("click", async () => {
      if (!hasApi()) return;
      await window.pywebview.api.minimize_to_tray();
    });

    $("prompt-confirm").addEventListener("click", async () => {
      const fn = pendingLaunchAction;
      hidePrompt();
      if (fn) await fn();
    });
    $("prompt-cancel").addEventListener("click", hidePrompt);
  }

  function init() {
    bindEvents();
    if (hasApi()) {
      refreshState();
    } else {
      window.addEventListener("pywebviewready", () => {
        refreshState();
      });
    }
    setInterval(() => {
      if (!document.hidden && hasApi()) {
        refreshState();
      }
    }, 2500);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
