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
function cover(b, badge = true) {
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
  add: '<circle cx="10" cy="10" r="7.5"/><path d="M10 6.5v7M6.5 10h7"/>',
  classic: '<rect x="3" y="3" width="14" height="14" rx="3"/><path d="M7 7h6M7 10h6M7 13h3"/>',
};
const icon = n => `<svg viewBox="0 0 20 20">${ICONS[n]}</svg>`;

// Sidebar shared by Home / Search / Library / Book Store / Podcast Store
function sidebar(active, cats = [], extra = '') {
  const a = (href, ic, label, key, n) => `<a class="nav${active === key ? ' on' : ''}" href="${href}">${icon(ic)}${esc(label)}${n != null ? `<span class="n">${n}</span>` : ''}</a>`;
  return a('/#search', 'search', 'Search', 'search') + a('/#home', 'home', 'Home', 'home') + a('/nas-library/', 'store', 'Book Store', 'store')
    + a('/nas-library/podcasts', 'podcast', 'Podcast Store', 'podcasts')
    + `<h6>Library</h6>` + a('/#all', 'all', 'All', 'all') + a('/#recent', 'recent', 'Recently Added', 'recent')
    + a('/#books', 'books', 'Books', 'books') + a('/#videos', 'video', 'Videos', 'videos')
    + (cats.length ? `<h6>Collections</h6>` + cats.map(([c, n]) => a('/#c/' + encodeURIComponent(c), 'list', c, 'c/' + c, n)).join('') : '')
    + `<h6>More</h6>` + a('/classic', 'classic', 'Classic Kiwix view', 'classic') + extra;
}
