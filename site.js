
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
  const counter = window.AI_JOURNAL_ANALYTICS?.counter;
  if (!Number.isSafeInteger(counter) || counter <= 0) return;

  const key = "ai-journal.analytics-choice";
  const grant = "metrika-v1:" + counter;
  const details = document.querySelector("#privacy");
  const status = document.querySelector("#analytics-status");
  const allow = document.querySelector("#analytics-allow");
  const deny = document.querySelector("#analytics-deny");
  const goals = new Set(["page_visit", "guide_open", "download_click", "feedback_click"]);
  const recorded = new Set();
  const queued = new Set();
  const optOutFlag = "disableYaCounter" + counter;
  window[optOutFlag] = true;
  let tag, ready = false;
  let allowed = readChoice() === grant;

  function readChoice() {
    try { return localStorage.getItem(key); } catch { return null; }
  }

  function remember(value) {
    try { localStorage.setItem(key, value); } catch { /* The current page still respects the choice. */ }
  }

  function send(goal) {
    if (!allowed || !goals.has(goal) || recorded.has(goal)) return;
    if (!ready) {
      if (tag) queued.add(goal);
      return;
    }
    recorded.add(goal);
    window.ym(counter, "reachGoal", goal);
  }

  function updateStatus(text) {
    status.textContent = text;
    allow.disabled = allowed;
    deny.textContent = allowed ? "Отозвать согласие" : "Не разрешать";
  }

  function start() {
    if (tag || !allowed) return;
    window[optOutFlag] = false;
    updateStatus("Аналитика разрешена.");
    const script = document.createElement("script");
    script.src = "https://mc.yandex.ru/metrika/tag.js";
    script.async = true;
    script.referrerPolicy = "no-referrer";
    // The standard loader may use the timestamp and queue during startup.
    window.ym = function () { (window.ym.a ||= []).push(arguments); };
    window.ym.l = Date.now();
    script.addEventListener("load", () => {
      if (!allowed || tag !== script) return;
      window.ym(counter, "init", {
        webvisor: false, clickmap: false, ecommerce: false, trackLinks: false,
        accurateTrackBounce: false, disableYtm: true, trackHash: false,
      });
      ready = true;
      send("page_visit");
      for (const goal of queued) send(goal);
      queued.clear();
    }, { once: true });
    script.addEventListener("error", () => {
      if (!allowed || tag !== script) return;
      queued.clear();
      updateStatus("Метрика недоступна. Сайт и скачивание работают.");
    }, { once: true });
    tag = script;
    document.head.append(script);
  }

  function stop() {
    allowed = false;
    queued.clear();
    if (ready) window.ym(counter, "destruct");
    window[optOutFlag] = true;
    ready = false;
    const loadedOrPending = Boolean(tag);
    tag?.remove();
    tag = undefined;
    updateStatus("Аналитика отключена.");
    // A clean document also removes any handlers or delayed work left by the SDK.
    if (loadedOrPending && readChoice() !== grant) location.reload();
  }

  allow.addEventListener("click", () => {
    remember(grant);
    allowed = true;
    start();
  });
  deny.addEventListener("click", () => {
    remember("denied");
    stop();
  });
  window.addEventListener("storage", event => {
    if ((event.key === key || event.key === null) && allowed && readChoice() !== grant) stop();
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted && allowed && readChoice() !== grant) stop();
  });
  function track(event) {
    const link = event.target.closest("a[data-event]");
    if (link && !event.defaultPrevented) send(link.dataset.event);
  }
  document.addEventListener("click", track, { capture: true });
  document.addEventListener("auxclick", event => { if (event.button === 1) track(event); }, { capture: true });
  document.querySelector("#analytics-controls").hidden = false;
  if (allowed) start();
  else if (readChoice() !== "denied") {
    updateStatus("Аналитика выключена. Вы можете разрешить её или отказаться.");
    details.open = true;
  }
}
analytics();
