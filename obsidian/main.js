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
  recovery: 'Проверка и восстановление транзакции',
  checkpoint: 'Чтение контрольной точки',
  sources: 'Проверка разрешённых снимков',
  plans: 'Отбор изменений',
  model: 'Получение предложений',
  validation: 'Проверка предложений и цитат',
  staging: 'Подготовка заметок',
  commit: 'Фиксация базы знаний',
  presentation: 'Публикация представления',
};
const errors = {
  source_check_failed: 'Локальная проверка источников не пройдена.',
  request_too_large: 'Даже уменьшенная порция не помещается в локальный лимит запроса.',
  cancelled: 'Отправка отменена.',
  preview_changed: 'Подготовленный контекст изменился. Откройте предпросмотр заново.',
  model_request_failed: 'Не удалось получить пригодный ответ модели.',
  proposal_invalid: 'Полученный ответ не соответствует формату предложений.',
  proposal_rejected: 'Предложения не прошли проверку цитат, ссылок или версий.',
  worker_exit_after_result: 'Рабочий процесс завершился с ошибкой после сообщения о публикации.',
  worker_result_missing: 'Рабочий процесс завершился без итогового сообщения.',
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
};
const defaultSettings = { root: '', node: '', python: '', selected: [] };

const sourceIssues = {
  vault_not_found: 'Папка Vault не найдена. Выберите её заново.',
  vault_path_unsafe: 'Путь к Vault недоступен или проходит через перенаправление.',
  chatbridge_not_installed: 'В выбранной папке нет установленного AI ChatBridge. Выберите корневую папку Vault с экспортом.',
  manifest_unavailable: 'Не удалось прочитать манифест AI ChatBridge.',
  invalid_manifest: 'Манифест AI ChatBridge повреждён или относится к другому плагину.',
  build_unavailable: 'Не удалось прочитать установленную сборку AI ChatBridge.',
  unsupported_chatbridge_version: 'Эта версия AI ChatBridge пока не проверена.',
  unsupported_chatbridge_build: 'SHA‑256 сборки AI ChatBridge не совпадает с проверенным.',
  multiple_computer_histories: 'Найдено несколько историй компьютеров. Укажите нужный JSON в расширенных настройках.',
  computer_history_not_found: 'История компьютера не найдена. Проверьте, что ChatBridge уже сохранил экспорт.',
  computer_history_unavailable: 'Каталог историй компьютеров недоступен.',
  history_unavailable: 'Не удалось открыть выбранный файл истории компьютера.',
  invalid_computer_file: 'Укажите только имя файла истории с расширением .json.',
  chatbridge_settings_unavailable: 'Настройки путей ChatBridge недоступны. Укажите папку JSON в расширенных настройках.',
  chatbridge_settings_invalid: 'Настройки путей ChatBridge имеют неподдерживаемый формат.',
  account_path_ambiguous: 'Для аккаунта найдено неоднозначное совпадение. Укажите папку JSON вручную.',
  raw_root_undetermined: 'По настройкам ChatBridge нельзя однозначно определить папку JSON. Укажите её вручную.',
  raw_root_not_found: 'Папка исходных JSON не найдена. Проверьте настройки экспорта или задайте путь вручную.',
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

async function compatibleRuntime(kind, fallback, vault, root, env) {
  const executable = kind + '.exe';
  const args = kind === 'python'
    ? ['-I', '-S', '-c', 'import sys; print(".".join(map(str, sys.version_info[:3])))']
    : ['--use-env-proxy', '--version'];
  const standard = candidateDirectories(env, kind).map(dir => path.join(dir, executable));
  const probes = [...standard, ...(typeof fallback === 'string' && path.isAbsolute(fallback) ? [fallback] : [])];
  const seen = new Set();
  for (const file of probes) {
    try {
      if (!/\.exe$/i.test(file) || /(?:^|[\\/])WindowsApps(?:[\\/]|$)/i.test(file)) continue;
      const canonical = realpathSync.native(file);
      const key = canonical.toLowerCase();
      if (seen.has(key) || insideDirectory(canonical, vault) || !statSync(canonical).isFile()) continue;
      seen.add(key);
      const version = await new Promise((resolve, reject) => {
        execFile(canonical, args, { cwd: root, env: runtimeEnvironment(env), windowsHide: true,
          maxBuffer: 4096, timeout: 3000 }, (error, stdout) => error ? reject(error) : resolve(stdout.trim()));
      });
      const match = /^v?(\d+)\.(\d+)\.(\d+)$/.exec(version);
      if (!match) continue;
      const [, major, minor] = match.map(Number);
      if (kind === 'python' ? major === 3 && minor >= 13 : major >= 22) return canonical;
    } catch { /* Continue to the next compatible executable. */ }
  }
  throw launchError(kind + '_unavailable');
}

function runtimeFiles(candidate) {
  try {
    if (typeof candidate !== 'string' || !path.isAbsolute(candidate)) return false;
    return ['obsidian/worker.mjs', 'ai_journal/__main__.py', 'research/node_modules/openai/package.json']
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

class TrialConsent extends Modal {
  constructor(app, event, respond) {
    super(app);
    this.event = event;
    this.respond = respond;
  }

  onOpen() {
    this.setTitle('Отправить выбранные данные в ChatGPT?');
    const e = this.event;
    this.contentEl.createEl('p', { text: 'Проект: ' + (e.project_name || e.project) });
    this.contentEl.createEl('p', { text: 'Проверено чатов: ' + e.verified_chats + ' · изменилось: '
      + e.changed_chats + ' · проверенный экспорт: ' + e.export_bytes + ' байт.' });
    this.contentEl.createEl('p', { text: 'Осталось запросов: ' + e.planned_requests + ' · сейчас: '
      + e.round_requests + ' · модель: ' + e.model + '.' });
    this.contentEl.createEl('p', { text: 'Оценка входных токенов: ' + e.approx_round_tokens
      + ' в этой серии, ' + e.approx_input_tokens + ' для всего текущего плана. Ответы учитываются отдельно.' });
    if (e.image_parts) this.contentEl.createEl('p', { text: 'В экспорте есть вложения-изображения (' + e.image_parts
      + '). Испытание обрабатывает доступный текст. Содержимое изображений в модель не передаётся.' });
    if (e.series) this.contentEl.createEl('p', { text: 'После подтверждения серия выполняется автоматически. '
      + 'Остановить или приостановить её можно между запросами. Пауза сохраняет этот снимок до 30 минут.' });
    this.contentEl.createEl('p', { text: e.preview
      ? 'Просмотрите источники и контекст единственного запроса. Подтверждение доступно в течение пяти минут.'
      : 'Сверьте состав и дату экспорта в ChatBridge. Разрешение действует для показанного набора переписок и истекает через 90 секунд.' });
    let send;
    let approved = false;
    let reviewed = !e.preview;
    const refresh = () => send?.setDisabled(!approved || !reviewed);
    if (e.preview) {
      const section = this.contentEl.createEl('details');
      section.createEl('summary', { text: 'Показать источники и контекст · ' + e.preview.size + ' байт запроса' });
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
        send.onClick(() => { this.finish(true); this.close(); });
      });
  }

  renderPreview(section, data) {
    const body = section.createDiv();
    body.setAttr('style', 'max-height: 45vh; overflow: auto;');
    const text = value => {
      const block = body.createEl('pre', { text: value });
      block.setAttr('style', 'white-space: pre-wrap; overflow-wrap: anywhere;');
    };
    body.createEl('h3', { text: 'Реплики, которые можно цитировать' });
    for (const item of data.sources) {
      body.createEl('p', { text: 'Источник ' + (item.source_id ?? '') + ' · снимок ' + item.snapshot_id });
      for (const message of item.messages) {
        body.createEl('p', { text: (message.author === 'user' ? 'Пользователь' : 'Ассистент')
          + ' · локатор ' + message.locator });
        text(message.content);
      }
    }
    if (data.tail) {
      body.createEl('h3', { text: 'Предшествующий текст для контекста' });
      text(data.tail);
    }
    if (data.earlier_text_outside_tail) body.createEl('p', { text: 'Более ранний текст в этой порции не передаётся.' });
    if (data.image_parts) body.createEl('p', { text: 'Содержимое изображений не передаётся.' });
    if (data.knowledge.length) {
      body.createEl('h3', { text: 'Ранее подтверждённые знания проекта' });
      for (const row of data.knowledge) {
        body.createEl('p', { text: (row.title || 'Запись') + ' · версия ' + row.version });
        text(row.content);
      }
    }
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

class JournalWindow extends Modal {
  constructor(plugin, testing = false) {
    super(plugin.app);
    this.plugin = plugin;
    this.testing = testing;
  }

  onOpen() {
    this.closed = false;
    this.setTitle(this.testing ? 'Испытание AI Journal' : 'Обновить знания');
    this.project = this.contentEl.createEl('h3', { text: 'AI Journal' });
    this.counts = this.contentEl.createEl('p');
    this.meter = this.contentEl.createEl('progress', { attr: { 'aria-label': 'Зафиксировано запросов', hidden: '' } });
    this.stage = this.contentEl.createEl('p', { attr: { 'aria-live': 'polite' } });
    this.tokens = this.contentEl.createEl('p');
    this.status = this.contentEl.createEl('p', { attr: { 'aria-live': 'polite' } });
    this.summary = this.contentEl.createDiv();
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
        .addOption('all', 'Весь оставшийся объём проекта')
        .setValue(mode).onChange(next => {
          mode = next;
          limit.settingEl.hidden = mode === 'all';
        }));
      limit = new Setting(this.contentEl).setName('Количество запросов')
        .addText(text => text.setValue(value).onChange(next => { value = next; }));
      new Setting(this.contentEl).addButton(button => {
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
        .addButton(button => button.setButtonText('Остановить').onClick(() => this.stopSeries()));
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
    new Setting(this.contentEl).setName('База знаний')
      .addButton(button => button.setButtonText('Открыть').onClick(() => this.plugin.openHome().then(opened => { if (opened) this.close(); })));
  }

  technical(text) {
    this.progress.createEl('li', { text });
    if (this.progress.childElementCount > 40) this.progress.firstElementChild.remove();
  }

  togglePause() {
    if (!this.sendCommand || this.stopping) return;
    if (this.paused) {
      this.sendCommand('resume');
      this.stage.setText('Возобновление обработки');
    } else {
      this.pausePending = true;
      this.sendCommand('pause');
      this.stage.setText('Пауза после завершения текущей порции');
    }
    this.pauseButton.setDisabled(true);
  }

  stopSeries() {
    if (!this.sendCommand || this.stopping) return;
    this.stopping = true;
    this.sendCommand('stop');
    this.pauseButton?.setDisabled(true);
    this.stage.setText('Остановка после текущей порции');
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
      for (const [key, label] of groups) {
        const item = result.groups[key];
        if (!Number.isSafeInteger(item?.count) || !Array.isArray(item.titles)) continue;
        const names = item.titles.filter(title => typeof title === 'string').join(', ');
        this.summary.createEl('p', { text: label + ' · ' + item.count + (names ? ' — ' + names : '') });
      }
      if (result.published) {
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

  async reconcile(runId, diagnostic) {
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
    this.startButton?.setDisabled(true);
    this.project.setText(real ? 'Выбранный проект' : 'Синтетические данные');
    this.counts.setText('');
    this.meter.hidden = true;
    this.stage.setText('');
    const usedTokens = { input: null, output: null };
    const showUsage = () => this.tokens.setText('Токены по отчётам модели · вход: '
      + (usedTokens.input?.toLocaleString('ru-RU') ?? '—') + ' · выход: '
      + (usedTokens.output?.toLocaleString('ru-RU') ?? '—'));
    showUsage();
    let approvedCount = 0;
    let projectCount = 0;
    const showCounts = (completed, remaining = projectCount - completed) => {
      if (!approvedCount) return;
      this.meter.max = approvedCount;
      this.meter.value = completed;
      this.meter.hidden = false;
      this.counts.setText('Зафиксировано ' + completed + ' из ' + approvedCount + ' запросов серии'
        + ' · Осталось запросов по проекту: ' + remaining);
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
      if (!real && !this.plugin.settings.selected.length) {
        this.status.setText('Отметьте синтетические проекты в настройках AI Journal.');
        return;
      }
      if (!real && this.plugin.settings.selected.includes('coolant-pump-trial') && this.plugin.settings.selected.length !== 1) {
        this.status.setText('Для испытания насоса оставьте выбранным только этот проект.');
        return;
      }
      this.status.setText('Обработка');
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
          projectCount = event.planned_requests;
          showCounts(0);
          this.stage.setText('Ожидание подтверждения');
          consent = new TrialConsent(this.app, event, answer => {
            respond(answer);
            if (!series || !answer.approved) return;
            this.stopping = false;
            this.paused = false;
            this.sendCommand = command => respond({ id: event.id, command });
            this.pauseButton.setButtonText('Приостановить').setDisabled(false);
            this.controls.settingEl.hidden = false;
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
            this.pauseButton.setButtonText('Продолжить').setDisabled(false);
          }
        }
        if (event.type === 'series_resumed') {
          this.paused = false;
          if (!this.stopping) {
            this.stage.setText('Продолжение обработки');
            this.pauseButton.setButtonText('Приостановить').setDisabled(false);
          }
        }
        if (event.type === 'batch_started') runId = event.run_id;
        if (event.type === 'batch_progress') {
          runId = event.run_id;
          if (/^[a-f0-9]{32}$/.test(runId)) committedRuns.add(runId);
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
          failure = (errors[event.code] ?? errors.request_failed) + requestSizeMessage(event.request_size);
          if (event.committed_batches) failure += ' Сохранено порций: ' + event.committed_batches
            + '. Осталось: ' + event.remaining_batches + '. Можно продолжить той же кнопкой.';
          else if (event.canonical_updated) failure += ' Каноническая база уже обновлена.';
        }
        if (event.type === 'result') result = event;
      }, series ? { selection: { ...this.plugin.settings.real, ...(host ? { host_vault: host } : {}) },
        request_limit: requestLimit }
        : real ? { ...this.plugin.settings.real, ...(host ? { host_vault: host } : {}) } : null);
      this.stage.setText('');
      if (real) {
        if (/^[a-f0-9]{32}$/.test(runId ?? '')) committedRuns.add(runId);
        await this.showCommittedSummary(committedRuns);
      }
      if (result?.stopped && !result.changed && !exit) {
        this.status.setText('Серия остановлена. Новые порции не сохранены.');
        return;
      }
      if (exit || failure || !result) {
        const diagnostic = failure ?? trialFailure({ code: 'worker_result_missing',
          stage: previous, exit_status: exit || undefined });
        const uncertain = !terminal || ['commit', 'presentation'].includes(terminal.stage)
          || ['worker_exit_after_result', 'worker_result_missing', 'request_failed']
          .includes(terminal.code);
        if (!real || !uncertain || !await this.reconcile(runId, diagnostic)) this.status.setText(diagnostic);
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
        this.status.setText('Серия остановлена. Сохранено порций: ' + result.committed_batches + '. Осталось: '
          + result.remaining_batches + '.');
        return;
      }
      if (result.remaining_batches) {
        this.status.setText((series ? 'Выполнен выбранный объём. ' : '') + 'Сохранено порций: ' + result.committed_batches + '. Осталось: ' + result.remaining_batches
          + '. Для оставшихся данных запустите обновление и подтвердите новый объём.');
        return;
      }
      this.status.setText(result.changed ? 'База обновлена. Страница доступна в текущем Vault.'
        : 'Изменений в источниках нет. Страница доступна в текущем Vault.');
    } catch (error) {
      const code = Object.hasOwn(errors, error?.code) ? error.code : 'worker_ui_callback';
      const diagnostic = launchErrors[error?.code] ?? trialFailure({ code, stage: previous });
      if (!real || !await this.reconcile(runId, diagnostic)) this.status.setText(diagnostic);
    } finally {
      try { consent?.close(); } catch { /* Modal cleanup must not replace the run status. */ }
      this.startButton?.setDisabled(false);
      this.sendCommand = null;
      this.consent = null;
      this.pausePending = this.paused = this.stopping = false;
      if (this.controls) this.controls.settingEl.hidden = true;
      this.plugin.running = false;
    }
  }
}

class JournalSettings extends PluginSettingTab {
  constructor(app, plugin) { super(app, plugin); this.plugin = plugin; }

  displayReal(status, advanced) {
    const { plugin } = this;
    const config = plugin.settings.real;
    const containerEl = status.parentElement;
    containerEl.createEl('h3', { text: 'Локальный экспорт ChatBridge' });
    const actions = containerEl.createDiv();
    const catalog = containerEl.createDiv();
    let folderSetting;
    const updateFolderLabel = () => folderSetting.setDesc(config.vault || 'Папка с установленным ChatBridge');
    const renderCatalog = accounts => {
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
            await plugin.saveData(plugin.settings);
            renderCatalog(accounts);
          });
        });
      }
      if (!selected) return;
      const issue = selected.issue ?? selected.source_issue;
      if (issue) {
        catalog.createEl('p', { text: trialFailure({ issues: { [issue]: 1 } }) });
        return;
      }
      if (!selected.projects.length) {
        catalog.createEl('p', { text: 'В актуальном локальном инвентаре проекта нет.' });
        return;
      }
      new Setting(catalog).setName('Разрешённый проект').addDropdown(dropdown => {
        dropdown.addOption('', 'Выберите один проект');
        for (const item of selected.projects) {
          dropdown.addOption(item.id, (item.name || item.id)
            + ' (' + item.inventory_chats + ' чатов)');
        }
        dropdown.setValue(config.project);
        dropdown.onChange(async value => { config.project = value; await plugin.saveData(plugin.settings); });
      });
    };

    const readCatalog = async ({ pick = false, local = null } = {}) => {
      if (plugin.running) return;
      plugin.running = true;
      let picked = false;
      try {
        if (pick || local) {
          const folder = local || await pickWindowsFolder();
          if (!folder) return;
          Object.assign(config, { vault: folder, computer: '', raw_root: '', account: '', project: '' });
          await plugin.saveData(plugin.settings);
          picked = true;
          return;
        }
        status.setText('Чтение локального каталога');
        catalog.empty();
        const options = { ...config };
        let result;
        const exit = await plugin.execute('catalog-real', event => { result = event; }, options);
        if (['vault', 'computer', 'raw_root'].some(key => options[key] !== config[key])) return;
        if (exit || result?.type !== 'catalog') {
          config.project = '';
          await plugin.saveData(plugin.settings);
          status.setText(trialFailure(result));
          return;
        }
        if (result.accounts.length === 1 && config.account !== result.accounts[0].account) {
          config.account = result.accounts[0].account;
          config.project = '';
        }
        const selected = result.accounts.find(item => item.account === config.account);
        if (selected?.issue || selected?.source_issue || !selected?.projects.some(item => item.id === config.project)) {
          config.project = '';
        }
        await plugin.saveData(plugin.settings);
        status.setText('Каталог ChatBridge ' + result.version + ' прочитан. Сверьте состав и актуальность экспорта.');
        renderCatalog(result.accounts);
      } catch {
        status.setText(pick ? 'Не удалось открыть окно выбора папки. Укажите путь в расширенных настройках.'
          : errors.source_check_failed);
      } finally {
        plugin.running = false;
        if (picked) this.display();
      }
    };
    folderSetting = new Setting(actions).setName('Vault с экспортом');
    updateFolderLabel();
    folderSetting.addButton(button => button.setButtonText('Выбрать папку Vault')
      .onClick(() => readCatalog({ pick: true })));
    folderSetting.addButton(button => button.setButtonText('Перечитать каталог').onClick(() => readCatalog()));

    advanced.createEl('h3', { text: 'Пути ChatBridge' });
    for (const [key, label] of [['vault', 'Путь к Vault с экспортом'], ['computer', 'Файл истории компьютера'],
      ['raw_root', 'Относительная папка исходных JSON']]) {
      new Setting(advanced).setName(label).addText(text => text.setValue(config[key])
        .setPlaceholder(key === 'vault' ? 'Путь к папке' : 'Определяется автоматически')
        .onChange(async value => {
          config[key] = value.trim();
          if (key === 'vault') config.computer = config.raw_root = '';
          config.account = config.project = '';
          updateFolderLabel();
          catalog.empty();
          status.setText('Настройки источника изменены. Перечитайте каталог.');
          await plugin.saveData(plugin.settings);
        }));
    }
    const discover = async () => {
      const current = plugin.activeVaultPath();
      if (!plugin.running && current && current !== config.vault) {
        try {
          const local = await plugin.discoverChatBridge(current);
          if (local && current !== config.vault) {
            new Setting(actions).setName('Найден локальный экспорт ChatBridge')
              .addButton(button => button.setButtonText('Использовать текущий Vault')
                .onClick(() => readCatalog({ local: current })));
          }
        } catch { /* Manual selection remains available. */ }
      }
      if (config.vault && !plugin.running) await readCatalog();
    };
    void discover();
  }


  display() {
    const { containerEl, plugin } = this;
    containerEl.empty();
    const main = containerEl.createDiv();
    const advanced = containerEl.createEl('details');
    advanced.createEl('summary', { text: 'Расширенные настройки' });
    for (const [key, label, hint] of [
      ['root', 'Каталог проекта AI Journal', 'Содержит ai_journal и obsidian/worker.mjs'],
      ['node', 'Путь к node.exe', 'Node с поддержкой --use-env-proxy'],
      ['python', 'Путь к python.exe', 'Python 3.13 или новее'],
    ]) {
      new Setting(advanced).setName(label).setDesc(hint)
        .addText(text => text.setValue(plugin.settings[key]).onChange(async value => {
          plugin.settings[key] = value.trim();
          plugin.runtimeCheck = null;
          await plugin.saveData(plugin.settings);
        }));
    }
    const dependencies = main.createEl('p', { attr: { 'aria-live': 'polite' } });
    const installation = main.createEl('details');
    installation.createEl('summary', { text: 'Установить Python или Node.js' });
    installation.createEl('p', { text: 'Выберите нужную команду в PowerShell. Затем перезапустите Obsidian.' });
    installation.createEl('pre', { text: 'winget install --exact --id Python.Python.3.13' });
    installation.createEl('pre', { text: 'winget install --exact --id OpenJS.NodeJS' });
    const refreshDependencies = async (recheck = false) => {
      dependencies.setText('Проверка Python, Node.js и комплекта AI Journal…');
      try {
        await plugin.runtime(recheck);
        dependencies.setText('AI Journal готов к входу.');
        installation.hidden = true;
      } catch (error) {
        dependencies.setText(launchErrors[error.code] ?? 'Не удалось проверить зависимости.');
        installation.hidden = error.code === 'bundle_unavailable';
        installation.open = !installation.hidden;
      }
    };
    new Setting(main).setName('Зависимости')
      .addButton(button => button.setButtonText('Проверить снова').onClick(() => refreshDependencies(true)));
    void refreshDependencies();
    const status = main.createEl('p', { attr: { 'aria-live': 'polite' } });
    const perform = async action => {
      if (plugin.running) return;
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
          status.setText(action === 'login' ? loginMessage(evidence) : (errors[evidence?.code] ?? errors.request_failed));
        } else if (action === 'check') {
          status.setText('Python, OpenAI SDK и DPAPI доступны');
        } else if (evidence?.remoteRevoked === false) {
          status.setText('Локальный сеанс завершён. Удалённый отзыв не подтверждён.');
        } else {
          status.setText(evidence?.connected ? 'ChatGPT подключён' : 'ChatGPT не подключён');
        }
      } catch (error) {
        status.setText(action === 'login' ? loginMessage({ code: error.code }) : errors.request_failed);
      } finally {
        plugin.running = false;
      }
    };
    new Setting(advanced).setName('Диагностика зависимостей')
      .addButton(button => button.setButtonText('Проверить').onClick(() => perform('check')));
    new Setting(main).setName('Аккаунт ChatGPT')
      .addButton(button => button.setButtonText('Статус').onClick(() => perform('status')))
      .addButton(button => button.setButtonText('Войти через ChatGPT').onClick(() => perform('login')))
      .addButton(button => button.setButtonText('Выйти').onClick(() => perform('logout')))
      .addButton(button => button.setButtonText('Лимиты и кредиты ChatGPT').onClick(() => shell.openExternal('https://chatgpt.com/settings/usage')));
    new Setting(advanced).setName('Испытательные режимы')
      .addButton(button => button.setButtonText('Открыть испытания').onClick(() => new JournalWindow(plugin, true).open()));
    if (plugin.isTestVault(true) || plugin.hostVault()) {
      this.displayReal(status, advanced);
      return;
    }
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
    main.createEl('p', { text: 'Импорт пользовательских переписок заблокирован до отдельной приёмки.' });
  }
}

module.exports = class AIJournalPlugin extends Plugin {
  async onload() {
    const saved = await this.loadData();
    this.settings = { ...defaultSettings, ...saved };
    for (const key of ['root', 'node', 'python']) {
      if (typeof this.settings[key] !== 'string') this.settings[key] = '';
    }
    this.settings.selected = Array.isArray(this.settings.selected)
      ? [...new Set(this.settings.selected.filter(key => Object.hasOwn(projects, key)))] : [];
    this.settings.real = Object.fromEntries(Object.entries(realDefaults).map(([key, fallback]) =>
      [key, typeof saved?.real?.[key] === 'string' ? saved.real[key] : fallback]));
    this.running = false;
    void this.runtime().catch(() => {});
    this.addSettingTab(new JournalSettings(this.app, this));
    const button = this.addStatusBarItem().createEl('button', { text: 'AI Journal · Обновить знания',
      attr: { type: 'button', 'aria-label': 'Открыть окно обновления AI Journal' } });
    this.registerDomEvent(button, 'click', () => new JournalWindow(this).open());
  }

  async resolveRuntime() {
    const vault = realpathSync.native(this.app.vault.adapter.getBasePath());
    const installed = path.join(vault, this.app.vault.configDir || '.obsidian', 'plugins', 'ai-journal', 'bundle');
    const root = runtimeFiles(installed) ? installed : this.settings.root;
    if (!runtimeFiles(root)) throw launchError('bundle_unavailable');
    const [node, python] = await Promise.all([
      compatibleRuntime('node', this.settings.node, vault, root, process.env),
      compatibleRuntime('python', this.settings.python, vault, root, process.env),
    ]);
    return { root, node, python };
  }

  runtime(recheck = false) {
    if (recheck) this.runtimeCheck = null;
    if (!this.runtimeCheck) this.runtimeCheck = this.resolveRuntime().catch(error => {
      this.runtimeCheck = null;
      throw error;
    });
    return this.runtimeCheck;
  }

  async execute(action, onEvent, input = null) {
    const { root, node, python } = await this.runtime(action === 'check');
    const { selected } = this.settings;
    return new Promise((resolve, reject) => {
      const run = action === 'run-offline' || action === 'run-cloud';
      const series = action === 'run-real-series';
      const one = ['run-real-one', 'run-real-one-128'].includes(action);
      const frameLimit = one ? 256 * 1024 : 64 * 1024;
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
            const limit = event.type === 'consent' && event.preview ? frameLimit : 64 * 1024;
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
