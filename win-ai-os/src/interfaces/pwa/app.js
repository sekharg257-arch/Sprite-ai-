"use strict";

(() => {
  const SAMPLE_DAG_NODES = [
    {
      node_id: "triage_goal",
      role: "os",
      tier: 1,
      status: "done",
      depends_on: [],
      action: "ps7.telemetry_snapshot",
    },
    {
      node_id: "read_workbook",
      role: "office",
      tier: 2,
      status: "done",
      depends_on: ["triage_goal"],
      action: "com.excel_summary",
    },
    {
      node_id: "lookup_docs",
      role: "browser",
      tier: 4,
      status: "running",
      depends_on: ["triage_goal"],
      action: "cdp.read_ax_isolated",
    },
    {
      node_id: "stage_email_draft",
      role: "comms",
      tier: 2,
      status: "waiting_approval",
      depends_on: ["read_workbook", "lookup_docs"],
      action: "com.outlook_create_draft",
    },
  ];

  const SAMPLE_APPROVALS = [
    {
      card_id: "preview-card-01",
      tool_name: "com.outlook_create_draft",
      side_effect_class: "external_write",
      taint: "UNTRUSTED_WEB",
      args_sha256: "3f2a9c8d1e7b4a6f0c5d8e2b9a1f4c7d6e8b0a2c4d6f8e1a3b5c7d9e0f1a2b3c",
      reason: "Staged external draft awaits owner passkey confirmation.",
      diff_preview:
        "--- draft/empty\n+++ draft/outlook_q4\n+To: team@example.internal\n+Subject: Q4 Metrics Summary\n+Mode: DRAFT_ONLY (never auto-sent)",
      status: "pending",
    },
  ];

  const state = {
    sessionToken: null,
    killEpoch: 0,
    killed: false,
    killReason: "",
    socket: null,
    reconnectTimer: null,
    reconnectDelayMs: 1500,
    dagNodes: SAMPLE_DAG_NODES.slice(),
    approvals: SAMPLE_APPROVALS.slice(),
    auditRecords: [],
    auditIntegrityOk: null,
    auditCount: 0,
    auditError: null,
    streamHandle: null,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function setToast(message) {
    const toast = document.getElementById("toast");
    if (toast) {
      toast.textContent = message;
    }
  }

  function statusPillClass(status) {
    const key = String(status || "").toLowerCase();
    if (key === "done" || key === "approved" || key === "verified" || key === "ok") {
      return "pill pill-green";
    }
    if (key === "waiting_approval" || key === "pending" || key === "running") {
      return "pill pill-amber";
    }
    if (key === "failed" || key === "cancelled" || key === "denied" || key === "halted") {
      return "pill pill-red";
    }
    if (key === "skipped") {
      return "pill pill-cyan";
    }
    return "pill pill-neutral";
  }

  function computeDagWaves(nodes) {
    const byId = new Map();
    nodes.forEach((n) => byId.set(n.node_id, n));
    const depthMemo = new Map();

    function depthOf(id, visiting) {
      if (depthMemo.has(id)) {
        return depthMemo.get(id);
      }
      if (visiting.has(id)) {
        return 0;
      }
      visiting.add(id);
      const node = byId.get(id);
      let maxParent = -1;
      if (node && Array.isArray(node.depends_on)) {
        node.depends_on.forEach((dep) => {
          if (byId.has(dep)) {
            maxParent = Math.max(maxParent, depthOf(dep, visiting));
          }
        });
      }
      visiting.delete(id);
      const depth = maxParent + 1;
      depthMemo.set(id, depth);
      return depth;
    }

    const waves = new Map();
    nodes.forEach((node) => {
      const waveIdx = depthOf(node.node_id, new Set());
      if (!waves.has(waveIdx)) {
        waves.set(waveIdx, []);
      }
      waves.get(waveIdx).push(node);
    });
    return Array.from(waves.entries()).sort((a, b) => a[0] - b[0]);
  }

  function renderDagWaves() {
    const container = document.getElementById("dag-waves");
    if (!container) {
      return;
    }
    clearNode(container);
    const waves = computeDagWaves(state.dagNodes);
    waves.forEach(([waveIndex, waveNodes]) => {
      const col = el("section", "glass wave-col");
      col.appendChild(el("h3", "wave-title", `Wave ${waveIndex + 1}`));
      waveNodes.forEach((node) => {
        const card = el("article", "dag-node");
        const header = el("div", "dag-node-header");
        header.appendChild(el("span", "dag-node-title", node.node_id));
        header.appendChild(el("span", statusPillClass(node.status), node.status));
        card.appendChild(header);
        card.appendChild(el("div", "dag-meta", `${node.action} | ${node.role} | T${node.tier}`));
        const deps = node.depends_on.length ? node.depends_on.join(", ") : "root";
        card.appendChild(el("div", "dag-meta", `depends_on: ${deps}`));
        col.appendChild(card);
      });
      container.appendChild(col);
    });
  }

  async function requestPasskeyAssertion(argsSha256) {
    if (
      typeof window.PublicKeyCredential === "undefined" ||
      !navigator.credentials ||
      typeof navigator.credentials.get !== "function"
    ) {
      return { status: "unavailable", detail: "WebAuthn API unavailable in this browser context." };
    }
    const detail = {
      status: "stub_ready",
      detail: `Passkey hook ready for args_sha256 ${argsSha256.slice(0, 12)}... (awaiting server challenge).`,
    };
    return detail;
  }

  async function handleApprovalDecision(cardId, decision) {
    const card = state.approvals.find((item) => item.card_id === cardId);
    if (!card || card.status !== "pending") {
      return;
    }
    if (decision === "approved") {
      const auth = await requestPasskeyAssertion(card.args_sha256);
      updatePasskeyUi(auth.status, auth.detail);
      if (auth.status === "unavailable") {
        setToast("Approval held: passkey verification unavailable.");
        return;
      }
    }
    card.status = decision;
    renderApprovals();
    setToast(`Approval card ${card.card_id} marked ${decision} (local preview).`);
  }

  function renderApprovals() {
    const list = document.getElementById("approval-list");
    const countBadge = document.getElementById("approval-count");
    if (!list) {
      return;
    }
    clearNode(list);
    const pendingCount = state.approvals.filter((a) => a.status === "pending").length;
    if (countBadge) {
      countBadge.textContent = `${pendingCount} pending`;
      countBadge.className = pendingCount > 0 ? "pill pill-amber" : "pill pill-green";
    }
    state.approvals.forEach((card) => {
      const article = el("article", "glass card");
      const header = el("div", "status-row");
      header.appendChild(el("h3", "", card.tool_name));
      header.appendChild(el("span", statusPillClass(card.status), card.status));
      article.appendChild(header);

      const badges = el("div", "inline-actions");
      badges.appendChild(el("span", "pill pill-cyan", card.side_effect_class));
      badges.appendChild(el("span", "pill pill-amber", card.taint));
      article.appendChild(badges);

      article.appendChild(el("p", "muted", card.reason));
      article.appendChild(el("p", "hash-line", `args_sha256: ${card.args_sha256}`));
      article.appendChild(el("pre", "diff-box", card.diff_preview));

      if (card.status === "pending") {
        const actions = el("div", "inline-actions");
        const approveBtn = el("button", "btn btn-approve", "Approve (Passkey)");
        approveBtn.type = "button";
        approveBtn.addEventListener("click", () => {
          void handleApprovalDecision(card.card_id, "approved");
        });
        const denyBtn = el("button", "btn btn-danger-outline", "Deny");
        denyBtn.type = "button";
        denyBtn.addEventListener("click", () => {
          void handleApprovalDecision(card.card_id, "denied");
        });
        actions.appendChild(approveBtn);
        actions.appendChild(denyBtn);
        article.appendChild(actions);
      }
      list.appendChild(article);
    });
  }

  function renderAudit() {
    const chainBadge = document.getElementById("audit-chain-badge");
    const countBadge = document.getElementById("audit-count-badge");
    const list = document.getElementById("audit-list");
    if (chainBadge) {
      if (state.auditIntegrityOk === true) {
        chainBadge.textContent = "CHAIN VERIFIED";
        chainBadge.className = "pill pill-green";
      } else if (state.auditIntegrityOk === false) {
        chainBadge.textContent = `TAMPERED (${state.auditError || "mismatch"})`;
        chainBadge.className = "pill pill-red";
      } else {
        chainBadge.textContent = "UNVERIFIED";
        chainBadge.className = "pill pill-neutral";
      }
    }
    if (countBadge) {
      countBadge.textContent = `${state.auditCount} entries`;
    }
    if (!list) {
      return;
    }
    clearNode(list);
    if (!state.auditRecords.length) {
      list.appendChild(
        el("p", "muted", "Connect to daemon and click Verify Chain to inspect ledger records.")
      );
      return;
    }
    state.auditRecords.forEach((rec) => {
      const row = el("article", "audit-row");
      const top = el("div", "audit-row-top");
      top.appendChild(el("span", "pill pill-cyan", `#${rec.seq}`));
      top.appendChild(el("strong", "", rec.action));
      top.appendChild(el("span", statusPillClass(rec.decision), rec.decision));
      top.appendChild(el("span", "pill pill-neutral", `epoch ${rec.kill_epoch}`));
      row.appendChild(top);
      row.appendChild(el("div", "dag-meta", `${rec.actor} | ${rec.timestamp_utc}`));
      row.appendChild(el("p", "hash-line", `entry_hash: ${rec.entry_hash}`));
      list.appendChild(row);
    });
  }

  function renderStatusHeader() {
    const daemonStatus = document.getElementById("daemon-status");
    const epochBadge = document.getElementById("epoch-badge");
    const killBanner = document.getElementById("kill-banner");
    const killReason = document.getElementById("kill-reason");
    if (epochBadge) {
      epochBadge.textContent = `epoch ${state.killEpoch}`;
    }
    if (daemonStatus) {
      if (state.killed) {
        daemonStatus.textContent = "HALTED";
        daemonStatus.className = "pill pill-red";
      } else if (state.sessionToken) {
        daemonStatus.textContent = "CONNECTED";
        daemonStatus.className = "pill pill-green";
      } else {
        daemonStatus.textContent = "OFFLINE PREVIEW";
        daemonStatus.className = "pill pill-neutral";
      }
    }
    if (killBanner) {
      killBanner.classList.toggle("hidden", !state.killed);
    }
    if (killReason && state.killReason) {
      killReason.textContent = `Reason: ${state.killReason}`;
    }
  }

  function updatePasskeyUi(status, detail) {
    const badge = document.getElementById("passkey-status");
    const note = document.getElementById("passkey-detail");
    if (badge) {
      badge.textContent = status.toUpperCase();
      badge.className =
        status === "unavailable" ? "pill pill-amber" : "pill pill-cyan";
    }
    if (note) {
      note.textContent = detail;
    }
  }

  function setWsBadge(label, cssClass) {
    const wsBadge = document.getElementById("ws-status");
    if (wsBadge) {
      wsBadge.textContent = label;
      wsBadge.className = cssClass;
    }
  }

  function stopScreenStream() {
    if (state.streamHandle && typeof state.streamHandle.stop === "function") {
      state.streamHandle.stop();
    }
    state.streamHandle = null;
    const video = document.getElementById("screen-video");
    const placeholder = document.getElementById("stream-placeholder");
    const badge = document.getElementById("stream-status");
    if (video) {
      video.classList.add("hidden");
    }
    if (placeholder) {
      placeholder.textContent = "Stream idle — owner consent required";
      placeholder.classList.remove("hidden");
    }
    if (badge) {
      badge.textContent = "IDLE";
      badge.className = "pill pill-neutral";
    }
  }

  function createScreenStreamStub() {
    const badge = document.getElementById("stream-status");
    const placeholder = document.getElementById("stream-placeholder");
    if (state.killed) {
      setToast("Cannot start stream while kill switch is active.");
      return;
    }
    if (typeof window.RTCPeerConnection !== "function") {
      if (badge) {
        badge.textContent = "UNAVAILABLE";
        badge.className = "pill pill-amber";
      }
      if (placeholder) {
        placeholder.textContent = "WebRTC unavailable in this browser context.";
      }
      return;
    }
    state.streamHandle = {
      stop() {
        return true;
      },
    };
    if (badge) {
      badge.textContent = "STUB ARMED";
      badge.className = "pill pill-cyan";
    }
    if (placeholder) {
      placeholder.textContent = "WebRTC peer stub armed (no signaling server connected).";
    }
    setToast("WebRTC stub armed; no media tracks captured.");
  }

  async function apiFetch(path, options = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
    if (state.sessionToken) {
      headers.Authorization = `Bearer ${state.sessionToken}`;
    }
    const response = await fetch(path, Object.assign({}, options, { headers }));
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    return response.json();
  }

  function connectEventsSocket() {
    if (!state.sessionToken || typeof WebSocket !== "function") {
      return;
    }
    if (state.socket) {
      state.socket.close();
      state.socket = null;
    }
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/ws/events?token=${encodeURIComponent(state.sessionToken)}`;
    const ws = new WebSocket(url);
    state.socket = ws;

    ws.addEventListener("open", () => {
      state.reconnectDelayMs = 1500;
      setWsBadge("ws live", "pill pill-green");
    });

    ws.addEventListener("message", (event) => {
      try {
        const payload = JSON.parse(String(event.data));
        if (typeof payload.kill_epoch === "number") {
          state.killEpoch = payload.kill_epoch;
        }
        if (typeof payload.killed === "boolean") {
          state.killed = payload.killed;
          if (state.killed) {
            stopScreenStream();
          }
        }
        if (payload.reason) {
          state.killReason = String(payload.reason);
        }
        renderStatusHeader();
      } catch {
        setToast("Ignored malformed websocket event.");
      }
    });

    ws.addEventListener("close", () => {
      setWsBadge("ws disconnected", "pill pill-neutral");
      if (state.sessionToken && !state.reconnectTimer) {
        const delay = state.reconnectDelayMs;
        state.reconnectDelayMs = Math.min(delay * 2, 15000);
        state.reconnectTimer = window.setTimeout(() => {
          state.reconnectTimer = null;
          connectEventsSocket();
        }, delay);
      }
    });
  }

  async function refreshAudit() {
    if (!state.sessionToken) {
      setToast("Connect to daemon first to verify the audit ledger.");
      return;
    }
    try {
      const data = await apiFetch("/api/v1/audit?limit=50");
      state.auditIntegrityOk = Boolean(data.integrity_ok);
      state.auditCount = Number(data.verified_count_or_error_seq || 0);
      state.auditError = data.error_reason || null;
      state.auditRecords = Array.isArray(data.records) ? data.records : [];
      renderAudit();
      setToast(state.auditIntegrityOk ? "Audit hash-chain verified." : "Audit hash-chain ALERT!");
    } catch (err) {
      setToast(`Audit refresh failed: ${err.message}`);
    }
  }

  async function connectDaemon() {
    try {
      const health = await apiFetch("/api/v1/health");
      state.killEpoch = Number(health.kill_epoch || 0);
      state.killed = Boolean(health.killed);
      const session = await apiFetch("/api/v1/session", { method: "POST" });
      state.sessionToken = String(session.session_token || "");
      renderStatusHeader();
      connectEventsSocket();
      await refreshAudit();
      setToast("Connected to localhost WinAI-OS daemon.");
    } catch {
      setToast("Daemon unreachable — staying in offline preview mode.");
    }
  }

  async function triggerKill() {
    stopScreenStream();
    if (!state.sessionToken) {
      state.killEpoch += 1;
      state.killed = true;
      state.killReason = "owner_pwa_local_preview";
      renderStatusHeader();
      setToast("Kill switch tripped in preview mode.");
      return;
    }
    try {
      const data = await apiFetch("/api/v1/kill", {
        method: "POST",
        body: JSON.stringify({ reason: "owner_pwa_emergency", triggered_by: "owner_pwa" }),
      });
      state.killEpoch = Number(data.kill_epoch || state.killEpoch);
      state.killed = Boolean(data.killed);
      state.killReason = String(data.reason || "");
      renderStatusHeader();
      await refreshAudit();
      setToast("EMERGENCY KILL executed — leases revoked.");
    } catch (err) {
      setToast(`Kill request failed: ${err.message}`);
    }
  }

  async function resumeDaemon() {
    const input = document.getElementById("resume-reason-input");
    const reason = input ? input.value.trim() : "";
    if (!reason) {
      setToast("Explicit non-blank reason is required to resume.");
      return;
    }
    if (!state.sessionToken) {
      state.killed = false;
      state.killReason = "";
      renderStatusHeader();
      if (input) {
        input.value = "";
      }
      setToast("Preview resumed.");
      return;
    }
    try {
      const data = await apiFetch("/api/v1/resume", {
        method: "POST",
        body: JSON.stringify({ reason, triggered_by: "owner_pwa" }),
      });
      state.killEpoch = Number(data.kill_epoch || state.killEpoch);
      state.killed = Boolean(data.killed);
      state.killReason = "";
      if (input) {
        input.value = "";
      }
      renderStatusHeader();
      await refreshAudit();
      setToast("Daemon resumed with explicit owner audit entry.");
    } catch (err) {
      setToast(`Resume failed: ${err.message}`);
    }
  }

  function wireTabs() {
    const buttons = Array.from(document.querySelectorAll(".tab-btn"));
    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-tab");
        buttons.forEach((b) => {
          const active = b === btn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        document.querySelectorAll(".panel").forEach((panel) => {
          panel.classList.toggle("active", panel.id === `panel-${target}`);
        });
      });
    });
  }

  function registerServiceWorker() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("./sw.js").catch(() => {
        setToast("Service worker registration skipped in this context.");
      });
    }
  }

  function init() {
    wireTabs();
    renderStatusHeader();
    renderDagWaves();
    renderApprovals();
    renderAudit();

    document.getElementById("connect-btn")?.addEventListener("click", () => void connectDaemon());
    document.getElementById("kill-btn")?.addEventListener("click", () => void triggerKill());
    document.getElementById("resume-btn")?.addEventListener("click", () => void resumeDaemon());
    document.getElementById("refresh-audit-btn")?.addEventListener("click", () => void refreshAudit());
    document.getElementById("passkey-test-btn")?.addEventListener("click", async () => {
      const sampleSha = "0".repeat(64);
      const res = await requestPasskeyAssertion(sampleSha);
      updatePasskeyUi(res.status, res.detail);
    });
    document.getElementById("stream-start-btn")?.addEventListener("click", createScreenStreamStub);
    document.getElementById("stream-stop-btn")?.addEventListener("click", stopScreenStream);

    registerServiceWorker();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
