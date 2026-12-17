const report = $report_data;
const ru = document.documentElement.lang === 'ru';
const labels = {
  activity: ['Activity', 'Активность'], profile: ['Work structure', 'Структура работы'],
  sessions: ['Per session', 'На сессию'], directories: ['Directories', 'Директории'],
  models: ['Models', 'Модели'], resources: ['Tokens', 'Токены'], coverage: ['Sources and limitations', 'Источники и ограничения'],
  messages: ['User messages', 'Сообщения пользователя'], tools: ['Tool calls', 'Вызовы инструментов'],
  active: ['Days with messages', 'Дни с сообщениями'], saved: ['Saved sessions', 'Сохранённые сессии'],
  from: ['Start', 'Начало'], to: ['End', 'Окончание'], metric: ['Metric', 'Показатель'],
  apply: ['Apply', 'Применить'], reset: ['Entire period', 'Весь период'], csv: ['Period CSV', 'CSV периода'],
  date: ['Date · UTC', 'Дата · UTC'], dailySessions: ['Active sessions', 'Активные сессии'],
  tokens: ['Recorded tokens', 'Записанные токены'], distribution: ['Conversation size', 'Размер диалога'],
  more: ['All tools / top five', 'Все инструменты / первые пять'], base: ['Coverage', 'База'],
  total: ['Total', 'Всего'], mean: ['Mean', 'Среднее'], median: ['Median', 'Медиана'],
  min: ['Minimum', 'Минимум'], max: ['Maximum', 'Максимум'], requests: ['Archived responses', 'Архивные ответы'],
  input_tokens: ['Input tokens', 'Входные токены'], output_tokens: ['Output tokens', 'Выходные токены'],
  cache_read_tokens: ['♻ Cached tokens', '♻ Кэшированные токены'], duration: ['Recorded response duration · seconds', 'Записанное время ответов · секунды'],
  search: ['Search model name', 'Поиск по имени модели'], sort: ['Sort', 'Сортировка'],
  count: ['By sessions', 'По сессиям'], name: ['By name', 'По имени'], all: ['All models', 'Все модели'],
  light: ['Light theme', 'Светлая тема'], dark: ['Dark theme', 'Тёмная тема'], print: ['Print / PDF', 'Печать / PDF'],
  empty: ['No recorded events', 'Нет записанных событий'], invalid: ['Choose a valid period within the snapshot', 'Выберите корректный период внутри снимка'],
  unknown: ['Not recorded', 'Не записано'], directory: ['Working directory', 'Рабочая директория'],
  dated: ['Dated usage', 'Usage с датой'], difference: ['Difference between sources', 'Разница источников'],
  subinput: ['Subagent input', 'Вход субагентов'], suboutput: ['Subagent output', 'Выход субагентов'],
  scope: ['All saved archives, including branches. Not a measure of productivity or code quality', 'Все сохранённые архивы, включая ответвления. Не оценка продуктивности или качества кода'],
  activityNote: ['Filters affect only this section. A session may be active on multiple days. Missing dates show zero recorded events, not proof of no work', 'Фильтры меняют только этот раздел. Сессия может быть активна в нескольких днях. Пустая дата означает ноль записанных событий, а не отсутствие работы'],
  sessionNote: ['Counts come from archived messages and calls. Duration covers only responses with recorded duration, not keyboard time or completed turns', 'Счётчики получены из архивных сообщений и вызовов. Время учитывает только ответы с записанной длительностью, а не время за клавиатурой или завершённые ходы'],
  modelNote: ['Exact names are not merged. A session can contain several models. Providers are not inferred from names', 'Точные имена не объединяются. Сессия может содержать несколько моделей. Провайдеры не определяются по имени'],
  tokenNote: ['Session totals come from saved metadata. Daily tokens come from dated assistant usage. Differences are not assigned to dates. Cache-read is already part of input. Missing values are not replaced by zero', 'Итоги сессий взяты из сохранённых метаданных. Дневные токены — из usage ответов с датой. Разница не распределяется по датам. Cache-read уже включён во вход. Неизвестное не заменяется нулём'],
  archiveNote: ['Sources: saved session history and metadata across all directories. Active archives may change after generation. Branches are not deduplicated and can repeat shared history', 'Источники: сохранённая история и метаданные сессий всех директорий. Активные архивы могут измениться после генерации. Ответвления не дедуплицированы и могут повторять общую историю'],
  unavailable: ['Commits, verified billing, task success and provider attribution are not collected. Session count is not completed-task count', 'Коммиты, подтверждённый биллинг, успешность задач и принадлежность провайдерам не собираются. Число сессий не равно числу завершённых задач'],
  aiNote: ['AI analysis below uses a bounded transcript and is separate from measured counters', 'Анализ модели ниже использует ограниченный транскрипт и отделён от измеренных счётчиков']
};
function text(key) {
  if (ru) {
    return labels[key][1];
  }

  return labels[key][0];
}
function escapeHtml(value) {
  return String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}
const number = new Intl.NumberFormat(document.documentElement.lang, {maximumFractionDigits: 2});
function format(value) {
  if (value === null || value === undefined) {
    return '—';
  }

  return number.format(value);
}
function table(headers, rows) {
  return '<div class="table-wrap" tabindex="0"><table><thead><tr>' + headers.map(value => '<th scope="col">' + escapeHtml(value) + '</th>').join('') + '</tr></thead><tbody>' + rows.map(row => '<tr>' + row.map(value => '<td>' + escapeHtml(value) + '</td>').join('') + '</tr>').join('') + '</tbody></table></div>';
}
function section(id, content) {
  return '<section class="section" id="' + id + '"><h2>' + text(id) + '</h2>' + content + '</section>';
}
function field(id, label, type) {
  return '<label>' + text(label) + '<input id="' + id + '" type="' + type + '"></label>';
}
const days = new Map((report.daily || []).map(row => [row[0], row]));
const dates = [...days.keys()].sort();
let first = '';
let last = '';

if (dates.length) {
  first = dates[0];
  last = dates[dates.length - 1];
}

let from = first;
let to = last;
let selected = last;
let expandedTools = false;
const metrics = report.session_metrics || {};
const directoryRows = report.directories || [];
const modelRows = report.models || [];
const overview = [[report.total_sessions || 0, 'saved'], [report.total_user || 0, 'messages'], [report.total_tool_calls || 0, 'tools'], [(report.daily || []).filter(row => row[1] > 0).length, 'active']];
const navigation = ['activity', 'profile', 'sessions', 'directories', 'models', 'resources', 'coverage'];
document.getElementById('dashboard').innerHTML = '<nav class="nav-toc">' + navigation.map(id => '<a href="#' + id + '">' + text(id) + '</a>').join('') + '</nav><div class="metrics">' + overview.map(row => '<div class="metric"><div class="label">' + text(row[1]) + '</div><div class="value">' + format(row[0]) + '</div></div>').join('') + '</div><p class="foot">' + text('scope') + '</p>' +
  section('activity', '<div class="card"><form id="period" class="controls">' + field('date-from', 'from', 'date') + field('date-to', 'to', 'date') + '<label>' + text('metric') + '<select id="activity-metric">' + ['messages', 'dailySessions', 'tokens'].map((key, index) => '<option value="' + (index + 1) + '">' + text(key) + '</option>').join('') + '</select></label><button type="submit">' + text('apply') + '</button><button id="reset-period" type="button">' + text('reset') + '</button><button id="export-csv" type="button">' + text('csv') + '</button></form><p id="period-error" class="error" role="alert" hidden></p><div id="period-totals" class="period-totals" aria-live="polite"></div><div id="activity-chart" class="activity-plot" role="group" aria-label="' + text('activity') + '"></div><div id="day-detail" class="day-detail" aria-live="polite"></div><p class="foot">' + text('activityNote') + '</p><details><summary>' + text('date') + '</summary><div id="daily-table"></div></details></div>') +
  section('profile', '<div class="grid-two"><article class="card"><h3>' + text('distribution') + '</h3><div id="distribution" class="distribution"></div><div id="distribution-legend"></div></article><article class="card"><h3>' + text('tools') + '</h3><div id="tool-bars" class="bars"></div><button id="tools-more" type="button" aria-expanded="false">' + text('more') + '</button></article></div>') +
  section('sessions', '<div class="card">' + table(['metric', 'base', 'total', 'mean', 'median', 'min', 'max'].map(text), Object.entries(metrics).map(([key, values]) => [text(key), ...values.map(format)])) + '<p class="foot">' + text('sessionNote') + '</p></div>') +
  section('directories', '<div class="card"><div class="controls"><label>' + text('sort') + '<select id="directory-sort">' + ['saved', 'messages', 'tokens'].map((key, index) => '<option value="' + (index + 1) + '">' + text(key) + '</option>').join('') + '</select></label></div><div id="directory-table"></div></div>') +
  section('models', '<div class="card"><div class="controls"><label class="search">' + text('search') + '<input id="model-search" type="search"></label><label>' + text('sort') + '<select id="model-sort"><option value="count">' + text('count') + '</option><option value="name">' + text('name') + '</option></select></label><select id="model-limit" aria-label="' + text('models') + '"><option value="12">12</option><option value="all">' + text('all') + '</option></select></div><div id="model-chart" class="model-bars"></div><p class="foot">' + text('modelNote') + '</p></div>') +
  section('resources', '<div class="card"><div id="token-breakdown"></div><p class="foot">' + text('tokenNote') + '</p></div>') +
  section('coverage', '<div class="card coverage"><p>' + text('archiveNote') + '</p><p>' + text('unavailable') + '</p><p>' + text('aiNote') + '</p><p>' + format(report.total_sessions || 0) + ' · ' + text('saved') + '<br>' + format(directoryRows.length) + ' · ' + text('directories') + '</p></div>');
function periodRows() {
  const rows = [];

  if (!from || !to) {
    return rows;
  }

  const cursor = new Date(from + 'T00:00:00Z');
  const end = new Date(to + 'T00:00:00Z');

  while (cursor <= end) {
    const date = cursor.toISOString().slice(0, 10);
    rows.push(days.get(date) || [date, 0, 0, 0]);
    cursor.setUTCDate(cursor.getUTCDate() + 1);
  }

  return rows;
}
function tip(row) {
  return row[0] + ' · UTC\n' + ['messages', 'dailySessions', 'tokens'].map((key, index) => text(key) + ': ' + format(row[index + 1])).join('\n');
}
function selectDay(date) {
  selected = date;
  document.getElementById('day-detail').textContent = tip(days.get(date) || [date, 0, 0, 0]);

  for (const button of document.querySelectorAll('.day')) {
    const active = button.dataset.date === date;
    button.setAttribute('aria-pressed', String(active));
    button.tabIndex = -1;

    if (active) {
      button.tabIndex = 0;
    }
  }
}
function drawActivity() {
  const rows = periodRows();
  const metric = Number(document.getElementById('activity-metric').value);
  const maximum = rows.reduce((value, row) => Math.max(value, row[metric]), 1);
  document.getElementById('activity-chart').innerHTML = rows.map(row => '<button type="button" class="day" data-date="' + row[0] + '" title="' + escapeHtml(tip(row)) + '" aria-label="' + escapeHtml(tip(row)) + '"><span class="day-fill" style="height:' + row[metric] / maximum * 100 + '%"></span></button>').join('');
  document.getElementById('daily-table').innerHTML = table(['date', 'messages', 'dailySessions', 'tokens'].map(text), rows.map(row => [row[0], ...row.slice(1).map(format)]));
  document.getElementById('period-totals').textContent = from + ' — ' + to + ' · ' + text('messages') + ': ' + format(rows.reduce((sum, row) => sum + row[1], 0)) + ' · ' + text('tokens') + ': ' + format(rows.reduce((sum, row) => sum + row[3], 0));

  if (!rows.length) {
    document.getElementById('day-detail').textContent = text('empty');
    return;
  }

  if (selected < from || selected > to) {
    selected = to;
  }

  selectDay(selected);
}
function bars(rows, maximum) {
  return rows.map(row => '<div><div class="bar-head"><span>' + escapeHtml(row[0]) + '</span><strong>' + format(row[1]) + '</strong></div><div class="track"><div class="fill" style="width:' + row[1] / maximum * 100 + '%"></div></div></div>').join('');
}
function drawTools() {
  const rows = Object.entries(report.tool_counts || {});
  let visible = rows;

  if (!expandedTools) {
    visible = rows.slice(0, 5);
  }

  const maximum = rows.reduce((value, row) => Math.max(value, row[1]), 1);
  document.getElementById('tool-bars').innerHTML = bars(visible, maximum);
  document.getElementById('tools-more').hidden = rows.length <= 5;
  document.getElementById('tools-more').setAttribute('aria-expanded', String(expandedTools));
}
function drawModels() {
  const query = document.getElementById('model-search').value.trim().toLocaleLowerCase();
  let rows = modelRows.filter(row => row[0].toLocaleLowerCase().includes(query));

  if (document.getElementById('model-sort').value === 'name') {
    rows.sort((a, b) => a[0].localeCompare(b[0]));
  } else {
    rows.sort((a, b) => b[1] - a[1]);
  }

  if (document.getElementById('model-limit').value !== 'all') {
    rows = rows.slice(0, 12);
  }

  document.getElementById('model-chart').innerHTML = bars(rows, modelRows.reduce((value, row) => Math.max(value, row[1]), 1));

  if (!rows.length) {
    document.getElementById('model-chart').textContent = text('empty');
  }
}
function drawDirectories() {
  const column = Number(document.getElementById('directory-sort').value);
  const rows = [...directoryRows].sort((a, b) => b[column] - a[column]);
  document.getElementById('directory-table').innerHTML = table(['directory', 'saved', 'messages', 'tokens', 'base'].map(text), rows.map(row => {
    let name = row[0];
    let tokens = null;

    if (!name) {
      name = text('unknown');
    }

    if (row[4]) {
      tokens = row[3];
    }

    return [name, format(row[1]), format(row[2]), format(tokens), format(row[4])];
  }));
}
const distribution = report.distribution || [0, 0, 0, 0, 0];
document.getElementById('distribution').innerHTML = distribution.map(count => '<span style="width:' + count / Math.max(report.total_sessions || 0, 1) * 100 + '%"></span>').join('');
document.getElementById('distribution-legend').innerHTML = ['0', '1', '2–5', '6–20', '21+'].map((label, index) => '<div class="resource-row"><span>' + label + '</span><strong>' + format(distribution[index]) + '</strong></div>').join('');
const resources = [];

for (const key of ['input_tokens', 'output_tokens', 'cache_read_tokens']) {
  let total = null;
  let coverage = 0;

  if (metrics[key]) {
    total = metrics[key][1];
    coverage = metrics[key][0];
  }

  resources.push([text(key), format(total) + ' · ' + text('base') + ': ' + coverage]);
}

const datedTokens = (report.daily || []).reduce((sum, row) => sum + row[3], 0);
resources.push([text('dated'), format(datedTokens)]);

if (metrics.input_tokens && metrics.output_tokens && metrics.input_tokens[0] && metrics.output_tokens[0]) {
  let cachedTokens = 0;

  if (metrics.cache_read_tokens) {
    cachedTokens = metrics.cache_read_tokens[1];
  }

  resources.push([text('difference'), format(metrics.input_tokens[1] + cachedTokens + metrics.output_tokens[1] - datedTokens)]);
}

let subInput = null;
let subOutput = null;

if (report.subagent_coverage) {
  subInput = report.subagent_input;
  subOutput = report.subagent_output;
}

resources.push([text('subinput'), format(subInput)], [text('suboutput'), format(subOutput)], [text('base') + ' · ' + text('subinput'), format(report.subagent_coverage || 0)]);
document.getElementById('token-breakdown').innerHTML = resources.map(row => '<div class="resource-row"><span>' + row[0] + '</span><strong>' + row[1] + '</strong></div>').join('');

for (const id of ['date-from', 'date-to']) {
  const input = document.getElementById(id);
  input.min = first;
  input.max = last;
  input.required = true;
  input.value = first;

  if (id === 'date-to') {
    input.value = last;
  }
}

document.getElementById('period').addEventListener('submit', event => {
  event.preventDefault();
  const start = document.getElementById('date-from').value;
  const end = document.getElementById('date-to').value;
  const error = document.getElementById('period-error');

  if (!start || !end || start > end || start < first || end > last) {
    error.textContent = text('invalid');
    error.hidden = false;
    return;
  }

  error.hidden = true;
  from = start;
  to = end;
  drawActivity();
});
document.getElementById('reset-period').addEventListener('click', () => {
  from = first;
  to = last;
  document.getElementById('date-from').value = from;
  document.getElementById('date-to').value = to;
  document.getElementById('period-error').hidden = true;
  drawActivity();
});
document.getElementById('activity-metric').addEventListener('change', drawActivity);
document.getElementById('activity-chart').addEventListener('click', event => {
  const button = event.target.closest('.day');

  if (button) {
    selectDay(button.dataset.date);
  }
});
document.getElementById('activity-chart').addEventListener('keydown', event => {
  const buttons = [...document.querySelectorAll('.day')];
  let index = buttons.indexOf(event.target);

  if (event.key === 'ArrowRight') {
    index = Math.min(index + 1, buttons.length - 1);
  } else if (event.key === 'ArrowLeft') {
    index = Math.max(index - 1, 0);
  } else if (event.key === 'Home') {
    index = 0;
  } else if (event.key === 'End') {
    index = buttons.length - 1;
  } else {
    return;
  }

  if (buttons[index]) {
    event.preventDefault();
    selectDay(buttons[index].dataset.date);
    buttons[index].focus();
  }
});
document.getElementById('tools-more').addEventListener('click', () => {
  expandedTools = !expandedTools;
  drawTools();
});
document.getElementById('model-search').addEventListener('input', drawModels);
document.getElementById('model-sort').addEventListener('change', drawModels);
document.getElementById('model-limit').addEventListener('change', drawModels);
document.getElementById('directory-sort').addEventListener('change', drawDirectories);
document.getElementById('theme').textContent = text('light');
document.getElementById('theme').addEventListener('click', event => {
  if (document.documentElement.dataset.theme === 'dark') {
    document.documentElement.dataset.theme = 'light';
    event.currentTarget.textContent = text('dark');
    event.currentTarget.setAttribute('aria-pressed', 'true');
  } else {
    document.documentElement.dataset.theme = 'dark';
    event.currentTarget.textContent = text('light');
    event.currentTarget.setAttribute('aria-pressed', 'false');
  }
});
document.getElementById('print').textContent = text('print');
document.getElementById('print').addEventListener('click', () => window.print());
document.getElementById('export-csv').addEventListener('click', () => {
  const csv = ['date_utc,user_messages,active_sessions,recorded_main_tokens', ...periodRows().map(row => row.join(','))].join('\r\n');
  const url = URL.createObjectURL(new Blob(['\ufeff', csv], {type: 'text/csv;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'activity_' + from + '_' + to + '.csv';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
drawActivity();
drawTools();
drawModels();
drawDirectories();

function copyText(button) {
  const code = button.parentElement.querySelector('code');
  navigator.clipboard.writeText(code.textContent).then(() => {
    button.textContent = $js_copied;
    setTimeout(() => {
      button.textContent = $js_copy;
    }, 2000);
  });
}

function copyCmdItem(index) {
  const checkbox = document.getElementById(`cmd-$${index}`);

  if (!checkbox) {
    return;
  }

  navigator.clipboard.writeText(checkbox.dataset.text || '').then(() => {
    const button = checkbox.parentElement.querySelector('.copy-btn');

    if (button) {
      button.textContent = $js_copied;
      setTimeout(() => {
        button.textContent = $js_copy;
      }, 2000);
    }
  });
}

function copyAllChecked() {
  const boxes = document.querySelectorAll('.cmd-checkbox:checked');
  const texts = [];

  boxes.forEach((checkbox) => {
    if (checkbox.dataset.text) {
      texts.push(checkbox.dataset.text);
    }
  });

  const button = document.querySelector('.copy-all-btn');
  navigator.clipboard.writeText(texts.join('\n')).then(() => {
    if (button) {
      button.textContent = $js_copied_n.replace('{n}', texts.length);
      button.classList.add('copied');
      setTimeout(() => {
        button.textContent = $js_copy_all;
        button.classList.remove('copied');
      }, 2000);
    }
  });
}
