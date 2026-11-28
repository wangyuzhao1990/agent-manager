/* Test Manager SPA — vanilla ES2020, no build step, CSP-friendly. */
(() => {
  "use strict";

  const TOKEN_KEY = "tm.session";
  const THEME_KEY = "tm.theme";
  const STATUS_LABELS = {
    queued: "排队中",
    pending: "等待调度",
    running: "运行中",
    succeeded: "成功",
    failed: "失败",
    cancelled: "已取消",
    lost: "丢失",
    unknown: "未知",
  };
  const TERMINAL = new Set(["succeeded", "failed", "cancelled", "lost"]);
  const POLL_MS = 5000;

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const state = {
    token: localStorage.getItem(TOKEN_KEY) || "",
    user: null,
    meta: null,
    tasks: [],
    filter: "",
    listTimer: null,
    detailTimer: null,
    logsTimer: null,
    detailId: null,
    detailTask: null,
    sessionExpiredNotified: false,
    listLoading: false,
    catalog: null,
    suites: [],
    suite: null,
    cases: [],
    selectedCases: new Set(),
    caseFilter: "",
    credentials: [],
    loadingCredentials: false,
    models: [],
    recommendedModels: [],
    loadingModels: false,
    admin: {
      users: [],
      userTotal: 0,
      tasks: [],
      taskTotal: 0,
      userQuery: "",
      userRole: "",
      userActive: "",
      taskQuery: "",
      taskStatus: "",
      view: "users",
      loadingUsers: false,
      loadingTasks: false,
      searchTimer: null,
      resetTarget: null,
      runner: null,
      loadingRunner: false,
      runnerBusy: false,
    },
  };

  class ApiError extends Error {
    constructor(message, status) {
      super(message);
      this.name = "ApiError";
      this.status = status;
    }
  }

  // ------------------------------------------------------------------ utils

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    })[ch]);
  }

  function formatTime(value, withSeconds = true) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      ...(withSeconds ? { second: "2-digit" } : {}),
      hour12: false,
    });
  }

  function formatBytes(value) {
    const bytes = Number(value);
    if (!Number.isFinite(bytes) || bytes <= 0) return "";
    const units = ["B", "KB", "MB", "GB"];
    let size = bytes;
    let index = 0;
    while (size >= 1024 && index < units.length - 1) {
      size /= 1024;
      index += 1;
    }
    return `${size >= 100 || index === 0 ? Math.round(size) : size.toFixed(1)} ${units[index]}`;
  }

  function artifactAvailableLabel(size) {
    return size ? `下载日志包 (.7z · ${size})` : "下载日志包 (.7z)";
  }

  function statusClass(status) {
    return `status-${esc(status || "unknown")}`;
  }

  function statusBadge(status) {
    const label = STATUS_LABELS[status] || status || "unknown";
    return `<span class="status-badge ${statusClass(status)}" title="${esc(label)}">${esc(status || "unknown")}</span>`;
  }

  function apiErrorMessage(data, httpStatus) {
    if (data && typeof data === "object") {
      if (typeof data.detail === "string") return data.detail;
      if (Array.isArray(data.detail)) {
        return data.detail
          .map((item) => {
            const where = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
            return where ? `${where}: ${item.msg}` : item.msg;
          })
          .join("；");
      }
      if (typeof data.message === "string") return data.message;
    }
    if (typeof data === "string" && data.trim() && !data.trim().startsWith("<")) {
      return data.trim().slice(0, 300);
    }
    return `请求失败 (HTTP ${httpStatus})`;
  }

  async function api(path, options = {}) {
    const headers = {};
    if (!options.anonymous && state.token) {
      headers.Authorization = `Bearer ${state.token}`;
    }
    const init = { method: options.method || "GET", headers };
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch {
      throw new ApiError("网络错误：无法连接 Test Manager 服务端", 0);
    }
    if (response.status === 401 && !options.anonymous) {
      handleSessionExpired();
      throw new ApiError("登录已过期，请重新登录", 401);
    }
    if (response.status === 204) return null;
    const contentType = response.headers.get("content-type") || "";
    let data = null;
    try {
      data = contentType.includes("application/json") ? await response.json() : await response.text();
    } catch {
      data = null;
    }
    if (!response.ok) {
      throw new ApiError(apiErrorMessage(data, response.status), response.status);
    }
    return data;
  }

  function toast(message, kind = "info", timeout = 4200) {
    const root = $("#toast-root");
    const node = document.createElement("div");
    node.className = `toast ${kind}`;
    node.textContent = message;
    root.appendChild(node);
    window.setTimeout(() => {
      node.remove();
    }, timeout);
  }

  function showFormError(form, message) {
    const node = $(".form-error", form);
    if (!node) return;
    node.textContent = message;
    node.hidden = !message;
  }

  function setBusy(button, busy, labelWhenBusy = "处理中…") {
    if (!button) return;
    if (busy) {
      button.dataset.originalLabel = button.textContent;
      button.disabled = true;
      button.textContent = labelWhenBusy;
    } else {
      button.disabled = false;
      if (button.dataset.originalLabel) button.textContent = button.dataset.originalLabel;
    }
  }

  // ------------------------------------------------------------------ theme

  function currentTheme() {
    return document.documentElement.dataset.theme === "light" ? "light" : "dark";
  }

  function applyTheme(theme, persist = true) {
    const next = theme === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    if (persist) {
      try {
        localStorage.setItem(THEME_KEY, next);
      } catch {
        /* ignore unavailable storage */
      }
    }
    const light = next === "light";
    $$("[data-theme-toggle]").forEach((button) => {
      button.setAttribute("aria-label", light ? "切换到深色风格" : "切换到浅色风格");
      button.setAttribute("title", light ? "切换到深色风格" : "切换到浅色风格");
      const label = $(".theme-label", button);
      if (label) label.textContent = light ? "深色" : "浅色";
    });
  }

  function bindTheme() {
    applyTheme(currentTheme(), false);
    $$("[data-theme-toggle]").forEach((button) => {
      button.addEventListener("click", () => {
        applyTheme(currentTheme() === "light" ? "dark" : "light");
      });
    });
  }

  // ------------------------------------------------------------------ session

  function clearSession() {
    state.token = "";
    state.user = null;
    localStorage.removeItem(TOKEN_KEY);
    stopTimers();
    closeAdminView();
    closeAccountDialogs();
  }

  function handleSessionExpired() {
    if (!state.token) return;
    const wasLoggedIn = Boolean(state.user);
    clearSession();
    closeDetail();
    showAuth();
    if (wasLoggedIn && !state.sessionExpiredNotified) {
      state.sessionExpiredNotified = true;
      toast("登录已过期，请重新登录", "error");
    }
    window.setTimeout(() => {
      state.sessionExpiredNotified = false;
    }, 8000);
  }

  function showAuth() {
    $("#auth-view").classList.remove("hidden");
    $("#app-view").classList.add("hidden");
    closeAdminView();
    $("#auth-title").textContent = "Agent 评测控制台";
    window.setTimeout(() => {
      const input = $("#login-form input[name=username]");
      if (input) input.focus();
    }, 40);
  }

  function showApp() {
    $("#auth-view").classList.add("hidden");
    $("#app-view").classList.remove("hidden");
  }

  function applyAdminOnlyVisibility(admin) {
    $$("[data-admin-only]").forEach((section) => {
      section.classList.toggle("hidden", !admin);
      $$("input, select, textarea, button", section).forEach((control) => {
        control.disabled = !admin;
      });
    });
  }

  function renderUser() {
    const user = state.user;
    if (!user) return;
    const isAdmin = user.role === "admin";
    $("#user-name").textContent = user.username;
    $("#user-id").textContent = user.id;
    $("#user-avatar").textContent = (user.username || "?").slice(0, 1);
    $("#user-chip").title = `${user.username} · ${user.id}`;
    $("#admin-btn").classList.toggle("hidden", !isAdmin);
    $("#user-role").classList.toggle("hidden", !isAdmin);
    applyAdminOnlyVisibility(isAdmin);
    if (!isAdmin) closeAdminView();
  }

  // ------------------------------------------------------------------ auth UI

  function bindAuth() {
    $$("[data-auth-tab]").forEach((tab) => {
      tab.addEventListener("click", () => {
        const which = tab.dataset.authTab;
        $$("[data-auth-tab]").forEach((item) => {
          const active = item === tab;
          item.classList.toggle("active", active);
          item.setAttribute("aria-selected", active ? "true" : "false");
        });
        $("#login-form").classList.toggle("hidden", which !== "login");
        $("#register-form").classList.toggle("hidden", which !== "register");
        showFormError($("#login-form"), "");
        showFormError($("#register-form"), "");
        const form = which === "login" ? $("#login-form") : $("#register-form");
        const input = $("input[name=username]", form);
        if (input) input.focus();
      });
    });

    $("#login-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const button = $("button[type=submit]", form);
      const data = new FormData(form);
      showFormError(form, "");
      setBusy(button, true, "登录中…");
      try {
        const result = await api("/api/v1/auth/login", {
          method: "POST",
          anonymous: true,
          body: {
            username: String(data.get("username") || "").trim(),
            password: String(data.get("password") || ""),
            remember: data.get("remember") === "on",
          },
        });
        await acceptSession(result);
        form.reset();
      } catch (error) {
        showFormError(form, error.message);
      } finally {
        setBusy(button, false);
      }
    });

    $("#register-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const button = $("button[type=submit]", form);
      const data = new FormData(form);
      showFormError(form, "");
      setBusy(button, true, "创建中…");
      try {
        const result = await api("/api/v1/auth/register", {
          method: "POST",
          anonymous: true,
          body: {
            username: String(data.get("username") || "").trim(),
            email: String(data.get("email") || "").trim() || null,
            password: String(data.get("password") || ""),
            remember: data.get("remember") === "on",
          },
        });
        await acceptSession(result);
        form.reset();
        toast("账号创建成功，用户 ID 已写入数据库", "success");
      } catch (error) {
        showFormError(form, error.message);
      } finally {
        setBusy(button, false);
      }
    });

    $("#logout-btn").addEventListener("click", async () => {
      try {
        await api("/api/v1/auth/logout", { method: "POST" });
      } catch {
        /* best effort */
      }
      clearSession();
      closeDetail();
      showAuth();
      toast("已退出登录");
    });
  }

  async function acceptSession(result) {
    state.token = result.access_token;
    state.user = result.user;
    localStorage.setItem(TOKEN_KEY, state.token);
    await enterApp();
  }

  async function restoreSession() {
    if (!state.token) {
      showAuth();
      return;
    }
    try {
      state.user = await api("/api/v1/auth/me");
      await enterApp();
    } catch (error) {
      if (error.status !== 401) {
        showAuth();
        toast(error.message, "error");
      }
    }
  }

  // ------------------------------------------------------------------ app init

  async function enterApp() {
    showApp();
    renderUser();
    showConsoleView();
    $("#auth-view").classList.add("hidden");
    await loadMeta();
    await Promise.all([loadCatalog(), loadCredentials(), loadModelNames()]);
    await refreshTasks({ silent: false });
    startListPolling();
  }

  async function loadMeta() {
    try {
      const meta = await api("/api/v1/meta");
      state.meta = meta;
      const defaults = meta.defaults || {};
      const limits = meta.limits || {};

      $("#env-pill").textContent = meta.k8s_enabled ? `k8s · ${meta.namespace}` : "k8s 未启用";

      const imageDisplay = $("#image-display");
      if (imageDisplay) {
        imageDisplay.value = meta.default_image || "未配置";
      }
      $("#image-hint").textContent = meta.default_image
        ? `由管理员统一配置（${meta.default_image_source === "admin" ? "管理后台" : "环境变量"}），新任务始终使用该镜像。`
        : "管理员尚未配置默认 Runner 镜像，请联系管理员后再提交任务。";

      const form = $("#task-form");
      const setValue = (name, value) => {
        const input = form.elements.namedItem(name);
        if (input && value !== undefined && value !== null && input.value === "") {
          input.value = value;
        }
      };
      setValue("timeout_seconds", defaults.timeout_seconds);
      setValue("ttl_seconds_after_finished", defaults.ttl_seconds_after_finished);
      setValue("backoff_limit", defaults.backoff_limit);
      setValue("cpu_request", defaults.cpu_request);
      setValue("cpu_limit", defaults.cpu_limit);
      setValue("memory_request", defaults.memory_request);
      setValue("memory_limit", defaults.memory_limit);
      setValue("switch_delay_seconds", defaults.switch_delay_seconds);

      const timeout = form.elements.namedItem("timeout_seconds");
      if (timeout) timeout.max = String(limits.max_timeout_seconds || 86400);
      const ttl = form.elements.namedItem("ttl_seconds_after_finished");
      if (ttl) ttl.max = String(limits.max_ttl_seconds_after_finished || 604800);
      const backoff = form.elements.namedItem("backoff_limit");
      if (backoff) backoff.max = String(limits.max_backoff_limit ?? 5);
      const repeat = form.elements.namedItem("bench_repeat");
      if (repeat) repeat.max = String(limits.max_repeat_per_task ?? 20);
      const repeatHint = $("#repeat-hint");
      if (repeatHint) {
        repeatHint.textContent = `上限 ${limits.max_repeat_per_task ?? 20}；总执行次数 = 用例数 × repeat`;
      }

      $("#quota-hint").textContent =
        `并发上限 ${limits.max_active_tasks_per_user ?? "?"} · 排队上限 ${limits.max_pending_tasks_per_user ?? "?"}` +
        (meta.k8s_enabled ? "" : " · 集群集成已关闭，暂时无法创建任务");

      const submit = $("#submit-task-btn");
      if (!meta.k8s_enabled) {
        submit.disabled = true;
        submit.title = "TM_K8S_MODE=disabled";
      }
    } catch (error) {
      toast(`加载平台配置失败：${error.message}`, "error");
    }
  }

  // ------------------------------------------------------------------ task list

  function startListPolling() {
    stopListPolling();
    state.listTimer = window.setInterval(() => {
      if (!document.hidden && state.token) refreshTasks({ silent: true });
    }, POLL_MS);
  }

  function stopListPolling() {
    if (state.listTimer) window.clearInterval(state.listTimer);
    state.listTimer = null;
  }

  function stopTimers() {
    stopListPolling();
    stopDetailTimers();
  }

  async function refreshTasks({ silent }) {
    if (state.listLoading || !state.token) return;
    state.listLoading = true;
    try {
      const query = new URLSearchParams({ limit: "100" });
      if (state.filter) query.set("status", state.filter);
      const result = await api(`/api/v1/tasks?${query.toString()}`);
      state.tasks = result.items || [];
      renderTasks(result.total);
    } catch (error) {
      if (error.status !== 401) {
        if (!silent) toast(error.message, "error");
        if (!state.tasks.length) {
          $("#task-list").innerHTML = `<div class="empty-state"><p>${esc(error.message)}</p></div>`;
        }
      }
    } finally {
      state.listLoading = false;
    }
  }

  function renderTasks(total) {
    const counts = { running: 0, pending: 0, succeeded: 0, failed: 0 };
    for (const task of state.tasks) {
      if (counts[task.status] !== undefined) counts[task.status] += 1;
    }
    const summary = [
      `${total ?? state.tasks.length} 个任务`,
      counts.running ? `运行 ${counts.running}` : null,
      counts.succeeded ? `成功 ${counts.succeeded}` : null,
      counts.failed ? `失败 ${counts.failed}` : null,
    ]
      .filter(Boolean)
      .join(" · ");
    $("#list-summary").textContent = summary;

    const container = $("#task-list");
    if (!state.tasks.length) {
      container.innerHTML = `
        <div class="empty-state">
          <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 7h16M4 12h16M4 17h10"/></svg>
          <p>还没有任务。在左侧填写配置并提交第一个测试。</p>
        </div>`;
      return;
    }

    container.innerHTML = state.tasks.map(taskCard).join("");
  }

  function benchmarkScope(benchmark) {
    if (!benchmark) return "—";
    if (benchmark.suite === "claw") {
      const selector = benchmark.levels
        ? `levels ${benchmark.levels}`
        : `ids ${benchmark.ids || "?"}`;
      const limit = benchmark.limit ? ` · limit ${benchmark.limit}` : "";
      return `${selector}${limit} · ${benchmark.platform || "?"} · ×${benchmark.repeat ?? 1}`;
    }
    return `#${benchmark.tasks || "?"} · ${benchmark.platform || "?"} · ×${benchmark.repeat ?? 1}`;
  }

  function taskCard(task) {
    const active = !TERMINAL.has(task.status);
    const runner = task.spec && task.spec.runner ? task.spec.runner : {};
    const benchmark = runner.benchmark || null;
    const cases = Array.isArray(runner.test_cases) ? runner.test_cases.length : 0;
    const scope = benchmark ? benchmarkScope(benchmark) : `${cases} cases`;
    const message = task.message || "—";
    return `
      <article class="task-card" data-task-card="${esc(task.id)}">
        <div class="task-card-top">
          <div class="task-title">
            <strong title="${esc(task.name)}">${esc(task.name)}</strong>
            <code title="${esc(task.id)}">${esc(task.id)}</code>
          </div>
          ${statusBadge(task.status)}
        </div>
        <div class="task-image" title="${esc(task.image)}">${esc(task.image)}</div>
        <div class="task-message" title="${esc(message)}">${esc(message)}</div>
        <div class="task-bottom">
          <span class="muted small">${esc(scope)}</span>
          <span class="task-time" title="${esc(task.created_at || "")}">${formatTime(task.created_at)}</span>
          <div class="task-actions">
            <button class="btn ghost tiny" type="button" data-action="view" data-task-id="${esc(task.id)}">详情</button>
            ${task.artifact_available ? `<button class="btn ghost tiny" type="button" data-action="artifact" data-task-id="${esc(task.id)}" title="下载 Watchtower 日志压缩包">日志包</button>` : ""}
            ${active ? `<button class="btn ghost tiny" type="button" data-action="cancel" data-task-id="${esc(task.id)}" title="删除对应的 Kubernetes Job 及其 Pod">取消 Job</button>` : ""}
            <button class="btn ghost tiny" type="button" data-action="delete" data-task-id="${esc(task.id)}">删除</button>
          </div>
        </div>
      </article>`;
  }

  function bindTaskList() {
    $("#task-list").addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-action]");
      if (!button) return;
      const taskId = button.dataset.taskId;
      const action = button.dataset.action;
      if (action === "view") {
        await openDetail(taskId);
      } else if (action === "artifact") {
        await downloadTaskArtifact(taskId, button);
      } else if (action === "cancel") {
        await cancelTask(taskId, button);
      } else if (action === "delete") {
        await deleteTask(taskId, button);
      }
    });

    $("#status-filter").addEventListener("change", (event) => {
      state.filter = event.target.value;
      refreshTasks({ silent: false });
    });

    $("#refresh-btn").addEventListener("click", () => refreshTasks({ silent: false }));
  }

  // ------------------------------------------------------------------ submit

  function bindTaskForm() {
    $("#add-env-btn").addEventListener("click", () => addEnvRow());
    $("#task-form").addEventListener("submit", submitTask);

    $("#bench-tasks").addEventListener("input", () => syncCasesFromInput());
    $("#claw-ids").addEventListener("input", () => syncClawCasesFromInput());
    $("#claw-levels").addEventListener("input", () => {
      if (isCodingSuite()) return;
      updateCaseCount();
      updateCaseHint();
      renderCasePicker();
    });
    $("#claw-levels").addEventListener("change", () => {
      if (isCodingSuite()) return;
      const levels = clawLevelList();
      const before = state.selectedCases.size;
      state.selectedCases = new Set(
        state.cases
          .filter(
            (item) =>
              state.selectedCases.has(item.id) &&
              levels.includes(String(item.level || "").toLowerCase()),
          )
          .map((item) => item.id),
      );
      if (state.selectedCases.size !== before) writeCaseSelection(true);
      updateCaseCheckboxes();
      updateCaseCount();
      updateCaseHint();
      renderCasePicker();
    });
    $("#claw-limit").addEventListener("input", () => updateCaseHint());
    $("#claw-skip").addEventListener("input", () => updateCaseHint());
    $("#bench-suite").addEventListener("change", (event) => {
      applySuite(String(event.target.value || "coding"));
    });
    $("#case-picker").addEventListener("change", (event) => {
      const checkbox = event.target.closest("input[data-case-id]");
      if (!checkbox) return;
      const id = checkbox.dataset.caseId;
      if (checkbox.checked) state.selectedCases.add(id);
      else state.selectedCases.delete(id);
      const option = checkbox.closest(".case-option");
      if (option) option.classList.toggle("selected", checkbox.checked);
      writeCaseSelection(true);
    });
    $("#case-search").addEventListener("input", (event) => {
      state.caseFilter = String(event.target.value || "").trim();
      renderCasePicker();
    });
    $("#case-clear-btn").addEventListener("click", () => {
      applyCaseSelection([]);
      $(isCodingSuite() ? "#bench-tasks" : "#claw-ids").focus();
    });
    $("#bench-platform").addEventListener("change", () => {
      applyPlatformDefaults(true);
      clearMismatchedCredential();
      renderCredentialSelect();
    });
    $("#credential-select").addEventListener("change", () => {
      applyCredentialSelection($("#credential-select").value);
    });
    $("#credential-add-btn").addEventListener("click", (event) => {
      addCredential(event.currentTarget);
    });
    $("#model-add-btn").addEventListener("click", (event) => {
      addModelName(event.currentTarget);
    });
    $("#model-delete-btn").addEventListener("click", (event) => {
      deleteModelName(event.currentTarget);
    });
    // Enter inside the provider configuration block must never submit the task
    // form (which requires a task name).  Saving a provider config is a
    // standalone action and works without a task name.
    $("#task-form").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing) return;
      const target = event.target;
      if (!(target instanceof HTMLInputElement)) return;
      if (target.type === "checkbox" || target.type === "button") return;
      if (target.closest(".model-add")) {
        event.preventDefault();
        addModelName($("#model-add-btn"));
        return;
      }
      if (target.closest("#new-key-block")) {
        event.preventDefault();
        addCredential($("#credential-add-btn"));
        return;
      }
      if (target.closest("#provider-fields")) {
        event.preventDefault();
      }
    });
    $("#credential-list").addEventListener("click", async (event) => {
      const useButton = event.target.closest("button[data-credential-use]");
      if (useButton) {
        applyCredentialSelection(useButton.dataset.credentialUse);
        return;
      }
      const button = event.target.closest("button[data-credential-delete]");
      if (!button) return;
      await deleteCredential(button.dataset.credentialDelete, button);
    });
    toggleNewKeyBlock();
  }

  // ------------------------------------------------------- catalog / cases

  function parseTaskIds(raw) {
    const ids = new Set();
    const invalid = [];
    const text = String(raw ?? "").replace(/，/g, ",");
    for (const part of text.split(",")) {
      const item = part.trim();
      if (!item) continue;
      if (item.includes("-")) {
        const match = item.match(/^(\d+)\s*-\s*(\d+)$/);
        if (!match) {
          invalid.push(item);
          continue;
        }
        const start = Number(match[1]);
        const end = Number(match[2]);
        if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start) {
          invalid.push(item);
          continue;
        }
        for (let id = start; id <= end; id += 1) ids.add(String(id));
      } else {
        if (!/^\d+$/.test(item) || Number(item) < 1) {
          invalid.push(item);
          continue;
        }
        ids.add(String(Number(item)));
      }
    }
    return { ids, invalid };
  }

  function compressTaskIds(values) {
    const numbers = Array.from(new Set(values.map(Number).filter((n) => Number.isInteger(n) && n > 0)))
      .sort((a, b) => a - b);
    if (!numbers.length) return "";
    const ranges = [];
    let start = numbers[0];
    let prev = numbers[0];
    for (const number of numbers.slice(1)) {
      if (number === prev + 1) {
        prev = number;
        continue;
      }
      ranges.push(start === prev ? String(start) : `${start}-${prev}`);
      start = number;
      prev = number;
    }
    ranges.push(start === prev ? String(start) : `${start}-${prev}`);
    return ranges.join(",");
  }

  function knownCaseIds() {
    return new Set(state.cases.map((item) => item.id));
  }

  function isCodingSuite() {
    return !state.suite || state.suite.id === "coding";
  }

  function clawLevelList() {
    const raw = String($("#claw-levels")?.value || "");
    return Array.from(
      new Set(
        raw
          .split(/[,，\s]+/)
          .map((item) => item.trim().toLowerCase())
          .filter(Boolean),
      ),
    );
  }

  function caseOrder(a, b) {
    const key = (value) => {
      const match = String(value).match(/^([A-Za-z]*)(\d+)(.*)$/);
      if (!match) return [Number.MAX_SAFE_INTEGER, String(value).toLowerCase(), ""];
      return [Number(match[2]), match[1].toLowerCase(), match[3].toLowerCase()];
    };
    const [na, pa, sa] = key(a.id);
    const [nb, pb, sb] = key(b.id);
    if (na !== nb) return na - nb;
    if (pa !== pb) return pa.localeCompare(pb);
    if (sa !== sb) return sa.localeCompare(sb);
    return String(a.id).localeCompare(String(b.id));
  }

  function visibleCases() {
    const cases = Array.isArray(state.cases) ? state.cases : [];
    if (isCodingSuite()) return cases.slice().sort(caseOrder);
    const levels = clawLevelList();
    if (!levels.length) return [];
    const order = new Map();
    (Array.isArray(state.suite?.levels) ? state.suite.levels : []).forEach((item, index) => {
      order.set(String(item.id), index);
    });
    return cases
      .filter((item) => levels.includes(String(item.level || "").toLowerCase()))
      .sort((a, b) => {
        const left = order.get(String(a.level)) ?? 99;
        const right = order.get(String(b.level)) ?? 99;
        return left !== right ? left - right : caseOrder(a, b);
      });
  }

  function shortCaseId(id) {
    const match = String(id).match(/^([A-Za-z]+\d+)/);
    return match ? match[1] : String(id);
  }

  const COMPLEXITY_CLASS = { "低": "low", "中": "medium", "高": "high", "超高": "ultra" };
  const COMPLEXITY_ORDER = ["低", "中", "高", "超高"];

  function complexityBadge(item) {
    const complexity = item?.complexity;
    if (!complexity || !complexity.level) return "";
    const cls = COMPLEXITY_CLASS[complexity.level] || "medium";
    const coding = isCodingSuite();
    const keys = coding
      ? ["requirement", "verification", "interaction", "data", "output"]
      : ["instruction", "input", "interaction", "domain", "output"];
    const names = coding
      ? ["需求", "验证", "交互", "数据", "产物"]
      : ["指令", "输入", "交互", "领域", "输出"];
    const dimensions = complexity.dimensions || {};
    const detail = keys
      .map((key, index) => (dimensions[key] === undefined ? null : `${names[index]} ${dimensions[key]}`))
      .filter(Boolean)
      .join(" · ");
    const title = `复杂度 ${complexity.score ?? "?"} / 100${detail ? ` · ${detail}` : ""}`;
    return `<span class="complexity-badge level-${cls}" title="${esc(title)}">${esc(complexity.level)}</span>`;
  }

  function renderComplexitySummary(cases, matched = cases.length) {
    const node = $("#complexity-summary");
    if (!node) return;
    const counts = { "低": 0, "中": 0, "高": 0, "超高": 0 };
    for (const item of cases) {
      const level = item?.complexity?.level;
      if (level in counts) counts[level] += 1;
    }
    if (!cases.length) {
      node.textContent = isCodingSuite() ? "暂无可用用例" : "填写档位后展示该档位用例";
      return;
    }
    const visible = matched === cases.length ? "" : `（显示 ${matched}）`;
    node.textContent =
      `共 ${cases.length} 个${visible}：` +
      COMPLEXITY_ORDER.map((level) => `${level} ${counts[level]}`).join(" · ");
  }

  function syncCasesFromInput() {
    if (!isCodingSuite()) return;
    const { ids, invalid } = parseTaskIds($("#bench-tasks").value);
    const known = knownCaseIds();
    const unknown = Array.from(ids).filter((id) => !known.has(id));
    state.selectedCases = new Set(Array.from(ids).filter((id) => known.has(id)));
    updateCaseCheckboxes();
    updateCaseCount();
    const hint = $("#bench-tasks-hint");
    if (invalid.length || unknown.length) {
      const bits = [];
      if (invalid.length) bits.push(`格式无效：${invalid.join("、")}`);
      if (unknown.length) bits.push(`不存在的编号：${unknown.join("、")}`);
      hint.textContent = bits.join("；");
      hint.classList.add("error");
    } else {
      hint.textContent = state.selectedCases.size
        ? `${state.selectedCases.size} 个用例已选`
        : "至少选择 1 个用例";
      hint.classList.toggle("error", state.selectedCases.size === 0);
    }
  }

  function syncClawCasesFromInput() {
    if (isCodingSuite()) return;
    const tokens = String($("#claw-ids").value || "")
      .split(/[,，]/)
      .map((item) => item.trim())
      .filter(Boolean);
    const known = new Map(state.cases.map((item) => [String(item.id), item]));
    const selected = new Set();
    const unknown = [];
    const deferred = [];
    for (const token of tokens) {
      if (/^\d+(?:\s*-\s*\d+)?$/.test(token)) {
        deferred.push(token);
        continue;
      }
      if (known.has(token)) selected.add(token);
      else unknown.push(token);
    }
    state.selectedCases = selected;
    updateCaseCheckboxes();
    updateCaseCount();
    const hint = $("#claw-ids-hint");
    if (!hint) return;
    const bits = [];
    if (selected.size) bits.push(`${selected.size} 个用例已选`);
    if (deferred.length) bits.push(`序号/区间 ${deferred.join("、")} 交由 runner 解析`);
    if (unknown.length) bits.push(`不存在的样本 ID：${unknown.join("、")}`);
    hint.textContent =
      bits.join("；") || "留空表示按 levels/limit/skip 运行；勾选用例会填入任务 ID";
    hint.classList.toggle("error", unknown.length > 0);
  }

  function updateCaseHint() {
    if (isCodingSuite()) {
      const hint = $("#bench-tasks-hint");
      hint.textContent = state.selectedCases.size
        ? `${state.selectedCases.size} 个用例已选`
        : "至少选择 1 个用例";
      hint.classList.toggle("error", state.selectedCases.size === 0);
      return;
    }
    const hint = $("#claw-ids-hint");
    if (!hint) return;
    const bits = [];
    if (state.selectedCases.size) bits.push(`${state.selectedCases.size} 个用例已选`);
    else bits.push("留空表示按 levels/limit/skip 运行");
    const levels = clawLevelList();
    if (levels.length) bits.push(`档位 ${levels.join(" / ")}`);
    const limit = numberOrUndefined($("#claw-limit")?.value);
    const skip = numberOrUndefined($("#claw-skip")?.value) ?? 0;
    let clipped = [];
    if (limit && state.selectedCases.size) {
      clipped = state.cases.filter(
        (item) =>
          state.selectedCases.has(item.id) &&
          Number.isInteger(Number(item.index)) &&
          (Number(item.index) <= skip || Number(item.index) > skip + limit),
      );
    }
    if (clipped.length) {
      bits.push(
        `当前 skip=${skip}/limit=${limit} 会在 IDS 过滤前截断 ${clipped.length} 个已选用例，请清空 limit 或调整范围`,
      );
    }
    hint.textContent = bits.join("；");
    hint.classList.toggle("error", clipped.length > 0);
  }

  function writeCaseSelection(canonicalize) {
    const coding = isCodingSuite();
    if (canonicalize) {
      if (coding) {
        $("#bench-tasks").value = compressTaskIds(Array.from(state.selectedCases));
      } else {
        const selected = state.cases
          .filter((item) => state.selectedCases.has(item.id))
          .sort(caseOrder);
        $("#claw-ids").value = selected.map((item) => item.id).join(",");
      }
    }
    updateCaseCount();
    updateCaseHint();
  }

  function applyCaseSelection(ids) {
    const known = knownCaseIds();
    state.selectedCases = new Set(Array.from(ids).filter((id) => known.has(id)));
    if (isCodingSuite()) {
      $("#bench-tasks").value = compressTaskIds(Array.from(state.selectedCases));
    } else {
      const selected = state.cases
        .filter((item) => state.selectedCases.has(item.id))
        .sort(caseOrder);
      $("#claw-ids").value = selected.map((item) => item.id).join(",");
    }
    updateCaseCheckboxes();
    writeCaseSelection(false);
  }

  function updateCaseCheckboxes() {
    for (const checkbox of $$("#case-picker input[data-case-id]")) {
      const checked = state.selectedCases.has(checkbox.dataset.caseId);
      checkbox.checked = checked;
      const option = checkbox.closest(".case-option");
      if (option) option.classList.toggle("selected", checked);
    }
  }

  function updateCaseCount() {
    const visible = visibleCases().length;
    $("#case-selected-count").textContent = `已选 ${state.selectedCases.size} · 可见 ${visible}`;
  }

  function renderCasePicker() {
    const container = $("#case-picker");
    if (!container) return;
    const coding = isCodingSuite();
    const all = visibleCases();
    const filter = state.caseFilter.toLowerCase();
    const cases = all.filter((item) => {
      if (!filter) return true;
      const fields = [
        item.id,
        item.title,
        item.description,
        item.level,
        item.category,
        item.language,
        item.complexity?.level,
      ];
      return fields.filter(Boolean).join(" ").toLowerCase().includes(filter);
    });
    renderComplexitySummary(all, cases.length);
    if (!coding && !clawLevelList().length) {
      container.innerHTML = `<div class="empty-state"><p>请先在上方填写档位（general / multi_turn / multimodal）。</p></div>`;
      return;
    }
    if (!cases.length) {
      container.innerHTML = `<div class="empty-state"><p>${
        coding ? "没有匹配的用例。" : "当前档位没有匹配的用例。"
      }</p></div>`;
      return;
    }
    container.innerHTML = cases
      .map((item) => {
        const checked = state.selectedCases.has(item.id);
        const idText = coding ? item.id : shortCaseId(item.id);
        const meta = [];
        if (!coding) {
          if (item.level) meta.push(item.level);
          if (item.category) meta.push(item.category);
          if (item.language) meta.push(item.language);
          const fixtures = Number(item.metrics?.fixtures || 0);
          if (fixtures) meta.push(`${fixtures} 个附件`);
        }
        return `
          <label class="case-option ${checked ? "selected" : ""}">
            <input type="checkbox" data-case-id="${esc(item.id)}" ${checked ? "checked" : ""}>
            <span class="case-id" title="${esc(item.id)}">#${esc(idText)}</span>
            <span class="case-copy">
              <strong>${esc(item.title || "未命名用例")}${complexityBadge(item)}</strong>
              ${meta.length ? `<span class="case-meta">${esc(meta.join(" · "))}</span>` : ""}
              <small>${esc(item.description || "暂无描述")}</small>
            </span>
          </label>`;
      })
      .join("");
  }

  async function loadCatalog() {
    try {
      const catalog = await api("/api/v1/catalog");
      state.catalog = catalog;
      const suites = Array.isArray(catalog.suites) ? catalog.suites : [];
      state.suites = suites;
      if (!suites.length) throw new Error("服务端没有可用的测试套件");

      const suiteSelect = $("#bench-suite");
      suiteSelect.replaceChildren();
      for (const suite of suites) {
        const option = document.createElement("option");
        option.value = suite.id;
        option.textContent = suite.name || suite.id;
        suiteSelect.appendChild(option);
      }

      const platformSelect = $("#bench-platform");
      platformSelect.replaceChildren();
      for (const platform of catalog.platforms || []) {
        const option = document.createElement("option");
        option.value = platform.id;
        option.textContent = platform.name || platform.id;
        option.dataset.url = platform.provider_url || "";
        option.dataset.description = platform.description || "";
        option.dataset.pathPrefix = platform.path_prefix || "";
        platformSelect.appendChild(option);
      }

      applySuite("coding");
    } catch (error) {
      if (error.status !== 401) toast(`加载用例目录失败：${error.message}`, "error");
      $("#case-picker").innerHTML = `<div class="empty-state"><p>${esc(error.message)}</p></div>`;
    }
  }

  function setFormValue(name, value) {
    const input = $("#task-form").elements.namedItem(name);
    if (input && value !== undefined && value !== null) input.value = value;
  }

  function setFormChecked(name, value) {
    const input = $("#task-form").elements.namedItem(name);
    if (input && value !== undefined && value !== null) input.checked = Boolean(value);
  }

  function applySuite(suiteId) {
    const suites = Array.isArray(state.suites) ? state.suites : [];
    const suite = suites.find((item) => item.id === suiteId) || suites[0];
    if (!suite) return;
    state.suite = suite;
    state.cases = Array.isArray(suite.cases) ? suite.cases : [];
    const coding = suite.id === "coding";
    const defaults = suite.defaults || {};

    $("#bench-suite").value = suite.id;
    $("#suite-hint").textContent = suite.description || "";
    $("#coding-tasks-field").classList.toggle("hidden", !coding);
    $("#coding-cases-block").classList.remove("hidden");
    $("#coding-phase-field").classList.toggle("hidden", !coding);
    $("#claw-levels-field").classList.toggle("hidden", coding);
    $("#claw-fields").classList.toggle("hidden", coding);
    $("#case-picker-title-label").textContent = coding
      ? "用例说明（按编号升序）"
      : "用例列表（按档位过滤，按编号升序）";
    state.caseFilter = "";
    $("#case-search").value = "";

    if (coding) {
      const phaseSelect = $("#bench-phase");
      const phases = Array.isArray(suite.phases) ? suite.phases : [];
      phaseSelect.replaceChildren();
      for (const phase of phases) {
        const option = document.createElement("option");
        option.value = phase.id;
        option.textContent = phase.name || phase.id;
        option.title = phase.description || "";
        phaseSelect.appendChild(option);
      }
      if (!phases.length) {
        ["dev", "debug", "eval", "all"].forEach((id) => {
          const option = document.createElement("option");
          option.value = id;
          option.textContent = id.toUpperCase();
          phaseSelect.appendChild(option);
        });
      }
      phaseSelect.value = defaults.phase || "dev";
      $("#bench-tasks").value = "1";
      applyCaseSelection(["1"]);
      renderCasePicker();
      $("#repeat-hint").textContent =
        `上限 ${state.meta?.limits?.max_repeat_per_task ?? 20}；总执行次数 = 用例数 × repeat`;
    } else {
      setFormValue("claw_levels", defaults.levels ?? "general");
      setFormValue("claw_limit", defaults.limit ?? 1);
      setFormValue("claw_skip", "");
      setFormValue("claw_ids", "");
      const levelInfo = (Array.isArray(suite.levels) ? suite.levels : [])
        .map((item) => {
          const count = Number(item.case_count);
          return Number.isFinite(count) && count > 0 ? `${item.id} ${count}` : item.id;
        })
        .join(" · ");
      if (levelInfo) {
        $("#claw-levels-hint").textContent = `${levelInfo}；用例按编号升序`;
      }
      setFormValue("claw_dataset_dir", defaults.dataset_dir || "claw-eval");
      setFormValue("claw_workspace", defaults.workspace || "codex_workspace");
      setFormValue("claw_fixtures_source", defaults.fixtures_source || "claw-eval");
      setFormValue("claw_approval_mode", defaults.approval_mode || "never");
      setFormValue("claw_gap_sec", defaults.gap_sec ?? 1);
      setFormValue("claw_warmup", defaults.warmup ?? 0);
      setFormValue("claw_purge_keep", "");
      setFormChecked("claw_purge_workspace", defaults.purge_workspace ?? true);
      setFormChecked("claw_purge_between_samples", defaults.purge_between_samples ?? true);
      setFormChecked("claw_purge_each_rep", defaults.purge_each_rep ?? false);
      setFormChecked("claw_restore_fixtures", defaults.restore_fixtures ?? true);
      state.selectedCases = new Set();
      updateCaseCheckboxes();
      updateCaseCount();
      updateCaseHint();
      renderCasePicker();
      $("#repeat-hint").textContent =
        `上限 ${state.meta?.limits?.max_repeat_per_task ?? 20}；总执行次数 = 样本数 × repeat`;
    }

    setFormValue("bench_repeat", defaults.repeat ?? 1);
    setModelValue(
      defaults.model || (coding ? "glm-5.3" : "deepseek-ai/DeepSeek-V4.1-Flash"),
    );
    if (defaults.platform) $("#bench-platform").value = defaults.platform;
    applyPlatformDefaults(true);
  }

  function currentPlatform() {
    const select = $("#bench-platform");
    return select.options[select.selectedIndex] || null;
  }

  function applyPlatformDefaults(force) {
    const option = currentPlatform();
    if (!option) return;
    const urlInput = $("#bench-provider-url");
    if (force || !urlInput.value) urlInput.value = option.dataset.url || "";
    updateProviderUrlHint();
  }

  function updateProviderUrlHint() {
    const option = currentPlatform();
    const hint = $("#provider-url-hint");
    if (!option) return;
    const description = option.dataset.description || "";
    const prefix = option.dataset.pathPrefix || "";
    hint.textContent = [description, prefix ? `路径前缀 ${prefix}` : null, "可覆盖为私有网关"]
      .filter(Boolean)
      .join(" · ");
  }

  // ---------------------------------------------------------- model names

  function modelSelect() {
    return $("#bench-model");
  }

  function setModelValue(value) {
    const select = modelSelect();
    if (!select) return;
    const name = String(value || "").trim();
    if (!name) {
      select.value = "";
      return;
    }
    let option = Array.from(select.options).find((item) => item.value === name);
    if (!option) {
      option = document.createElement("option");
      option.value = name;
      option.textContent = `${name}（当前）`;
      option.dataset.current = "1";
      select.appendChild(option);
    }
    select.value = name;
  }

  function renderModelOptions(preferred) {
    const select = modelSelect();
    if (!select) return;
    const wanted = preferred === undefined ? select.value : preferred;
    select.replaceChildren();

    const customNames = new Set(state.models.map((item) => item.name));
    const recommended = state.recommendedModels.filter((name) => !customNames.has(name));
    const credentialNames = [];
    const seen = new Set([...customNames, ...recommended]);
    for (const item of state.credentials) {
      const name = String(item.model || "").trim();
      if (!name || seen.has(name)) continue;
      seen.add(name);
      credentialNames.push(name);
    }

    const addGroup = (label, names, dataset = {}) => {
      if (!names.length) return;
      const group = document.createElement("optgroup");
      group.label = label;
      for (const name of names) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        Object.assign(option.dataset, dataset);
        group.appendChild(option);
      }
      select.appendChild(group);
    };

    addGroup("我的模型", state.models.map((item) => item.name));
    addGroup("推荐模型", recommended);
    addGroup("已保存配置", credentialNames);

    const all = [...seen];
    if (!all.length) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "暂无模型，请添加";
      option.disabled = true;
      select.appendChild(option);
    }
    if (wanted && !all.includes(wanted)) {
      setModelValue(wanted);
      return;
    }
    select.value = all.includes(wanted) ? wanted : all[0] || "";
  }

  async function loadModelNames() {
    if (state.loadingModels) return;
    state.loadingModels = true;
    try {
      const result = await api("/api/v1/models");
      state.models = Array.isArray(result.items) ? result.items : [];
      state.recommendedModels = Array.isArray(result.recommended)
        ? result.recommended
        : [];
      renderModelOptions();
    } catch (error) {
      if (error.status !== 401) toast(`加载模型列表失败：${error.message}`, "error");
    } finally {
      state.loadingModels = false;
    }
  }

  async function addModelName(button) {
    if (button?.disabled) return;
    const input = $("#new-model-input");
    const name = input.value.trim();
    if (!name) {
      toast("请填写模型名称", "error");
      input.focus();
      return;
    }
    if (/[\u0000-\u001f]/.test(name)) {
      toast("模型名称不能包含控制字符", "error");
      input.focus();
      return;
    }
    if (state.models.some((item) => item.name === name)) {
      toast("该模型已在列表中", "error");
      setModelValue(name);
      return;
    }
    if (state.recommendedModels.includes(name)) {
      toast("该模型已在推荐列表中", "error");
      setModelValue(name);
      return;
    }
    setBusy(button, true, "添加中…");
    try {
      const created = await api("/api/v1/models", {
        method: "POST",
        body: { name },
      });
      input.value = "";
      toast(`模型已添加：${created.name}`, "success");
      await loadModelNames();
      setModelValue(created.name);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  async function deleteModelName(button) {
    if (button?.disabled) return;
    const name = modelSelect().value.trim();
    const item = state.models.find((row) => row.name === name);
    if (!item) {
      if (state.recommendedModels.includes(name)) {
        toast("推荐模型不可删除", "error");
      } else if (name) {
        toast("该模型来自已保存配置或当前输入，不在可删除列表中", "error");
      } else {
        toast("请先选择一个模型", "error");
      }
      return;
    }
    if (!window.confirm(`删除模型名称“${name}”？已保存的供应商配置不受影响。`)) return;
    setBusy(button, true, "删除中…");
    try {
      await api(`/api/v1/models/${item.id}`, { method: "DELETE" });
      toast(`模型已删除：${name}`, "success");
      await loadModelNames();
      renderModelOptions(state.recommendedModels[0] || "");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  // ---------------------------------------------------------- credentials

  function platformId() {
    return $("#bench-platform").value || "huawei";
  }

  async function loadCredentials() {
    if (state.loadingCredentials) return;
    state.loadingCredentials = true;
    try {
      const result = await api("/api/v1/credentials");
      state.credentials = Array.isArray(result.items) ? result.items : [];
      renderCredentialSelect();
      renderCredentialManager();
      renderAdminProviders();
      renderModelOptions();
    } catch (error) {
      if (error.status !== 401) toast(`加载凭证失败：${error.message}`, "error");
    } finally {
      state.loadingCredentials = false;
    }
  }

  function credentialLabel(item) {
    const used = item.last_used_at ? `最近 ${formatTime(item.last_used_at, false)}` : "未使用";
    const model = item.model ? ` · ${item.model}` : "";
    return `${item.label} · ${item.platform}${model} · ${item.key_mask} (${item.key_length} 字符) · ${used}`;
  }

  function selectedCredential() {
    const id = $("#credential-select").value;
    return state.credentials.find((item) => item.id === id) || null;
  }

  function clearMismatchedCredential() {
    const credential = selectedCredential();
    if (credential && credential.platform !== platformId()) {
      $("#credential-select").value = "";
      toggleNewKeyBlock();
    }
  }

  function applyCredentialSelection(credentialId) {
    const select = $("#credential-select");
    const known = state.credentials.some((item) => item.id === credentialId);
    select.value = known ? credentialId : "";
    toggleNewKeyBlock();
    const credential = known
      ? state.credentials.find((item) => item.id === credentialId)
      : null;
    if (!credential) return;
    if ($("#bench-platform").value !== credential.platform) {
      $("#bench-platform").value = credential.platform;
      applyPlatformDefaults(true);
    }
    if (credential.model) setModelValue(credential.model);
    if (credential.base_url) $("#bench-provider-url").value = credential.base_url;
    updateProviderUrlHint();
  }

  function renderCredentialSelect() {
    const select = $("#credential-select");
    const current = select.value;
    const items = state.credentials;
    select.replaceChildren();
    const fresh = document.createElement("option");
    fresh.value = "";
    fresh.textContent = "使用新 API Key（不保存配置）";
    select.appendChild(fresh);
    for (const item of items) {
      const option = document.createElement("option");
      option.value = item.id;
      option.textContent = credentialLabel(item);
      select.appendChild(option);
    }
    select.value = items.some((item) => item.id === current) ? current : "";
    const hint = $("#credential-hint");
    if (!items.length) {
      hint.textContent = "暂无已保存配置；填写新 Key 和配置名称后可添加。";
    } else {
      hint.textContent = `共 ${items.length} 个已保存配置，选择后会自动带出平台、模型和 URL；明文不会返回前端。`;
    }
    toggleNewKeyBlock();
  }

  function toggleNewKeyBlock() {
    const selected = Boolean($("#credential-select").value);
    $("#new-key-block").classList.toggle("hidden", selected);
    if (selected) $("#api-key-input").value = "";
  }

  function renderCredentialManager() {
    const container = $("#credential-list");
    $("#credential-count").textContent = String(state.credentials.length);
    if (!state.credentials.length) {
      container.innerHTML = `<p class="muted small">暂无已保存配置。填写新 Key、配置名称和测试平台等信息后点击“保存供应商配置”即可复用。</p>`;
      return;
    }
    container.innerHTML = state.credentials
      .map(
        (item) => `
        <div class="credential-item">
          <div class="credential-copy">
            <strong>${esc(item.label)}</strong>
            <span class="chip">${esc(item.platform)}</span>
            ${item.model ? `<span class="chip muted-chip">${esc(item.model)}</span>` : ""}
            <span class="chip muted-chip">${esc(item.key_mask)} · ${esc(item.key_length)} 字符</span>
            <small>${item.last_used_at ? `最近使用 ${esc(formatTime(item.last_used_at, false))}` : "尚未使用"} · 创建 ${esc(formatTime(item.created_at, false))}</small>
            ${item.base_url ? `<small class="mono">${esc(item.base_url)}</small>` : ""}
          </div>
          <div class="credential-actions">
            <button class="btn tiny ghost" type="button" data-credential-use="${esc(item.id)}">使用</button>
            <button class="btn tiny ghost danger-text" type="button" data-credential-delete="${esc(item.id)}">删除</button>
          </div>
        </div>`,
      )
      .join("");
  }

  async function addCredential(button) {
    if (button?.disabled) return;
    const label = $("#credential-label").value.trim();
    const apiKey = $("#api-key-input").value.trim();
    const platform = platformId();
    const model = $("#bench-model").value.trim();
    const baseUrl = $("#bench-provider-url").value.trim();
    if (!label) {
      toast("请填写配置名称", "error");
      $("#credential-label").focus();
      return;
    }
    if (!apiKey) {
      toast("请填写新 API Key", "error");
      $("#api-key-input").focus();
      return;
    }
    if (!model) {
      toast("请填写模型名称", "error");
      $("#bench-model").focus();
      return;
    }
    if (!/^https?:\/\//i.test(baseUrl)) {
      toast("供应商 URL 必须以 http:// 或 https:// 开头", "error");
      $("#bench-provider-url").focus();
      return;
    }
    setBusy(button, true, "保存中…");
    try {
      const created = await api("/api/v1/credentials", {
        method: "POST",
        body: { label, platform, model, base_url: baseUrl, api_key: apiKey },
      });
      $("#credential-label").value = "";
      $("#api-key-input").value = "";
      toast(`供应商配置已保存：${created.label}`, "success");
      await loadCredentials();
      applyCredentialSelection(created.id);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  function renderAdminProviders() {
    const container = $("#admin-provider-list");
    if (!container) return;
    if (!state.credentials.length) {
      container.innerHTML = `<p class="muted small">暂无已保存配置。使用上方表单添加测试平台、模型、供应商 URL 和 API Key。</p>`;
      return;
    }
    container.innerHTML = state.credentials
      .map(
        (item) => `
        <div class="credential-item">
          <div class="credential-copy">
            <strong>${esc(item.label)}</strong>
            <span class="chip">${esc(item.platform)}</span>
            ${item.model ? `<span class="chip muted-chip">${esc(item.model)}</span>` : ""}
            <span class="chip muted-chip">${esc(item.key_mask)} · ${esc(item.key_length)} 字符</span>
            <small>${item.last_used_at ? `最近使用 ${esc(formatTime(item.last_used_at, false))}` : "尚未使用"} · 创建 ${esc(formatTime(item.created_at, false))}</small>
            ${item.base_url ? `<small class="mono">${esc(item.base_url)}</small>` : ""}
          </div>
          <div class="credential-actions">
            <button class="btn tiny ghost danger-text" type="button" data-admin-credential-delete="${esc(item.id)}">删除</button>
          </div>
        </div>`,
      )
      .join("");
  }

  async function adminAddProvider(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const platform = String(data.get("platform") || "").trim();
    const model = String(data.get("model") || "").trim();
    const baseUrl = String(data.get("base_url") || "").trim();
    const label = String(data.get("label") || "").trim();
    const apiKey = String(data.get("api_key") || "").trim();
    if (!label) {
      toast("请填写配置名称", "error");
      return;
    }
    if (!model) {
      toast("请填写模型名称", "error");
      return;
    }
    if (!/^https?:\/\//i.test(baseUrl)) {
      toast("供应商 URL 必须以 http:// 或 https:// 开头", "error");
      return;
    }
    if (!apiKey) {
      toast("请填写 API Key", "error");
      return;
    }
    const submit = form.querySelector("button[type=submit]");
    setBusy(submit, true, "保存中…");
    try {
      const created = await api("/api/v1/credentials", {
        method: "POST",
        body: { label, platform, model, base_url: baseUrl, api_key: apiKey },
      });
      form.reset();
      toast(`配置已添加：${created.label}`, "success");
      await loadCredentials();
      renderAdminProviders();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(submit, false);
    }
  }

  async function deleteCredential(credentialId, button) {
    if (!window.confirm("删除后无法恢复，已提交任务不受影响。确认删除该供应商配置？")) return;
    setBusy(button, true, "删除中…");
    try {
      await api(`/api/v1/credentials/${encodeURIComponent(credentialId)}`, { method: "DELETE" });
      toast("配置已删除", "success");
      await loadCredentials();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  // ------------------------------------------------------------- help tips

  function bindHelpTips() {
    const tip = $("#help-tip");
    let active = null;
    const hide = () => {
      if (active) active.removeAttribute("aria-describedby");
      active = null;
      tip.hidden = true;
    };
    const show = (trigger) => {
      const text = trigger.dataset.help;
      if (!text) return;
      active = trigger;
      trigger.setAttribute("aria-describedby", "help-tip");
      tip.textContent = text;
      tip.hidden = false;
      tip.style.visibility = "hidden";
      const width = Math.min(340, window.innerWidth - 24);
      tip.style.width = `${width}px`;
      tip.style.left = "0px";
      tip.style.top = "0px";
      const rect = trigger.getBoundingClientRect();
      const box = tip.getBoundingClientRect();
      let left = rect.left + rect.width / 2 - width / 2;
      left = Math.max(12, Math.min(left, window.innerWidth - width - 12));
      let top = rect.bottom + 10;
      if (top + box.height > window.innerHeight - 12) top = Math.max(12, rect.top - box.height - 10);
      tip.style.left = `${left}px`;
      tip.style.top = `${top}px`;
      tip.style.visibility = "";
    };
    document.addEventListener("pointerover", (event) => {
      const trigger = event.target.closest(".help-trigger");
      if (trigger) show(trigger);
    });
    document.addEventListener("pointerout", (event) => {
      const trigger = event.target.closest(".help-trigger");
      if (trigger && !trigger.contains(event.relatedTarget)) hide();
    });
    document.addEventListener("focusin", (event) => {
      const trigger = event.target.closest(".help-trigger");
      if (trigger) show(trigger);
    });
    document.addEventListener("focusout", (event) => {
      if (event.target.closest(".help-trigger")) hide();
    });
    document.addEventListener("click", (event) => {
      const trigger = event.target.closest(".help-trigger");
      if (trigger) {
        event.preventDefault();
        show(trigger);
      } else if (!event.target.closest("#help-tip")) {
        hide();
      }
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") hide();
    });
    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
  }

  function addEnvRow(name = "", value = "", secret = false) {
    const rows = $("#env-rows");
    const row = document.createElement("div");
    row.className = "env-row";

    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.placeholder = "NAME";
    nameInput.value = name;
    nameInput.setAttribute("aria-label", "环境变量名");
    nameInput.maxLength = 128;
    nameInput.className = "env-name";

    const valueInput = document.createElement("input");
    valueInput.type = "text";
    valueInput.placeholder = "value";
    valueInput.value = value;
    valueInput.setAttribute("aria-label", "环境变量值");
    valueInput.maxLength = 8192;
    valueInput.className = "env-value";

    const label = document.createElement("label");
    label.className = "check";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = secret;
    checkbox.className = "env-secret";
    checkbox.title = "以 Secret 注入，不写入任务详情";
    valueInput.type = secret ? "password" : "text";
    checkbox.addEventListener("change", () => {
      valueInput.type = checkbox.checked ? "password" : "text";
    });
    label.appendChild(checkbox);
    const labelText = document.createElement("span");
    labelText.textContent = "secret";
    label.appendChild(labelText);

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "btn ghost icon";
    remove.title = "移除变量";
    remove.setAttribute("aria-label", "移除变量");
    remove.textContent = "✕";
    remove.addEventListener("click", () => {
      row.remove();
      updateEnvCount();
    });

    row.append(nameInput, valueInput, label, remove);
    rows.appendChild(row);
    updateEnvCount();
    nameInput.focus();
  }

  function updateEnvCount() {
    const count = $$("#env-rows .env-row").length;
    $("#env-count").textContent = String(count);
  }

  function collectEnv() {
    const result = [];
    const seen = new Set();
    for (const row of $$("#env-rows .env-row")) {
      const name = $(".env-name", row).value.trim();
      const value = $(".env-value", row).value;
      const secret = $(".env-secret", row).checked;
      if (!name && !value) continue;
      if (!name) throw new Error("环境变量缺少名称");
      if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) {
        throw new Error(`环境变量名不合法：${name}`);
      }
      if (seen.has(name)) throw new Error(`环境变量重复：${name}`);
      seen.add(name);
      result.push({ name, value, secret });
    }
    return result;
  }

  function numberOrUndefined(value) {
    const trimmed = String(value ?? "").trim();
    if (!trimmed) return undefined;
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) ? parsed : undefined;
  }

  async function submitTask(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const submit = $("#submit-task-btn");
    const errorNode = $("#task-error");
    errorNode.hidden = true;
    errorNode.textContent = "";

    try {
      const data = new FormData(form);
      const name = String(data.get("name") || "").trim();
      if (!name) throw new Error("请填写任务名称");

      // Runner image is admin-managed; "default" resolves to the live
      // admin-configured image at submit time so users always get the latest.
      const image = "default";

      const suite = state.suite ? state.suite.id : String(data.get("bench_suite") || "coding");
      if (!suite) throw new Error("测试套件尚未加载完成，请稍后重试");

      const platform = String(data.get("bench_platform") || "").trim();
      if (!platform) throw new Error("请选择测试平台");
      const model = String(data.get("bench_model") || "").trim();
      if (!model) throw new Error("请填写模型名称");
      const providerUrl = String(data.get("bench_provider_url") || "").trim();
      if (!/^https?:\/\//i.test(providerUrl)) {
        throw new Error("供应商 URL 必须以 http:// 或 https:// 开头");
      }
      const repeat = Number(data.get("bench_repeat") || 1);
      const maxRepeat = state.meta?.limits?.max_repeat_per_task ?? 20;
      if (!Number.isInteger(repeat) || repeat < 1 || repeat > maxRepeat) {
        throw new Error(`repeat 必须是 1-${maxRepeat} 的整数`);
      }

      const benchmark = {
        suite,
        repeat,
        platform,
        provider_url: providerUrl,
        model,
      };

      if (suite === "coding") {
        if (!state.cases.length) throw new Error("用例目录尚未加载完成，请稍后重试");
        const parsed = parseTaskIds($("#bench-tasks").value);
        if (parsed.invalid.length) throw new Error(`任务编号格式无效：${parsed.invalid.join("、")}`);
        const known = knownCaseIds();
        const unknown = Array.from(parsed.ids).filter((id) => !known.has(id));
        if (unknown.length) throw new Error(`任务编号不存在：${unknown.join("、")}`);
        if (!parsed.ids.size) throw new Error("请至少选择 1 个用例");
        benchmark.tasks = compressTaskIds(Array.from(parsed.ids));
        benchmark.phase = String(data.get("bench_phase") || "dev");
      } else if (suite === "claw") {
        const levels = String(data.get("claw_levels") || "").trim();
        const ids = String(data.get("claw_ids") || "").trim();
        if (!levels && !ids) throw new Error("Claw 测试必须填写档位 levels 或样本 IDS");
        if (levels) benchmark.levels = levels;
        if (ids) benchmark.ids = ids;

        const limitRaw = String(data.get("claw_limit") || "").trim();
        if (limitRaw) {
          const limit = Number(limitRaw);
          if (!Number.isInteger(limit) || limit < 1) throw new Error("limit 必须是正整数");
          benchmark.limit = limit;
        }
        const skipRaw = String(data.get("claw_skip") || "").trim();
        if (skipRaw) {
          const skip = Number(skipRaw);
          if (!Number.isInteger(skip) || skip < 0) throw new Error("skip 必须是非负整数");
          benchmark.skip = skip;
        }
        if (ids) {
          const levelSet = new Set(
            levels
              .split(/[,，\s]+/)
              .map((item) => item.trim().toLowerCase())
              .filter(Boolean),
          );
          const known = new Map(state.cases.map((item) => [String(item.id), item]));
          const selectedCases = [];
          const levelMismatch = [];
          for (const token of ids.split(/[,，]/).map((item) => item.trim()).filter(Boolean)) {
            const item = known.get(token);
            if (!item) continue; // 数字序号/区间由 runner 解析
            selectedCases.push(item);
            if (levelSet.size && !levelSet.has(String(item.level || "").toLowerCase())) {
              levelMismatch.push(item.id);
            }
          }
          if (levelMismatch.length) {
            throw new Error(
              `样本 ${levelMismatch.slice(0, 3).join("、")}${
                levelMismatch.length > 3 ? " 等" : ""
              } 不属于档位 ${levels}；请调整 levels 或取消勾选`,
            );
          }
          const limit = benchmark.limit;
          const skip = benchmark.skip || 0;
          if (limit) {
            const clipped = selectedCases.filter(
              (item) =>
                Number.isInteger(Number(item.index)) &&
                (Number(item.index) <= skip || Number(item.index) > skip + limit),
            );
            if (clipped.length) {
              const sample = clipped[0];
              throw new Error(
                `用例 ${sample.id} 是档位内第 ${sample.index} 条，当前 skip=${skip}、limit=${limit} 会在 IDS 过滤前截断；请清空 limit 或调整 skip/limit`,
              );
            }
          }
        }
        const gapRaw = String(data.get("claw_gap_sec") || "").trim();
        if (gapRaw) {
          const gap = Number(gapRaw);
          if (!Number.isFinite(gap) || gap < 0) throw new Error("gap-sec 必须是非负数");
          benchmark.gap_sec = gap;
        }
        const warmupRaw = String(data.get("claw_warmup") || "").trim();
        if (warmupRaw) {
          const warmup = Number(warmupRaw);
          if (!Number.isInteger(warmup) || warmup < 0) throw new Error("warmup 必须是非负整数");
          benchmark.warmup = warmup;
        }
        const datasetDir = String(data.get("claw_dataset_dir") || "").trim();
        if (datasetDir) benchmark.dataset_dir = datasetDir;
        const workspace = String(data.get("claw_workspace") || "").trim();
        if (workspace) benchmark.workspace = workspace;
        const fixturesSource = String(data.get("claw_fixtures_source") || "").trim();
        if (fixturesSource) benchmark.fixtures_source = fixturesSource;
        const purgeKeep = String(data.get("claw_purge_keep") || "").trim();
        if (purgeKeep) benchmark.purge_keep = purgeKeep;
        benchmark.approval_mode = String(data.get("claw_approval_mode") || "never");
        benchmark.purge_workspace = data.get("claw_purge_workspace") === "on";
        benchmark.purge_between_samples = data.get("claw_purge_between_samples") === "on";
        benchmark.purge_each_rep = data.get("claw_purge_each_rep") === "on";
        benchmark.restore_fixtures = data.get("claw_restore_fixtures") === "on";
      } else {
        throw new Error(`不支持的测试套件：${suite}`);
      }

      const env = collectEnv();
      const admin = isAdmin();
      const runner = { benchmark };
      if (admin) {
        runner.switch_delay_seconds =
          numberOrUndefined(data.get("switch_delay_seconds")) ?? 30;
        runner.watchtower_enabled = data.get("watchtower_enabled") === "on";
      }

      const credentialId = String(data.get("credential_id") || "").trim();
      if (credentialId) {
        runner.credential_id = credentialId;
      } else {
        const apiKey = String(data.get("api_key") || "").trim();
        if (!apiKey) throw new Error("请填写 API Key，或选择一个已保存配置");
        runner.api_key = apiKey;
      }

      const resources = {};
      if (admin) {
        for (const key of ["cpu_request", "cpu_limit", "memory_request", "memory_limit"]) {
          const value = String(data.get(key) || "").trim();
          if (value) resources[key] = value;
        }
      }

      const payload = { name, image, runner, env };
      if (admin) {
        payload.resources = resources;
        const timeout = numberOrUndefined(data.get("timeout_seconds"));
        if (timeout !== undefined) payload.timeout_seconds = timeout;
        const backoff = numberOrUndefined(data.get("backoff_limit"));
        if (backoff !== undefined) payload.backoff_limit = backoff;
        const ttl = numberOrUndefined(data.get("ttl_seconds_after_finished"));
        if (ttl !== undefined) payload.ttl_seconds_after_finished = ttl;
      }

      setBusy(submit, true, "提交中…");
      const task = await api("/api/v1/tasks", { method: "POST", body: payload });
      toast(`任务已提交：${task.job_name}`, "success");
      form.elements.namedItem("name").value = "";
      form.elements.namedItem("api_key").value = "";
      await loadCredentials();
      await refreshTasks({ silent: true });
      await openDetail(task.id);
    } catch (error) {
      if (error instanceof ApiError || error instanceof Error) {
        errorNode.textContent = error.message;
        errorNode.hidden = false;
      }
    } finally {
      setBusy(submit, false);
    }
  }

  // ------------------------------------------------------------------ detail

  function bindDetail() {
    const dialog = $("#detail-dialog");
    $("#detail-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
    dialog.addEventListener("close", () => {
      stopDetailTimers();
      state.detailId = null;
      state.detailTask = null;
    });

    $("#logs-refresh-btn").addEventListener("click", () => loadLogs());
    $("#logs-tail").addEventListener("change", () => loadLogs());
    $("#logs-autorefresh").addEventListener("change", (event) => {
      if (event.target.checked) {
        loadLogs();
        startLogsTimer();
      } else {
        stopLogsTimer();
      }
    });
    $("#detail-cancel-btn").addEventListener("click", async () => {
      if (!state.detailTask) return;
      await cancelTask(state.detailTask.id, $("#detail-cancel-btn"));
    });
    $("#detail-artifact-btn").addEventListener("click", async () => {
      if (!state.detailTask) return;
      await downloadTaskArtifact(state.detailTask.id, $("#detail-artifact-btn"));
    });
    $("#detail-delete-btn").addEventListener("click", async () => {
      if (!state.detailTask) return;
      await deleteTask(state.detailTask.id, $("#detail-delete-btn"));
    });
  }

  async function openDetail(taskId) {
    state.detailId = taskId;
    const dialog = $("#detail-dialog");
    if (!dialog.open) dialog.showModal();
    $("#detail-logs").textContent = "正在加载日志…";
    await refreshDetail();
    startDetailPolling();
    if ($("#logs-autorefresh").checked) {
      await loadLogs();
      startLogsTimer();
    }
  }

  function startDetailPolling() {
    if (state.detailTimer) window.clearInterval(state.detailTimer);
    state.detailTimer = window.setInterval(() => {
      if (!document.hidden && state.detailId) refreshDetail();
    }, POLL_MS);
  }

  function startLogsTimer() {
    stopLogsTimer();
    state.logsTimer = window.setInterval(() => {
      if (!document.hidden && state.detailId && $("#logs-autorefresh").checked) loadLogs(true);
    }, POLL_MS + 3000);
  }

  function stopLogsTimer() {
    if (state.logsTimer) window.clearInterval(state.logsTimer);
    state.logsTimer = null;
  }

  function stopDetailTimers() {
    if (state.detailTimer) window.clearInterval(state.detailTimer);
    state.detailTimer = null;
    stopLogsTimer();
  }

  async function refreshDetail() {
    if (!state.detailId) return;
    try {
      const task = await api(`/api/v1/tasks/${encodeURIComponent(state.detailId)}`);
      state.detailTask = task;
      renderDetail(task);
    } catch (error) {
      if (error.status === 404) {
        closeDetail();
        toast("任务不存在或已被删除", "error");
      } else if (error.status !== 401) {
        toast(error.message, "error");
      }
    }
  }

  function renderDetail(task) {
    const spec = task.spec || {};
    const runner = spec.runner || {};
    $("#detail-name").textContent = task.name;
    $("#detail-status").className = `status-badge ${statusClass(task.status)}`;
    $("#detail-status").textContent = task.status;
    $("#detail-status").title = STATUS_LABELS[task.status] || task.status;
    $("#detail-cancel-btn").classList.toggle("hidden", TERMINAL.has(task.status));
    const artifactBtn = $("#detail-artifact-btn");
    artifactBtn.classList.toggle("hidden", !task.artifact_available);
    const artifactSize = formatBytes(task.artifact_size);
    artifactBtn.title = task.artifact_available
      ? `下载 Watchtower 日志压缩包${artifactSize ? `（${artifactSize}）` : ""}`
      : "该任务没有可下载的日志压缩包";
    artifactBtn.textContent = artifactAvailableLabel(artifactSize);
    $("#detail-message").textContent = task.message || "—";
    $("#detail-id").textContent = task.id;
    $("#detail-job").textContent = task.job_name;
    $("#detail-image").textContent = task.image;
    $("#detail-namespace").textContent = task.namespace;
    $("#detail-created").textContent = formatTime(task.created_at);
    $("#detail-started").textContent = formatTime(task.started_at);
    $("#detail-finished").textContent = formatTime(task.finished_at);
    $("#detail-owner").textContent = task.user_id;
    $("#detail-synced").textContent = `已刷新 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;

    const benchmark = runner.benchmark || null;
    if (benchmark && benchmark.suite === "claw") {
      const chips = [];
      if (benchmark.levels) chips.push(`<span class="chip">levels: ${esc(benchmark.levels)}</span>`);
      if (benchmark.ids) chips.push(`<span class="chip">ids: ${esc(benchmark.ids)}</span>`);
      if (benchmark.limit) chips.push(`<span class="chip">limit: ${esc(benchmark.limit)}</span>`);
      if (benchmark.skip) chips.push(`<span class="chip">skip: ${esc(benchmark.skip)}</span>`);
      $("#detail-cases").innerHTML = chips.length
        ? chips.join("")
        : '<span class="muted small">未指定 Claw 样本选择</span>';
    } else {
      const cases = Array.isArray(runner.test_cases) ? runner.test_cases : [];
      const shown = cases.slice(0, 14);
      const chips = shown.map((item) => `<span class="chip">${esc(item)}</span>`);
      if (cases.length > shown.length) chips.push(`<span class="chip more">+${cases.length - shown.length}</span>`);
      $("#detail-cases").innerHTML = chips.length
        ? chips.join("")
        : '<span class="muted small">未指定 test case（镜像可使用内置用例）</span>';
    }

    const bits = [];
    if (benchmark) {
      if (benchmark.suite !== "claw") {
        bits.push(
          `bench=coding ${benchmark.tasks || "?"} ×${benchmark.repeat ?? 1} ${benchmark.phase || "dev"}`,
        );
      } else {
        bits.push(
          `bench=claw ${benchmark.levels || benchmark.ids || "?"} ×${benchmark.repeat ?? 1}`,
        );
        if (benchmark.limit !== undefined && benchmark.limit !== null) bits.push(`limit=${benchmark.limit}`);
        if (benchmark.skip) bits.push(`skip=${benchmark.skip}`);
        if (benchmark.approval_mode) bits.push(`approval=${benchmark.approval_mode}`);
        if (benchmark.gap_sec !== undefined && benchmark.gap_sec !== null) bits.push(`gap=${benchmark.gap_sec}s`);
        if (benchmark.workspace) bits.push(`workspace=${benchmark.workspace}`);
        if (benchmark.fixtures_source) bits.push(`fixtures=${benchmark.fixtures_source}`);
        if (benchmark.restore_fixtures === false) bits.push("restore-fixtures=off");
      }
      bits.push(`platform=${benchmark.platform || "?"}`);
      if (benchmark.provider_url) bits.push(`provider=${benchmark.provider_url}`);
    }
    if (runner.model) bits.push(`model=${runner.model}`);
    if (runner.api_base) bits.push(`api=${runner.api_base}`);
    if (runner.provider_profile) bits.push(`profile=${runner.provider_profile}`);
    if (runner.credential_label) bits.push(`credential=${runner.credential_label}`);
    if (isAdmin()) {
      bits.push(`watchtower=${runner.watchtower_enabled ? "on" : "off"}`);
      bits.push(`switch=${runner.switch_delay_seconds ?? "?"}s`);
      if (spec.timeout_seconds) bits.push(`timeout=${spec.timeout_seconds}s`);
      if (spec.resources) bits.push(`${spec.resources.cpu_limit || "?"} CPU / ${spec.resources.memory_limit || "?"} RAM`);
    }
    if (runner.has_api_key) bits.push("api-key=secret");
    $("#detail-runner-meta").textContent = bits.join(" · ");

    const active = !TERMINAL.has(task.status);
    $("#detail-cancel-btn").disabled = !active;
    $("#detail-cancel-btn").title = active ? "" : "任务已结束";
  }

  async function loadLogs(silent = false) {
    if (!state.detailId) return;
    const pre = $("#detail-logs");
    const tail = $("#logs-tail").value || "500";
    try {
      const result = await api(
        `/api/v1/tasks/${encodeURIComponent(state.detailId)}/logs?tail_lines=${encodeURIComponent(tail)}`
      );
      const text = result.logs && result.logs.trim() ? result.logs : "(容器尚未产生日志)";
      pre.textContent = text;
      $("#detail-pod").textContent = result.pod_name ? `pod: ${result.pod_name}` : "";
      pre.scrollTop = pre.scrollHeight;
    } catch (error) {
      if (!silent && error.status !== 401) {
        pre.textContent = `无法读取日志：${error.message}`;
        toast(error.message, "error");
      }
    }
  }

  function closeDetail() {
    const dialog = $("#detail-dialog");
    if (dialog.open) dialog.close();
  }

  function taskForId(taskId) {
    if (state.detailTask && state.detailTask.id === taskId) return state.detailTask;
    return state.tasks.find((item) => item.id === taskId) || null;
  }

  function taskDateSuffix(task) {
    const value = task && (task.finished_at || task.started_at || task.created_at);
    const date = value ? new Date(value) : new Date();
    if (Number.isNaN(date.getTime())) return "";
    const pad = (part) => String(part).padStart(2, "0");
    return `${date.getFullYear()}${pad(date.getMonth() + 1)}${pad(date.getDate())}${pad(date.getHours())}`;
  }

  async function downloadTaskArtifact(taskId, button) {
    const label = button ? button.textContent : "";
    if (button) {
      button.disabled = true;
      button.textContent = "下载中…";
    }
    try {
      const headers = {};
      if (state.token) headers.Authorization = `Bearer ${state.token}`;
      let response;
      try {
        response = await fetch(
          `/api/v1/tasks/${encodeURIComponent(taskId)}/artifact`,
          { headers }
        );
      } catch {
        throw new ApiError("网络错误：无法连接 Test Manager 服务端", 0);
      }
      if (response.status === 401) {
        handleSessionExpired();
        throw new ApiError("登录已过期，请重新登录", 401);
      }
      if (!response.ok) {
        let data = null;
        try {
          data = await response.json();
        } catch {
          data = null;
        }
        throw new ApiError(apiErrorMessage(data, response.status), response.status);
      }
      const blob = await response.blob();
      const task = taskForId(taskId);
      const base = task && task.job_name ? task.job_name : taskId;
      const stamp = taskDateSuffix(task);
      const filename = `${base}-watchtower-logs${stamp ? `-${stamp}` : ""}.7z`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.rel = "noopener";
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
      toast("日志压缩包已开始下载", "success");
    } catch (error) {
      if (error.status !== 401) toast(error.message, "error");
    } finally {
      if (button) {
        button.disabled = false;
        button.textContent = label;
      }
    }
  }

  async function cancelTask(taskId, button) {
    if (!window.confirm("取消该 Job？对应的 Kubernetes Job 及其 Pod 将被立即删除。")) return;
    const label = button ? button.textContent : "";
    if (button) {
      button.disabled = true;
      button.textContent = "取消中…";
    }
    try {
      await api(`/api/v1/tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" });
      toast("Job 已取消，Pod 已删除", "success");
      await refreshTasks({ silent: true });
      await maybeRefreshAdminTasks();
      if (state.detailId === taskId) await refreshDetail();
    } catch (error) {
      if (error.status !== 401) toast(error.message, "error");
    } finally {
      if (button) {
        button.disabled = false;
        button.textContent = label;
      }
    }
  }

  async function deleteTask(taskId, button) {
    if (!window.confirm("删除该任务？对应的 Kubernetes Job、Pod 与 Secret 会被清理，记录不可恢复。")) return;
    if (button) button.disabled = true;
    try {
      await api(`/api/v1/tasks/${encodeURIComponent(taskId)}`, { method: "DELETE" });
      toast("任务已删除", "success");
      if (state.detailId === taskId) closeDetail();
      await refreshTasks({ silent: true });
      await maybeRefreshAdminTasks();
    } catch (error) {
      if (error.status !== 401) toast(error.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ------------------------------------------------------------------ admin

  function isAdmin() {
    return Boolean(state.user && state.user.role === "admin");
  }

  function isAdminViewOpen() {
    const view = $("#admin-view");
    return Boolean(view && !view.classList.contains("hidden"));
  }

  function showConsoleView() {
    const adminView = $("#admin-view");
    const consoleView = $("#console-view");
    if (adminView) adminView.classList.add("hidden");
    if (consoleView) consoleView.classList.remove("hidden");
  }

  function closeAdminView() {
    showConsoleView();
  }

  async function showAdminView() {
    if (!isAdmin()) return;
    const consoleView = $("#console-view");
    const adminView = $("#admin-view");
    if (consoleView) consoleView.classList.add("hidden");
    if (adminView) adminView.classList.remove("hidden");
    setAdminTab(state.admin.view, false);
    await loadAdminOverview();
    if (state.admin.view === "users") await loadAdminUsers();
    else if (state.admin.view === "tasks") await loadAdminTasks();
    else if (state.admin.view === "providers") await loadCredentials();
    else await loadAdminRunnerImages();
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  const ADMIN_VIEWS = ["users", "tasks", "runner", "providers"];

  function setAdminTab(view, load = true) {
    state.admin.view = ADMIN_VIEWS.includes(view) ? view : "users";
    $$("[data-admin-tab]").forEach((tab) => {
      const active = tab.dataset.adminTab === state.admin.view;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("#admin-users-panel").classList.toggle("hidden", state.admin.view !== "users");
    $("#admin-tasks-panel").classList.toggle("hidden", state.admin.view !== "tasks");
    $("#admin-runner-panel").classList.toggle("hidden", state.admin.view !== "runner");
    $("#admin-providers-panel").classList.toggle("hidden", state.admin.view !== "providers");
    if (!load) return;
    if (state.admin.view === "users") loadAdminUsers();
    else if (state.admin.view === "tasks") loadAdminTasks();
    else if (state.admin.view === "providers") loadCredentials();
    else loadAdminRunnerImages();
  }

  async function loadAdminOverview() {
    try {
      const data = await api("/api/v1/admin/overview");
      const stats = [
        ["用户总数", data.users, ""],
        ["活跃用户", data.active_users, "success"],
        ["管理员", data.admins, "accent"],
        ["测试任务", data.tasks, ""],
        ["活跃任务", data.active_tasks, "info"],
      ];
      $("#admin-stats").innerHTML = stats
        .map(
          ([label, value, tone]) =>
            `<div class="stat-card ${tone}"><div class="stat-label">${esc(label)}</div><div class="stat-value">${esc(value)}</div></div>`
        )
        .join("");
    } catch (error) {
      if (error.status !== 401) {
        $("#admin-stats").innerHTML = `<div class="stat-card"><div class="stat-label">OVERVIEW</div><div class="stat-value">—</div></div>`;
        toast(error.message, "error");
      }
    }
  }

  async function loadAdminUsers() {
    if (!isAdmin() || state.admin.loadingUsers) return;
    state.admin.loadingUsers = true;
    $("#admin-users-summary").textContent = "加载中…";
    try {
      const params = new URLSearchParams({ limit: "200" });
      if (state.admin.userQuery) params.set("search", state.admin.userQuery);
      if (state.admin.userRole) params.set("role", state.admin.userRole);
      if (state.admin.userActive) params.set("is_active", state.admin.userActive);
      const result = await api(`/api/v1/admin/users?${params.toString()}`);
      state.admin.users = result.items || [];
      state.admin.userTotal = result.total || 0;
      renderAdminUsers();
    } catch (error) {
      if (error.status !== 401) {
        $("#admin-users-summary").textContent = "加载失败";
        toast(error.message, "error");
      }
    } finally {
      state.admin.loadingUsers = false;
    }
  }

  function renderAdminUsers() {
    const users = state.admin.users;
    const shown = users.length;
    $("#admin-users-summary").textContent = state.admin.userQuery ||
      state.admin.userRole ||
      state.admin.userActive
      ? `显示 ${shown} / ${state.admin.userTotal} 个用户`
      : `共 ${state.admin.userTotal} 个用户`;
    const body = $("#admin-users-body");
    body.innerHTML = users.map(adminUserRow).join("");
    const wrap = body.closest(".table-wrap");
    if (wrap) wrap.classList.toggle("hidden", users.length === 0);
    $("#admin-users-empty").classList.toggle("hidden", users.length !== 0);
  }

  function adminUserRow(user) {
    const self = state.user && user.id === state.user.id;
    const isAdminUser = user.role === "admin";
    const active = Boolean(user.is_active);
    const guard = self ? ' disabled title="不能在此修改自己的账号"' : "";
    return `
      <tr>
        <td>
          <div class="cell-main">${esc(user.username)}</div>
          <div class="cell-sub">${esc(user.email || "未设置邮箱")}</div>
          <code class="cell-id">${esc(user.id)}</code>
        </td>
        <td><span class="role-pill ${isAdminUser ? "admin" : ""}">${isAdminUser ? "管理员" : "用户"}</span></td>
        <td><span class="state-pill ${active ? "active" : "inactive"}">${active ? "已启用" : "已禁用"}</span></td>
        <td>${esc(user.task_count ?? 0)}</td>
        <td>${formatTime(user.last_login_at)}</td>
        <td>
          <div class="table-actions">
            <button class="btn ghost tiny" type="button" data-admin-user-action="toggle-active" data-user-id="${esc(user.id)}"${guard}>${active ? "禁用" : "启用"}</button>
            <button class="btn ghost tiny" type="button" data-admin-user-action="toggle-role" data-user-id="${esc(user.id)}"${guard}>${isAdminUser ? "取消管理员" : "设为管理员"}</button>
            <button class="btn ghost tiny" type="button" data-admin-user-action="reset-password" data-user-id="${esc(user.id)}"${guard}>重置密码</button>
          </div>
        </td>
      </tr>`;
  }

  async function adminUpdateUser(user, payload, successMessage, button) {
    if (button) button.disabled = true;
    try {
      await api(`/api/v1/admin/users/${encodeURIComponent(user.id)}`, {
        method: "PATCH",
        body: payload,
      });
      toast(successMessage, "success");
      await Promise.all([loadAdminUsers(), loadAdminOverview()]);
    } catch (error) {
      if (error.status !== 401) toast(error.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function handleAdminUserAction(action, userId, button) {
    const user = state.admin.users.find((item) => item.id === userId);
    if (!user) return;
    if (action === "toggle-active") {
      const verb = user.is_active ? "禁用" : "启用";
      if (!window.confirm(`${verb}用户 ${user.username}？${user.is_active ? "禁用后该用户现有会话会立即失效。" : ""}`)) return;
      await adminUpdateUser(
        user,
        { is_active: !user.is_active },
        `用户 ${user.username} 已${verb}`,
        button
      );
    } else if (action === "toggle-role") {
      const makeAdmin = user.role !== "admin";
      if (
        !window.confirm(
          makeAdmin
            ? `将 ${user.username} 设为管理员？管理员可以管理所有用户与测试任务。`
            : `取消 ${user.username} 的管理员权限？`
        )
      ) return;
      await adminUpdateUser(
        user,
        { role: makeAdmin ? "admin" : "user" },
        `${user.username} 的角色已更新`,
        button
      );
    } else if (action === "reset-password") {
      openResetPasswordDialog(user);
    }
  }

  async function loadAdminTasks() {
    if (!isAdmin() || state.admin.loadingTasks) return;
    state.admin.loadingTasks = true;
    $("#admin-tasks-summary").textContent = "加载中…";
    try {
      const params = new URLSearchParams({ limit: "100" });
      if (state.admin.taskStatus) params.set("status", state.admin.taskStatus);
      const result = await api(`/api/v1/tasks?${params.toString()}`);
      state.admin.tasks = result.items || [];
      state.admin.taskTotal = result.total || 0;
      renderAdminTasks();
    } catch (error) {
      if (error.status !== 401) {
        $("#admin-tasks-summary").textContent = "加载失败";
        toast(error.message, "error");
      }
    } finally {
      state.admin.loadingTasks = false;
    }
  }

  function taskCaseCount(task) {
    try {
      const benchmark = task.spec.runner.benchmark;
      if (benchmark && benchmark.suite === "claw") {
        return benchmark.levels ? `claw ${benchmark.levels}` : `claw ${benchmark.ids || "?"}`;
      }
      return Array.isArray(task.spec.runner.test_cases) ? task.spec.runner.test_cases.length : 0;
    } catch {
      return 0;
    }
  }

  function renderAdminTasks() {
    const q = state.admin.taskQuery.toLowerCase();
    const tasks = q
      ? state.admin.tasks.filter((task) =>
          [task.name, task.id, task.user_id, task.owner_username, task.image]
            .filter(Boolean)
            .join(" ")
            .toLowerCase()
            .includes(q)
        )
      : state.admin.tasks;
    $("#admin-tasks-summary").textContent = q
      ? `显示 ${tasks.length} / ${state.admin.taskTotal} 个任务`
      : `共 ${state.admin.taskTotal} 个任务`;
    const body = $("#admin-tasks-body");
    body.innerHTML = tasks.map(adminTaskRow).join("");
    const wrap = body.closest(".table-wrap");
    if (wrap) wrap.classList.toggle("hidden", tasks.length === 0);
    $("#admin-tasks-empty").classList.toggle("hidden", tasks.length !== 0);
  }

  function adminTaskRow(task) {
    const cases = taskCaseCount(task);
    const active = !TERMINAL.has(task.status);
    const owner = task.owner_username || "—";
    return `
      <tr>
        <td>
          <div class="cell-main">${esc(task.name)}</div>
          <code class="cell-id">${esc(task.id)}</code>
        </td>
        <td>
          <div class="cell-main">@${esc(owner)}</div>
          <code class="cell-id">${esc(task.user_id)}</code>
        </td>
        <td>${statusBadge(task.status)}</td>
        <td>${esc(String(cases))}</td>
        <td>${formatTime(task.created_at)}</td>
        <td>
          <div class="table-actions">
            <button class="btn ghost tiny" type="button" data-admin-task-action="view" data-task-id="${esc(task.id)}">详情 / 日志</button>
            ${task.artifact_available ? `<button class="btn ghost tiny" type="button" data-admin-task-action="artifact" data-task-id="${esc(task.id)}" title="下载 Watchtower 日志压缩包">日志包</button>` : ""}
            ${active ? `<button class="btn ghost tiny" type="button" data-admin-task-action="cancel" data-task-id="${esc(task.id)}" title="删除对应的 Kubernetes Job 及其 Pod">取消 Job</button>` : ""}
            <button class="btn ghost tiny" type="button" data-admin-task-action="delete" data-task-id="${esc(task.id)}">删除</button>
          </div>
        </td>
      </tr>`;
  }

  async function maybeRefreshAdminTasks() {
    if (isAdminViewOpen() && state.admin.view === "tasks") await loadAdminTasks();
  }

  // ------------------------------------------------------------------ runner images

  function runnerSourceLabel(source) {
    return source === "admin" ? "管理后台" : "环境变量";
  }

  async function loadAdminRunnerImages() {
    if (!isAdmin() || state.admin.loadingRunner) return;
    state.admin.loadingRunner = true;
    $("#admin-runner-summary").textContent = "加载中…";
    try {
      const data = await api("/api/v1/admin/runner-images");
      state.admin.runner = data;
      renderAdminRunner();
    } catch (error) {
      if (error.status !== 401) {
        $("#admin-runner-summary").textContent = "加载失败";
        toast(error.message, "error");
      }
    } finally {
      state.admin.loadingRunner = false;
    }
  }

  function renderAdminRunner() {
    const data = state.admin.runner;
    if (!data) {
      $("#admin-runner-summary").textContent = "暂未加载";
      $("#admin-runner-current").innerHTML = "";
      $("#admin-runner-body").innerHTML = "";
      $("#admin-runner-empty").classList.remove("hidden");
      return;
    }

    const options = Array.isArray(data.options) ? data.options : [];
    const allowed = Array.isArray(data.allowed_prefixes) ? data.allowed_prefixes : [];
    $("#admin-runner-summary").textContent =
      `共 ${options.length} 个版本 · 来源 ${runnerSourceLabel(data.source)}` +
      (data.updated_at ? ` · ${data.updated_by ? `${data.updated_by} ` : ""}${formatTime(data.updated_at)} 更新` : "");

    const current = data.current || "";
    const sourceTone = data.source === "admin" ? "accent" : "";
    $("#admin-runner-current").innerHTML = `
      <div class="stat-card runner-current-card ${sourceTone}">
        <div class="stat-label">新建任务使用的镜像</div>
        <div class="runner-current-image"><code id="admin-runner-current-image">${esc(current || "未配置")}</code></div>
        <div class="runner-current-meta">
          <span class="chip">来源：${esc(runnerSourceLabel(data.source))}</span>
          <span class="chip">拉取策略：${esc(data.pull_policy || "—")}</span>
          <span class="chip">允许前缀：${esc(allowed.length ? allowed.join(", ") : "任意")}</span>
        </div>
        ${current && current !== data.env_default ? `<div class="cell-sub">环境变量默认：<code>${esc(data.env_default || "—")}</code></div>` : ""}
        ${data.source === "admin" ? `<button class="btn ghost tiny" type="button" id="admin-runner-reset">恢复环境变量默认</button>` : ""}
      </div>`;

    const body = $("#admin-runner-body");
    body.innerHTML = options
      .map((image) => {
        const isCurrent = image === current;
        return `
        <tr>
          <td>
            <div class="cell-main"><code>${esc(image)}</code></div>
            ${isCurrent ? '<div class="cell-sub">新建任务默认使用此镜像</div>' : ""}
          </td>
          <td>${isCurrent
            ? '<span class="state-pill active">使用中</span>'
            : '<span class="state-pill inactive">备用</span>'}</td>
          <td>
            <div class="table-actions">
              <button class="btn ghost tiny" type="button" data-runner-action="activate" data-image="${esc(image)}"${isCurrent ? " disabled" : ""}>切换到此版本</button>
              <button class="btn ghost tiny danger-text" type="button" data-runner-action="remove" data-image="${esc(image)}" title="仅从可选列表中移除，不影响正在运行的任务"${isCurrent || options.length <= 1 ? " disabled" : ""}>移除</button>
            </div>
          </td>
        </tr>`;
      })
      .join("");
    const wrap = body.closest(".table-wrap");
    if (wrap) wrap.classList.toggle("hidden", options.length === 0);
    $("#admin-runner-empty").classList.toggle("hidden", options.length !== 0);

    const reset = $("#admin-runner-reset");
    if (reset) reset.addEventListener("click", () => adminRunnerUpdate({ reset: true }, "已恢复环境变量默认镜像"));
  }

  async function adminRunnerUpdate(payload, successMessage) {
    if (!isAdmin() || state.admin.runnerBusy) return false;
    state.admin.runnerBusy = true;
    let ok = false;
    try {
      const data = await api("/api/v1/admin/runner-images", { method: "PUT", body: payload });
      state.admin.runner = data;
      renderAdminRunner();
      toast(successMessage, "success");
      ok = true;
      await loadMeta();
    } catch (error) {
      if (error.status !== 401) toast(`镜像配置失败：${error.message}`, "error");
      await loadAdminRunnerImages();
    } finally {
      state.admin.runnerBusy = false;
      if (state.admin.runner) renderAdminRunner();
    }
    return ok;
  }

  async function handleRunnerAction(action, image, button) {
    if (!image) return;
    if (action === "activate") {
      if (!window.confirm(`将 Runner 镜像切换为：\n${image}\n\n新建任务会使用该镜像；运行中的任务不受影响。`)) return;
      await adminRunnerUpdate({ image }, `已切换到 ${image}`);
    } else if (action === "remove") {
      if (!window.confirm(`从可选列表移除 ${image}？\n不会删除节点上的镜像，也不影响正在运行的任务。`)) return;
      const options = (state.admin.runner?.options || []).filter((item) => item !== image);
      await adminRunnerUpdate({ options }, `已移除 ${image}`);
    }
  }

  async function adminAddRunnerImage() {
    const input = $("#admin-runner-new");
    const image = String(input?.value || "").trim();
    if (!image) {
      input?.focus();
      return;
    }
    const options = (state.admin.runner?.options || []).slice();
    if (options.includes(image)) {
      toast(`${image} 已在列表中，可直接点击“切换到此版本”`, "info");
      if (input) input.value = "";
      return;
    }
    options.push(image);
    const ok = await adminRunnerUpdate({ options }, `已添加 ${image}`);
    if (ok && input) input.value = "";
  }

  function bindAdmin() {
    $("#admin-btn").addEventListener("click", showAdminView);
    $("#admin-back-btn").addEventListener("click", () => {
      closeAdminView();
      loadMeta();
      refreshTasks({ silent: true });
    });
    $$("[data-admin-tab]").forEach((tab) => {
      tab.addEventListener("click", () => setAdminTab(tab.dataset.adminTab));
    });

    $("#admin-runner-refresh").addEventListener("click", () => loadAdminRunnerImages());
    $("#admin-runner-add").addEventListener("click", () => adminAddRunnerImage());
    $("#admin-runner-new").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        adminAddRunnerImage();
      }
    });
    $("#admin-runner-body").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-runner-action]");
      if (!button || button.disabled) return;
      handleRunnerAction(button.dataset.runnerAction, button.dataset.image, button);
    });

    $("#admin-providers-refresh").addEventListener("click", () => loadCredentials());
    $("#admin-provider-form").addEventListener("submit", adminAddProvider);
    $("#admin-provider-list").addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-admin-credential-delete]");
      if (!button) return;
      await deleteCredential(button.dataset.adminCredentialDelete, button);
    });

    $("#admin-user-search").addEventListener("input", (event) => {
      state.admin.userQuery = event.target.value.trim();
      if (state.admin.searchTimer) window.clearTimeout(state.admin.searchTimer);
      state.admin.searchTimer = window.setTimeout(() => loadAdminUsers(), 280);
    });
    $("#admin-user-role-filter").addEventListener("change", (event) => {
      state.admin.userRole = event.target.value;
      loadAdminUsers();
    });
    $("#admin-user-active-filter").addEventListener("change", (event) => {
      state.admin.userActive = event.target.value;
      loadAdminUsers();
    });
    $("#admin-users-refresh").addEventListener("click", () => loadAdminUsers());
    $("#admin-users-body").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-admin-user-action]");
      if (!button || button.disabled) return;
      handleAdminUserAction(button.dataset.adminUserAction, button.dataset.userId, button);
    });

    $("#admin-task-search").addEventListener("input", (event) => {
      state.admin.taskQuery = event.target.value.trim();
      renderAdminTasks();
    });
    $("#admin-task-status-filter").addEventListener("change", (event) => {
      state.admin.taskStatus = event.target.value;
      loadAdminTasks();
    });
    $("#admin-tasks-refresh").addEventListener("click", () => loadAdminTasks());
    $("#admin-tasks-body").addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-admin-task-action]");
      if (!button) return;
      const taskId = button.dataset.taskId;
      const action = button.dataset.adminTaskAction;
      if (action === "view") await openDetail(taskId);
      else if (action === "artifact") await downloadTaskArtifact(taskId, button);
      else if (action === "cancel") await cancelTask(taskId, button);
      else if (action === "delete") await deleteTask(taskId, button);
    });
  }

  // ------------------------------------------------------------------ account dialogs

  function closeAccountDialogs() {
    for (const id of ["password-dialog", "reset-password-dialog"]) {
      const dialog = $(`#${id}`);
      if (dialog && dialog.open) dialog.close();
    }
    state.admin.resetTarget = null;
  }

  function openPasswordDialog() {
    const dialog = $("#password-dialog");
    const form = $("#password-form");
    form.reset();
    showFormError(form, "");
    if (!dialog.open) dialog.showModal();
    const input = form.elements.namedItem("current_password");
    if (input) input.focus();
  }

  function openResetPasswordDialog(user) {
    state.admin.resetTarget = user;
    const dialog = $("#reset-password-dialog");
    const form = $("#reset-password-form");
    form.reset();
    showFormError(form, "");
    $("#reset-target-name").textContent = user.username;
    if (!dialog.open) dialog.showModal();
    const input = form.elements.namedItem("new_password");
    if (input) input.focus();
  }

  function bindDialogDismiss(dialogId, closeIds) {
    const dialog = $(`#${dialogId}`);
    for (const id of closeIds) {
      const button = $(`#${id}`);
      if (button) button.addEventListener("click", () => dialog.close());
    }
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
  }

  function bindPassword() {
    $("#password-btn").addEventListener("click", openPasswordDialog);
    bindDialogDismiss("password-dialog", ["password-close", "password-cancel"]);
    bindDialogDismiss("reset-password-dialog", ["reset-password-close", "reset-password-cancel"]);

    $("#password-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const data = new FormData(form);
      const currentPassword = String(data.get("current_password") || "");
      const newPassword = String(data.get("new_password") || "");
      const confirmPassword = String(data.get("confirm_password") || "");
      const minLength = state.meta?.limits?.password_min_length || 8;
      showFormError(form, "");
      if (newPassword.length < minLength) {
        showFormError(form, `新密码至少 ${minLength} 位`);
        return;
      }
      if (newPassword !== confirmPassword) {
        showFormError(form, "两次输入的新密码不一致");
        return;
      }
      const button = $("#password-submit");
      setBusy(button, true, "更新中…");
      try {
        const result = await api("/api/v1/auth/password", {
          method: "POST",
          body: { current_password: currentPassword, new_password: newPassword },
        });
        state.token = result.access_token;
        state.user = result.user;
        localStorage.setItem(TOKEN_KEY, state.token);
        renderUser();
        form.reset();
        $("#password-dialog").close();
        toast("密码已更新，其他设备上的会话已失效", "success");
      } catch (error) {
        showFormError(form, error.message);
      } finally {
        setBusy(button, false);
      }
    });

    $("#reset-password-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const target = state.admin.resetTarget;
      if (!target) {
        showFormError(form, "未选择用户");
        return;
      }
      const data = new FormData(form);
      const newPassword = String(data.get("new_password") || "");
      const confirmPassword = String(data.get("confirm_password") || "");
      const minLength = state.meta?.limits?.password_min_length || 8;
      showFormError(form, "");
      if (newPassword.length < minLength) {
        showFormError(form, `新密码至少 ${minLength} 位`);
        return;
      }
      if (newPassword !== confirmPassword) {
        showFormError(form, "两次输入的新密码不一致");
        return;
      }
      const button = $("#reset-password-submit");
      setBusy(button, true, "重置中…");
      try {
        await api(`/api/v1/admin/users/${encodeURIComponent(target.id)}/password`, {
          method: "POST",
          body: { new_password: newPassword },
        });
        form.reset();
        state.admin.resetTarget = null;
        $("#reset-password-dialog").close();
        toast(`已重置 ${target.username} 的密码，其所有会话已失效`, "success");
        await loadAdminUsers();
      } catch (error) {
        showFormError(form, error.message);
      } finally {
        setBusy(button, false);
      }
    });
  }

  // ------------------------------------------------------------------ boot

  function bindGlobal() {
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && state.token) {
        refreshTasks({ silent: true });
        if (isAdminViewOpen()) {
          if (state.admin.view === "users") loadAdminUsers();
          else loadAdminTasks();
        }
        if (state.detailId) refreshDetail();
      }
    });
  }

  async function init() {
    bindTheme();
    bindAuth();
    bindTaskList();
    bindTaskForm();
    bindDetail();
    bindAdmin();
    bindPassword();
    bindGlobal();
    bindHelpTips();
    await restoreSession();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
