'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const VIDEO_RE = /\.(mp4|mov|webm|mkv)$/i;
  const NUMBERED_RE = /^0*(\d+)\.(mp4|mov|webm|mkv)$/i;
  const STATUS = {
    green: { label: 'Соответствует', glyph: '✓' },
    yellow: { label: 'Есть недочёты', glyph: '!' },
    red: { label: 'Не соответствует', glyph: '✕' },
    pending: { label: 'Ожидает проверки', glyph: '…' },
  };
  const DECISION = {
    match: { label: 'Соответствует', tone: 'green', glyph: '✓' },
    mismatch: { label: 'Не соответствует', tone: 'red', glyph: '✕' },
    uncertain: { label: 'Нужна проверка', tone: 'yellow', glyph: '?' },
  };
  const VERDICT_TITLES = {
    green: 'Все сюжеты соответствуют справке',
    yellow: 'Есть недочёты — нужна проверка',
    red: 'Обнаружены несоответствия',
  };
  const MODEL_NAMES = { yandex: 'Алиса (Яндекс)', sber: 'GigaChat Pro' };
  const SERVICE_STATE = { ok: 'готов', warn: 'загрузка', error: 'недоступен', off: 'выключен', unknown: '—' };
  const STAGE_NAMES = {
    upload: 'Подготовка', ocr: 'Таблица сюжетов', files: 'Проверка файлов', file: 'Запуск проверки',
    frames: 'Извлечение кадров', asr: 'Распознавание речи', vision: 'Анализ кадров',
    semantic: 'Сверка темы', done: 'Готово', error: 'Остановлено',
  };

  const state = {
    selected: [], jobId: null, job: null, running: false, services: [], filter: 'all',
    cards: new Map(), blobs: new Map(), lightbox: null, expandAll: false,
    runStarted: 0, processStarted: 0, percent: null, phase: 'upload', uploadStarted: 0,
    eventsSignature: '', localEvents: [], xhr: null, cancelRequested: false, timer: null,
  };

  // ───────────── Вспомогательные функции ─────────────
  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value == null || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'dataset') Object.assign(node.dataset, value);
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : value);
    }
    for (const child of children.flat()) if (child != null && child !== false) node.append(child);
    return node;
  }
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const clock = seconds => {
    const total = Math.max(0, Math.round(seconds));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
  };
  const plural = (n, forms) => {
    const a = Math.abs(n) % 100, b = a % 10;
    return forms[a > 10 && a < 20 ? 2 : b > 1 && b < 5 ? 1 : b === 1 ? 0 : 2];
  };
  const megabytes = bytes => (bytes / 1048576).toFixed(1);
  const option = name => (document.querySelector(`input[name="${name}"]:checked`) || {}).value;
  const headers = () => {
    const token = $('folder-token').value.trim();
    return token ? { Authorization: `Bearer ${token}` } : {};
  };

  async function call(url, options = {}) {
    const response = await fetch(url, { ...options, headers: { ...headers(), ...(options.headers || {}) } });
    if (!response.ok) {
      let data = {};
      try { data = await response.json(); } catch { /* не JSON */ }
      throw new Error(data.error?.message || data.detail || `Ошибка ${response.status}`);
    }
    return response;
  }
  const api = () => `/api/folder-checks/${encodeURIComponent(state.jobId)}`;

  function showError(message) {
    const box = $('folder-error');
    box.textContent = message;
    box.hidden = !message;
  }

  // ───────────── Состояние сервисов ─────────────
  async function loadServices() {
    try {
      state.services = (await (await call('/api/folder-checks/services')).json()).services;
    } catch {
      state.services = [];
    }
    renderServices();
    refreshStart();
  }

  function renderServices() {
    const box = $('services');
    const chips = state.services.map(service => el('span', {
      class: 'service', dataset: { status: service.status }, title: service.message, tabindex: 0,
      'aria-label': `${service.name}: ${service.message}`,
    }, el('i', { class: 'dot' }), service.name, el('span', { class: 'service-state', text: SERVICE_STATE[service.status] || '' })));
    if (!chips.length) {
      chips.push(el('span', { class: 'service', dataset: { status: 'unknown' } }, el('i', { class: 'dot' }), 'Состояние сервисов неизвестно'));
    }
    chips.push(el('button', { class: 'service-retry', type: 'button', title: 'Проверить сервисы снова', 'aria-label': 'Проверить сервисы снова', text: '↻', onclick: loadServices }));
    box.replaceChildren(...chips);
  }

  function requiredServices() {
    const needed = [];
    if (option('media') !== 'video') needed.push('asr');
    if (option('models') !== 'sber') needed.push('yandex');
    if (option('models') !== 'yandex') needed.push('sber');
    return needed;
  }

  function refreshStart() {
    const blockers = requiredServices()
      .map(id => state.services.find(s => s.id === id))
      .filter(s => s && (s.status === 'error' || s.status === 'off'));
    const notice = $('service-warning');
    notice.hidden = state.running || !blockers.length;
    if (!notice.hidden) notice.textContent = 'Нельзя начать: ' + blockers.map(s => `${s.name} — ${s.message}`).join('; ');
    $('folder-start').disabled = state.running || !state.selected.length || blockers.length > 0;
    $('folder-start').hidden = state.running;
    $('folder-cancel').hidden = !state.running;
    for (const input of document.querySelectorAll('input[name="media"], input[name="models"], #folder-files')) input.disabled = state.running;
  }

  // ───────────── Выбор папки ─────────────
  function renderFolder() {
    const files = state.selected;
    const zone = $('dropzone');
    zone.classList.toggle('is-filled', files.length > 0);
    if (!files.length) {
      $('dropzone-title').textContent = 'Выберите папку';
      $('dropzone-hint').textContent = 'Видео с номерами в названии: 01.mp4, 02.mp4…';
      $('folder-chips').replaceChildren();
      return;
    }
    const folder = (files[0].webkitRelativePath || '').split('/')[0] || 'Папка выбрана';
    const total = files.reduce((sum, f) => sum + f.size, 0);
    $('dropzone-title').textContent = folder;
    $('dropzone-hint').textContent = `${files.length} ${plural(files.length, ['файл', 'файла', 'файлов'])} · ${megabytes(total)} МБ · нажмите, чтобы сменить`;
    const videos = files.filter(f => VIDEO_RE.test(f.name));
    const chips = videos.slice(0, 12).map(f => NUMBERED_RE.test(f.name)
      ? el('li', { class: 'chip chip-ok', text: `✓ ${f.name}` })
      : el('li', { class: 'chip chip-warn', title: 'Номер в названии не найден — файл не будет проверен', text: `! ${f.name}` }));
    if (videos.length > 12) chips.push(el('li', { class: 'chip', text: `+ ещё ${videos.length - 12}` }));
    if (!videos.length) chips.push(el('li', { class: 'chip chip-warn', text: 'Видеофайлов не найдено' }));
    if (files.some(f => /\.pdf$/i.test(f.name))) chips.push(el('li', { class: 'chip', title: 'В демо-режиме PDF не читается', text: 'PDF пропущен' }));
    $('folder-chips').replaceChildren(...chips);
  }

  // ───────────── Ход проверки ─────────────
  function logEvent(message) {
    state.localEvents.push({ time: new Date().toISOString(), message });
    state.localEvents = state.localEvents.slice(-60);
    drawEvents([]);
  }

  function drawEvents(serverEvents) {
    const all = [...state.localEvents, ...serverEvents].sort((a, b) => Date.parse(a.time) - Date.parse(b.time));
    const signature = `${all.length}:${all.length ? all[all.length - 1].message : ''}`;
    if (signature === state.eventsSignature) return;
    state.eventsSignature = signature;
    const list = $('progress-events');
    const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
    list.replaceChildren(...all.slice(-150).map(e => el('li', {},
      el('time', { text: new Date(e.time).toLocaleTimeString('ru-RU') }), e.message)));
    if (atBottom) list.scrollTop = list.scrollHeight;
  }

  function setProgress(percent, stage, message, phase) {
    state.percent = percent;
    state.phase = phase || state.phase;
    $('run-phase').textContent = state.phase === 'upload' ? 'Шаг 1 из 2 · загрузка' : 'Шаг 2 из 2 · проверка';
    $('progress-stage').textContent = stage;
    $('folder-progress').textContent = message;
    const bar = $('progress-bar');
    bar.classList.toggle('is-indeterminate', percent == null);
    bar.classList.toggle('is-active', state.running);
    const rounded = percent == null ? 0 : Math.max(0, Math.min(100, Math.round(percent)));
    bar.style.setProperty('--p', `${rounded}%`);
    bar.setAttribute('aria-valuenow', String(rounded));
    $('progress-percent').textContent = percent == null ? '…' : String(rounded);
    document.title = state.running ? `${percent == null ? '…' : rounded + '%'} · Проверка сюжетов` : 'Проверка сюжетов';
    refreshClock();
  }

  function refreshClock() {
    if (!state.runStarted) return;
    const now = Date.now();
    $('progress-elapsed').textContent = clock((now - state.runStarted) / 1000);
    let eta = 'считаем…';
    if (state.percent != null && state.percent >= 100) {
      eta = '0:00';
    } else if (state.percent != null && state.percent >= 3) {
      const since = state.phase === 'upload' ? state.uploadStarted : state.processStarted;
      if (since) eta = '≈ ' + clock(((now - since) / 1000) * (100 - state.percent) / state.percent);
    }
    $('progress-eta').textContent = eta;
  }

  function updateProgress(job) {
    const p = job.progress || {};
    const percent = p.total ? (p.current / p.total) * 100 : null;
    const running = (job.rows || []).filter(r => r.state === 'running');
    const message = running.length
      ? running.map(r => `${r.file}: ${r.stage || 'в работе'}`).join('  ·  ')
      : job.phase || 'Выполняется';
    setProgress(percent, STAGE_NAMES[p.stage] || 'Обработка', message, 'process');
    $('progress-parallel').textContent = running.length
      ? `${running.length} ${plural(running.length, ['файл', 'файла', 'файлов'])}` : '—';
    $('progress-done').textContent = `${job.completed || 0} из ${job.total || (job.rows || []).length}`;
    drawEvents(job.events || []);
  }

  // ───────────── Результаты ─────────────
  function render(job) {
    $('folder-results').hidden = false;
    $('folder-empty').hidden = true;
    const rows = job.rows || [];
    const finished = rows.filter(r => r.state === 'done');
    const count = c => finished.filter(r => r.status === c).length;
    const counts = { green: count('green'), yellow: count('yellow'), red: count('red') };

    const box = $('folder-verdict');
    const done = job.status === 'completed';
    let tone = 'idle', glyph = '…', title = 'Проверка выполняется';
    if (done) { tone = job.verdict || 'yellow'; glyph = STATUS[tone].glyph; title = VERDICT_TITLES[tone]; }
    else if (job.status === 'cancelled') { glyph = '■'; title = 'Проверка остановлена'; }
    else if (job.status === 'failed') { tone = 'red'; glyph = '✕'; title = 'Проверка прервана из-за ошибки'; }
    box.dataset.color = tone;
    $('verdict-icon').textContent = '';
    $('verdict-icon').dataset.glyph = glyph;
    $('verdict-title').textContent = title;
    $('folder-summary').textContent = `Проверено ${finished.length} из ${rows.length} · зелёных ${counts.green}, жёлтых ${counts.yellow}, красных ${counts.red}`;
    $('export-bar').hidden = !(done || job.status === 'cancelled');

    const meter = $('verdict-meter');
    const total = Math.max(1, rows.length);
    for (const [key, name] of [['green', '--g'], ['yellow', '--y'], ['red', '--r']]) meter.style.setProperty(name, `${(counts[key] / total) * 100}%`);

    $('folder-warnings').replaceChildren(...(job.warnings || []).map(text => el('p', { text })));
    const remapBox = $('folder-remap');
    const remaps = job.remap_suggestions || [];
    remapBox.hidden = !remaps.length;
    if (remaps.length) {
      remapBox.replaceChildren(
        el('strong', { text: 'Подсказка: похоже, файлы в папке перепутаны по номерам' }),
        el('ul', {}, remaps.map(item => el('li', {},
          el('b', { text: `${item.file} (сейчас №${item.current_number})` }),
          ` → подходит к `,
          el('b', { text: `№${item.suggested_number}` }),
          item.actual_topic ? ` · тема файла: «${item.actual_topic}»` : '',
          item.reason ? ` — ${item.reason}` : ''))),
      );
    } else {
      remapBox.replaceChildren();
    }
    $('folder-extras').replaceChildren(...(job.extras?.length
      ? [el('p', { class: 'notice notice-warn', text: `Файлы без строки в справке (не проверялись): ${job.extras.join(', ')}` })] : []));

    for (const button of document.querySelectorAll('.filter')) {
      const key = button.dataset.filter;
      button.querySelector('b').textContent = key === 'all' ? rows.length : counts[key];
    }
    syncCards(rows);
    if (!state.running) {
      $('run-panel').classList.toggle('is-done', done || job.status === 'cancelled');
    }
  }

  function syncCards(rows) {
    const container = $('folder-rows');
    for (const row of rows) {
      const signature = JSON.stringify(row);
      let entry = state.cards.get(row.number);
      if (!entry) {
        entry = { signature: '', node: null };
        state.cards.set(row.number, entry);
      }
      if (entry.signature === signature) continue;
      const node = buildCard(row);
      node.open = entry.node ? entry.node.open : state.expandAll;
      if (entry.node) entry.node.replaceWith(node); else container.append(node);
      entry.node = node;
      entry.signature = signature;
    }
    applyFilter();
  }

  function effectiveStatus(row) {
    return row.state === 'done' || row.status !== 'pending' ? row.status : 'pending';
  }

  function applyFilter() {
    let visible = 0;
    for (const [number, entry] of state.cards) {
      const row = (state.job?.rows || []).find(r => r.number === number);
      if (!row || !entry.node) continue;
      const show = state.filter === 'all' || effectiveStatus(row) === state.filter;
      entry.node.hidden = !show;
      if (show) visible += 1;
    }
    $('filter-empty').hidden = visible > 0 || !state.cards.size;
  }

  function evidenceItem(text) {
    const match = /^\s*\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*(.*)$/.exec(text);
    return match
      ? el('li', {}, el('time', { text: match[1] }), match[2])
      : el('li', { text });
  }

  function opinionCard(model, answer) {
    const decision = DECISION[answer.status] || DECISION.uncertain;
    return el('article', { class: 'opinion', dataset: { decision: answer.status } },
      el('header', {}, el('strong', { text: MODEL_NAMES[model] || model }),
        el('span', { class: `tag tag-${decision.tone}`, text: `${decision.glyph} ${decision.label}` })),
      el('p', { text: answer.reason || 'Обоснование не получено.' }),
      answer.evidence?.length ? el('ul', { class: 'evidence', 'aria-label': 'Доказательства' }, answer.evidence.map(evidenceItem)) : null,
      (answer.warnings || []).length ? el('ul', { class: 'list' }, answer.warnings.map(w => el('li', { text: w }))) : null);
  }

  function durationBlock(row) {
    if (row.actual_seconds == null) return null;
    const expected = row.expected_seconds;
    const actual = row.actual_seconds;
    const scale = Math.max(actual, expected || 0) * 1.05 || 1;
    const short = expected != null && actual < expected;
    const track = el('div', { class: 'duration-track' }, el('span', { class: 'duration-fill' }), expected != null ? el('span', { class: 'duration-mark' }) : null);
    track.style.setProperty('--actual', `${(actual / scale) * 100}%`);
    track.style.setProperty('--expected', `${((expected || 0) / scale) * 100}%`);
    const verdict = expected == null ? 'Хронометраж в справке не распознан'
      : short ? `Короче справки на ${clock(expected - actual)}` : 'Не короче, чем в справке';
    return el('div', { class: 'duration', dataset: { short: String(short) } }, track,
      el('div', { class: 'duration-legend' },
        el('span', {}, 'Файл: ', el('b', { text: clock(actual) })),
        el('span', { text: verdict }),
        el('span', {}, 'В справке: ', el('b', { text: expected != null ? clock(expected) : '—' }))));
  }

  function thumbnails(row) {
    return el('div', { class: 'thumbs' }, row.thumbnails.map((thumb, index) => {
      const image = el('img', { alt: `Кадр на ${clock(thumb.time)}`, decoding: 'async' });
      const button = el('button', {
        class: 'thumb is-loading', type: 'button', 'aria-label': `Открыть кадр на ${clock(thumb.time)}`,
        onclick: () => openLightbox(row.number, index),
      }, image, el('span', { text: clock(thumb.time) }));
      blobUrl(thumb.url).then(url => { image.src = url; }).catch(() => { button.hidden = true; })
        .finally(() => button.classList.remove('is-loading'));
      return button;
    }));
  }

  function blobUrl(url) {
    if (!state.blobs.has(url)) {
      state.blobs.set(url, call(url).then(r => r.blob()).then(blob => URL.createObjectURL(blob)));
    }
    return state.blobs.get(url);
  }

  function fold(title, ...content) {
    return el('details', { class: 'fold' }, el('summary', { text: title }), el('div', { class: 'fold-body' }, content));
  }

  function buildBody(row) {
    const body = el('div', { class: 'story-body' });
    if (row.state !== 'done') {
      body.append(el('div', { class: 'section' }, el('h3', { text: 'Выполняется' }),
        el('p', { class: 'story-stage', text: row.state === 'running' ? (row.stage || 'Проверка идёт…') : 'Ждёт своей очереди' })));
      return body;
    }
    const facts = el('dl', { class: 'facts' },
      el('div', { class: 'fact' }, el('dt', { text: 'Файл' }), el('dd', { text: row.file || 'не найден' })),
      el('div', { class: 'fact' }, el('dt', { text: 'Выход в эфир' }), el('dd', { text: `${row.date || '—'} ${row.time || ''}`.trim() })),
      el('div', { class: 'fact' }, el('dt', { text: 'Хронометраж в справке' }), el('dd', { text: row.duration_raw || '—' })));
    const duration = durationBlock(row);
    body.append(el('div', { class: 'section' }, el('h3', { text: 'Сюжет' }), facts, duration));
    if (row.suggested_match) {
      const hint = row.suggested_match;
      body.append(el('div', { class: 'remap-note' },
        el('strong', { text: `↪ Подсказка по перестановке: ${hint.file} подходит к сюжету №${hint.suggested_number}` }),
        hint.suggested_theme ? ` («${hint.suggested_theme}»)` : '',
        hint.reason ? ` — ${hint.reason}` : ''));
    }

    const models = Object.entries(row.models || {});
    if (models.length) {
      const section = el('div', { class: 'section' }, el('h3', { text: models.length > 1 ? 'Сравнение мнений моделей' : 'Мнение модели' }));
      if (row.agreement === 'agree') {
        const answer = DECISION[models[0][1].status] || DECISION.uncertain;
        section.append(el('p', { class: 'agree agree-same', text: `Модели согласны: ${answer.label.toLowerCase()}` }));
      } else if (row.agreement === 'disagree') {
        const parts = models.map(([m, a]) => `${MODEL_NAMES[m]} — ${(DECISION[a.status] || DECISION.uncertain).label.toLowerCase()}`);
        section.append(el('p', { class: 'agree agree-diff', text: `⚖ Мнения расходятся: ${parts.join('; ')}. Нужна ручная проверка.` }));
      }
      section.append(el('div', { class: 'opinions' }, models.map(([m, a]) => opinionCard(m, a))));
      body.append(section);
    }

    if (row.thumbnails?.length) {
      body.append(el('div', { class: 'section' }, el('h3', { text: 'Ключевые кадры' }), thumbnails(row)));
    }
    if (row.reasons?.length > 2) {
      body.append(el('div', { class: 'section' }, el('h3', { text: 'Почему такой вывод' }),
        el('ul', { class: 'list' }, row.reasons.map(text => el('li', { text })))));
    }
    if (row.details?.length) {
      body.append(el('div', { class: 'section' }, el('h3', { text: 'Замечания' }),
        el('ul', { class: 'list' }, row.details.map(text => el('li', { text })))));
    }
    const folds = [];
    for (const [model, answer] of models) {
      if (answer.frame_descriptions?.length) {
        folds.push(fold(`Описание кадров · ${MODEL_NAMES[model]}`, answer.frame_descriptions.map(f =>
          el('p', { class: 'frame-line' }, el('time', { text: `${clock(f.start)}–${clock(f.end)}` }), f.text))));
      }
    }
    if (row.transcription) {
      const text = row.transcription.text || (row.transcription.warnings || []).join('\n') || 'Текст не получен';
      folds.push(fold(`Расшифровка речи · ${row.transcription.status}`, el('pre', { text: row.transcription.timeline || text })));
    }
    if (folds.length) body.append(el('div', { class: 'section' }, el('h3', { text: 'Материалы анализа' }), folds));
    return body;
  }

  function buildCard(row) {
    const status = effectiveStatus(row);
    const info = STATUS[status] || STATUS.pending;
    const tags = [];
    if (row.actual_seconds != null && row.expected_seconds != null) {
      const short = row.actual_seconds < row.expected_seconds;
      tags.push(el('span', { class: `tag ${short ? 'tag-yellow' : ''}`, title: 'Файл / справка', text: `⏱ ${clock(row.actual_seconds)} / ${clock(row.expected_seconds)}${short ? ' · короче' : ''}` }));
    }
    for (const [model, answer] of Object.entries(row.models || {})) {
      const decision = DECISION[answer.status] || DECISION.uncertain;
      tags.push(el('span', { class: `tag tag-${decision.tone}`, title: `${MODEL_NAMES[model]}: ${decision.label}`, text: `${model === 'yandex' ? 'Алиса' : 'GigaChat'} ${decision.glyph}` }));
    }
    if (row.agreement === 'disagree') tags.push(el('span', { class: 'tag tag-yellow', text: '⚖ мнения расходятся' }));
    if (row.suggested_match) tags.push(el('span', { class: 'tag tag-yellow', text: `↪ к №${row.suggested_match.suggested_number}` }));

    const summary = el('summary', { class: 'story-summary' },
      el('span', { class: 'status-icon', 'aria-hidden': 'true', text: info.glyph }),
      el('span', { class: 'visually-hidden', text: info.label + '. ' }),
      el('span', { class: 'story-main' },
        el('span', { class: 'story-title' }, el('b', { text: `№ ${row.number}` }), el('span', { class: 'story-file', text: row.file || 'файл не найден' })),
        el('span', { class: 'story-theme', title: row.theme || '', text: row.theme || 'Тема не распознана' }),
        row.state === 'done' && row.headline ? el('span', { class: 'story-headline', text: row.headline })
          : row.state !== 'done' ? el('span', { class: 'story-stage', text: row.state === 'running' ? `${row.stage || 'Проверка идёт…'}` : 'В очереди' }) : null),
      el('span', { class: 'story-meta' }, tags),
      el('span', { class: 'chevron', 'aria-hidden': 'true' }));
    if (row.state === 'running') {
      const strip = el('span', { class: 'story-progress' });
      strip.style.setProperty('--p', `${Math.round((row.progress || 0) * 100)}%`);
      summary.append(strip);
    }
    return el('details', { class: 'story', dataset: { status } }, summary, buildBody(row));
  }

  // ───────────── Просмотр кадра ─────────────
  function openLightbox(number, index) {
    state.lightbox = { number, index };
    showLightbox();
    if (!$('lightbox').open) $('lightbox').showModal();
  }

  function showLightbox() {
    const row = state.job.rows.find(r => r.number === state.lightbox.number);
    const thumb = row.thumbnails[state.lightbox.index];
    $('lightbox-caption').textContent = `№ ${row.number} · ${row.file} · ${clock(thumb.time)} (${state.lightbox.index + 1} из ${row.thumbnails.length})`;
    $('lightbox-image').alt = `Кадр на ${clock(thumb.time)}`;
    blobUrl(thumb.url).then(url => { $('lightbox-image').src = url; });
  }

  function stepLightbox(delta) {
    const row = state.job.rows.find(r => r.number === state.lightbox.number);
    const count = row.thumbnails.length;
    state.lightbox.index = (state.lightbox.index + delta + count) % count;
    showLightbox();
  }

  // ───────────── Загрузка и запуск ─────────────
  function uploadFile(file, onProgress) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      state.xhr = xhr;
      xhr.open('POST', `${api()}/files?${new URLSearchParams({ name: file.name })}`);
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      for (const [key, value] of Object.entries(headers())) xhr.setRequestHeader(key, value);
      xhr.upload.onprogress = event => { if (event.lengthComputable) onProgress(event.loaded); };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) return resolve();
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch { /* не JSON */ }
        reject(new Error(data.error?.message || data.detail || `Ошибка загрузки ${xhr.status}`));
      };
      xhr.onerror = () => reject(new Error('Не удалось загрузить файл: нет связи с сервером.'));
      xhr.onabort = () => reject(new Error('Загрузка остановлена.'));
      xhr.send(file);
    });
  }

  function resetRun() {
    state.cards.clear();
    state.job = null;
    state.filter = 'all';
    state.expandAll = false;
    state.localEvents = [];
    state.eventsSignature = '';
    state.cancelRequested = false;
    $('folder-rows').replaceChildren();
    $('toggle-all').textContent = 'Развернуть всё';
    for (const button of document.querySelectorAll('.filter')) {
      const active = button.dataset.filter === 'all';
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    }
    $('folder-results').hidden = true;
    $('folder-empty').hidden = true;
    $('run-panel').hidden = false;
    $('run-panel').classList.remove('is-done');
    $('progress-debug').open = true;
    $('progress-events').replaceChildren();
    $('progress-done').textContent = '0';
    $('progress-parallel').textContent = '—';
    showError('');
  }

  async function startCheck() {
    if (!state.selected.length || state.running) return;
    state.running = true;
    resetRun();
    refreshStart();
    state.runStarted = Date.now();
    state.processStarted = 0;
    state.uploadStarted = 0;
    state.timer = setInterval(refreshClock, 500);
    try {
      setProgress(null, 'Подготовка', 'Создаём задачу…', 'upload');
      const options = { media: option('media'), models: option('models'), skip_pdf: true };
      const created = await (await call('/api/folder-checks', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(options),
      })).json();
      state.jobId = created.id;
      logEvent('Чтение PDF пропущено: используем заданные сюжеты');
      let job = await (await call(`${api()}/prepare`, { method: 'POST' })).json();
      state.job = job;

      const numbers = new Set(job.rows.map(r => r.number));
      const pairs = state.selected.filter(f => VIDEO_RE.test(f.name)).map(f => ({ file: f, match: NUMBERED_RE.exec(f.name) }));
      const matched = pairs.filter(p => p.match && numbers.has(Number(p.match[1])));
      const extras = pairs.filter(p => !p.match || !numbers.has(Number(p.match[1]))).map(p => p.file.name);
      logEvent(`Видео по таблице: ${matched.length}, вне таблицы: ${extras.length}`);
      render(job);

      const totalBytes = matched.reduce((sum, p) => sum + p.file.size, 0) || 1;
      let doneBytes = 0;
      state.uploadStarted = Date.now();
      for (const [index, pair] of matched.entries()) {
        const base = doneBytes;
        logEvent(`Загрузка ${index + 1}/${matched.length}: ${pair.file.name}`);
        await uploadFile(pair.file, loaded => {
          const percent = ((base + loaded) / totalBytes) * 100;
          setProgress(percent, 'Загрузка видео',
            `Файл ${index + 1} из ${matched.length}: ${pair.file.name} · ${megabytes(base + loaded)} из ${megabytes(totalBytes)} МБ`, 'upload');
        });
        doneBytes += pair.file.size;
      }

      state.processStarted = Date.now();
      job = await (await call(`${api()}/start`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(extras),
      })).json();
      state.job = job;
      render(job);
      updateProgress(job);
      while (job.status === 'running') {
        await sleep(1500);
        job = await (await call(api())).json();
        state.job = job;
        render(job);
        updateProgress(job);
      }
      if (job.status === 'failed') throw new Error(job.error || 'Проверка прервана из-за ошибки.');
      finishRun(job);
    } catch (error) {
      if (state.cancelRequested) {
        if (state.job) finishRun({ ...state.job, status: 'cancelled' });
        else setProgress(null, 'Остановлено', 'Проверка остановлена.', state.phase);
      } else {
        showError(error.message);
        setProgress(state.percent, 'Ошибка', 'Проверка не завершена.', state.phase);
        logEvent(`Ошибка: ${error.message}`);
      }
    } finally {
      state.running = false;
      clearInterval(state.timer);
      state.xhr = null;
      $('progress-bar').classList.remove('is-active');
      document.title = 'Проверка сюжетов';
      refreshStart();
    }
  }

  function finishRun(job) {
    state.running = false;
    const total = clock((Date.now() - state.runStarted) / 1000);
    const cancelled = job.status === 'cancelled';
    setProgress(cancelled ? state.percent : 100, cancelled ? 'Проверка остановлена' : 'Проверка завершена',
      `Общее время: ${total}`, 'process');
    $('run-panel').classList.add('is-done');
    $('progress-debug').open = false;
    render(job);
    $('folder-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  async function cancelCheck() {
    state.cancelRequested = true;
    if (state.xhr) state.xhr.abort();
    if (state.jobId && state.job?.status === 'running') {
      try { await call(`${api()}/cancel`, { method: 'POST' }); } catch (error) { showError(error.message); }
    }
  }

  async function exportReport(kind) {
    const paths = { pdf: ['report.pdf', 'заключение.pdf'], xlsx: ['report.xlsx', 'заключение.xlsx'], json: ['result.json', 'заключение.json'] };
    const [path, name] = paths[kind];
    const button = document.querySelector(`[data-export="${kind}"]`);
    const label = button.textContent;
    button.disabled = true;
    button.textContent = 'Готовим…';
    try {
      const blob = await (await call(`${api()}/${path}`)).blob();
      const link = el('a', { href: URL.createObjectURL(blob), download: name });
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 2000);
    } catch (error) {
      showError(error.message);
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  }

  // ───────────── Подключение событий ─────────────
  $('folder-files').addEventListener('change', () => {
    state.selected = Array.from($('folder-files').files);
    renderFolder();
    refreshStart();
  });
  for (const input of document.querySelectorAll('input[name="media"], input[name="models"]')) input.addEventListener('change', refreshStart);
  $('folder-start').addEventListener('click', startCheck);
  $('folder-cancel').addEventListener('click', cancelCheck);
  for (const button of document.querySelectorAll('[data-export]')) button.addEventListener('click', () => exportReport(button.dataset.export));
  for (const button of document.querySelectorAll('.filter')) {
    button.addEventListener('click', () => {
      state.filter = button.dataset.filter;
      for (const other of document.querySelectorAll('.filter')) {
        other.classList.toggle('is-active', other === button);
        other.setAttribute('aria-pressed', String(other === button));
      }
      applyFilter();
    });
  }
  $('toggle-all').addEventListener('click', () => {
    state.expandAll = !state.expandAll;
    for (const entry of state.cards.values()) if (entry.node && !entry.node.hidden) entry.node.open = state.expandAll;
    $('toggle-all').textContent = state.expandAll ? 'Свернуть всё' : 'Развернуть всё';
  });
  $('lightbox-close').addEventListener('click', () => $('lightbox').close());
  $('lightbox-prev').addEventListener('click', () => stepLightbox(-1));
  $('lightbox-next').addEventListener('click', () => stepLightbox(1));
  $('lightbox').addEventListener('click', event => { if (event.target === $('lightbox')) $('lightbox').close(); });
  document.addEventListener('keydown', event => {
    if (!$('lightbox').open) return;
    if (event.key === 'ArrowLeft') stepLightbox(-1);
    if (event.key === 'ArrowRight') stepLightbox(1);
  });
  window.addEventListener('beforeunload', event => {
    if (state.running) { event.preventDefault(); event.returnValue = ''; }
  });

  renderServices();
  loadServices();
  setInterval(() => { if (!state.running) loadServices(); }, 20000);
  refreshStart();
})();
