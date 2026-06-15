const statusPill = document.querySelector("#statusPill");
const accountName = document.querySelector("#accountName");
const endpointText = document.querySelector("#endpointText");
const keyStatus = document.querySelector("#keyStatus");
const credentialStatus = document.querySelector("#credentialStatus");
const portChip = document.querySelector("#portChip");
const totalCalls = document.querySelector("#totalCalls");
const totalTokens = document.querySelector("#totalTokens");
const successRate = document.querySelector("#successRate");
const streamCalls = document.querySelector("#streamCalls");
const statsUpdatedAt = document.querySelector("#statsUpdatedAt");
const dailyChart = document.querySelector("#dailyChart");
const modelList = document.querySelector("#modelList");
const recentCalls = document.querySelector("#recentCalls");
const proxyInput = document.querySelector("#proxyInput");
const aliasInput = document.querySelector("#aliasInput");
const manualAuthInput = document.querySelector("#manualAuthInput");
const callbackHint = document.querySelector("#callbackHint");
const callbackHintTitle = document.querySelector("#callbackHintTitle");
const callbackHintBody = document.querySelector("#callbackHintBody");
const bridgeCommand = document.querySelector("#bridgeCommand");
const accountList = document.querySelector("#accountList");
const accountCount = document.querySelector("#accountCount");
const loginButton = document.querySelector("#loginButton");
const pasteAuthButton = document.querySelector("#pasteAuthButton");
const importAuthButton = document.querySelector("#importAuthButton");
const copyBridgeButton = document.querySelector("#copyBridgeButton");
const refreshButton = document.querySelector("#refreshButton");
const refreshAccountsButton = document.querySelector("#refreshAccountsButton");
const copyEndpointButton = document.querySelector("#copyEndpointButton");
const toast = document.querySelector("#toast");

let pollTimer = null;
let toastTimer = null;

function renderIcons() {
  if (window.lucide) {
    window.lucide.createIcons();
  }
}

function showToast(message) {
  window.clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.add("show");
  toastTimer = window.setTimeout(() => toast.classList.remove("show"), 2600);
}

function setPill(loggedIn) {
  statusPill.classList.toggle("ready", loggedIn);
  statusPill.classList.toggle("offline", !loggedIn);
  statusPill.classList.remove("pending");
  statusPill.innerHTML = `<span></span>${loggedIn ? "已授权" : "未授权"}`;
}

function endpointBase() {
  return `${window.location.origin}/v1`;
}

function formatNumber(value) {
  return new Intl.NumberFormat("zh-CN").format(Number(value || 0));
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function formatPercent(success, total) {
  if (!total) {
    return "--";
  }
  return `${Math.round((success / total) * 100)}%`;
}

function formatTime(value) {
  if (!value) {
    return "--";
  }
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

function compactDate(value) {
  const parts = String(value || "").split("-");
  return parts.length === 3 ? `${parts[1]}/${parts[2]}` : "--";
}

function renderEmpty(target, text) {
  target.innerHTML = `<div class="empty-state">${text}</div>`;
}

function bridgeCommandText() {
  return `uv run hm-api bridge --target ${window.location.origin} --port 8000`;
}

function setCallbackHint(title, body, active = false) {
  callbackHintTitle.textContent = title;
  callbackHintBody.textContent = body;
  callbackHint.classList.toggle("active", active);
}

async function refreshStatus() {
  try {
    const response = await fetch("/api/status");
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    const loggedIn = Boolean(data.logged_in);
    const count = data.user?.account_count || 0;

    setPill(loggedIn);
    accountName.textContent = loggedIn
      ? count > 1
        ? `${data.user?.user_name || data.user?.user_id || "已授权"} (+${count - 1})`
        : data.user?.user_name || data.user?.user_id || "已授权账号"
      : "未授权";
    endpointText.textContent = endpointBase();
    keyStatus.textContent = data.api_key_enabled ? "已启用" : "未启用";
    credentialStatus.textContent = loggedIn ? "账号池已就绪" : "等待授权";
    portChip.textContent = window.location.port || "80";

    if (loggedIn && pollTimer) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  } catch (error) {
    setPill(false);
    accountName.textContent = "服务不可用";
    credentialStatus.textContent = "检测失败";
    showToast("状态刷新失败");
  }
}

function renderDailyChart(rows) {
  if (!rows.length) {
    renderEmpty(dailyChart, "暂无调用数据");
    return;
  }

  const maxTokens = Math.max(...rows.map((row) => row.total_tokens || 0), 1);
  dailyChart.innerHTML = rows
    .map((row) => {
      const height = Math.max(Math.round(((row.total_tokens || 0) / maxTokens) * 100), 3);
      return `
        <div class="usage-bar" title="${compactDate(row.date)} · ${formatNumber(row.requests)} 次 · ${formatNumber(row.total_tokens)} tokens">
          <div class="usage-bar-track">
            <span class="usage-bar-fill" style="height:${height}%"></span>
          </div>
          <span class="usage-bar-value">${formatNumber(row.requests)}</span>
          <span class="usage-bar-label">${compactDate(row.date)}</span>
        </div>
      `;
    })
    .join("");
}

function renderModels(rows) {
  if (!rows.length) {
    renderEmpty(modelList, "暂无模型数据");
    return;
  }

  const maxTokens = Math.max(...rows.map((row) => row.total_tokens || 0), 1);
  modelList.innerHTML = rows
    .slice(0, 8)
    .map((row) => {
      const width = Math.max(Math.round(((row.total_tokens || 0) / maxTokens) * 100), 4);
      return `
        <div class="model-row">
          <div>
            <div class="model-name">${escapeHtml(row.model)}</div>
            <div class="model-meta">${formatNumber(row.requests)} 次 · ${formatNumber(row.total_tokens)} tokens</div>
          </div>
          <div class="model-meta">${formatPercent(row.success, row.requests)}</div>
          <div class="model-bar"><span style="width:${width}%"></span></div>
        </div>
      `;
    })
    .join("");
}

function renderRecent(rows) {
  if (!rows.length) {
    renderEmpty(recentCalls, "暂无请求记录");
    return;
  }

  recentCalls.innerHTML = rows
    .slice(0, 12)
    .map((row) => {
      const statusClass = row.success ? "ok" : "fail";
      const statusText = row.success ? "成功" : `失败 ${row.status_code || ""}`;
      const mode = row.stream ? "流式" : "非流式";
      return `
        <div class="recent-row">
          <div>
            <div class="recent-model">${escapeHtml(row.model || "unknown")}</div>
            <div class="recent-meta">${formatTime(row.time)} · ${mode}</div>
          </div>
          <div class="recent-status ${statusClass}">${statusText}</div>
          <div class="recent-meta">${formatNumber(row.total_tokens)} tokens</div>
          <div class="recent-meta">${formatNumber(row.duration_ms)} ms</div>
        </div>
      `;
    })
    .join("");
}

async function refreshStats() {
  try {
    const response = await fetch("/api/stats");
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    const totals = data.totals || {};
    totalCalls.textContent = formatNumber(totals.requests);
    totalTokens.textContent = formatNumber(totals.total_tokens);
    successRate.textContent = formatPercent(totals.success, totals.requests);
    streamCalls.textContent = formatNumber(totals.stream);
    statsUpdatedAt.textContent = data.updated_at ? `更新 ${formatTime(data.updated_at)}` : "未更新";
    renderDailyChart(data.daily || []);
    renderModels(data.models || []);
    renderRecent(data.recent || []);
  } catch (error) {
    statsUpdatedAt.textContent = "统计不可用";
    renderEmpty(dailyChart, "统计加载失败");
    renderEmpty(modelList, "统计加载失败");
    renderEmpty(recentCalls, "统计加载失败");
  }
}

async function renderAccounts() {
  try {
    const response = await fetch("/api/accounts");
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    const data = await response.json();
    const accounts = data.accounts || [];
    const lastId = data.last_picked_id;
    accountCount.textContent = String(accounts.length);

    if (!accounts.length) {
      accountList.innerHTML = `<div class="empty-state">账号池为空，请先授权登录添加账号</div>`;
      return;
    }

    accountList.innerHTML = accounts
      .map((a) => {
        const statusText =
          a.status === "active"
            ? "可用"
            : a.status === "cooling"
              ? `冷却 ${a.cooldown_remaining}s`
              : "已禁用";
        const currentClass = a.id === lastId ? " current" : "";
        const title = a.alias
          ? escapeHtml(a.alias)
          : escapeHtml(a.user_name || a.user_id || "账号");
        const sub = a.alias ? escapeHtml(a.user_name || a.user_id || "") : "";
        const toggleEnabled = a.status !== "disabled";
        const toggleIcon = toggleEnabled ? "circle-check" : "circle-slash";
        return `
          <div class="account-row${currentClass}">
            <div class="account-main">
              <div class="account-title">${title}</div>
              ${sub ? `<div class="account-sub">${sub}</div>` : ""}
              <div class="account-meta">${formatNumber(a.stats.requests)} 次 · ${formatNumber(a.stats.total_tokens)} tokens</div>
            </div>
            <div class="account-side">
              <span class="account-status ${escapeHtml(a.status)}">${statusText}</span>
              <div class="account-actions">
                <button class="icon-button" data-toggle="${escapeHtml(a.id)}" data-enabled="${toggleEnabled}" title="${toggleEnabled ? "禁用" : "启用"}">
                  <i data-lucide="${toggleIcon}"></i>
                </button>
                <button class="icon-button danger" data-remove="${escapeHtml(a.id)}" title="删除账号">
                  <i data-lucide="trash-2"></i>
                </button>
              </div>
            </div>
          </div>
        `;
      })
      .join("");
    renderIcons();

    accountList.querySelectorAll("[data-remove]").forEach((btn) => {
      btn.addEventListener("click", () => removeAccount(btn.dataset.remove));
    });
    accountList.querySelectorAll("[data-toggle]").forEach((btn) => {
      btn.addEventListener("click", () =>
        toggleAccount(btn.dataset.toggle, btn.dataset.enabled !== "true")
      );
    });
  } catch (error) {
    accountList.innerHTML = `<div class="empty-state">账号池加载失败</div>`;
  }
}

async function removeAccount(id) {
  if (!window.confirm("确认从账号池删除该账号？")) {
    return;
  }
  try {
    const response = await fetch(`/api/accounts/${id}`, { method: "DELETE" });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    showToast("已删除账号");
    await renderAccounts();
    await refreshStatus();
  } catch (error) {
    showToast("删除失败");
  }
}

async function toggleAccount(id, enable) {
  try {
    const response = await fetch(`/api/accounts/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: enable }),
    });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }
    showToast(enable ? "已启用账号" : "已禁用账号");
    await renderAccounts();
  } catch (error) {
    showToast("操作失败");
  }
}

function authPayload(extra) {
  const payload = { ...extra };
  const proxy = proxyInput.value.trim();
  const alias = aliasInput.value.trim();
  if (proxy) {
    payload.proxy = proxy;
  }
  if (alias) {
    payload.alias = alias;
  }
  return payload;
}

async function startLogin() {
  loginButton.disabled = true;

  try {
    const response = await fetch("/api/auth/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(authPayload({})),
    });
    if (!response.ok) {
      throw new Error(`HTTP ${response.status}`);
    }

    const data = await response.json();
    window.open(data.login_url, "_blank", "noopener,noreferrer");
    showToast("授权页已打开");
    setCallbackHint(
      "等待本机回调",
      "若新标签页显示 localhost 无法访问，请先运行桥接命令后重新授权。",
      true
    );

    window.clearInterval(pollTimer);
    pollTimer = window.setInterval(refreshStatus, 3000);
  } catch (error) {
    showToast("授权启动失败");
  } finally {
    loginButton.disabled = false;
  }
}

async function pasteManualAuth() {
  try {
    const text = await navigator.clipboard.readText();
    if (!text.trim()) {
      showToast("剪贴板为空");
      return;
    }
    manualAuthInput.value = text.trim();
    manualAuthInput.focus();
    showToast("已读取剪贴板");
  } catch (error) {
    showToast("请手动粘贴回调内容");
  }
}

async function importManualAuth() {
  const callback = manualAuthInput.value.trim();
  if (!callback) {
    showToast("请粘贴回调 URL 或 tempToken");
    manualAuthInput.focus();
    return;
  }

  importAuthButton.disabled = true;

  try {
    const response = await fetch("/api/auth/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(authPayload({ callback })),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.error || `HTTP ${response.status}`);
    }

    manualAuthInput.value = "";
    window.clearInterval(pollTimer);
    pollTimer = null;
    await refreshStatus();
    await refreshStats();
    await renderAccounts();
    const label = data.account?.alias || data.user?.user_name || "";
    const message = data.created
      ? `已添加账号 ${label}（池中共 ${accountCount.textContent} 个）`
      : "账号已存在，已更新凭据";
    setCallbackHint("授权已导入", "凭据已写入账号池。", false);
    showToast(message);
  } catch (error) {
    showToast(error.message || "导入失败");
  } finally {
    importAuthButton.disabled = false;
  }
}

async function copyBridgeCommand() {
  const value = bridgeCommandText();
  try {
    await navigator.clipboard.writeText(value);
    showToast("桥接命令已复制");
  } catch (error) {
    showToast("复制失败，请手动复制");
  }
}

async function copyEndpoint() {
  const value = endpointBase();
  try {
    await navigator.clipboard.writeText(value);
    showToast("API 地址已复制");
  } catch (error) {
    endpointText.textContent = value;
    showToast("复制失败，地址已显示");
  }
}

loginButton.addEventListener("click", startLogin);
pasteAuthButton.addEventListener("click", pasteManualAuth);
importAuthButton.addEventListener("click", importManualAuth);
copyBridgeButton.addEventListener("click", copyBridgeCommand);
refreshButton.addEventListener("click", refreshStatus);
refreshAccountsButton.addEventListener("click", renderAccounts);
copyEndpointButton.addEventListener("click", copyEndpoint);

window.addEventListener("focus", refreshStatus);
window.addEventListener("load", () => {
  bridgeCommand.textContent = bridgeCommandText();
  renderIcons();
  refreshStatus();
  refreshStats();
  renderAccounts();
  window.setInterval(() => {
    refreshStats();
    renderAccounts();
  }, 15000);
});
