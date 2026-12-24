// Book Store: the + menu, the EPUB Folders sheet, its folder picker, and progress of a watched folder
const FOLDER_SVG = '<svg viewBox="0 0 20 20"><path d="M2.5 5.5A1.5 1.5 0 014 4h3.6l1.8 2H16a1.5 1.5 0 011.5 1.5v7A1.5 1.5 0 0116 16H4a1.5 1.5 0 01-1.5-1.5z"/></svg>';
const plural = (n, w) => `${fmtN(n)} ${w}${n === 1 ? '' : 's'}`;
const crumbs = p => esc(String(p || '').split('/').join(' › '));

async function foldersApi(body) {
  const r = await fetch('/nas-library/api/epub-folders' + (body ? '' : '?folders=1'),
    body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
  const j = await r.json(); if (!r.ok) throw new Error(j.error || r.status); return j;
}

function closeAddMenu() { document.querySelector('.menu.addmenu')?.remove(); }
function openAddMenu(btn) {
  if (document.querySelector('.menu.addmenu')) return closeAddMenu();
  const m = document.createElement('div'); m.className = 'menu addmenu';
  m.innerHTML = `<button data-add="upload"><svg viewBox="0 0 16 16"><path d="M8 11V3M5 6l3-3 3 3M3 10v3h10v-3"/></svg>Upload EPUBs…</button><hr>
    <button data-add="folders"><svg viewBox="0 0 16 16"><path d="M2 4h4l1.3 1.5H14V13H2z"/></svg>EPUB Folders…</button>`;
  document.body.appendChild(m);
  const r = btn.getBoundingClientRect();
  m.style.left = Math.max(8, r.right - m.offsetWidth) + 'px'; m.style.top = r.bottom + 10 + 'px';
  m.onclick = e => { const a = e.target.closest('[data-add]'); if (!a) return; closeAddMenu(); a.dataset.add === 'upload' ? pickEpub() : epubFolders(); };
}
document.addEventListener('click', e => { if (!e.target.closest('.addmenu, #pick')) closeAddMenu(); }, true);
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeAddMenu(); });

async function epubFolders() {
  const [s, close] = linkBox('<h3>EPUB Folders</h3><p class="msg">Loading…</p>');
  const box = s.querySelector('.alert'); box.classList.add('efs');
  let d, timer;
  const alive = () => document.body.contains(s);
  const show = (html, fn) => { clearTimeout(timer); box.innerHTML = html; box.onclick = async e => {
    const b = e.target.closest('[data-do]'); if (!b || b.disabled) return;
    try { await fn(b.dataset.do, b); } catch (err) { say(err.message); b.disabled = false; } }; };
  const say = t => { const m = box.querySelector('.chk'); if (m) { m.className = 'chk err'; m.textContent = t; } };
  const reload = async () => { d = await foldersApi(); };

  function stat() {
    const w = d.stats, left = w.waiting, bits = [plural(w.total, 'EPUB'), `${fmtN(w.added)} added`];
    if (d.problem) return `<div class="st"><span class="bad">${esc(d.problem)}</span></div>`;
    if (!d.checked && !w.total) return '<div class="st">Looking through the folder…</div>';
    if (left) bits.push(`${fmtN(left)} waiting`);
    if (w.removed) bits.push(`${fmtN(w.removed)} not in the library`);
    const mins = Math.max(0, Math.round((Date.now() / 1000 - d.checked) / 60));
    return `<div class="st">${bits.join(' · ')}${d.checked ? ` · Checked ${mins < 1 ? 'just now' : plural(mins, 'minute') + ' ago'}` : ''}</div>`
      + (w.errors.length ? `<details class="st"><summary class="bad">${plural(w.errors.length, 'file')} couldn’t be added</summary>${w.errors.map(x => `<div>${esc(x.file)}: ${esc(x.error)}</div>`).join('')}</details>` : '');
  }
  const card = (what, title, text) => { const o = d[what]; return `<div class="ecard"><div class="top"><div><b>${title}</b><div class="d">${text}</div></div>
      <button class="sw${o.on ? ' on' : ''}" role="switch" aria-checked="${o.on}" aria-label="${title}" data-do="toggle-${what}"></button></div>
    ${o.on ? `<div class="fr">${FOLDER_SVG}<span title="${esc(o.path)}">${crumbs(o.path)}</span><button data-do="pick-${what}">Change…</button></div>${what === 'watch' ? stat() : ''}` : ''}</div>`; };

  function main() {
    show(`<h3>EPUB Folders</h3><p class="msg">Use either option, or both. They apply to everyone who uses this library.</p>
      ${card('keep', 'Keep original EPUBs', 'Save a copy of every EPUB uploaded here, so you can still use it on an e-reader.')}
      ${card('watch', 'Add books from a folder', 'EPUBs in this folder are added to the library automatically. The files are only read, never changed, moved or deleted.')}
      <div class="chk"></div><div class="btns"><button class="primary" data-cancel>Done</button></div>`,
    async (act, b) => {
      const [verb, what] = act.split('-');
      if (verb === 'toggle' && d[what].on) { b.disabled = true; await foldersApi({ [what]: { on: false } }); await reload(); return main(); }
      return picker(what);
    });
    if (d.watch.on) timer = setTimeout(async () => { if (!alive()) return;
      const open = box.querySelector('details')?.open; try { await reload(); } catch {} if (alive() && box.querySelector('[data-do="toggle-watch"]')) { main(); const x = box.querySelector('details'); if (x && open) x.open = true; } }, 4000);
  }

  function help() {
    show(`<h3>No folders to choose from yet</h3><p class="msg">Kiwix Library can only see folders you share with it. Add one line for each folder under <b>volumes</b> of the <b>library</b> service in docker-compose.yml, then run <b>docker compose up -d</b>.</p>
      <pre>volumes:\n  - ./zims:/zims\n  - /path/to/Ebooks:/folders/Ebooks:ro</pre>
      <p class="msg"><b>:ro</b> makes the folder read-only, which is enough for adding books from it. Leave it out for the folder that keeps your originals.</p>
      <div class="chk"></div><div class="btns two"><button data-do="back">Back</button><button class="primary" data-do="again">Check Again</button></div>`,
    async (act, b) => { if (act === 'back') return main(); b.disabled = true; await reload(); if (d.folders.length) return main(); b.disabled = false; say('Still no shared folders.'); });
  }

  function picker(what) {
    if (!d.folders.length) return help();
    const keep = what === 'keep', usable = f => !keep || f.writable;
    let sel = d.folders.find(f => f.path === d[what].path && usable(f)) || d.folders.find(usable);
    const note = f => keep ? (f.writable ? '' : 'Read-only') : plural(f.epubs, 'EPUB');
    const info = () => {
      if (keep) return `<label class="fl">New folder inside ${crumbs(sel?.path)} (optional)<input id="newdir" maxlength="80" placeholder="e.g. Originals" autocomplete="off"></label>`;
      const same = d.watch.on && d.watch.path === sel.path;
      return `<div class="ecard"><b>${sel.new ? `${plural(sel.new, 'EPUB')} will be added to your library` : 'Nothing to add right now'}</b>
        <div class="d">${sel.new ? `They are converted one at a time in the background. The converted copies need roughly ${fmtB(sel.bytes)}; ${fmtB(d.free)} is free. ` : ''}${same ? 'This folder is already in use. ' : ''}New EPUBs that appear here later are added too. Your EPUB files stay as they are.</div></div>`;
    };
    const paint = () => { box.querySelector('.pk').innerHTML = d.folders.map((f, i) => `<button data-do="sel" data-i="${i}" class="${f === sel ? 'on' : ''}" ${usable(f) ? '' : 'disabled'}
        style="padding-left:${13 + f.depth * 21}px">${FOLDER_SVG}<span>${esc(f.name)}</span><i>${note(f)}</i></button>`).join('');
      box.querySelector('#pinfo').innerHTML = sel ? info() : '<div class="ecard"><div class="d">All shared folders are read-only. To keep originals in one, remove <b>:ro</b> from its line in docker-compose.yml.</div></div>';
      const ok = box.querySelector('[data-do="ok"]'); ok.disabled = !sel; ok.textContent = keep ? 'Use This Folder' : sel.new ? `Add ${plural(sel.new, 'Book')}` : 'Use This Folder'; };
    show(`<h3>${keep ? 'Choose where to keep originals' : 'Choose a folder to add books from'}</h3><p class="msg">${keep ? 'Copies are named “Author - Title.epub”. Nothing already there is replaced.' : 'EPUBs in its subfolders are included.'}</p>
      <div class="pk"></div><div id="pinfo"></div><div class="chk"></div>
      <div class="btns two"><button data-do="back">Cancel</button><button class="primary" data-do="ok"></button></div>`,
    async (act, b) => {
      if (act === 'back') return main();
      if (act === 'sel') { sel = d.folders[+b.dataset.i]; const y = box.querySelector('.pk').scrollTop; paint(); box.querySelector('.pk').scrollTop = y; return; }
      b.disabled = true;
      await foldersApi({ [what]: { on: true, path: sel.path, new: box.querySelector('#newdir')?.value || '' } });
      await reload(); main(); if (!keep) watchFolder(8);
    });
    paint(); box.querySelector('.pk .on')?.scrollIntoView({ block: 'nearest' });
  }

  try { await reload(); if (alive()) main(); } catch (e) { box.querySelector('.msg').textContent = e.message; }
}

// progress panel for books being added from the folder, bottom right like uploads
let watchT, watchSeen = false, watchHidden = false;
function paintFolder(p) {
  let el = $('#fadds');
  const errs = p?.errors || [];
  if (!p || watchHidden || !(p.active || watchSeen)) { el?.remove(); return; }
  if (!el) { el = document.createElement('div'); el.id = 'fadds'; el.className = 'item'; addsPanel().prepend(el); }
  el.innerHTML = `<div class="h"><b>${p.active ? 'Adding from' : 'Added from'} ${esc(p.folder)}</b><button data-hide title="Close">✕</button></div>
    <div class="it">${p.active ? `<div class="t">${esc(p.title)}</div><div class="s">Converting… · ${p.n} of ${p.total}</div><div class="bar"><i style="width:${Math.round(100 * (p.n - 1) / p.total)}%"></i></div>`
      : `<div class="s">${plural(p.total - errs.length, 'EPUB')} done. <a href="/#recent">Open the library</a></div>`}</div>
    ${errs.length ? `<div class="it"><div class="t">${plural(errs.length, 'file')} couldn’t be added</div>${errs.slice(0, 4).map(x => `<div class="s"><span class="err">${esc(x.file)}: ${esc(x.error)}</span></div>`).join('')}</div>` : ''}`;
}
async function watchFolder(tries = 0) {
  clearTimeout(watchT); let p = null;
  if (tries) watchHidden = false;
  try { p = (await fetch('/nas-library/api/status').then(r => r.json())).epub_folder; } catch {}
  if (p?.active) watchSeen = true;
  if (p) paintFolder(p);
  if (p?.active || tries > 1) watchT = setTimeout(() => watchFolder(p?.active ? 0 : tries - 1), 2000);
}
document.addEventListener('click', e => { if (e.target.closest('#fadds [data-hide]')) { watchHidden = true; $('#fadds').remove(); tidyAdds(); } });
