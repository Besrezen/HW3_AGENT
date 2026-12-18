"use strict";

const $ = id => document.getElementById(id);
let token = "";
let rows = [];
let session = crypto.randomUUID();
let activeTrace = null;
let streaming = null;
let noticeTimer;
const confirmationKeys = new Map();
const tracing = () => location.pathname === "/traces";
const states = {
  running: "В работе", completed: "Завершён", cancelled: "Отменён",
  failed: "Ошибка", limited: "Лимит"
};
const errors = {
  missing_api_key: "Ключ модели не настроен. Проверьте .env и перезапустите сервис.",
  deadline: "Истёк общий срок выполнения запроса.",
  invalid_arguments: "Не удалось проверить параметры вызова. Уточните вопрос.",
  llm_budget: "Исчерпан бюджет модели. Сократите запрос.",
  repeated_tool: "Остановлен повтор одного и того же действия.",
  llm_http_429: "Превышено число одновременных запросов к модели. Повторите позже.",
  llm_http_402: "Проверьте остаток токенов у провайдера.",
  llm_http_401: "Проверьте ключ модели в .env.",
  llm_timeout: "Модель не ответила вовремя.",
  vector_unavailable: "Поиск временно недоступен.",
  memory_not_found: "Такого ключа нет в памяти.",
  dialog_busy: "В этом диалоге ещё обрабатывается запрос.",
  idempotency_conflict: "Ключ уже использован для другого запроса.",
  timeout: "Время ожидания истекло.",
  transport: "Оборвалось соединение с сервисом.",
  http_429: "Превышена квота запросов. Повторите позже."
};

// User messages, model output and trace fields are always plain text.
function node(tag, text = "", cls = "") {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  return el;
}

function button(text, onClick, cls) {
  const el = node("button", text, cls);
  el.type = "button";
  el.onclick = onClick;
  return el;
}

function notice(text) {
  clearTimeout(noticeTimer);
  $("notice").textContent = text;
  $("notice").hidden = false;
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 5000);
}

async function request(path, { method = "GET", data, signal, stream = false } = {}) {
  const headers = { Authorization: "Bearer " + token };
  if (data) headers["Content-Type"] = "application/json";
  const res = await fetch(path, {
    method, headers, body: JSON.stringify(data), signal, cache: "no-store", redirect: "error"
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    if (res.status === 401) throw new Error("Проверьте токен доступа.");
    if (res.status === 422) throw new Error("Проверьте формат и длину полей.");
    if (errors[body.detail]) throw new Error(errors[body.detail]);
    if (res.status === 409) throw new Error("Предложение изменилось или уже недоступно.");
    const error = new Error("Ошибка " + res.status + (typeof body.detail === "string" ? " · " + body.detail : ""));
    error.status = res.status;
    throw error;
  }
  if (stream) return res.body;
  return res.status === 204 ? null : res.json();
}

// The TCP chunks can split an event or even one UTF-8 character.
async function* events(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += value || "";
      const packets = buffer.split(/\r?\n\r?\n/);
      buffer = packets.pop();
      if (done && buffer.trim()) packets.push(buffer);
      for (const packet of packets) {
        const lines = packet.split(/\r?\n/);
        const event = lines.find(line => line.startsWith("event:"))?.slice(6).trim();
        const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5)).join("\n");
        if (event && data) yield { event, data: JSON.parse(data) };
      }
      if (done) return;
    }
  } finally {
    reader.releaseLock();
  }
}

function drawer(open) {
  $("workspace").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", String(open));
}
$("menu").onclick = () => drawer(true);
$("shade").onclick = () => drawer(false);
document.addEventListener("keydown", event => {
  if (event.key === "Escape") drawer(false);
});

function date(iso) {
  return new Date(iso).toLocaleString("ru-RU", {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit"
  });
}

function showList() {
  const seen = new Set();
  $("list").replaceChildren();
  $("list-title").textContent = tracing() ? "Последние запросы" : "Недавние диалоги";
  for (const row of rows) {
    if (!tracing() && seen.has(row.session)) continue;
    seen.add(row.session);
    const selected = tracing() ? activeTrace === row.request_id : session === row.session;
    const item = button("", () => {
      drawer(false);
      if (session !== row.session) question.value = "";
      session = row.session;
      activeTrace = row.request_id;
      render();
    }, selected ? "selected" : "");
    item.title = row.question;
    item.append(node("span", row.question), node("small", date(row.created_at) + " · " +
      (tracing() ? states[row.state] : row.config)));
    $("list").append(item);
  }
  if (!rows.length) $("list").append(node("small", "Здесь появится история запросов."));
}

function render() {
  $("chat").hidden = tracing();
  $("trace").hidden = !tracing();
  $("page-title").textContent = tracing() ? "Трассы" : "Поддержка";
  $("new").hidden = tracing();
  $("dialogs").setAttribute("aria-current", tracing() ? "false" : "page");
  $("traces").setAttribute("aria-current", tracing() ? "page" : "false");
  showList();
  if (tracing()) showTrace(activeTrace);
  else showThread();
}

function navigate(path) {
  drawer(false);
  if (path !== location.pathname) history.pushState(null, "", path);
  render();
}

async function refresh() {
  rows = await request("/requests");
  if (!rows.some(r => r.request_id === activeTrace)) activeTrace = rows[0]?.request_id;
  render();
}

$("dialogs").onclick = () => navigate("/");
$("traces").onclick = () => navigate("/traces");
$("refresh").onclick = () => refresh().catch(e => notice(e.message));
$("new").onclick = () => {
  question.value = "";
  resize();
  session = crypto.randomUUID();
  navigate("/");
  $("question").focus();
};
window.addEventListener("popstate", () => {
  if (token && !streaming) render();
});

$("auth").onsubmit = async event => {
  event.preventDefault();
  const submit = $("auth").querySelector("button");
  submit.disabled = true;
  $("auth-error").textContent = "";
  token = $("token").value.trim().replace(/^TOKEN_[A-Z_]+=\s*/, "");
  $("token").value = "";
  try {
    const [ready, requests] = await Promise.all([
      fetch("/ready", { cache: "no-store" }).then(r => r.json()), request("/requests")
    ]);
    $("environment").textContent = ready.provider === "mock" ? "Имитатор" : ready.model;
    $("config").textContent = ready.config;
    rows = requests;
    session = rows[0]?.session || crypto.randomUUID();
    activeTrace = rows[0]?.request_id;
    $("login").hidden = true;
    $("workspace").hidden = false;
    render();
  } catch (e) {
    token = "";
    $("auth-error").textContent = e.message;
    $("token").focus();
  } finally {
    submit.disabled = false;
  }
};

$("logout").onclick = () => {
  token = "";
  location.replace("/");
};
window.addEventListener("pageshow", e => {
  if (e.persisted) location.reload();
});

// Dialogue and actions
function turn(question, answer = "") {
  const block = node("article", "", "turn");
  const who = node("div", "NimbusDesk", "who");
  who.prepend(document.querySelector(".logo").cloneNode(true));
  who.firstChild.removeAttribute("class");
  block.append(node("div", question, "question"), who, node("div", answer, "answer"));
  $("messages").append(block);
  return block;
}

function draftCard(result, current) {
  const card = node("div", "", "draft");
  card.append(node("span", result.service_id + " · " + result.priority, "chip"),
    node("h3", result.subject), node("p", result.description));
  if (current) card.append(button("Подтвердить и создать обращение", () => confirmTicket(result), "primary"));
  else card.append(node("small", "Архив предложения"));
  return card;
}

function showThread() {
  $("messages").replaceChildren();
  const thread = rows.filter(r => r.session === session);
  $("intro").hidden = thread.length > 0;
  for (const row of thread.reverse()) {
    const label = row.result?.ticket_id ? "Создание обращения" : row.question;
    const block = turn(label, row.result?.ticket_id ? "" : row.answer || "");
    if (row.state === "completed" && row.result?.proposal_id) {
      block.append(draftCard(row.result, ["pending", "sending"].includes(row.proposal_state)));
    }
    if (row.result?.ticket_id) block.append(node("strong", "Обращение " + row.result.ticket_id));
    const meta = node("div", "", "row");
    meta.append(node("small", [date(row.created_at), row.config, states[row.state]].join(" · ")),
      button("Трасса ↗", () => {
        activeTrace = row.request_id;
        navigate("/traces");
      }, "link"));
    block.append(meta);
  }
  $("feed").scrollTop = $("feed").scrollHeight;
}

function lock(busy) {
  $("rail").inert = busy;
  $("menu").disabled = busy;
  $("question").disabled = busy;
  $("send").hidden = busy;
  $("stop").hidden = !streaming;
  $("messages").querySelectorAll("button").forEach(el => { el.disabled = busy; });
}

async function confirmTicket(result) {
  lock(true);
  const id = result.proposal_id;
  if (!confirmationKeys.has(id)) confirmationKeys.set(id, crypto.randomUUID());
  try {
    const ticket = await request("/confirm", {
      method: "POST",
      data: { session, proposal_id: id, idempotency_key: confirmationKeys.get(id) }
    });
    activeTrace = ticket.request_id;
    notice("Создано обращение " + ticket.ticket_id);
  } catch (e) {
    // A recorded failure needs a fresh attempt. A lost reply reuses the same key.
    if (e.status === 503) confirmationKeys.delete(id);
    notice(e.message);
  } finally {
    await refresh().catch(e => notice(e.message));
    lock(false);
  }
}

const question = $("question");
function resize() {
  question.style.height = "auto";
  question.style.height = question.scrollHeight + "px";
}
question.oninput = resize;
question.onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("compose").requestSubmit();
  }
};
document.querySelectorAll(".examples button").forEach(el => {
  el.onclick = () => {
    question.value = el.textContent;
    resize();
    question.focus();
  };
});
$("stop").onclick = () => streaming?.abort();
$("compose").onsubmit = async event => {
  event.preventDefault();
  const text = question.value.trim();
  if (!text || streaming) return;
  question.value = "";
  resize();
  $("intro").hidden = true;
  const block = turn(text);
  const answer = block.querySelector(".answer");
  const status = node("small", "Подготовка ответа…");
  block.append(status);
  const feed = $("feed");
  feed.scrollTop = feed.scrollHeight;
  streaming = new AbortController();
  lock(true);
  let done = false;
  try {
    const body = await request("/chat", {
      method: "POST", data: { session, text, idempotency_key: crypto.randomUUID() },
      signal: streaming.signal, stream: true
    });
    for await (const packet of events(body)) {
      const follow = feed.scrollHeight - feed.clientHeight - feed.scrollTop < 80;
      const data = packet.data;
      if (packet.event === "start") {
        activeTrace = data.request_id;
        $("config").textContent = data.config;
      } else if (packet.event === "tool") {
        status.textContent = spanNames[data.name] || data.name;
      } else if (packet.event === "text") {
        answer.append(document.createTextNode(data.text));
        status.textContent = "Идёт ответ…";
      } else if (packet.event === "proposal") {
        status.textContent = "Сохранение предложения…";
      } else if (packet.event === "done") {
        done = true;
        activeTrace = data.request_id;
        status.textContent = states[data.state];
        if (data.error) notice(errors[data.error] || data.error);
      }
      if (follow) feed.scrollTop = feed.scrollHeight;
    }
    if (!done) throw new Error("Поток остановлен до завершения ответа.");
  } catch (e) {
    const cancelled = streaming.signal.aborted;
    status.textContent = cancelled ? "Ответ остановлен" : e.message;
    notice(status.textContent);
    if (cancelled) await new Promise(resolve => setTimeout(resolve, 200));
    else if (!answer.textContent) {
      question.value = text;
      resize();
    }
  } finally {
    streaming = null;
    await refresh().catch(e => notice(e.message));
    lock(false);
    if (!tracing()) question.focus();
  }
};

$("edit-memory").onclick = () => {
  drawer(false);
  $("memory-error").textContent = "";
  $("memory").showModal();
};
$("close").onclick = () => $("memory").close();
$("save-memory").onsubmit = event => {
  event.preventDefault();
  changeMemory("PUT");
};
$("forget").onclick = () => {
  if ($("memory-key").reportValidity() && confirm("Удалить факт из памяти?")) changeMemory("DELETE");
};
async function changeMemory(method) {
  const key = $("memory-key").value;
  const data = method === "PUT" ? { value: $("memory-value").value.trim() } : undefined;
  $("save-memory").inert = true;
  try {
    await request("/memory/" + encodeURIComponent(key), { method, data });
    $("memory").close();
    $("save-memory").reset();
    notice(method === "PUT" ? "Факт сохранён" : "Факт удалён");
  } catch (e) {
    $("memory-error").textContent = e.message;
  } finally {
    $("save-memory").inert = false;
  }
}

// Trace explorer
const spanNames = {
  llm_queue: "Ожидание модели",
  history: "История", memory: "Память", search_knowledge: "База знаний",
  get_account: "Организация", get_ticket: "Обращение", get_service_status: "Статус сервиса",
  create_ticket: "Создание", stream: "Поток", validate_plan: "Проверка плана",
  commit: "Фиксация", proposal: "Предложение", llm: "Модель"
};
const ms = n => Number.isFinite(n) ? n.toLocaleString("ru-RU", { maximumFractionDigits: 2 }) + " мс" : "—";

function exportTrace(trace) {
  const file = new Blob([JSON.stringify(trace, null, 2)], { type: "application/json" });
  const anchor = node("a");
  anchor.href = URL.createObjectURL(file);
  anchor.download = "trace-" + trace.request_id + ".json";
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(anchor.href), 5000);
}

function fields(data) {
  const list = node("dl", "", "data");
  for (const [key, value] of Object.entries(data)) {
    const item = node("div");
    const label = Array.isArray(data) ? String(Number(key) + 1) : key;
    const entry = node("dd");
    if (value && typeof value === "object") {
      const group = node("details");
      const count = Object.keys(value).length;
      const title = value.title || value.name || value.role || value.document_id;
      group.append(node("summary", title || (Array.isArray(value) ? "Элементы · " : "Поля · ") + count));
      group.ontoggle = () => {
        if (group.open && group.children.length === 1) group.append(fields(value));
      };
      entry.append(group);
    } else {
      entry.textContent = value == null ? "—" : String(value);
    }
    item.append(node("dt", label), entry);
    list.append(item);
  }
  return list;
}

function metrics(trace) {
  const list = node("dl", "", "metrics");
  const estimated = trace.spans.some(span => span.name === "llm" && span.tokens_source !== "provider");
  const tiles = [
    ["До первого текста", ms(trace.ttft_ms)],
    ["Полное время", ms(trace.duration_ms)],
    trace.provider === "gigachat"
      ? ["Оценка по тарифу, ₽", trace.cost_rub == null ? "Нет данных" : trace.cost_rub.toFixed(5)]
      : ["Стоимость, USD", trace.cost_usd == null ? "Нет данных" : trace.cost_usd.toFixed(8)],
    ["LLM / инструменты", trace.llm_calls + " / " + trace.tool_calls],
    [estimated ? "Токены вход / выход ≈" : "Токены вход / выход", trace.input_tokens + " / " + trace.output_tokens],
    ["Повторы", trace.retries]
  ];
  for (const [label, value] of tiles) {
    const item = node("div");
    item.append(node("dt", label), node("dd", value));
    list.append(item);
  }
  return list;
}

function timeline(trace) {
  const panel = node("section", "", "panel");
  panel.append(node("h3", "Этапы запроса"));
  const total = Math.max(0.001, trace.duration_ms || 0);
  for (const span of trace.spans) {
    const part = node("details", "", "span");
    const summary = node("summary", "", span.status === "error" ? "bad" : "");
    let name = spanNames[span.name] || span.name;
    if (span.name === "llm") name += span.stage === "plan" ? " · план" : " · ответ";
    if (span.retry) name += " ×" + (span.retry + 1);
    if (span.status === "error") name += " · сбой";
    const track = node("span", "", "track");
    const bar = node("i");
    bar.style.left = Math.min(99, 100 * span.start_ms / total) + "%";
    bar.style.width = 100 * span.duration_ms / total + "%";
    track.append(bar);
    summary.title = "Начало через " + ms(span.start_ms);
    summary.append(node("span", name), track, node("small", ms(span.duration_ms)));
    part.append(summary, fields(span));
    panel.append(part);
  }
  return panel;
}

async function showTrace(id) {
  const details = $("details");
  details.replaceChildren(node("p", id ? "Загрузка…" : "Отправьте первое сообщение, чтобы увидеть его трассу."));
  $("trace").scrollTop = 0;
  if (!id) return;
  try {
    const row = await request("/requests/" + encodeURIComponent(id));
    if (activeTrace !== id) return;
    const trace = row.trace || {};
    const heading = node("div", "", "heading");
    heading.append(node("h2", states[row.state], row.state === "failed" ? "bad" : ""),
      node("span", row.config, "chip"));
    details.replaceChildren(heading, node("p", row.question, "trace-text"),
      node("small", date(row.created_at) + " · " + (trace.model || "—") + " · " + id));
    if (trace.error) details.append(node("p", trace.error, "bad"));
    if (!Array.isArray(trace.spans)) {
      details.append(node("p", "Подробная трасса пока недоступна."),
        button("Обновить", () => refresh().catch(e => notice(e.message)), "link"));
      return;
    }
    heading.append(button("Скачать JSON ↓", () => exportTrace(trace)));
    const turn = node("details", "", "panel");
    turn.append(node("summary", "Ответ и результат"), fields({
      session: row.session, answer: row.answer, result: row.result
    }));
    const meta = node("details", "", "panel");
    const { spans, ...rest } = trace;
    meta.append(node("summary", "Параметры, версии и бюджет"), fields(rest));
    details.append(metrics(trace), timeline(trace), turn, meta);
  } catch (e) {
    if (activeTrace === id) details.replaceChildren(node("p", e.message, "bad"));
  }
}
