// Shared helpers for the Apple Books-style Kiwix pages
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const hash = s => [...String(s)].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7);
const LANGS = { eng:'English', por:'Portuguese', spa:'Spanish', fra:'French', deu:'German', ita:'Italian', mul:'Multilingual', rus:'Russian', jpn:'Japanese', zho:'Chinese', ara:'Arabic' };
const LANG2 = { eng:'EN', por:'PT', spa:'ES', fra:'FR', deu:'DE', ita:'IT', mul:'MUL', rus:'RU', jpn:'JA', zho:'ZH', ara:'AR', nld:'NL', pol:'PL' };
// Deep, bookish cover colours [dark, light]
const PAL = [['#1c3a6e','#3767b5'],['#7a1a26','#c4384a'],['#164f45','#2f9479'],['#4f2479','#8b50c4'],['#8a4209','#e08a2c'],
  ['#20292e','#4c6470'],['#0b5675','#2a9ec8'],['#6a1648','#b2427f'],['#37460f','#7d9a2f'],['#4a2f27','#93695a'],['#0f3a35','#2a7d70'],
  ['#28296b','#5a5ed0'],['#b3261e','#ef5a3c'],['#0e0e10','#3a3a40']];
const pal = k => PAL[hash(k) % PAL.length];
const fmtN = n => Number(n || 0).toLocaleString();
const fmtB = b => b >= 1e12 ? (b/1e12).toFixed(1)+' TB' : b >= 1e9 ? (b/1e9).toFixed(1)+' GB' : b >= 1e6 ? (b/1e6).toFixed(0)+' MB' : (b/1e3).toFixed(0)+' KB';
const titleCase = s => { s = String(s || '').replace(/[-_]/g, ' ').trim(); return s ? s[0].toUpperCase() + s.slice(1) : ''; };

// b: {key, title, author, category, flavour, icon}
// a little drawn street map for map books: coastline, parks, streets and a pin, seeded by the book
function mapArt(key) {
  let x = hash(key) || 1; const r = () => ((x = (x * 1103515245 + 12345) >>> 0) / 4294967296);
  const pts = [], n = 11, cx = 60 + (r() - .5) * 14, cy = 92 + (r() - .5) * 20;
  for (let i = 0; i < n; i++) { const a = i / n * Math.PI * 2, d = 44 + r() * 26; pts.push(`${(cx + Math.cos(a) * d * .95).toFixed(1)},${(cy + Math.sin(a) * d * 1.25).toFixed(1)}`); }
  let streets = '';
  for (let i = 0; i < 9; i++) { const y = 20 + i * 18 + r() * 8; streets += `<path d="M-5 ${y.toFixed(1)} Q60 ${(y + (r() - .5) * 30).toFixed(1)} 125 ${(y + (r() - .5) * 20).toFixed(1)}"/>`; }
  for (let i = 0; i < 6; i++) { const xx = 10 + i * 20 + r() * 8; streets += `<path d="M${xx.toFixed(1)} -5 Q${(xx + (r() - .5) * 26).toFixed(1)} 90 ${(xx + (r() - .5) * 20).toFixed(1)} 185"/>`; }
  const parks = [0, 1, 2].map(() => `<ellipse cx="${(30 + r() * 60).toFixed(1)}" cy="${(50 + r() * 90).toFixed(1)}" rx="${(6 + r() * 9).toFixed(1)}" ry="${(5 + r() * 8).toFixed(1)}"/>`).join('');
  const hw = `M${(r() * 30).toFixed(1)} 185 C${(20 + r() * 30).toFixed(1)} 120 ${(70 + r() * 30).toFixed(1)} 90 ${(90 + r() * 30).toFixed(1)} -5`;
  return `<svg class="mapart" viewBox="0 0 120 180" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
    <rect width="120" height="180" class="sea"/><clipPath id="m${hash(key)}"><polygon points="${pts.join(' ')}"/></clipPath>
    <polygon points="${pts.join(' ')}" class="land"/><g clip-path="url(#m${hash(key)})"><g class="park">${parks}</g><g class="st">${streets}</g><path d="${hw}" class="hw"/></g>
    <path d="M60 70c-6 0-10 4.4-10 9.6C50 87 60 98 60 98s10-11 10-18.4C70 74.4 66 70 60 70z" class="pin"/><circle cx="60" cy="79.6" r="3.4" fill="#fff"/></svg>`;
}

function cover(b, badge = true) {
  if (b.map) return `<div class="cover mapc">${mapArt(b.key)}<div class="pub">OpenStreetMap</div><div class="ttl">${esc(b.title)}</div></div>`;
  // books made from an EPUB show their real cover (falls back to the drawn one if it fails to load)
  if (b.coverImg) return `<div class="cover img"><img src="${esc(b.coverImg)}" alt="" loading="lazy"
    onerror="this.parentNode.outerHTML=cover(Object.assign(JSON.parse(this.dataset.b),{coverImg:''}),${badge})" data-b="${esc(JSON.stringify({ key: b.key, title: b.title, author: b.author, category: b.category, icon: b.icon }))}"></div>`;
  const [a, c] = pal(b.key), style = ['s-a', 's-c', 's-a', 's-b', 's-a', 's-c', 's-a', 's-c'][hash(b.key + '!') % 8];
  const bg = style === 's-c' ? `background:${c}` : `background:linear-gradient(165deg, ${c}, ${a})`;
  return `<div class="cover ${style}" style="${bg}">
    ${style === 's-b' ? '<i class="frame"></i>' : ''}
    ${badge && b.flavour ? `<span class="badge">${esc(b.flavour)}</span>` : ''}
    <div class="pub">${esc(b.author || titleCase(b.category))}</div>
    <div class="art"><span>${b.icon ? `<img src="${esc(b.icon)}" alt="" loading="lazy">` : ''}</span></div>
    <div class="ttl">${esc(b.title)}</div></div>`;
}

const ICONS = {
  search: '<circle cx="9" cy="9" r="6"/><path d="M13.5 13.5L18 18"/>',
  home: '<path d="M3 9.5L10 3.5l7 6V17a1 1 0 01-1 1h-4v-5H8v5H4a1 1 0 01-1-1z"/>',
  store: '<path d="M4 7h12l-1 10.5a1 1 0 01-1 .5H6a1 1 0 01-1-.5z"/><path d="M7 7V5.5a3 3 0 016 0V7"/>',
  all: '<rect x="2.5" y="4" width="3" height="12.5" rx=".6"/><rect x="6.5" y="2.5" width="3" height="14" rx=".6"/><path d="M11 5.5l2.8-.9 3.4 11.2-2.8.9z"/>',
  recent: '<circle cx="10" cy="10" r="7"/><path d="M10 6v4l2.5 2"/>',
  books: '<path d="M2.5 4.5c2.6-.9 5.1-.6 7.5 1v11c-2.4-1.6-4.9-1.9-7.5-1z"/><path d="M17.5 4.5c-2.6-.9-5.1-.6-7.5 1v11c2.4-1.6 4.9-1.9 7.5-1z"/>',
  video: '<rect x="2.5" y="4.5" width="15" height="11" rx="2"/><path d="M8.5 7.8v4.4l3.8-2.2z"/>',
  list: '<path d="M4 6h12M4 10h12M4 14h12"/>',
  podcast: '<path d="M10 2.5a5.5 5.5 0 00-5.5 5.5v1.5M10 2.5A5.5 5.5 0 0115.5 8v1.5"/><rect x="3" y="9.5" width="3.5" height="6" rx="1.2"/><rect x="13.5" y="9.5" width="3.5" height="6" rx="1.2"/>',
  map: '<path d="M2.5 5.2l4.8-1.9 5.4 1.9 4.8-1.9v11.5l-4.8 1.9-5.4-1.9-4.8 1.9z"/><path d="M7.3 3.3v11.5M12.7 5.2v11.5"/>',
  mapstore: '<path d="M10 17.5s-5.2-5-5.2-9a5.2 5.2 0 0110.4 0c0 4-5.2 9-5.2 9z"/><circle cx="10" cy="8.4" r="1.9"/>',
  add: '<circle cx="10" cy="10" r="7.5"/><path d="M10 6.5v7M6.5 10h7"/>',
  globe: '<circle cx="10" cy="10" r="7.5"/><path d="M2.5 10h15M10 2.5c2.2 2.2 3 4.7 3 7.5s-.8 5.3-3 7.5c-2.2-2.2-3-4.7-3-7.5s.8-5.3 3-7.5z"/>',
  newlink: '<path d="M10 4.5v11M4.5 10h11"/>',
  classic: '<rect x="3" y="3" width="14" height="14" rx="3"/><path d="M7 7h6M7 10h6M7 13h3"/>',
};
const icon = n => `<svg viewBox="0 0 20 20">${ICONS[n]}</svg>`;

// Sidebar shared by Home / Search / Library / Book Store / Podcast Store
function sidebar(active, cats = [], extra = '') {
  const a = (href, ic, label, key, n) => `<a class="nav${active === key ? ' on' : ''}" href="${href}">${icon(ic)}${esc(label)}${n != null ? `<span class="n">${n}</span>` : ''}</a>`;
  return a('/#search', 'search', 'Search', 'search') + a('/#home', 'home', 'Home', 'home') + a('/nas-library/', 'store', 'Book Store', 'store')
    + a('/nas-library/podcasts', 'podcast', 'Podcast Store', 'podcasts') + a('/nas-library/maps', 'mapstore', 'Map Store', 'mapstore')
    + `<h6>Library</h6>` + a('/#all', 'all', 'All', 'all') + a('/#recent', 'recent', 'Recently Added', 'recent')
    + a('/#books', 'books', 'Books', 'books') + a('/#maps', 'map', 'Maps', 'maps') + a('/#videos', 'video', 'Videos', 'videos')
    + (cats.length ? `<h6>Collections</h6>` + cats.map(([c, n]) => a('/#c/' + encodeURIComponent(c), 'list', c, 'c/' + c, n)).join('') : '')
    + `<h6>Links</h6><div id="links-nav">${linksNav(active)}</div>`
    + `<a class="nav addlink" href="#" data-newlink>${icon('newlink')}New Link</a>`
    + `<h6>More</h6>` + a('/classic', 'classic', 'Classic Kiwix view', 'classic') + extra;
}

// ---- Your own links: shortcuts to other pages, opened in a new tab or inside the library ----
let LINKS = (() => { try { return JSON.parse(localStorage.getItem('kiwix_links')) || []; } catch { return []; } })();
let linksActive = '';
function linksNav(active = linksActive) {
  linksActive = active;
  return LINKS.map(l => {
    const embed = l.mode === 'embed';
    const ic = l.icon ? `<img class="fav" src="${esc(l.icon)}" alt="" onerror="this.outerHTML=icon('globe')">` : icon('globe');
    return `<a class="nav link${active === 'link/' + l.id ? ' on' : ''}" href="${esc(embed ? '/#link/' + l.id : l.url)}"
      ${embed ? '' : 'target="_blank" rel="noopener noreferrer"'} title="${esc(l.url)}">${ic}<span class="lt">${esc(l.name)}</span>
      ${embed ? '' : '<span class="ext">↗</span>'}<button class="ldots" data-link="${esc(l.id)}" title="Edit link">•••</button></a>`;
  }).join('');
}
function setLinks(list) {
  LINKS = list; localStorage.setItem('kiwix_links', JSON.stringify(list));
  const nav = document.getElementById('links-nav'); if (nav) nav.innerHTML = linksNav();
  dispatchEvent(new Event('linkschange'));
}
const loadLinks = () => fetch('/nas-library/api/links').then(r => r.json()).then(j => setLinks(j.links || [])).catch(() => {});
async function linkApi(what, body) {
  const r = await fetch('/nas-library/api/links/' + what, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json(); if (!r.ok) throw new Error(j.error || r.status); return j;
}
const LMI = { edit: '<path d="M3 13h2l7-7-2-2-7 7z"/><path d="M10 4l2 2"/>', up: '<path d="M8 13V3M4 7l4-4 4 4"/>',
  down: '<path d="M8 3v10M4 9l4 4 4-4"/>', open: '<path d="M9 3h4v4M13 3L7 9"/><path d="M11 9.5V13H3V5h3.5"/>',
  remove: '<path d="M3 4h10M6 4V2.5h4V4M4.5 4l.7 9.5h5.6l.7-9.5"/>' };
const lmi = k => `<svg viewBox="0 0 16 16">${LMI[k]}</svg>`;
function closeLinkMenu() { document.querySelector('.menu.lmenu')?.remove(); document.querySelectorAll('.ldots.on').forEach(d => d.classList.remove('on')); }
function openLinkMenu(btn) {
  closeLinkMenu(); const l = LINKS.find(x => x.id === btn.dataset.link); if (!l) return;
  const i = LINKS.indexOf(l); btn.classList.add('on');
  const m = document.createElement('div'); m.className = 'menu lmenu';
  m.innerHTML = `<button data-act="edit">${lmi('edit')}Edit…</button>
    ${l.mode === 'embed' ? `<button data-act="open">${lmi('open')}Open in New Tab</button>` : ''}<hr>
    ${i > 0 ? `<button data-act="up">${lmi('up')}Move Up</button>` : ''}${i < LINKS.length - 1 ? `<button data-act="down">${lmi('down')}Move Down</button>` : ''}
    ${LINKS.length > 1 ? '<hr>' : ''}<button data-act="remove">${lmi('remove')}Remove…</button>`;
  document.body.appendChild(m);
  const r = btn.getBoundingClientRect(), h = m.offsetHeight;
  m.style.left = Math.min(innerWidth - m.offsetWidth - 8, r.left) + 'px';
  m.style.top = (r.bottom + h + 6 > innerHeight ? r.top - h - 6 : r.bottom + 6) + 'px';
  m.onclick = async e => {
    const a = e.target.closest('[data-act]'); if (!a) return; closeLinkMenu();
    if (a.dataset.act === 'edit') return linkSheet(l);
    if (a.dataset.act === 'open') return open(l.url, '_blank', 'noopener,noreferrer');
    if (a.dataset.act === 'remove') return removeLink(l);
    setLinks((await linkApi('move', { id: l.id, step: a.dataset.act === 'up' ? -1 : 1 })).links);
  };
}
function linkBox(html) {
  const s = document.createElement('div'); s.className = 'scrim'; s.innerHTML = `<div class="alert lsheet" role="dialog">${html}</div>`;
  document.body.appendChild(s);
  const close = () => { s.remove(); removeEventListener('keydown', key, true); };
  const key = e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
  addEventListener('keydown', key, true);
  s.addEventListener('click', e => { if (e.target === s || e.target.closest('[data-cancel]')) close(); });
  return [s, close];
}
function removeLink(l) {
  const [s, close] = linkBox(`<h3>Remove “${esc(l.name)}” from the sidebar?</h3><p class="msg">Only the tab is removed, for every device. The page itself isn't touched.</p>
    <div class="btns"><button class="danger" data-ok>Remove</button><button data-cancel>Cancel</button></div>`);
  s.querySelector('[data-ok]').focus();
  s.querySelector('[data-ok]').onclick = async e => {
    e.target.disabled = true;
    try { setLinks((await linkApi('remove', { id: l.id })).links); close(); if (location.hash === '#link/' + l.id) location.hash = 'home'; }
    catch (err) { e.target.disabled = false; s.querySelector('.msg').textContent = err.message; }
  };
}
function linkSheet(l = null) {
  const [s, close] = linkBox(`<h3>${l ? 'Edit Link' : 'New Link'}</h3>
    <p class="msg">Add a page to the sidebar, like an app on your home network.</p>
    <label class="fl">Name<input id="ln" maxlength="40" placeholder="e.g. Home Assistant" value="${esc(l?.name || '')}"></label>
    <label class="fl">Address<input id="lu" placeholder="http://nas.local:8123" spellcheck="false" autocapitalize="off" value="${esc(l?.url || '')}"></label>
    <div class="fl">Opens</div>
    <div class="seg" role="radiogroup"><button type="button" data-mode="tab">In a New Tab</button><button type="button" data-mode="embed">Inside the Library</button></div>
    <div class="chk" id="lchk"></div>
    <div class="btns"><button class="primary" data-ok>${l ? 'Save' : 'Add Link'}</button><button data-cancel>Cancel</button></div>`);
  const $s = q => s.querySelector(q), name = $s('#ln'), url = $s('#lu'), chk = $s('#lchk');
  let mode = l?.mode || 'tab', verdict = null, checked = '', seq = 0;
  const paint = () => s.querySelectorAll('[data-mode]').forEach(b => {
    b.classList.toggle('on', b.dataset.mode === mode); b.disabled = b.dataset.mode === 'embed' && verdict?.embeddable === false; });
  const say = (cls, html) => { chk.className = 'chk ' + cls; chk.innerHTML = html; };
  async function check() {
    const v = url.value.trim(); if (!v || v === checked) return; checked = v;
    const n = ++seq; say('busy', 'Checking the page…');
    try {
      const j = await linkApi('check', { url: v }); if (n !== seq) return;
      verdict = j;
      if (!name.value.trim() && j.title) name.placeholder = j.title;
      if (!j.reachable) say('warn', `The NAS couldn't open this page, so it can't tell if it can be shown inside the library. You can still add it.`);
      else if (j.embeddable) say('ok', '✓ This page can be shown inside the library.');
      else { if (mode === 'embed') mode = 'tab'; say('warn', `This site can only open in a new tab: ${esc(j.reason)}.`); }
    } catch (err) { if (n === seq) { verdict = null; say('err', esc(err.message)); } }
    paint();
  }
  s.querySelectorAll('[data-mode]').forEach(b => b.onclick = () => { mode = b.dataset.mode; paint(); });
  url.addEventListener('blur', check); url.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); check(); } });
  name.addEventListener('keydown', e => { if (e.key === 'Enter') $s('[data-ok]').click(); });
  $s('[data-ok]').onclick = async e => {
    e.target.disabled = true; say('busy', l ? 'Saving…' : 'Adding the link…');
    try {
      const j = await linkApi('save', { id: l?.id, name: name.value, url: url.value, mode });
      setLinks(j.links); close();
      if (j.link.mode === 'embed' && !l) location.href = '/#link/' + j.link.id;
      else if (l && j.link.mode !== 'embed' && location.hash === '#link/' + l.id) location.hash = 'home';
    } catch (err) { e.target.disabled = false; say('err', esc(err.message)); }
  };
  paint(); (l ? name : url).focus();
  if (l) { checked = l.url; verdict = { embeddable: l.embeddable, reason: l.reason }; if (l.embeddable === false) say('warn', `This site can only open in a new tab: ${esc(l.reason)}.`); paint(); }
}
document.addEventListener('click', e => {
  const d = e.target.closest('.ldots');
  if (d) { e.preventDefault(); e.stopImmediatePropagation(); return d.classList.contains('on') ? closeLinkMenu() : openLinkMenu(d); }
  if (e.target.closest('[data-newlink]')) { e.preventDefault(); e.stopImmediatePropagation(); return linkSheet(); }
  if (!e.target.closest('.lmenu')) closeLinkMenu();
}, true);
addEventListener('scroll', closeLinkMenu, true);
addEventListener('DOMContentLoaded', loadLinks);
