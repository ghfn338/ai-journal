
"use strict";

const images = {
  setup: ["02-components.png", "AI Journal показывает отсутствующие Python и Node.js и объём загрузки", "Установка недостающих компонентов", 1100, 820],
  chats: ["05-choose-chats.png", "В настройках выбран синтетический проект и указан один чат", "Разрешённый проект и выбранные переписки", 1100, 860],
  preview: ["06-consent.png", "Предпросмотр показывает объём выбранных переписок и требует разрешения перед отправкой", "Предпросмотр и подтверждение отправки", 1100, 900],
  base: ["07-knowledge-base.png", "Главная страница синтетической базы со ссылками на проекты, дневник и предложения", "Главная страница базы знаний", 1060, 760],
  review: ["08-review.png", "Неоднозначное предложение показывает варианты решения и дословную цитату", "Ручное рассмотрение предложения с источником", 1282, 1003],
};

const controls = document.querySelector("#gallery-controls");
const viewer = document.querySelector("#gallery-image");
const caption = document.querySelector("#gallery-caption");
const imageLink = document.querySelector("#gallery-link");
controls.hidden = false;
controls.addEventListener("click", event => {
  const button = event.target.closest("[data-shot]");
  if (!button || !Object.hasOwn(images, button.dataset.shot)) return;
  const [file, alt, label, width, height] = images[button.dataset.shot];
  viewer.width = width;
  viewer.height = height;
  viewer.src = "media/" + file;
  viewer.alt = alt;
  caption.textContent = label;
  imageLink.href = viewer.src;
  controls.querySelectorAll("button").forEach(item => item.setAttribute("aria-pressed", String(item === button)));
});

function analytics() {
  const settings = window.AI_JOURNAL_ANALYTICS;
  if (!settings?.endpoint || !settings.notice) return;
  function absoluteHttps(value) {
    const url = new URL(value);
    if (url.protocol !== "https:" || url.username || url.password || url.hash || url.search) throw new Error("Invalid analytics URL");
    return url;
  }
  let endpoint, notice;
  try {
    endpoint = absoluteHttps(settings.endpoint);
    notice = absoluteHttps(settings.notice);
  } catch { return; }
  const storageKey = "ai-journal.analytics-choice";
  const policy = "events-v1|" + endpoint.href + "|" + notice.href;
  const status = document.querySelector("#analytics-status");
  const block = document.querySelector("#analytics-controls");
  const link = document.querySelector("#analytics-policy");
  const allow = document.querySelector("#analytics-allow");
  const deny = document.querySelector("#analytics-deny");
  const knownEvents = new Set(["page_visit", "guide_open", "download_click", "feedback_click"]);
  let choice;
  try { choice = localStorage.getItem(storageKey); } catch { /* Consent remains off. */ }
  let enabled = choice === policy;
  let countedVisit = false;
  block.hidden = false;
  link.href = notice.href;

  function send(event) {
    if (!enabled || !knownEvents.has(event)) return;
    void fetch(endpoint, {
      method: "POST", credentials: "omit", referrerPolicy: "no-referrer", redirect: "error",
      keepalive: true, headers: { "Content-Type": "text/plain;charset=UTF-8" }, body: JSON.stringify({ event }),
    }).catch(() => {});
  }

  function update() {
    status.textContent = enabled ? "Аналитика разрешена в этом браузере." : "Для аналитики требуется ваше согласие.";
    allow.disabled = enabled;
    deny.disabled = !enabled;
    if (enabled && !countedVisit) {
      send("page_visit");
      countedVisit = true;
    }
  }

  allow.addEventListener("click", () => {
    enabled = true;
    try { localStorage.setItem(storageKey, policy); } catch { /* Consent is temporary. */ }
    update();
  });
  deny.addEventListener("click", () => {
    enabled = false;
    try { localStorage.removeItem(storageKey); } catch { /* Consent was temporary. */ }
    update();
  });
  document.addEventListener("click", event => {
    const link = event.target.closest("a[data-event]");
    if (link) send(link.dataset.event);
  });
  update();
}
analytics();
