const $ = selector => document.querySelector(selector);
const root = document.documentElement;
const main = $('main');
const languages = $('#languages');
const sidebar = $('#sidebar');
const finder = $('#finder');
const input = $('#finder input');
const results = $('#results');
const notice = $('#notice');
const sections = [...document.querySelectorAll('article section')];
const links = [...document.querySelectorAll('aside a')];
const labels = main.dataset;
let noticeTimer;

function save(key, value) {
  try { localStorage.setItem('necli.' + key, value); } catch {}
}

$('#theme').onclick = () => {
  root.dataset.theme = getComputedStyle(root).colorScheme === 'dark' ? 'light' : 'dark';
  save('theme', root.dataset.theme);
};

for (const link of languages.querySelectorAll('a')) {
  link.onclick = () => {
    save('language', link.lang);
    if (link.pathname.split('/').pop() === location.pathname.split('/').pop()) link.hash = location.hash;
  };
}

function menu(open) {
  sidebar.classList.toggle('open', open);
  $('#toggle').setAttribute('aria-expanded', open);
  if (open) sidebar.querySelector('[aria-current]')?.focus();
}

$('#toggle').onclick = () => menu(!sidebar.classList.contains('open'));
document.addEventListener('click', event => {
  if (!languages.contains(event.target)) languages.open = false;
  if (!event.target.closest('#toggle, #sidebar')) menu(false);
});

function highlight() {
  let current = -1;
  sections.forEach((section, i) => {
    if (section.getBoundingClientRect().top <= 114) current = i;
  });
  if (window.innerHeight + scrollY >= root.scrollHeight - 2) current = links.length - 1;
  links.forEach((link, i) => link.classList.toggle('active', i === current));
}
window.addEventListener('scroll', highlight, {passive: true});
highlight();
const current = sidebar.querySelector('[aria-current]');
if (current && current.offsetTop > sidebar.clientHeight - 70) sidebar.scrollTop = current.offsetTop - 140;

async function copy(value) {
  try {
    await navigator.clipboard.writeText(value);
    notice.textContent = labels.copied;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { notice.textContent = ''; }, 1900);
  } catch {
    const area = $('#fallback textarea');
    area.value = value;
    $('#fallback').showModal();
    area.select();
  }
}

$('#copy-page').onclick = () => copy($('#markdown').content.textContent);
for (const pre of document.querySelectorAll('pre')) {
  const box = document.createElement('div');
  box.className = 'snippet';
  const button = document.createElement('button');
  button.textContent = labels.copy;
  button.onclick = () => copy(pre.textContent.trimEnd());
  pre.replaceWith(box);
  box.append(button, pre);
}

const normalize = s => s.toLocaleLowerCase(root.lang).normalize('NFD').replace(/\p{M}/gu, '');
let index;
let selected = 0;
function select(i) {
  if (!results.children.length) return;
  selected = (i + results.children.length) % results.children.length;
  [...results.children].forEach((item, n) => item.classList.toggle('chosen', n === selected));
  results.children[selected].scrollIntoView({block: 'nearest'});
}

function search() {
  if (!index) return;
  const query = normalize(input.value.trim());
  const words = query.split(/\s+/);
  const matches = [];
  for (const entry of index) {
    const [page, title, body, href, heading, all] = entry;
    if (!query && title) continue;
    if (!words.every(word => all.includes(word))) continue;
    let score = heading === query ? 100 : heading.includes(query) ? 50 : 0;
    score += words.filter(word => heading.includes(word)).length * 5;
    matches.push({page, title, body, href, score});
  }
  results.replaceChildren();
  for (const {page, title, body, href} of matches.sort((a,b) => b.score - a.score).slice(0, 40)) {
    const link = document.createElement('a');
    link.href = href;
    const name = document.createElement('strong');
    name.textContent = title ? page + ' › ' + title : page;
    const excerpt = document.createElement('span');
    const start = Math.max(0, normalize(body).indexOf(words[0]) - 42);
    excerpt.textContent = (start ? '…' : '') + body.slice(start, start + 135) + (body.length > start + 135 ? '…' : '');
    link.append(name, excerpt);
    link.onclick = () => finder.close();
    results.append(link);
  }
  if (!matches.length) results.textContent = results.dataset.empty;
  select(0);
}

async function openSearch() {
  languages.open = false;
  menu(false);
  finder.showModal();
  input.select();
  if (!index) {
    results.textContent = '…';
    try {
      const response = await fetch('search.json');
      if (!response.ok) throw Error(response.status);
      const entries = await response.json();
      index = entries.map(([p,t,b,u]) => [p,t,b,u,normalize(t || p),normalize([p,t,b].join(' '))]);
    } catch {
      results.textContent = 'search.json ×';
      return;
    }
  }
  search();
}

$('#search').onclick = openSearch;
input.oninput = search;
finder.onclick = event => { if (event.target === finder) finder.close(); };
finder.onkeydown = event => {
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    select(selected + (event.key === 'ArrowDown' ? 1 : -1));
  } else if (event.key === 'Enter' && event.target === input) {
    event.preventDefault();
    results.children[selected]?.click();
  }
};
document.addEventListener('keydown', event => {
  if (document.querySelector('dialog[open]')) return;
  if (event.key === 'Escape') {
    languages.open = false;
    menu(false);
  }
  if (((event.ctrlKey || event.metaKey) && event.code === 'KeyK') || event.key === '/') {
    event.preventDefault();
    openSearch();
  }
});
