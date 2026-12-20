const { Modal, Notice, Plugin, PluginSettingTab, Setting } = require('obsidian');
const { execFile, execFileSync, spawn } = require('node:child_process');
const path = require('node:path');
const { realpathSync, readdirSync, statSync } = require('node:fs');
const { shell } = require('electron');

const projects = {
  'sensor-bench': 'Стенд испытаний датчиков',
  workshop: 'Учебная мастерская',
  'coolant-pump-trial': 'Испытание насоса',
};
const offlineHome = 'AI Journal.md';
const cloudHome = 'Облачное испытание/AI Journal.md';
const stages = {
  configuration: 'Проверка настроек',
  recovery: 'Проверка предыдущего обновления',
  checkpoint: 'Проверка ранее обработанных данных',
  sources: 'Проверка выбранных переписок',
  plans: 'Отбор изменений',
  model: 'ChatGPT читает переписку',
  validation: 'Проверка предложений и цитат',
  staging: 'Подготовка заметок',
  commit: 'Сохранение знаний',
  presentation: 'Обновление страниц Obsidian',
};
const errors = {
  source_check_failed: 'Локальная проверка источников не пройдена.',
  request_too_large: 'Не удалось уместить данные в один запрос. Размер и причина указаны в подробностях.',
  cancelled: 'Отправка отменена.',
  preview_changed: 'Подготовленный контекст изменился. Откройте предпросмотр заново.',
  model_request_failed: 'Не удалось получить пригодный ответ модели.',
  proposal_invalid: 'Полученный ответ не соответствует формату предложений.',
  proposal_rejected: 'Предложения не прошли проверку цитат, ссылок или версий.',
  worker_exit_after_result: 'Обновление завершилось с ошибкой. Проверяем, сохранились ли знания.',
  worker_result_missing: 'Обновление прервалось. Проверяем, сохранились ли знания.',
  worker_event_too_large: 'Служебное сообщение превысило допустимый размер.',
  worker_invalid_event: 'Служебное сообщение не удалось прочитать.',
  worker_ui_callback: 'Obsidian не смог обработать служебное сообщение.',
  worker_timeout: 'Истекло время ожидания рабочего процесса.',
  worker_start: 'Не удалось запустить рабочий процесс.',

  request_failed: 'Проверьте зависимости, настройки сети и локальное хранилище.',
  update_failed: 'Обновление базы прервано.',
  publication_failed: 'Представление не опубликовано. Существующие правки сохранены.',
  configuration_failed: 'Не удалось подготовить синтетическое хранилище.',
  usage_limit: 'Достигнут лимит ChatGPT. Проверьте настройки использования.',
  usage_unavailable: 'ChatGPT временно не сообщает доступный лимит.',
  reauthorize: 'Войдите через ChatGPT.',
  logout_required: 'Завершите старый сеанс и войдите снова.',
  account_mismatch: 'Выбран другой аккаунт. Используйте аккаунт установленной регистрации.',
  credential_storage: 'Не удалось открыть защищённое хранилище Windows.',
  session_busy: 'Сеанс занят другим процессом.',
  review_unavailable: 'Не удалось открыть или сохранить предложение. Обновите список и проверьте состояние базы.',
  review_stale: 'Предложение уже рассмотрено или знание изменилось. Откройте его заново.',
  review_busy: 'База занята другим обновлением. Повторите после его завершения.',
  review_invalid_sources: 'Исходные цитаты не удалось подтвердить по сохранённым снимкам.',
  review_validation_failed: 'Решение не прошло проверку цитат, авторства, версии или дублей.',
  review_open_conflict: 'У этой записи есть открытый конфликт. Существующее знание сохранено.',
  review_details_too_large: 'Запись слишком велика для окна проверки. Откройте исходную заметку.',
};
const defaultSettings = { selected: [] };

const sourceIssues = {
  vault_not_found: 'Папка Vault не найдена. Выберите её заново.',
  vault_path_unsafe: 'Путь к Vault недоступен или проходит через перенаправление.',
  chatbridge_not_installed: 'В выбранной папке нет установленного AI ChatBridge. Выберите корневую папку Vault с экспортом.',
  manifest_unavailable: 'Не удалось прочитать манифест AI ChatBridge.',
  invalid_manifest: 'Манифест AI ChatBridge повреждён или относится к другому плагину.',
  build_unavailable: 'Не удалось прочитать установленную сборку AI ChatBridge.',
  unsupported_chatbridge_version: 'Эта версия AI ChatBridge пока не проверена.',
  unsupported_chatbridge_build: 'SHA‑256 сборки AI ChatBridge не совпадает с проверенным.',
  multiple_computer_histories: 'ChatBridge хранит несколько историй компьютеров. Проверьте настройки экспорта или выберите другое хранилище.',
  computer_history_not_found: 'История компьютера не найдена. Проверьте, что ChatBridge уже сохранил экспорт.',
  computer_history_unavailable: 'Каталог историй компьютеров недоступен.',
  history_unavailable: 'Не удалось открыть выбранный файл истории компьютера.',
  invalid_computer_file: 'Сохранённый источник ChatBridge недоступен. Подключите хранилище заново.',
  chatbridge_settings_unavailable: 'Настройки ChatBridge недоступны. Проверьте экспорт в ChatBridge.',
  chatbridge_settings_invalid: 'Настройки путей ChatBridge имеют неподдерживаемый формат.',
  account_path_ambiguous: 'Для аккаунта найдено несколько расположений экспорта. Проверьте настройки в ChatBridge.',
  raw_root_undetermined: 'Расположение экспорта не определилось. Проверьте настройки в ChatBridge.',
  raw_root_not_found: 'Папка экспорта не найдена. Проверьте настройки экспорта в ChatBridge.',
  unsafe_configured_raw_root: 'В настройках ChatBridge указан недопустимый путь к JSON.',
  unsafe_raw_root: 'Разрешена только отдельная папка JSON внутри выбранного Vault, без ссылок.',
  invalid_index_pages: 'В индексе повреждён список страниц чата.',
  preflight_page_count_limit: 'Превышен лимит страниц чата.',
  preflight_page_size_limit: 'Страница JSON превышает локальный лимит.',
  preflight_chat_budget: 'Превышен локальный объём одного чата.',
  preflight_read_budget: 'Для страницы не хватает общего бюджета локальной проверки.',
  raw_missing_or_unsafe: 'Файл экспорта отсутствует, недоступен или не прошёл проверку пути.',
  raw_revision_mismatch: 'Метка времени чата не соответствует формату этой версии экспорта.',
  export_overlaps_trial: 'Выбранные Vault вложены друг в друга или пересекаются с локальным профилем AI Journal.',
  raw_overlaps_journal: 'Папка экспорта пересекается с папкой AI Journal. Выберите отдельный каталог JSON в настройках ChatBridge.',
  invalid_chat_selection: 'Отметьте хотя бы один чат или явно выберите весь проект.',
  selected_chat_unavailable: 'Один из выбранных чатов больше недоступен в этом проекте. Перечитайте каталог и проверьте выбор.',
  too_many_catalog_chats: 'Список чатов превышает допустимый размер.',
  raw_outside_approved_root: 'Текущий JSON чата находится вне разрешённой папки экспорта.',
  chatbridge_settings_changed: 'Пути ChatBridge изменились во время проверки. Повторите её после обновления.',
};

function requestSizeMessage(size) {
  if (!size || !['knowledge', 'minimum_fragment', 'portion'].includes(size.scope)
      || !['knowledge_bytes', 'base_bytes', 'minimum_bytes', 'limit_bytes'].every(key =>
        Number.isSafeInteger(size[key]) && size[key] >= 0)) return '';
  const kib = n => (n / 1024).toLocaleString('ru-RU', { maximumFractionDigits: 1 }) + ' КиБ';
  const explanation = {
    knowledge: ' обязательный контекст исчерпал лимит.',
    minimum_fragment: ' обязательный контекст и один исходный фрагмент превышают лимит.',
    portion: ' обязательный контекст вырос после подготовки порции. Повторите обновление, чтобы пересчитать план.',
  };
  return ' Причина —' + explanation[size.scope] + ' Контекст ' + kib(size.base_bytes)
    + ' (из них знания ' + kib(size.knowledge_bytes) + '), минимум с фрагментом '
    + kib(size.minimum_bytes) + ', предел ' + kib(size.limit_bytes) + '.'
    + (size.scope === 'portion' ? '' : ' Для продолжения нужен отдельно согласованный способ сократить обязательный контекст или изменить предел.');
}

function validationDetails(diagnostic) {
  const reasons = {
    batch_schema: 'Ответ не соответствует схеме предложений.',
    input_lists: 'Некорректные списки снимков или знаний.',
    invalid_validator_inputs: 'Локальные снимки или знания не соответствуют формату.',
    invalid_source_snapshot: 'Снимок некорректен или повторяется.',
    invalid_source_message: 'Реплика в локальном снимке не прошла проверку.',
    invalid_snapshot_fingerprint: 'Контрольная сумма локального снимка не совпала.',
    reference_schema: 'Ссылка на источник имеет неверный формат.',
    source_not_offered: 'Идентификатор источника отсутствует в этой порции.',
    snapshot_mismatch: 'Идентификатор снимка не принадлежит указанному источнику.',
    locator_out_of_range: 'Локатор не указывает на реплику в этом снимке.',
    author_mismatch: 'Указанный автор не совпадает с автором реплики.',
    quote_not_verbatim: 'Цитата не встречается дословно в указанной реплике.',
    unknown_knowledge: 'Запись с указанным идентификатором отсутствует.',
    version_mismatch: 'Версия записи не совпадает с текущей.',
    knowledge_project_mismatch: 'Запись и источник принадлежат разным проектам.',
    mixed_project_references: 'Ссылки операции относятся к разным проектам.',
    missing_author_evidence: 'В источниках нет цитаты нужного автора: решение подтверждает пользователь, рекомендацию даёт ассистент.',
    duplicate_content: 'Содержимое уже есть в базе или повторено в этой партии.',
    knowledge_already_exists: 'Операция создания совпала с существующим знанием.',
    repeated_target: 'Одна запись затронута несколькими операциями партии.',
    placement_requires_review: 'Принадлежность записи ещё требует решения пользователя.',
    organization_label_too_long: 'Название или категория превышает допустимую длину.',
    invalid_conflict_state: 'Локальные сведения о конфликте некорректны.',
    invalid_conflict_target: 'Некорректная цель конфликта.',
    ambiguous_open_conflicts: 'Для одной записи открыто несколько конфликтов.',
    untrusted_resolution: 'Отсутствует доверенное разрешение конфликта.',
    unknown_or_closed_conflict: 'Конфликт отсутствует или уже закрыт.',
    invalid_or_repeated_resolution: 'Разрешение конфликта неверное или повторное.',
    invalid_resolution_choice: 'Выбор пользователя и предлагаемая операция не совпадают.',
    duplicate_knowledge_id: 'В текущих знаниях повторяется идентификатор.',
    invalid_project: 'Для источника или знания не указан допустимый проект.',
    ambiguous_duplicate_project: 'Не удалось определить проект для проверки дубликата.',
    repeated_conflict: 'Конфликт уже зарегистрирован.',
    missing_matching_approval: 'Для изменения конфликтной записи отсутствует согласие пользователя.',
    missing_approved_revision: 'В партии отсутствует ранее согласованное изменение.',
  };
  if (!Object.hasOwn(reasons, diagnostic?.reason)) return '';
  const location = (Number.isSafeInteger(diagnostic.operation) && diagnostic.operation > 0
    ? ' Операция ' + diagnostic.operation : '')
    + (Number.isSafeInteger(diagnostic.reference) && diagnostic.reference > 0
      ? ', ссылка ' + diagnostic.reference : '');
  return ' ' + (location ? location.trimStart() + ' · ' : '') + reasons[diagnostic.reason]
    + ' (' + diagnostic.reason + ')';
}


function trialFailure(event) {
  const entries = Object.entries(event?.issues ?? {}).filter(([key, count]) =>
    /^[a-z_]{3,60}$/.test(key) && Number.isSafeInteger(count) && count > 0);
  const versions = [event?.detected_version, ...(Array.isArray(event?.supported_versions)
    ? event.supported_versions.slice(0, 8) : [])].filter(version =>
    typeof version === 'string' && /^\d{1,4}(?:\.\d{1,4}){1,3}$/.test(version));
  const details = versions.length ? ' Версии (найденная, если определена, и поддерживаемые): ' + versions.join(', ') + '.' : '';
  const message = errors[event?.code] ?? errors.source_check_failed;
  const status = Number.isSafeInteger(event?.http_status) ? ' HTTP ' + event.http_status + '.' : '';
  const detail = typeof event?.model_kind === 'string' ? ' Код: ' + event.model_kind + '.' : '';
  const sizes = { sse_stream: 'Поток SSE', final_output: 'Итоговый JSON', output_text_delta: 'Части итогового текста' };
  const data = event?.response_size;
  const bytes = Object.hasOwn(sizes, data?.scope) && Number.isSafeInteger(data.observed_bytes)
    && Number.isSafeInteger(data.limit_bytes) ? ' ' + sizes[data.scope] + ' · '
      + (data.complete ? '' : 'не менее ') + data.observed_bytes.toLocaleString('ru-RU')
      + ' байт при лимите ' + data.limit_bytes.toLocaleString('ru-RU') + ' байт.' : '';
  const events = Number.isSafeInteger(event?.event_limit?.observed) && Number.isSafeInteger(event.event_limit.limit)
    ? ' Событий SSE · ' + event.event_limit.observed + ' при лимите ' + event.event_limit.limit + '.' : '';
  const stops = { http_headers: 'ожидание заголовков HTTP', sse_idle: 'пауза между событиями SSE',
    request_total: 'общее время запроса' };
  const timer = event?.timeout;
  const elapsed = Object.hasOwn(stops, timer?.scope)
    ? ' Тайм-аут · ' + stops[timer.scope] + ', предел ' + timer.limit_ms + ' мс, прошло '
      + timer.elapsed_ms + ' мс.' + (Number.isSafeInteger(timer.since_last_event_ms)
        ? ' С последнего события ' + timer.since_last_event_ms + ' мс.' : '')
      + (Number.isSafeInteger(timer.events) ? ' Событий ' + timer.events + '.' : '') : '';
  const connection = event?.transport_failure;
  const connectionStages = { request_setup: 'подготовка запроса', http_headers: 'ожидание заголовков HTTP',
    response_headers: 'проверка заголовков HTTP', sse_detection: 'определение формата потока',
    sse_stream: 'чтение потока SSE' };
  const terminals = ['response.completed', 'response.failed', 'response.incomplete', 'error'];
  const transport = Object.hasOwn(connectionStages, connection?.stage)
    ? ' Сбой транспорта · ' + connectionStages[connection.stage] + ', прошло ' + connection.elapsed_ms
      + ' мс, получено ' + connection.events + ' событий и ' + connection.sse_bytes + ' байт.'
      + (connection.network_code ? ' Сетевой код ' + connection.network_code + '.' : ' Сетевой код недоступен.')
      + (terminals.includes(connection.terminal_event) ? ' Терминальное событие ' + connection.terminal_event + '.'
        : ' Терминальное событие не получено.') : '';
  const request = typeof event?.request_id === 'string' ? ' Request ID ' + event.request_id + '.' : '';
  const step = Object.hasOwn(stages, event?.stage) ? ' Этап «' + stages[event.stage] + '».' : '';
  const exit = Number.isSafeInteger(event?.exit_status) ? ' Код завершения ' + event.exit_status + '.' : '';
  return entries.length ? entries.map(([key, count]) => Object.hasOwn(sourceIssues, key)
    ? sourceIssues[key] + ' (' + key + ' ×' + count + ')' : message + ' ' + key + ' ×' + count).join(' ') + details : message + step + status + detail + bytes + events + elapsed + transport + request + exit + validationDetails(event?.validation);
}


const authStages = {
  auth_profile: 'локальный профиль',
  oidc_discovery: 'OIDC discovery',
  browser: 'вход в браузере',
  oauth_code_exchange: 'обмен кода авторизации',
  oidc_jwks: 'загрузка ключей OpenID',
  oidc_identity: 'проверка ответа OpenID',
  credentials: 'сохранение сеанса',
};
const proxyLabels = {
  environment: 'из окружения', windows: 'из настроек Windows', direct: 'прямое подключение',
};
const authDetails = {
  html_response: 'получен HTML вместо ответа API',
  unexpected_http_response: 'неожиданный HTTP-ответ',
  api_json_error: 'отказ OAuth',
  unexpected_json: 'неожиданный JSON',
  unexpected_redirect: 'перенаправление отклонено',
  timeout: 'истекло время ожидания',
  network: 'сетевая ошибка',
  browser_launch: 'не удалось открыть браузер',
  browser_timeout: 'браузер не вернул результат вовремя',
  browser_callback: 'вход отклонён или ответ браузера недействителен',
  local_or_invalid_response: 'операция прервана или получен недействительный ответ',
};
const launchErrors = {
  proxy_settings_unavailable: 'Не удалось прочитать настройки прокси Windows.',
  proxy_unsupported: 'Настройка прокси Windows не поддерживается. Запустите Obsidian с явными HTTPS_PROXY и NO_PROXY.',
  worker_start: 'Не удалось запустить настроенный Node.js.',
  worker_protocol: 'Не удалось прочитать ответ дочернего Node.js.',
  worker_timeout: 'Дочерний Node.js не завершил операцию вовремя.',
  worker_exit: 'Дочерний Node.js завершился без результата входа.',
  bundle_unavailable: 'Комплект AI Journal неполный. Распакуйте папку ai-journal целиком.',
  python_unavailable: 'Нужен Python 3.13 или новее. Установите его по инструкции в настройках AI Journal.',
  node_unavailable: 'Нужен Node.js с поддержкой системного прокси. Установите его по инструкции в настройках AI Journal.',
};

function loginMessage(event) {
  const rule = code => typeof code === 'string' && Object.hasOwn(launchErrors, code);
  if (rule(event?.code)) return launchErrors[event.code];
  const details = event?.auth ?? {};
  const parts = [
    Object.hasOwn(authStages, details.stage) && authStages[details.stage],
    Number.isInteger(details.status) && details.status >= 100 && details.status <= 599
      && 'HTTP ' + details.status,
    Object.hasOwn(authDetails, details.kind) && authDetails[details.kind],
    [details.provider_code, details.network_code].find(value => typeof value === 'string'
      && /^[A-Za-z][A-Za-z0-9_]{1,63}$/.test(value)),
    typeof details.request_id === 'string'
      && /^(?:req_[a-z0-9_-]{6,80}|[a-f0-9]{16,64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i.test(details.request_id)
      && 'request ID ' + details.request_id,
    Object.hasOwn(proxyLabels, event?.proxy) && 'маршрут Node.js: ' + proxyLabels[event.proxy],
  ].filter(Boolean);
  if (!parts.length) return errors[event?.code] ?? launchErrors.worker_exit;
  const known = event.code !== 'request_failed' && errors[event.code];
  return (known || 'Вход через ChatGPT не завершён.') + ' ' + parts.join(' · ');
}

function launchError(code) {
  return Object.assign(new Error(code), { code });
}

function runtimeEnvironment(env) {
  return Object.fromEntries(['SystemRoot', 'PATH', 'LOCALAPPDATA', 'TEMP', 'TMP']
    .filter(key => Object.hasOwn(env, key)).map(key => [key, env[key]]));
}

function candidateDirectories(env, kind) {
  const installed = [];
  if (kind === 'python') {
    for (const [base, suffix] of [[env.LOCALAPPDATA, 'Programs/Python'], [env.ProgramFiles, '']]) {
      if (!base || !path.isAbsolute(base)) continue;
      const parent = path.join(base, suffix);
      try {
        for (const name of readdirSync(parent).filter(name => /^Python3\d{2}(?:-arm64|-64|-32)?$/i.test(name)).sort().reverse()) {
          installed.push(path.join(parent, name));
        }
      } catch { /* Optional install directory. */ }
    }
  } else {
    for (const [base, suffix] of [[env.ProgramFiles, 'nodejs'], [env['ProgramFiles(x86)'], 'nodejs'],
      [env.LOCALAPPDATA, 'Programs/nodejs']]) {
      if (base && path.isAbsolute(base)) installed.push(path.join(base, suffix));
    }
  }
  const inherited = (env.PATH ?? env.Path ?? '').split(path.delimiter).map(entry => entry.trim().replace(/^"(.*)"$/, '$1'));
  return [...installed, ...inherited.filter(dir => path.isAbsolute(dir))];
}

function insideDirectory(candidate, directory) {
  const relative = path.relative(directory, candidate);
  return relative === '' || (relative !== '..' && !relative.startsWith('..' + path.sep) && !path.isAbsolute(relative));
}

async function probeRuntime(kind, file, root, env) {
  const args = kind === 'python'
    ? ['-I', '-S', '-c', 'import sys; print(".".join(map(str, sys.version_info[:3])))']
    : ['--use-env-proxy', '--version'];
  try {
    const version = await new Promise((resolve, reject) => {
      execFile(file, args, { cwd: root, env: runtimeEnvironment(env), windowsHide: true,
        maxBuffer: 4096, timeout: 3000 }, (error, stdout) => error ? reject(error) : resolve(stdout.trim()));
    });
    const match = /^v?(\d+)\.(\d+)\.(\d+)$/.exec(version);
    if (!match) return null;
    const [, major, minor] = match.map(Number);
    const supported = kind === 'python' ? major === 3 && minor >= 13 : major >= 22;
    return supported ? version.replace(/^v/, '') : null;
  } catch { return null; }
}

async function compatibleRuntime(kind, vault, root, env) {
  const seen = new Set();
  for (const dir of candidateDirectories(env, kind)) {
    const file = path.join(dir, kind + '.exe');
    try {
      if (/(?:^|[\\/])WindowsApps(?:[\\/]|$)/i.test(file)) continue;
      const canonical = realpathSync.native(file);
      const key = canonical.toLowerCase();
      if (seen.has(key) || insideDirectory(canonical, vault) || !statSync(canonical).isFile()) continue;
      seen.add(key);
      if (await probeRuntime(kind, canonical, root, env)) return canonical;
    } catch { /* Continue to the next compatible executable. */ }
  }
  return null;
}

const componentTitles = { python: 'Python', node: 'Node.js' };
const setupStages = { download: 'Загрузка', verify: 'Проверка контрольной суммы', extract: 'Распаковка',
  test: 'Проверка запуска' };
const setupErrors = {
  setup_cancelled: 'Установка отменена. Готовые компоненты сохранены.',
  setup_network: 'Не удалось скачать компонент. Проверьте подключение и повторите установку.',
  setup_proxy: 'Прокси запрашивает авторизацию. Проверьте подключение Windows и повторите установку.',
  setup_timeout: 'Поставщик слишком долго не отвечал. Повторите установку.',
  setup_integrity: 'Полученный файл не совпадает с проверенной версией. Запуск отменён.',
  setup_archive: 'Архив не прошёл проверку структуры. Запуск отменён.',
  setup_path: 'Windows не разрешила запись в локальный каталог AI Journal или путь недоступен.',
  setup_space: 'Не хватает места для установки. Освободите место и повторите попытку.',
  setup_incompatible: 'Компонент скачан, но Windows не смогла его запустить.',
  setup_existing: 'Ранее установленный компонент повреждён или блокируется Windows. Подробности в инструкции.',
  setup_plan_changed: 'Список недостающих компонентов изменился. Проверьте его перед загрузкой.',
  setup_unavailable: 'Не удалось запустить установку. Проверьте политику запуска Windows и повторите попытку.',
};

function downloadSize(bytes) {
  return (bytes / 1024 ** 2).toLocaleString('ru-RU', { maximumFractionDigits: 1 }) + ' МиБ';
}

function runtimeFiles(candidate) {
  try {
    if (typeof candidate !== 'string' || !path.isAbsolute(candidate)) return false;
    return ['obsidian/worker.mjs', 'obsidian/python_runtime.mjs', 'obsidian/runtime_setup.cjs',
      'obsidian/runtime_setup.ps1', 'ai_journal/__main__.py', 'research/node_modules/openai/package.json']
      .every(file => statSync(path.join(candidate, file)).isFile());
  } catch { return false; }
}

function pickWindowsFolder() {
  const system = process.env.SystemRoot;
  if (!system || !path.isAbsolute(system)) return Promise.reject(launchError('folder_picker_unavailable'));
  const executable = path.join(system, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const script = "$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Windows.Forms; "
    + "$dialog=New-Object System.Windows.Forms.FolderBrowserDialog; $dialog.ShowNewFolderButton=$false; "
    + "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
    + "try { if($dialog.ShowDialog() -eq 'OK'){[Console]::Write($dialog.SelectedPath)} } finally {$dialog.Dispose()}";
  return new Promise((resolve, reject) => {
    execFile(executable, ['-NoProfile', '-STA', '-NonInteractive', '-Command', script],
      { encoding: 'utf8', timeout: 180_000, maxBuffer: 64 * 1024, windowsHide: true },
      (error, stdout) => {
        if (error || (stdout && !path.isAbsolute(stdout))) reject(launchError('folder_picker_unavailable'));
        else resolve(stdout);
      });
  });
}


function windowsProxy() {
  const system = process.env.SystemRoot;
  if (!system || !path.isAbsolute(system)) throw launchError('proxy_settings_unavailable');
  const command = "$ErrorActionPreference='Stop'; "
    + "$key='Software\\Microsoft\\Windows\\CurrentVersion\\Internet Settings'; "
    + "$policy=Get-ItemProperty -LiteralPath ('HKLM:\\Software\\Policies\\Microsoft\\Windows\\CurrentVersion\\Internet Settings') -ErrorAction SilentlyContinue; "
    + "$hive=if($policy.ProxySettingsPerUser -eq 0){'HKLM:'}else{'HKCU:'}; "
    + "$p=Get-ItemProperty -LiteralPath ($hive+'\\'+$key); "
    + "@{enabled=([int]$p.ProxyEnable -eq 1);server=[string]$p.ProxyServer;pac=[bool]$p.AutoConfigURL;exclude=[string]$p.ProxyOverride}|ConvertTo-Json -Compress";
  try {
    return JSON.parse(execFileSync(path.join(system, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
      ['-NoProfile', '-NonInteractive', '-Command', command],
      { encoding: 'utf8', timeout: 5000, maxBuffer: 8192, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] }));
  } catch {
    throw launchError('proxy_settings_unavailable');
  }
}

function proxyUrl(value) {
  if (!/^(?:https?:\/\/)?(?:[a-z0-9.-]+|\[[a-f0-9:]+\]):[0-9]{1,5}$/i.test(value)) {
    throw launchError('proxy_unsupported');
  }
  try {
    const url = new URL(value.includes('://') ? value : 'http://' + value);
    if (url.port === '0') throw new Error();
    return url.origin;
  } catch {
    throw launchError('proxy_unsupported');
  }
}

function networkEnv(parent, readWindows = windowsProxy) {
  const inherited = new Map(Object.entries(parent).map(([key, value]) => [key.toUpperCase(), value]));
  const env = Object.fromEntries(['HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY']
    .filter(key => inherited.get(key)).map(key => [key, inherited.get(key)]));
  let proxy = 'direct';
  if (env.HTTPS_PROXY) {
    proxy = 'environment';
  } else {
    const system = readWindows();
    if (system.pac) throw launchError('proxy_unsupported');
    if (system.enabled) {
      const value = system.server.trim();
      const assignments = new Map();
      for (const setting of value.split(';')) {
        const match = /^(https?|ftp|socks)=\s*(.+)$/i.exec(setting.trim());
        if (match) assignments.set(match[1].toLowerCase(), match[2]);
      }
      const https = value.includes('=') ? assignments.get('https') : value;
      if (!https) throw launchError('proxy_unsupported');
      env.HTTPS_PROXY = proxyUrl(https);
      const http = assignments.get('http');
      if (!env.HTTP_PROXY && http) env.HTTP_PROXY = proxyUrl(http);
      if (!env.NO_PROXY && system.exclude) {
        env.NO_PROXY = system.exclude.split(';').map(item => item.trim())
          .filter(item => item && item.toLowerCase() !== '<local>').join(',');
      }
      proxy = 'windows';
    }
  }
  env.NO_PROXY = [...new Set([...(env.NO_PROXY ?? '').split(',').map(item => item.trim()).filter(Boolean),
    'localhost', '127.0.0.1', '::1', '[::1]'])].join(',');
  return { env, proxy };
}

const realDefaults = { vault: '', computer: '', raw_root: '', account: '', project: '' };
const chatIdPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const maxSelectedChats = 200;
const runIdPattern = /^[0-9a-f]{32}$/;

function rememberedRuns(value) {
  if (!Array.isArray(value)) return [];
  return [...new Set(value.filter(id => typeof id === 'string' && runIdPattern.test(id)))].slice(-20_000);
}

function sourceOptions(config) {
  return Object.fromEntries(Object.keys(realDefaults).map(key => [key, config[key]]));
}

function selectedChatIds(value) {
  if (value === null) return null;
  if (!Array.isArray(value) || value.length > maxSelectedChats
      || value.some(id => typeof id !== 'string' || !chatIdPattern.test(id))
      || new Set(value).size !== value.length) return [];
  return [...value];
}

class TrialConsent extends Modal {
  constructor(app, event, respond) {
    super(app);
    this.event = event;
    this.respond = respond;
  }

  onOpen() {
    this.setTitle('Отправить выбранные данные в ChatGPT?');
    const e = this.event;
    this.contentEl.addClass('ai-journal-ui');
    this.contentEl.createEl('h3', { text: e.project_name || 'Выбранный проект' });
    this.contentEl.createEl('p', { text: (e.chat_scope === 'selected' ? 'Выбранные чаты' : 'Весь проект')
      + ' · Проверено: ' + e.verified_chats + ' · С изменениями: ' + e.changed_chats });
    const scope = e.chat_scope === 'selected' ? 'для выбранных переписок' : 'для всего проекта';
    this.contentEl.createEl('p', { text: 'К отправке: ' + e.round_requests + ' · Оценка ' + scope + ': ' + e.planned_requests });
    this.contentEl.createEl('p', { text: 'Оценка входных токенов: ' + e.approx_round_tokens
      + ' в этом запуске, ' + e.approx_input_tokens + ' ' + scope + '. Ответы учитываются отдельно.' });
    if (e.image_parts) this.contentEl.createEl('p', { text: 'В экспорте есть вложения-изображения (' + e.image_parts
      + '). Испытание обрабатывает доступный текст. Содержимое изображений в модель не передаётся.' });
    if (e.series) this.contentEl.createEl('p', { text: 'После подтверждения серия выполняется автоматически. '
      + 'Пауза и остановка вступают в силу после текущего запроса. Продолжить можно в течение 30 минут.' });
    this.contentEl.createEl('p', { text: e.preview
      ? 'Подтверждение отправит один реальный запрос в ChatGPT. Знания из ответа сохранятся после проверки. Отмена ничего не отправляет. Подтверждение доступно в течение пяти минут.'
      : 'Сверьте состав и дату экспорта в ChatBridge. Разрешение действует для показанного набора переписок и истекает через 90 секунд.' });
    let send;
    let approved = false;
    let reviewed = !e.preview;
    const refresh = () => send?.setDisabled(!approved || !reviewed);
    if (e.preview) {
      const section = this.contentEl.createEl('details');
      section.createEl('summary', { text: 'Просмотреть переписку и контекст' });
      section.addEventListener('toggle', () => {
        if (!section.open || reviewed) return;
        reviewed = true;
        this.renderPreview(section, e.preview);
        refresh();
      });
    }
    new Setting(this.contentEl).setName('Я сверил экспорт, проверил чаты на секреты и разрешаю отправку')
      .addToggle(toggle => toggle.onChange(value => { approved = value; refresh(); }));
    new Setting(this.contentEl)
      .addButton(button => button.setButtonText('Отмена').onClick(() => this.close()))
      .addButton(button => {
        send = button.setButtonText('Отправить в ChatGPT').setWarning().setDisabled(true);
        send.onClick(() => { if (approved && reviewed) { this.finish(true); this.close(); } });
      });
  }

  renderPreview(section, data) {
    const request = JSON.parse(data.request);
    const input = request.input[0].content;
    const context = JSON.parse(input.slice('DATA JSON\n'.length));
    const body = section.createDiv({ cls: 'ai-journal-preview' });
    const text = (parent, value) => parent.createEl('p', { text: value, cls: 'ai-journal-text' });
    const groups = new Map();
    for (const snapshot of context.snapshots) {
      const meta = data.labels?.[snapshot.source_id];
      const key = meta?.group ?? Object.values(data.labels ?? {})[0]?.group ?? 'preview-chat';
      if (!groups.has(key)) groups.set(key, { title: meta?.title, messages: [] });
      const group = groups.get(key);
      group.title ||= meta?.title;
      for (const message of snapshot.messages) group.messages.push({ message, date: meta?.date });
    }
    body.createEl('h4', { text: 'Переписка, которую обработает ChatGPT' });
    let number = 0;
    for (const { title, messages } of groups.values()) {
      number++;
      const chat = body.createDiv({ cls: 'ai-journal-chat' });
      chat.createEl('h5', { text: title || 'Чат · название недоступно (' + number + ')' });
      for (const { message, date } of messages) {
        chat.createEl('p', { cls: 'ai-journal-caption',
          text: (message.author === 'user' ? 'Пользователь' : 'Ассистент') + (date ? ' · ' + new Date(date).toLocaleString('ru-RU') : '') });
        text(chat, message.content);
      }
    }
    if (context.previous_chat_context) {
      body.createEl('h4', { text: 'Предшествующий текст' });
      text(body, context.previous_chat_context);
    }
    if (context.earlier_text_outside_tail) text(body, 'Более ранний текст здесь не отправляется.');
    if (context.unavailable_chat_image_parts) text(body, 'Изображения здесь не отправляются.');
    if (context.knowledge.length) {
      body.createEl('h4', { text: 'Знания проекта, включённые в запрос' });
      for (const row of context.knowledge) {
        body.createEl('p', { cls: 'ai-journal-caption', text: row.title || 'Запись' });
        text(body, row.content);
      }
    }
    const details = body.createEl('details');
    details.createEl('summary', { text: 'Полный запрос и технические сведения · ' + data.size + ' байт' });
    details.addEventListener('toggle', () => {
      if (!details.open || details.lastElementChild?.tagName === 'PRE') return;
      details.createEl('pre', { text: data.request, cls: 'ai-journal-text' });
    });
  }

  finish(approved) {
    const respond = this.respond;
    this.respond = null;
    respond?.({ id: this.event.id, approved });
  }

  onClose() {
    this.finish(false);
    this.event.preview = undefined;
    this.contentEl.empty();
  }
}

function modelUsageText(event) {
  const parts = [];
  if (Number.isSafeInteger(event.elapsed_ms)) parts.push(event.elapsed_ms + ' мс');
  for (const [key, label] of [['input', 'вход'], ['output', 'выход'], ['total', 'всего'], ['cached', 'из кеша'], ['reasoning', 'рассуждение']]) {
    if (Number.isSafeInteger(event.usage?.[key])) parts.push(label + ' ' + event.usage[key]);
  }
  if (Number.isSafeInteger(event.sse_bytes)) parts.push('SSE ' + event.sse_bytes + ' байт');
  if (Number.isSafeInteger(event.output_bytes)) parts.push('ответ ' + event.output_bytes + ' байт');
  return parts.length ? ' · ' + parts.join(' · ') : '';
}

class ReviewWindow extends Modal {
  constructor(plugin) {
    super(plugin.app);
    this.plugin = plugin;
  }

  onOpen() {
    this.closed = false;
    this.setTitle('Требует внимания');
    this.contentEl.addClass('ai-journal-ui');
    this.status = this.contentEl.createEl('p', { attr: { 'aria-live': 'polite' } });
    this.body = this.contentEl.createDiv();
    void this.list();
  }

  onClose() {
    this.closed = true;
    this.contentEl.empty();
  }

  button(body, label, action) {
    const button = body.createEl('button', { text: label, attr: { type: 'button' } });
    button.addEventListener('click', () => { if (!this.loading) return action(); });
    return button;
  }

  async ask(request, success) {
    if (this.loading || this.closed) return;
    this.loading = true;
    this.status.setText('Проверяем сохранённые данные…');
    let response;
    try {
      response = await this.plugin.reviewRequest(request);
    } catch (error) {
      if (!this.closed) this.status.setText(errors[error.code] || errors.review_unavailable);
      return;
    } finally {
      this.loading = false;
    }
    if (this.closed) return;
    this.status.setText('');
    success(response);
  }

  page(event, offset, navigate, select, caption) {
    const items = this.body.createEl('ul');
    for (const item of event.items) this.button(items.createEl('li'), caption(item), () => select(item));
    if (offset > 0) this.button(this.body, 'Предыдущая страница', () => navigate(Math.max(0, offset - 40)));
    if (offset + event.items.length < event.total && event.items.length) {
      this.button(this.body, 'Следующая страница', () => navigate(offset + event.items.length));
    }
  }

  list(offset = 0) {
    return this.ask({ action: 'list', offset }, event => {
      this.body.empty();
      this.body.createEl('p', { text: event.total ? 'Предложений на проверке: ' + event.total
        : 'Предложений на проверке нет.' });
      if (event.publication_pending) this.button(this.body, 'Обновить страницы Obsidian',
        () => this.ask({ action: 'publish' }, response => this.saved(undefined, response)));
      this.page(event, offset, next => this.list(next), item => this.detail(item.id),
        item => item.title + ' · ' + item.project);
    });
  }

  article(value) {
    this.body.createEl('h3', { text: value.title });
    this.body.createEl('p', { text: value.content, cls: 'ai-journal-text' });
    const sources = this.body.createEl('details');
    sources.createEl('summary', { text: 'Источники и дословные цитаты' });
    for (const ref of value.sources) {
      const author = ref.author === 'user' ? 'Пользователь' : ref.author === 'assistant' ? 'ChatGPT' : ref.author;
      sources.createEl('p', { text: author + ' · реплика ' + (ref.locator + 1) });
      sources.createEl('blockquote', { text: ref.quote, cls: 'ai-journal-text' });
      sources.createEl('p', { text: 'Снимок: ' + ref.snapshot_id, cls: 'ai-journal-caption' });
    }
  }

  detail(id) {
    return this.ask({ action: 'detail', id }, proposal => this.showProposal(proposal));
  }

  showProposal(proposal) {
    this.body.empty();
    this.article(proposal);
    this.body.createEl('p', { text: proposal.reason });
    this.button(this.body, 'Принять как новое знание', () => this.confirm(proposal, 'accept'));
    this.button(this.body, 'Обновить существующее знание', () => this.targets(proposal));
    this.button(this.body, 'Отклонить предложение', () => this.confirm(proposal, 'reject'));
    this.button(this.body, 'Оставить на проверке', () => this.list());
  }

  targets(proposal, offset = 0, query = '') {
    const id = proposal.id;
    return this.ask({ action: 'targets', id, offset, query }, event => {
      this.body.empty();
      this.body.createEl('h3', { text: 'Выберите актуальное знание этого проекта' });
      const field = this.body.createEl('input', { attr: { type: 'search', maxlength: '120',
        'aria-label': 'Поиск по названиям знаний' } });
      field.value = query;
      this.button(this.body, 'Найти', () => this.targets(proposal, 0, field.value));
      if (!event.total) this.body.createEl('p', { text: 'Подходящих знаний нет. Записи с открытым конфликтом недоступны.' });
      this.page(event, offset, next => this.targets(proposal, next, query),
        item => this.ask({ action: 'target', id, target: item.id }, target => this.confirm(proposal, 'revise', target)),
        item => item.title + ' · версия ' + item.version);
      this.button(this.body, 'Назад', () => this.showProposal(proposal));
    });
  }

  confirm(proposal, choice, target) {
    this.body.empty();
    this.article(proposal);
    if (target) {
      this.body.createEl('p', { text: 'Текущая версия ' + target.version + '. Она сохранится в истории.' });
      this.article(target);
    }
    const label = { accept: 'Принять как новое знание', revise: 'Сохранить новую версию', reject: 'Отклонить предложение' };
    this.body.createEl('p', { text: 'Решение сохраняется локально.' });
    this.button(this.body, label[choice], () => this.ask({
      action: 'decide', id: proposal.id, ticket: proposal.ticket, choice,
      ...(target ? { target: target.id, target_ticket: target.ticket } : {}),
    }, event => this.saved(proposal.id, event)));
    this.button(this.body, 'Назад', () => this.showProposal(proposal));
  }

  saved(id, result) {
    this.body.empty();
    this.status.setText(result.published ? 'Решение сохранено. Страницы Obsidian обновлены.'
      : 'Решение сохранено. Страницы Obsidian не обновились. Существующие правки сохранены.');
    if (!result.published) this.button(this.body, 'Повторить публикацию',
      () => this.ask({ action: 'publish', id }, event => this.saved(id, event)));
    this.button(this.body, 'К списку предложений', () => this.list());
  }
}

class JournalWindow extends Modal {
  constructor(plugin, testing = false, resultOnly = false) {
    super(plugin.app);
    this.plugin = plugin;
    this.testing = testing;
    this.resultOnly = resultOnly;
  }

  onOpen() {
    this.closed = false;
    this.setTitle(this.resultOnly ? 'Последний результат AI Journal' : this.testing ? 'Испытание AI Journal' : 'Обновить знания');
    this.contentEl.addClass('ai-journal-ui');
    if (this.resultOnly) {
      this.summary = this.contentEl.createDiv({ cls: 'ai-journal-summary', attr: { 'aria-live': 'polite' } });
      const ids = rememberedRuns(this.plugin.settings.lastResultRuns);
      if (ids.length) void this.showCommittedSummary(new Set(ids));
      else this.summary.createEl('p', { text: 'Здесь появятся изменения после первого сохранённого обновления в этой версии.' });
      return;
    }
    const reviewButton = this.contentEl.createEl('button', { text: 'Требует внимания', attr: { type: 'button' } });
    reviewButton.addEventListener('click', () => {
      this.close();
      new ReviewWindow(this.plugin).open();
    });
    this.project = this.contentEl.createEl('h3', { text: this.projectName() });
    this.seriesState = 'idle';
    if (!this.testing && this.plugin.settings.real.project) {
      void this.plugin.ensureProjectName?.().then(() => { if (!this.closed && !this.plugin.running) this.project.setText(this.projectName()); });
    }
    this.counts = this.contentEl.createEl('p');
    this.meter = this.contentEl.createEl('progress', { attr: { 'aria-label': 'Сохранено из выбранного объёма', hidden: '' } });
    this.estimate = this.contentEl.createEl('p', { cls: 'ai-journal-caption' });
    this.stage = this.contentEl.createEl('p', { attr: { 'aria-live': 'polite' } });
    this.tokens = this.contentEl.createEl('p');
    this.status = this.contentEl.createEl('p', { attr: { 'aria-live': 'polite' } });
    this.summary = this.contentEl.createDiv({ cls: 'ai-journal-summary' });
    const details = this.contentEl.createEl('details');
    details.createEl('summary', { text: 'Технические подробности' });
    this.progress = details.createEl('ol');
    const real = this.plugin.isTestVault(true) || Boolean(this.plugin.hostVault());
    if (real && !this.testing) {
      let mode = 'limited';
      let value = '1';
      let limit;
      new Setting(this.contentEl).setName('Объём обновления').addDropdown(dropdown => dropdown
        .addOption('limited', 'Ограниченное количество запросов')
        .addOption('all', this.plugin.settings.real.chat_ids === null
          ? 'Весь оставшийся объём проекта' : 'Весь оставшийся объём выбранных переписок')
        .setValue(mode).onChange(next => {
          mode = next;
          limit.settingEl.hidden = mode === 'all';
        }));
      limit = new Setting(this.contentEl).setName('Количество запросов')
        .addText(text => text.setValue(value).onChange(next => { value = next; }));
      new Setting(this.contentEl)
        .addButton(button => { this.previewButton = button.setButtonText('Предпросмотр одного запроса')
          .onClick(() => this.run('run-real-one')); })
        .addButton(button => {
          this.startButton = button.setButtonText('Проверить и обновить').setCta().onClick(() => {
            const count = Number(value);
            if (mode === 'limited' && (!/^[1-9][0-9]*$/.test(value) || !Number.isSafeInteger(count))) {
              this.status.setText('Укажите целое положительное число запросов.');
              return;
            }
            return this.run('run-real-series', mode === 'limited' ? count : null);
          });
        });
      this.controls = new Setting(this.contentEl)
        .addButton(button => { this.pauseButton = button.setButtonText('Приостановить').onClick(() => this.togglePause()); })
        .addButton(button => { this.stopButton = button.setButtonText('Остановить').onClick(() => this.stopSeries()); });
      this.controls.settingEl.hidden = true;
    } else if (this.testing && real) {
      new Setting(this.contentEl).setName('Разрешённый локальный проект')
        .addButton(button => button.setButtonText('Предпросмотр · 1 запрос').onClick(() => this.run('run-real-one')));
    } else if (this.testing) {
      new Setting(this.contentEl).setName('Локальное испытание')
        .addButton(button => button.setButtonText('Обновить офлайн').setCta().onClick(() => this.run('run-offline')));
      new Setting(this.contentEl).setName('ChatGPT Plan Usage')
        .setDesc('Отправляет только синтетику. Перед запуском проверьте доступный лимит и настройки кредитов.')
        .addButton(button => button.setButtonText('Отправить синтетический запрос').onClick(() => this.run('run-cloud')));
    } else {
      this.status.setText('Синтетические испытания доступны в расширенных настройках AI Journal.');
    }
    const navigation = new Setting(this.contentEl).setName('База знаний')
      .addButton(button => button.setButtonText('Открыть главную')
        .onClick(() => this.plugin.openHome().then(opened => { if (opened) this.close(); })));
    if (real) navigation.addButton(button => button.setButtonText('Последний результат')
      .onClick(() => new JournalWindow(this.plugin, false, true).open()));
  }

  technical(text) {
    this.progress.createEl('li', { text });
    if (this.progress.childElementCount > 40) this.progress.firstElementChild.remove();
  }

  projectName() {
    const key = this.plugin.settings.real.project;
    return this.plugin.projectNames?.get(key) || (key ? 'Выбранный проект' : 'Проект не выбран');
  }

  setSeriesState(state) {
    this.seriesState = state;
    if (this.controls) this.controls.settingEl.hidden = state === 'idle';
    this.pauseButton?.setButtonText(state === 'paused' ? 'Продолжить' : 'Приостановить')
      .setDisabled(state !== 'running' && state !== 'paused');
    this.stopButton?.setDisabled(!['running', 'pausing', 'paused', 'resuming'].includes(state));
  }

  togglePause() {
    if (!this.sendCommand) return;
    if (this.seriesState === 'paused') {
      this.setSeriesState('resuming');
      this.sendCommand('resume');
      this.stage.setText('Продолжение обработки…');
    } else if (this.seriesState === 'running') {
      this.pausePending = true;
      this.setSeriesState('pausing');
      this.sendCommand('pause');
      this.stage.setText('Пауза после завершения текущего запроса');
    }
  }

  stopSeries() {
    if (!this.sendCommand || !['running', 'paused', 'pausing', 'resuming'].includes(this.seriesState)) return;
    this.stopping = true;
    this.setSeriesState('stopping');
    this.sendCommand('stop');
    this.stage.setText('Остановка после текущего запроса');
  }

  onClose() {
    this.closed = true;
    this.consent?.close();
    this.stopSeries();
  }

  async showCommittedSummary(runIds) {
    if (!this.summary || !runIds.size || this.closed) return;
    try {
      let result;
      const host = this.plugin.hostVault?.();
      const input = host ? { host_vault: host, run_ids: [...runIds] } : [...runIds];
      const code = await this.plugin.execute('summarize-real', event => { result = event; }, input);
      if (this.closed) return;
      if (code || result?.type !== 'committed_summary') throw new Error('Summary unavailable');
      const groups = [['created', 'Новые знания'], ['revised', 'Обновления'],
        ['attention', 'Требуют внимания']];
      this.summary.createEl('h4', { text: 'Изменения за запуск' });
      let more = false;
      for (const [key, label] of groups) {
        const item = result.groups[key];
        if (!Number.isSafeInteger(item?.count) || !Array.isArray(item.titles)) continue;
        const links = result.published && Array.isArray(item.links) ? item.links : [];
        const names = links.length ? '' : item.titles.filter(title => typeof title === 'string').join(', ');
        if (item.count > links.length) more = true;
        this.summary.createEl('p', { text: label + ' · ' + item.count + (names ? ' — ' + names : '') });
        if (links.length) {
          const list = this.summary.createEl('ul');
          for (const entry of links) {
            if (typeof entry?.title !== 'string' || !this.plugin.isJournalNotePath(entry.path)) continue;
            const link = list.createEl('li').createEl('button', { text: entry.title, attr: { type: 'button' } });
            link.addEventListener('click', async () => { if (await this.plugin.openJournalNote(entry.path)) this.close(); });
          }
        }
      }
      if (result.published) {
        if (more && result.days.length) this.summary.createEl('p', { text: 'Полный список доступен в дневнике.' });
        for (const day of result.days.filter(day => /^\d{4}-\d{2}-\d{2}$/.test(day))) {
          const button = this.summary.createEl('button', { text: 'Открыть дневник · ' + day, attr: { type: 'button' } });
          button.addEventListener('click', async () => { if (await this.plugin.openDiary(day)) this.close(); });
        }
      } else if (result.days.length) {
        this.summary.createEl('p', { text: 'Дневник пока недоступен в этом Vault.' });
      }
    } catch {
      this.summary.createEl('p', { text: 'Не удалось прочитать сводку сохранённых изменений.' });
    }
  }

  async reconcile(runId, diagnostic, committedRuns) {
    if (!/^[0-9a-f]{32}$/.test(runId ?? '')) return false;
    try {
      let evidence;
      const host = this.plugin.hostVault?.();
      const home = host ? 'AI Journal/' + offlineHome : offlineHome;
      const exit = await this.plugin.execute('inspect-real', event => { evidence = event; },
        { run_id: runId, ...(host ? { host_vault: host } : {}) });
      if (exit || evidence?.type !== 'inspection' || evidence.run_id !== runId) return false;
      if (!evidence.committed) {
        this.status.setText(diagnostic + ' Для этой порции фиксация не подтверждена.');
        return true;
      }
      committedRuns?.add(runId);
      if (evidence.published && this.plugin.matchesHome(evidence.home, home, true)) {
        this.plugin.lastHome = home;
      }
      const published = evidence.published && await this.plugin.findHome(home, { wait: true, real: true });
      this.status.setText('Порция зафиксирована. ' + (published ? 'Страница доступна в Vault. '
        : 'Представление пока недоступно в Obsidian. ') + diagnostic);
      const metrics = evidence.metrics;
      if (Number.isSafeInteger(metrics?.elapsed_ms) || Number.isSafeInteger(metrics?.usage?.total)) {
        this.progress.createEl('li', { text: 'Метрики сохранённой порции' + modelUsageText(metrics) });
      }
      return true;
    } catch {
      return false;
    }
  }


  async run(action, requestLimit = null) {
    if (this.plugin.running) return;
    this.plugin.running = true;
    this.progress.empty();
    this.summary?.empty();
    const committedRuns = new Set();
    const series = action === 'run-real-series';
    const real = series || action === 'run-real-one' || action === 'run-real-one-128';
    const host = real ? this.plugin.hostVault?.() : null;
    const scope = real ? selectedChatIds(this.plugin.settings.real.chat_ids) : [];
    this.startButton?.setDisabled(true);
    this.previewButton?.setDisabled(true);
    this.project.setText(real ? this.projectName() : 'Синтетические данные');
    this.estimate?.setText('');
    this.counts.setText('');
    this.meter.hidden = true;
    this.stage.setText('');
    const usedTokens = { input: null, output: null };
    const showUsage = () => this.tokens.setText('Токены по отчётам модели · вход: '
      + (usedTokens.input?.toLocaleString('ru-RU') ?? '—') + ' · выход: '
      + (usedTokens.output?.toLocaleString('ru-RU') ?? '—'));
    showUsage();
    let approvedCount = 0;
    let plannedCount = 0;
    const remainingScope = scope === null ? 'по проекту' : 'для выбранных переписок';
    const showCounts = (completed, remaining = plannedCount - completed) => {
      if (!approvedCount) return;
      this.meter.max = approvedCount;
      this.meter.value = completed;
      this.meter.hidden = false;
      this.counts.setText('Сохранено ' + completed + ' из ' + approvedCount + ' запросов выбранного объёма');
      this.estimate?.setText('Оценка оставшихся запросов ' + remainingScope + ': ' + Math.max(0, remaining));
    };
    let runId;
    let previous;
    let consent;
    try {
      if (!this.plugin.isTestVault(real) && !host) {
        this.status.setText('Откройте предназначенный для этого режима AI Journal Vault.');
        return;
      }
      if (real && (!this.plugin.settings.real.project || !this.plugin.settings.real.account)) {
        this.status.setText('Выберите проект и аккаунт в настройках AI Journal.');
        return;
      }
      if (real && scope?.length === 0) {
        this.status.setText('Отметьте чаты или выберите весь проект в настройках AI Journal.');
        return;
      }
      if (!real && !this.plugin.settings.selected.length) {
        this.status.setText('Отметьте синтетические проекты в настройках AI Journal.');
        return;
      }
      if (!real && this.plugin.settings.selected.includes('coolant-pump-trial') && this.plugin.settings.selected.length !== 1) {
        this.status.setText('Для испытания насоса оставьте выбранным только этот проект.');
        return;
      }
      const selection = real ? { ...sourceOptions(this.plugin.settings.real), chat_ids: scope,
        ...(host ? { host_vault: host } : {}) } : null;
      const input = series ? { selection, request_limit: requestLimit } : selection;
      this.status.setText('Подготавливаем обновление…');
      let failure;
      let result;
      let terminal;
      const exit = await this.plugin.execute(action, (event, respond) => {
        if (event.type === 'consent') {
          if (this.closed) {
            respond({ id: event.id, approved: false });
            return;
          }
          this.project.setText(event.project_name || 'Выбранный проект');
          approvedCount = event.round_requests;
          plannedCount = event.planned_requests;
          showCounts(0);
          this.stage.setText('Ожидание подтверждения');
          consent = new TrialConsent(this.app, event, answer => {
            respond(answer);
            if (!series || !answer.approved) return;
            this.stopping = false;
            this.paused = false;
            this.sendCommand = command => respond({ id: event.id, command });
            this.setSeriesState('running');
            this.status.setText('Обновление выполняется.');
          });
          this.consent = consent;
          consent.open();
        }
        if (event.type === 'progress' && stages[event.stage] && event.stage !== previous) {
          if (!this.stopping && !this.paused && !this.pausePending) this.stage.setText(stages[event.stage]);
          this.technical(stages[event.stage]);
          previous = event.stage;
        }
        if (event.type === 'series_paused') {
          this.paused = true;
          this.pausePending = false;
          if (!this.stopping) {
            this.stage.setText('На паузе');
            this.setSeriesState('paused');
          }
        }
        if (event.type === 'series_resumed') {
          this.paused = false;
          if (!this.stopping) {
            this.stage.setText('Продолжение обработки');
            this.setSeriesState('running');
          }
        }
        if (event.type === 'batch_started') runId = event.run_id;
        if (event.type === 'batch_progress') {
          runId = event.run_id;
          if (runIdPattern.test(runId ?? '')) committedRuns.add(runId);
          showCounts(event.completed, event.remaining);
          if (event.metrics_unavailable) this.technical('Не удалось сохранить метрики порции.');
        }
        if (event.type === 'usage') {
          if (!event.simulated) {
            for (const key of ['input', 'output']) {
              const value = event.usage?.[key];
              if (Number.isSafeInteger(value) && value >= 0) usedTokens[key] = (usedTokens[key] ?? 0) + value;
            }
            showUsage();
          }
          this.technical(event.simulated ? 'Офлайн-ответ SDK получен'
            : 'Ответ модели получен' + modelUsageText(event) + (event.usage ? '' : ' · нет отчёта о токенах'));
        }
        if (event.type === 'failure') {
          terminal = event;
          if (real) this.technical(trialFailure(event));
          failure = errors[event.code] ?? 'Обновление не завершилось. Подробности доступны ниже.';
          if (event.committed_batches) failure = 'Часть обновления сохранена. ' + failure
            + ' Сохранено запросов: ' + event.committed_batches + '.';
          else if (event.canonical_updated) failure += ' Знания сохранены. Проверьте доступность заметок.';
        }
        if (event.type === 'result') result = event;
      }, input);
      this.stage.setText('');
      this.setSeriesState('idle');
      if (result?.stopped && !result.changed && !exit) {
        this.status.setText('Обновление остановлено. Новых знаний не сохранено.');
        return;
      }
      if (exit || failure || !result) {
        const diagnostic = failure ?? trialFailure({ code: 'worker_result_missing',
          stage: previous, exit_status: exit || undefined });
        const uncertain = !terminal || ['commit', 'presentation'].includes(terminal.stage)
          || ['worker_exit_after_result', 'worker_result_missing', 'request_failed']
          .includes(terminal.code);
        if (!real || !uncertain || !await this.reconcile(runId, diagnostic, committedRuns)) this.status.setText(diagnostic);
        return;
      }
      const relative = host ? 'AI Journal/' + offlineHome : action === 'run-cloud' ? cloudHome : offlineHome;
      if (this.plugin.matchesHome(result.home, relative, real)) this.plugin.lastHome = relative;
      else {
        this.status.setText('Представление недоступно в текущем Vault.');
        return;
      }
      if (!await this.plugin.findHome(relative, { wait: true, real })) {
        this.status.setText('Страница сохранена. Obsidian ещё не показывает её в текущем Vault.');
        return;
      }
      if (result.stopped) {
        this.status.setText('Обновление остановлено. Сохранённая часть доступна в базе знаний.');
        return;
      }
      if (result.remaining_batches) {
        this.status.setText('Выполнен выбранный объём. Чтобы обработать остаток ' + remainingScope + ', начните новое обновление.');
        return;
      }
      this.status.setText(result.changed ? 'База обновлена. Страница доступна в текущем Vault.'
        : 'Изменений в источниках нет. Страница доступна в текущем Vault.');
    } catch (error) {
      const code = Object.hasOwn(errors, error?.code) ? error.code : 'worker_ui_callback';
      const diagnostic = launchErrors[error?.code] ?? trialFailure({ code, stage: previous });
      if (!real || !await this.reconcile(runId, diagnostic, committedRuns)) this.status.setText(diagnostic);
    } finally {
      try { consent?.close(); } catch { /* Modal cleanup must not replace the run status. */ }
      this.startButton?.setDisabled(false);
      this.sendCommand = null;
      this.consent = null;
      this.pausePending = this.paused = this.stopping = false;
      this.setSeriesState('idle');
      this.previewButton?.setDisabled(false);
      try {
        if (committedRuns.size) await this.plugin.rememberLastResult?.(committedRuns);
      } catch {
        this.technical('Не удалось сохранить ссылку на последний результат в настройках.');
      } finally {
        try {
          if (real) {
            const summaryRuns = new Set(committedRuns);
            if (runIdPattern.test(runId ?? '')) summaryRuns.add(runId);
            await this.showCommittedSummary(summaryRuns);
          }
        } finally {
          this.plugin.running = false;
        }
      }
    }
  }
}

class JournalSettings extends PluginSettingTab {
  constructor(app, plugin) { super(app, plugin); this.plugin = plugin; }

  displayReal(status, advanced) {
    const { plugin } = this;
    const config = plugin.settings.real;
    const containerEl = status.parentElement;
    const actions = containerEl.createDiv();
    const catalog = containerEl.createDiv();
    let attempts = 0;
    const details = advanced.createEl('p', { attr: { 'aria-live': 'polite' } });
    const overrides = advanced.createDiv();
    const showSourceError = event => {
      details.setText(trialFailure(event));
      overrides.empty();
      const issues = event?.issues ?? {};
      const field = Object.hasOwn(issues, 'multiple_computer_histories') ? 'computer'
        : ['chatbridge_settings_unavailable', 'account_path_ambiguous', 'raw_root_undetermined', 'raw_root_not_found']
          .some(code => Object.hasOwn(issues, code)) ? 'raw_root' : null;
      if (!field) return;
      new Setting(overrides).setName(field === 'computer' ? 'Файл истории ChatBridge' : 'Папка экспорта ChatBridge')
        .setDesc(field === 'computer' ? 'При неоднозначности укажите имя нужного файла истории.'
          : 'При неоднозначности укажите папку экспорта относительно корня подключённого хранилища.')
        .addText(text => text.setValue(config[field]).onChange(async value => {
          config[field] = value.trim();
          attempts++;
          catalog.empty();
          status.setText('Источник изменён. Обновите список переписок.');
          await plugin.saveData(plugin.settings);
        }));
    };
    const currentVault = () => plugin.activeVaultPath();
    const inCurrentVault = () => Boolean(config.vault && currentVault()?.toLowerCase() === config.vault.toLowerCase());
    const renderCatalog = accounts => {
      attempts++;
      catalog.empty();
      const selected = accounts.find(item => item.account === config.account);
      if (!accounts.length) catalog.createEl('p', { text: 'В локальном каталоге нет аккаунтов ChatGPT.' });
      if (accounts.length > 1) {
        new Setting(catalog).setName('Аккаунт экспорта').addDropdown(dropdown => {
          dropdown.addOption('', 'Выберите аккаунт');
          for (const entry of accounts) dropdown.addOption(entry.account, entry.account);
          dropdown.setValue(selected ? config.account : '');
          dropdown.onChange(async value => {
            config.account = value;
            config.project = '';
            config.chat_ids = [];
            await plugin.saveData(plugin.settings);
            renderCatalog(accounts);
          });
        });
      }
      if (!selected) return;
      const issue = selected.issue ?? selected.source_issue;
      if (issue) {
        catalog.createEl('p', { text: 'Этот экспорт пока недоступен. Подробности в расширенных настройках.' });
        showSourceError({ issues: { [issue]: 1 } });
        return;
      }
      if (!selected.projects.length) {
        catalog.createEl('p', { text: 'В актуальном локальном инвентаре проекта нет.' });
        return;
      }
      new Setting(catalog).setName('Разрешённый проект').addDropdown(dropdown => {
        dropdown.addOption('', 'Выберите один проект');
        plugin.projectNames ??= new Map();
        for (const [index, item] of selected.projects.entries()) {
          const name = item.name || 'Проект без названия (' + (index + 1) + ')';
          plugin.projectNames.set(item.id, name);
          dropdown.addOption(item.id, name + ' · ' + item.inventory_chats + ' чатов');
        }
        dropdown.setValue(config.project);
        dropdown.onChange(async value => {
          if (config.project !== value) {
            config.project = value;
            config.chat_ids = [];
            await plugin.saveData(plugin.settings);
            renderCatalog(accounts);
          }
        });
      });
      if (!config.project) return;
      const panel = catalog.createDiv({ cls: 'ai-journal-chats' });
      const options = { ...sourceOptions(config), list_chats: true };
      const current = attempts;
      panel.createEl('p', { text: 'Чтение списка чатов…' });
      void (async () => {
        let result;
        try {
          const exit = await plugin.execute('catalog-real', event => { result = event; }, options);
          if (current !== attempts || !panel.isConnected) return;
          if (exit || result?.type !== 'catalog' || !Array.isArray(result.chats)) throw new Error('chat catalog');
          panel.empty();
          this.renderChatPicker(panel, result.chats);
        } catch {
          if (current !== attempts || !panel.isConnected) return;
          panel.empty();
          panel.createEl('p', { text: 'Не удалось прочитать список чатов. Перечитайте каталог.' });
          if (result) showSourceError(result);
        }
      })();
    };

    const readCatalog = async ({ pick = false, local = null } = {}) => {
      if (plugin.running) return;
      plugin.running = true;
      let picked = false;
      try {
        if (pick || local) {
          const folder = local || await pickWindowsFolder();
          if (!folder) return;
          Object.assign(config, { vault: folder, computer: '', raw_root: '', account: '', project: '', chat_ids: [] });
          await plugin.saveData(plugin.settings);
          picked = true;
          return;
        }
        status.setText('Проверяем подключение ChatBridge…');
        attempts++;
        catalog.empty();
        overrides.empty();
        const options = sourceOptions(config);
        let result;
        const exit = await plugin.execute('catalog-real', event => { result = event; }, options);
        if (['vault', 'computer', 'raw_root'].some(key => options[key] !== config[key])) return;
        if (exit || result?.type !== 'catalog') {
          status.setText('ChatBridge не подключён. Проверьте, что в хранилище есть локальный экспорт.');
          showSourceError(result);
          return;
        }
        if (result.accounts.length === 1 && config.account !== result.accounts[0].account) {
          config.account = result.accounts[0].account;
          config.project = '';
          config.chat_ids = [];
        }
        const selected = result.accounts.find(item => item.account === config.account);
        if (selected && !selected.issue && !selected.source_issue &&
            !selected.projects.some(item => item.id === config.project)) {
          config.project = '';
          config.chat_ids = [];
        }
        await plugin.saveData(plugin.settings);
        const connected = result.accounts.some(item => !item.issue && !item.source_issue && item.projects.length);
        status.setText(connected ? 'ChatBridge подключён · ' + (inCurrentVault()
          ? 'текущее хранилище' : path.basename(config.vault))
          : 'ChatBridge найден. Готовых к обработке проектов пока нет.');
        details.setText('Версия ChatBridge: ' + result.version);
        renderCatalog(result.accounts);
      } catch {
        status.setText(pick ? 'Не удалось открыть окно выбора хранилища. Попробуйте ещё раз.'
          : errors.source_check_failed);
      } finally {
        plugin.running = false;
        if (picked) this.display();
      }
    };
    const sourceSetting = new Setting(actions).setName('Источник переписок')
      .setDesc('AI Journal читает локальный экспорт. Синхронизация выполняется в ChatBridge.');
    sourceSetting.addButton(button => button.setButtonText('Обновить список переписок')
      .setDisabled(!config.vault).onClick(() => readCatalog()));

    const alternate = actions.createEl('details');
    alternate.createEl('summary', { text: 'Подключить другое хранилище' });
    new Setting(alternate).setDesc('Выберите корневую папку хранилища Obsidian, в котором установлен ChatBridge и сохранён экспорт переписок.')
      .addButton(button => button.setButtonText('Выбрать хранилище').onClick(() => readCatalog({ pick: true })));
    const discover = async () => {
      const current = currentVault();
      if (!config.vault) status.setText('Источник пока не выбран.');
      if (!plugin.running && current && !inCurrentVault()) {
        try {
          const local = await plugin.discoverChatBridge(current);
          if (local && !inCurrentVault() && actions.isConnected) {
            if (!config.vault) status.setText('ChatBridge найден в текущем хранилище. Подключите его для выбора чатов.');
            const target = config.vault ? new Setting(alternate).setName('ChatBridge найден в текущем хранилище') : sourceSetting;
            target.addButton(button => {
              button.setButtonText('Подключить текущее хранилище').onClick(() => readCatalog({ local: current }));
              if (!config.vault) button.setCta();
            });
          }
        } catch { /* Manual selection remains available. */ }
      }
      if (config.vault && !plugin.running) await readCatalog();
    };
    void discover();
  }


  renderChatPicker(panel, rows) {
    const { plugin } = this;
    const config = plugin.settings.real;
    const chats = rows.filter(row => row && typeof row.id === 'string' && chatIdPattern.test(row.id))
      .map(({ id, title }, index) => ({ id, title: (typeof title === 'string' && title) || 'Чат без названия (' + (index + 1) + ')' }));
    const available = new Set(chats.map(chat => chat.id));
    const status = panel.createEl('p', { attr: { 'aria-live': 'polite' } });
    new Setting(panel).setName('Какие чаты обрабатывать').addDropdown(dropdown => {
      dropdown.addOption('selected', 'Отдельные чаты').addOption('all', 'Весь проект')
        .setValue(config.chat_ids === null ? 'all' : 'selected').onChange(async mode => {
          config.chat_ids = mode === 'all' ? null : [];
          refresh();
          await plugin.saveData(plugin.settings);
        });
    });
    const picker = panel.createDiv();
    const search = picker.createEl('input', {
      attr: { type: 'search', 'aria-label': 'Поиск по названию чата', placeholder: 'Поиск по названию чата' },
    });
    const list = picker.createDiv({ cls: 'ai-journal-chat-list' });
    const refreshCount = ids => {
      status.setText(ids === null ? 'Выбран весь проект · ' + chats.length + ' чатов'
        : 'Выбрано чатов: ' + ids.filter(id => available.has(id)).length + ' из ' + chats.length
          + (ids.some(id => !available.has(id)) ? '. Некоторые сохранённые чаты недоступны. Проверьте выбор.' : ''));
      picker.hidden = ids === null;
      if (ids !== null) {
        for (const checkbox of list.querySelectorAll('input[type="checkbox"]')) {
          checkbox.disabled = !checkbox.checked && ids.length >= maxSelectedChats;
        }
      }
    };
    const refresh = () => {
      const ids = selectedChatIds(config.chat_ids);
      list.empty();
      refreshCount(ids);
      if (ids === null) return;
      const query = search.value.trim().toLocaleLowerCase('ru');
      const selected = new Set(ids);
      for (const id of [...selected]) {
        if (available.has(id)) continue;
        const button = list.createEl('button', { text: 'Снять выбор недоступного чата', attr: { type: 'button' } });
        button.addEventListener('click', async () => {
          config.chat_ids = config.chat_ids.filter(value => value !== id);
          refresh();
          await plugin.saveData(plugin.settings);
        });
      }
      for (const chat of chats) {
        if (!chat.title.toLocaleLowerCase('ru').includes(query)) continue;
        const line = list.createEl('label');
        const checkbox = line.createEl('input', { attr: { type: 'checkbox' } });
        checkbox.checked = selected.has(chat.id);
        checkbox.disabled = !checkbox.checked && selected.size >= maxSelectedChats;
        line.createEl('span', { text: chat.title });
        checkbox.addEventListener('change', async () => {
          if (config.chat_ids === null) return;
          const current = new Set(config.chat_ids);
          if (checkbox.checked && current.size < maxSelectedChats) current.add(chat.id);
          else if (!checkbox.checked) current.delete(chat.id);
          config.chat_ids = [...current];
          checkbox.checked = current.has(chat.id);
          refreshCount(config.chat_ids);
          await plugin.saveData(plugin.settings);
        });
      }
      if (!list.childElementCount) list.createEl('p', { text: query ? 'Чаты не найдены.' : 'Доступных чатов нет.' });
    };
    search.addEventListener('input', refresh);
    refresh();
  }

  display() {
    const { containerEl, plugin } = this;
    containerEl.empty();
    const main = containerEl.createDiv({ cls: 'ai-journal-ui ai-journal-settings' });
    const advanced = containerEl.createEl('details', { cls: 'ai-journal-ui' });
    advanced.createEl('summary', { text: 'Расширенные настройки' });
    const dependencies = main.createEl('p', { attr: { 'aria-live': 'polite' } });
    const installation = main.createDiv();
    const progress = main.createEl('progress', { attr: { hidden: '', 'aria-label': 'Установка компонентов' } });
    const ready = main.createDiv();
    ready.hidden = true;
    const sourcePanel = ready.createDiv();
    const authPanel = ready.createDiv();
    const status = authPanel.createEl('p', { attr: { 'aria-live': 'polite' } });
    let readyShown = false;
    let refreshGeneration = 0;

    const watch = async (job, generation) => {
      installation.empty();
      const cancel = installation.createEl('button', { text: 'Отменить установку', attr: { type: 'button' } });
      cancel.addEventListener('click', () => {
        cancel.disabled = true;
        job.controller.abort();
        dependencies.setText('Останавливаем установку…');
      });
      const render = () => {
        if (!dependencies.isConnected || generation !== refreshGeneration || job.controller.signal.aborted) return;
        const event = job.progress;
        dependencies.setText(event ? setupStages[event.stage] + ' · ' + componentTitles[event.kind] : 'Подготовка установки…');
        progress.hidden = !event;
        if (event) {
          progress.max = event.total;
          progress.value = event.bytes;
        }
      };
      render();
      const timer = setInterval(render, 125);
      let message;
      try { await job.promise; }
      catch (error) { message = setupErrors[error.code] || errors[error.code] || setupErrors.setup_unavailable; }
      finally { clearInterval(timer); }
      if (dependencies.isConnected && generation === refreshGeneration) await refreshDependencies(message);
    };

    const refreshDependencies = async (message = '') => {
      const generation = ++refreshGeneration;
      if (plugin.componentSetup) { await watch(plugin.componentSetup, generation); return; }
      dependencies.setText('Проверка компонентов AI Journal…');
      progress.hidden = true;
      try {
        const report = await plugin.componentReport();
        if (!dependencies.isConnected || generation !== refreshGeneration) return;
        installation.empty();
        if (report.missing.length === 0) {
          plugin.runtimeCheck = Promise.resolve({ root: report.root, node: report.node, python: report.python });
          dependencies.setText(message ? message + ' Компоненты готовы.' : 'Компоненты готовы.');
          ready.hidden = false;
          if (!readyShown) {
            readyShown = true;
            openReady();
          }
          return;
        }
        ready.hidden = true;
        plugin.runtimeCheck = null;
        const setup = plugin.setupModule(report.root);
        const specs = report.missing.map(kind => setup.packageFor(kind));
        const labels = report.missing.map(kind => componentTitles[kind]).join(' и ');
        dependencies.setText((message ? message + ' ' : '') + 'Не найдены совместимые компоненты: ' + labels + '.');
        if (specs.some(spec => !spec)) {
          installation.createEl('p', { text: 'Для этой архитектуры автоматическая установка недоступна. Установите совместимые компоненты по инструкции.' });
          return;
        }
        const bytes = specs.reduce((sum, spec) => sum + spec.bytes, 0);
        installation.createEl('p', { text: 'Будут загружены ' + specs.map(spec => componentTitles[spec.kind] + ' ' + spec.version).join(' и ')
          + ' с официальных сайтов в локальную папку AI Journal. Системные установки останутся нетронутыми.' });
        const install = installation.createEl('button', { cls: 'mod-cta',
          text: 'Установить необходимые компоненты · ' + downloadSize(bytes), attr: { type: 'button' } });
        install.addEventListener('click', () => {
          install.disabled = true;
          try { void watch(plugin.installComponents(report.missing), generation); }
          catch (error) { install.disabled = false; dependencies.setText(errors[error.code] || setupErrors.setup_unavailable); }
        });
      } catch (error) {
        if (!dependencies.isConnected || generation !== refreshGeneration) return;
        ready.hidden = true;
        installation.empty();
        dependencies.setText(launchErrors[error.code] ?? 'Не удалось проверить компоненты.');
      }
    };
    new Setting(main).setName('Компоненты')
      .addButton(button => button.setButtonText('Проверить снова').onClick(() => refreshDependencies()));
    const authDetails = advanced.createEl('p', { attr: { 'aria-live': 'polite' } });
    let authAction = false;
    let signInButton, signOutButton;
    const showAuth = connected => {
      status.setText(connected ? 'ChatGPT подключён' : 'ChatGPT не подключён');
      signInButton.buttonEl.style.display = connected ? 'none' : '';
      signOutButton.buttonEl.style.display = connected ? '' : 'none';
    };
    const perform = async action => {
      if (plugin.running || plugin.componentSetup) return;
      authAction = true;
      plugin.running = true;
      try {
        status.setText(action === 'login' ? 'Подготовка входа через ChatGPT' : 'Проверка');
        let evidence;
        const exit = await plugin.execute(action, event => {
          if (action === 'login' && event.type === 'auth_progress') {
            if (event.stage === 'browser') status.setText('Завершите вход в системном браузере');
          } else evidence = event;
        });
        if (exit || evidence?.type === 'failure') {
          status.setText(action === 'login' ? 'Вход не завершён. Подробности в расширенных настройках.'
            : (errors[evidence?.code] ?? errors.request_failed));
          if (action === 'login') authDetails.setText(loginMessage(evidence));
        } else if (action === 'check') {
          authDetails.setText('Python, OpenAI SDK и DPAPI доступны');
        } else if (evidence?.remoteRevoked === false) {
          showAuth(false);
          status.setText('Локальный сеанс завершён. Удалённый отзыв не подтверждён.');
        } else {
          showAuth(Boolean(evidence?.connected));
        }
      } catch (error) {
        status.setText(action === 'login' ? 'Вход не завершён. Подробности в расширенных настройках.' : errors.request_failed);
        if (action === 'login') authDetails.setText(loginMessage({ code: error.code }));
      } finally {
        plugin.running = false;
      }
    };
    new Setting(advanced).setName('Диагностика зависимостей')
      .addButton(button => button.setButtonText('Проверить').onClick(() => perform('check')));
    new Setting(authPanel).setName('Аккаунт ChatGPT')
      .addButton(button => { signInButton = button.setButtonText('Войти через ChatGPT').onClick(() => perform('login')); })
      .addButton(button => { signOutButton = button.setButtonText('Выйти').onClick(() => perform('logout')); });
    signInButton.buttonEl.style.display = 'none';
    signOutButton.buttonEl.style.display = 'none';
    new Setting(advanced).setName('Подключение ChatGPT')
      .addButton(button => button.setButtonText('Проверить состояние').onClick(() => perform('status')));
    const usageUrl = 'https://chatgpt.com/settings/usage';
    const usageLink = authPanel.createEl('a', { text: 'Лимиты и кредиты ChatGPT', attr: { href: usageUrl } });
    usageLink.addEventListener('click', event => {
      event.preventDefault();
      void shell.openExternal(usageUrl);
    });
    new Setting(advanced).setName('Испытательные режимы')
      .addButton(button => button.setButtonText('Открыть испытания').onClick(() => new JournalWindow(plugin, true).open()));
    const showAuthUnavailable = () => {
      status.setText('Не удалось проверить подключение ChatGPT.');
      signInButton.buttonEl.style.display = '';
    };
    const openReady = () => {
      if (plugin.isTestVault(true) || plugin.hostVault()) {
        const sourceStatus = sourcePanel.createEl('p', { attr: { 'aria-live': 'polite' } });
        this.displayReal(sourceStatus, advanced);
      } else {
        sourcePanel.createEl('p', { text: 'Для локального экспорта откройте основной Vault. Здесь доступны синтетические испытания.' });
      }
      status.setText('Проверка подключения ChatGPT…');
      void plugin.execute('status', event => {
        if (!status.isConnected || authAction) return;
        if (event.type === 'auth') showAuth(event.connected);
        else showAuthUnavailable();
      }).catch(() => { if (status.isConnected && !authAction) showAuthUnavailable(); });
    };
    void refreshDependencies();
    if (!plugin.isTestVault(false)) return;
    advanced.createEl('h3', { text: 'Разрешённые синтетические проекты' });
    for (const [key, label] of Object.entries(projects)) {
      new Setting(advanced).setName(label).addToggle(toggle => toggle.setValue(plugin.settings.selected.includes(key))
        .onChange(async value => {
          const chosen = new Set(plugin.settings.selected);
          if (value) chosen.add(key);
          else chosen.delete(key);
          plugin.settings.selected = [...chosen];
          await plugin.saveData(plugin.settings);
        }));
    }
  }
}

module.exports = class AIJournalPlugin extends Plugin {
  async onload() {
    const saved = await this.loadData();
    this.settings = { ...defaultSettings };
    this.settings.selected = Array.isArray(saved?.selected)
      ? [...new Set(saved.selected.filter(key => Object.hasOwn(projects, key)))] : [];
    this.settings.real = Object.fromEntries(Object.entries(realDefaults).map(([key, fallback]) =>
      [key, typeof saved?.real?.[key] === 'string' ? saved.real[key] : fallback]));
    this.settings.real.chat_ids = selectedChatIds(saved?.real?.chat_ids);
    this.settings.lastResultRuns = rememberedRuns(saved?.lastResultRuns);
    this.running = false;
    void this.runtime().catch(() => {});
    this.addSettingTab(new JournalSettings(this.app, this));
    const button = this.addStatusBarItem().createEl('button', { text: 'AI Journal · Обновить знания',
      attr: { type: 'button', 'aria-label': 'Открыть окно обновления AI Journal' } });
    this.registerDomEvent(button, 'click', () => new JournalWindow(this).open());
    this.addCommand({ id: 'open-last-result', name: 'Открыть последний результат',
      callback: () => new JournalWindow(this, false, true).open() });
    this.addCommand({ id: 'review-proposals', name: 'Рассмотреть предложения',
      callback: () => new ReviewWindow(this).open() });
  }

  async rememberLastResult(runIds) {
    const ids = rememberedRuns([...runIds]);
    if (!ids.length) return;
    this.settings.lastResultRuns = ids;
    await this.saveData(this.settings);
  }

  setupModule(root) {
    return require(path.join(root, 'obsidian', 'runtime_setup.cjs'));
  }

  async componentReport() {
    const vault = realpathSync.native(this.app.vault.adapter.getBasePath());
    const root = path.join(vault, this.app.vault.configDir || '.obsidian', 'plugins', 'ai-journal', 'bundle');
    if (!runtimeFiles(root)) throw launchError('bundle_unavailable');
    const kinds = ['python', 'node'];
    const entries = await Promise.all(kinds.map(async kind => {
      const current = await compatibleRuntime(kind, vault, root, process.env);
      if (current || !process.env.LOCALAPPDATA) return [kind, current];
      const managed = await this.setupModule(root).findManaged(kind, vault, process.env);
      if (managed && await probeRuntime(kind, managed, root, process.env)) return [kind, managed];
      return [kind, null];
    }));
    return { vault, root, ...Object.fromEntries(entries), missing: entries.filter(([, file]) => !file).map(([kind]) => kind) };
  }

  async resolveRuntime() {
    const { root, node, python } = await this.componentReport();
    if (!node || !python) throw launchError(node ? 'python_unavailable' : 'node_unavailable');
    return { root, node, python };
  }

  installComponents(approved) {
    if (this.componentSetup) return this.componentSetup;
    if (this.running) throw launchError('review_busy');
    const controller = new AbortController();
    const job = { controller, progress: null, promise: null };
    this.componentSetup = job;
    job.promise = this.componentReport().then(async report => {
      const setup = this.setupModule(report.root);
      for (const kind of report.missing) {
        if (!approved.includes(kind)) throw launchError('setup_plan_changed');
      }
      for (const kind of report.missing) {
        const spec = setup.packageFor(kind);
        if (!spec) throw launchError('setup_unavailable');
        await setup.installRuntime(spec, {
          vault: report.vault, env: process.env, signal: controller.signal,
          helper: path.join(report.root, 'obsidian', 'runtime_setup.ps1'),
          progress: event => { job.progress = event; },
          probe: (name, file) => probeRuntime(name, file, report.root, process.env),
        });
      }
    }).finally(() => {
      this.componentSetup = null;
      this.runtimeCheck = null;
    });
    return job;
  }

  onunload() {
    this.componentSetup?.controller.abort();
  }

  runtime(recheck = false) {
    if (recheck) this.runtimeCheck = null;
    if (!this.runtimeCheck) this.runtimeCheck = this.resolveRuntime().catch(error => {
      this.runtimeCheck = null;
      throw error;
    });
    return this.runtimeCheck;
  }

  async reviewRequest(request) {
    if (this.running) throw launchError('review_busy');
    const offline = this.isTestVault(false);
    const host = this.hostVault();
    if (!offline && !host && !this.isTestVault(true)) throw launchError('review_unavailable');
    let response;
    const code = await this.execute('review-local', event => { response = event; },
      { ...request, scope: offline ? 'offline' : 'desktop', host_vault: host });
    if (code || !response || response.type === 'failure') throw launchError(response?.code || 'review_unavailable');
    return response;
  }

  async execute(action, onEvent, input = null) {
    const { root, node, python } = await this.runtime(action === 'check');
    const { selected } = this.settings;
    return new Promise((resolve, reject) => {
      const run = action === 'run-offline' || action === 'run-cloud';
      const series = action === 'run-real-series';
      const one = ['run-real-one', 'run-real-one-128'].includes(action);
      const chatCatalog = action === 'catalog-real' && input?.list_chats === true;
      const review = action === 'review-local';
      const frameLimit = one || chatCatalog || review ? 512 * 1024 : 64 * 1024;
      const env = Object.fromEntries(['SystemRoot', 'PATH', 'LOCALAPPDATA', 'TEMP', 'TMP']
        .filter(key => Object.hasOwn(process.env, key)).map(key => [key, process.env[key]]));
      const route = ['login', 'logout', 'run-cloud', 'run-real', 'run-real-one', 'run-real-one-128', 'run-real-series'].includes(action) ? networkEnv(process.env) : null;
      if (route) {
        Object.assign(env, route.env);
        if (process.env.NODE_EXTRA_CA_CERTS) env.NODE_EXTRA_CA_CERTS = process.env.NODE_EXTRA_CA_CERTS;
      }
      const child = spawn(node, ['--use-env-proxy', path.join(root, 'obsidian', 'worker.mjs'),
        action, python, ...(run ? selected : [])],
      { cwd: root, env, windowsHide: true, stdio: [input ? 'pipe' : 'ignore', 'pipe', 'ignore'] });
      let respond;
      if (input) {
        child.stdin.on('error', () => {});
        child.stdin.write(JSON.stringify(input) + '\n');
        if (!series && action !== 'run-real' && !one) child.stdin.end();
        else respond = answer => {
          if (child.stdin.writableEnded || child.stdin.destroyed) return;
          const line = JSON.stringify(answer) + '\n';
          if (series) child.stdin.write(line);
          else child.stdin.end(line);
        };
      }
      let pending = '';
      let timer;
      const watchdog = ms => {
        clearTimeout(timer);
        timer = setTimeout(() => {
          child.kill();
          reject(launchError('worker_timeout'));
        }, ms);
      };
      watchdog(action === 'run-real' ? 1_560_000 : one ? 780_000 : series ? 660_000 : 320_000);
      child.stdout.setEncoding('utf8');
      child.stdout.on('data', part => {
        try {
          pending += part;
          for (let end = pending.indexOf(String.fromCharCode(10)); end >= 0; end = pending.indexOf(String.fromCharCode(10))) {
            if (end > frameLimit) throw launchError('worker_event_too_large');
            const line = pending.slice(0, end);
            pending = pending.slice(end + 1);
            let event;
            try { event = JSON.parse(line); } catch { throw launchError('worker_invalid_event'); }
            if (!event || typeof event.type !== 'string') throw launchError('worker_invalid_event');
            const limit = (event.type === 'consent' && event.preview || chatCatalog && event.type === 'catalog' || review)
              ? frameLimit : 64 * 1024;
            if (Buffer.byteLength(line) > limit) throw launchError('worker_event_too_large');
            if (series) watchdog(event.type === 'series_paused' ? 1_920_000 : 660_000);
            if (action === 'login' && route && event.type === 'failure') event.proxy = route.proxy;
            try { onEvent(event, respond); } catch { throw launchError('worker_ui_callback'); }
          }
          if (Buffer.byteLength(pending) > frameLimit) throw launchError('worker_event_too_large');
        } catch (error) {
          child.kill();
          reject(error);
        }
      });
      child.once('error', () => { clearTimeout(timer); reject(launchError('worker_start')); });
      child.once('close', code => {
        clearTimeout(timer);
        if (pending.length) reject(launchError('worker_invalid_event'));
        else resolve(code ?? 1);
      });
    });
  }

  activeVaultPath() {
    try { return realpathSync.native(this.app.vault.adapter.getBasePath()); }
    catch { return null; }
  }

  hostVault() {
    const current = this.activeVaultPath();
    return current && !this.isTestVault(true) && !this.isTestVault(false) ? current : null;
  }

  async ensureProjectName() {
    const options = sourceOptions(this.settings.real);
    if (!options.project || !options.vault || this.projectNames?.has(options.project) || this.running) return;
    let catalog;
    try {
      const code = await this.execute('catalog-real', event => { catalog = event; }, options);
      if (code || catalog?.type !== 'catalog' || this.settings.real.vault !== options.vault
          || this.settings.real.project !== options.project) return;
      const name = catalog.accounts.find(account => account.account === options.account
        && !account.issue && !account.source_issue)?.projects.find(project => project.id === options.project)?.name;
      if (!name) return;
      this.projectNames ??= new Map();
      this.projectNames.set(options.project, name);
    } catch { /* The actual update reports source failures. */ }
  }

  async discoverChatBridge(vault) {
    let catalog;
    const code = await this.execute('catalog-real', event => { catalog = event; }, { ...realDefaults, vault });
    return !code && catalog?.type === 'catalog' && catalog.accounts.some(account =>
      !account.issue && !account.source_issue && account.projects.length);
  }

  homeTarget(real) {
    const host = real ? this.hostVault() : null;
    return host ? { vault: host, names: ['AI Journal/' + offlineHome] }
      : this.isTestVault(real) ? { vault: this.testVaultPath(real), names: real ? [offlineHome] : [offlineHome, cloudHome] }
      : null;
  }

  testVaultPath(real = false) {
    if (!process.env.LOCALAPPDATA) return null;
    return path.join(realpathSync.native(process.env.LOCALAPPDATA), 'AIJournal-Desktop',
      real ? 'real-trial' : 'synthetic-offline', 'AI Journal Vault');
  }

  isTestVault(real = false) {
    try {
      const active = this.app.vault.adapter.getBasePath();
      return realpathSync.native(active) === this.testVaultPath(real);
    } catch { return false; }
  }

  matchesHome(file, relative, real = false) {
    const target = this.homeTarget(real);
    if (!target?.names.includes(relative) || typeof file !== 'string') return false;
    try {
      const expected = path.join(target.vault, relative);
      return path.normalize(file) === expected && realpathSync.native(file) === expected;
    } catch { return false; }
  }

  async findHome(relative, { wait = false, real = false } = {}) {
    const target = this.homeTarget(real);
    if (!target?.names.includes(relative)) return null;
    if (!this.matchesHome(path.join(target.vault, relative), relative, real)) return null;
    for (let attempt = 0; attempt < (wait ? 21 : 1); attempt++) {
      const file = this.app.vault.getFileByPath(relative);
      if (file) return file;
      if (wait && attempt < 20) await new Promise(resolve => setTimeout(resolve, 100));
    }
    return null;
  }

  isJournalNotePath(relative) {
    if (typeof relative !== 'string' || relative.includes('\\') || !relative.endsWith('.md')) return false;
    const parts = relative.split('/');
    return parts.length >= 3 && ['Проекты', 'Личные знания', 'Требует внимания'].includes(parts[0])
      && parts.every(part => part && part !== '.' && part !== '..' && !/[:\x00-\x1f]/.test(part));
  }

  async openJournalNote(relative) {
    if (!this.isJournalNotePath(relative)) return false;
    try {
      const target = this.homeTarget(true);
      if (!target) return false;
      const vaultPath = (this.hostVault() ? 'AI Journal/' : '') + relative;
      const expected = path.join(target.vault, vaultPath);
      if (realpathSync.native(expected) !== expected) return false;
      const file = this.app.vault.getFileByPath(vaultPath);
      if (file) {
        await this.app.workspace.getLeaf(false).openFile(file);
        return true;
      }
    } catch { /* Obsidian may not have indexed a just-published note. */ }
    new Notice('Заметка пока недоступна. Её можно открыть из дневника.');
    return false;
  }

  async openDiary(day) {
    try {
      const target = this.homeTarget(true);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || !target) return false;
      const relative = (this.hostVault() ? 'AI Journal/' : '') + 'Дневник/' + day + '.md';
      const expected = path.join(target.vault, relative);
      if (realpathSync.native(expected) !== expected) return false;
      const file = this.app.vault.getFileByPath(relative);
      if (file) {
        await this.app.workspace.getLeaf(false).openFile(file);
        return true;
      }
    } catch { /* The generated page may not yet be indexed or accessible. */ }
    new Notice('Дневник пока недоступен в текущем Vault.');
    return false;
  }

  async openHome() {
    try {
      const host = this.hostVault();
      const file = host || this.isTestVault(true)
        ? await this.findHome(host ? 'AI Journal/' + offlineHome : offlineHome, { wait: true, real: true })
        : this.lastHome ? await this.findHome(this.lastHome, { wait: true })
        : await this.findHome(cloudHome, { wait: true }) ?? await this.findHome(offlineHome);
      if (!file) {
        new Notice('Страница AI Journal пока недоступна в текущем Vault.');
        return false;
      }
      await this.app.workspace.getLeaf(false).openFile(file);
      return true;
    } catch {
      new Notice('Obsidian не смог открыть страницу AI Journal в текущем Vault.');
      return false;
    }
  }
};
