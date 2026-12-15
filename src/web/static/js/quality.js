// 只展示旧判断供人工对照。新版本必须经现有详情页逐字段确认。
function revisionCard(item, controls = false) {
  const label = key => escapeXml(t('revisions', key));
  const values = Object.entries(item.corrections || {}).map(([k,v]) =>
    `<p>${escapeXml(k)} · ${escapeXml(v)}</p>`).join('');
  return `<article class="revision">
    <strong>${label('old')} #${escapeXml(item.prior_id)} · ${escapeXml(item.previous_hash?.slice(0,10) || '—')}</strong>
    <div class="quality-meta">${escapeXml(item.archived_at || '')}</div>
    <p>${escapeXml(item.old_title || '—')}</p>${values}
    ${item.excluded ? `<p>${label('excluded')}</p>` : ''}
    ${item.decisions ? `<p>${label('links')} · ${escapeXml(item.decisions)}</p>` : ''}
    ${controls ? `<hr><strong>${label('current')} #${escapeXml(item.id)} · ${escapeXml(item.current_hash?.slice(0,10) || '—')}</strong>
      <p>${escapeXml(item.title)}</p><div class="quality-path">${escapeXml(item.path)}</div>
      ${item.parsed ? `<button type="button" class="action-btn" data-action="detail" data-id="${escapeXml(item.id)}">${label('inspect')}</button>` : label('pending')}
      <button type="button" class="action-btn" data-review="${escapeXml(item.prior_id)}" data-current="${escapeXml(item.id)}"
          data-reviewed="${Boolean(item.reviewed)}">${label(item.reviewed ? 'undo' : 'done')}</button>` : ''}
  </article>`;
}

// 资料检查只读取本机快照。筛选、分页和分组不影响检索页的状态。
const qualityView = (() => {
  const panel = document.getElementById('quality-panel');
  const toggle = document.getElementById('quality-toggle');
  const search = document.getElementById('quality-query');
  const reason = document.getElementById('quality-reason');
  const list = document.getElementById('quality-list');
  const count = document.getElementById('quality-count');
  const tabs = document.getElementById('quality-tabs');
  const pager = document.getElementById('quality-pages');
  const categories = ['all', 'parse', 'title', 'year', 'identical', 'versions', 'references', 'bibliography'];
  const label = key => t('quality', key);
  const inbox = document.getElementById('revision-inbox');
  inbox.addEventListener('click', async e => {
    const button = e.target.closest('[data-review]');
    if (!button || button.disabled) return;
    button.disabled = true;
    try {
      const res = await fetch('/api/revisions/review', {method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({id: Number(button.dataset.current), prior_id: Number(button.dataset.review),
          reviewed: button.dataset.reviewed !== 'true'})});
      if (!res.ok) throw new Error();
      await refresh();
    } catch { showToast(t('app.error'), true); }
    finally { button.disabled = false; }
  });
  const pageSize = 12;
  let category = 'all', page = 1, request = 0, returnY = 0;
  let data = null;

  function fileRow(doc) {
    const text = doc.title || doc.filename;
    const tags = Object.entries(doc.issues).map(([type, key]) => {
      const name = escapeXml(label(key));
      if (type !== category && (type === 'identical' || type === 'versions')) {
        return `<button type="button" class="quality-tag" data-compare="${type}">${name} →</button>`;
      }
      return `<span class="quality-tag">${name}</span>`;
    }).join('');
    const meta = [doc.researcher, _docTypeLabel(doc.doc_type), doc.academic_year &&
      t('filter.academic_year') + ' ' + doc.academic_year,
      doc.year && t('filter.year') + ' ' + doc.year,
      doc.title_source === 'overlay' && t('overlay.manual_source')].filter(Boolean);
    if (doc.ref_count) meta.push(t('relation.issues') + ' ' + doc.ref_issues + ' / ' + doc.ref_count);
    const id = escapeXml(doc.id);
    const action = doc.has_metadata ? 'detail' : 'revealFile';
    return `<article class="quality-file" data-file="${id}">
      <div class="quality-file-info">
        <div class="quality-meta">#${id} · ${escapeXml(doc.extension)}${meta.length ? ' · ' + escapeXml(meta.join(' · ')) : ''}</div>
        <button type="button" class="quality-title" data-action="${action}" data-id="${id}">${escapeXml(text)}</button>
        <div class="quality-path" title="${escapeXml(doc.path)}">${escapeXml(doc.path)}</div>
      </div>
      <div class="quality-tags">${tags}</div>
      <div class="quality-actions">
        ${doc.has_metadata ? `<button type="button" class="action-btn" data-action="detail" data-id="${id}">${escapeXml(label('review'))} →</button>` : ''}
        <button type="button" class="action-btn" data-action="revealFile" data-id="${id}">${escapeXml(t('detail.open_folder'))}</button>
      </div>
    </article>`;
  }

  function render() {
    toggle.textContent = label(panel.hidden ? 'titlebar' : 'back');
    if (panel.hidden || !data) return;
    const docs = data.documents;
    const sources = data.references || [];
    const versions = data.revisions || [];
    const pending = versions.filter(v => !v.reviewed);
    const reviewed = versions.filter(v => v.reviewed);
    const cards = items => items.map(item => revisionCard(item, true)).join('');
    inbox.innerHTML = versions.length ? `<details ${pending.length ? 'open' : ''}>
      <summary>${escapeXml(t('revisions.title'))} · ${pending.length}</summary>
      <p>${escapeXml(t('revisions.note'))}</p>${cards(pending)}
      ${reviewed.length ? `<details><summary>${escapeXml(t('revisions.reviewed'))} · ${reviewed.length}</summary>${cards(reviewed)}</details>` : ''}
    </details>` : '';
    const grouped = category === 'identical' || category === 'versions';
    document.getElementById('quality-total').textContent = label('total')
      .replace('{count}', docs.length).replace('{total}', data.total);
    document.getElementById('quality-hint').textContent = label(category + '_hint');
    tabs.innerHTML = categories.map(key => {
      const n = key === 'bibliography' ? sources.length : key === 'all' ? docs.length : docs.filter(d => d.issues[key]).length;
      return `<button type="button" data-category="${key}" aria-pressed="${category === key}">
        ${escapeXml(label(key))}<b>${n}</b></button>`;
    }).join('');
    const eligible = category === "bibliography" ? sources : docs.filter(d => category === 'all' || d.issues[category]);
    const previous = reason.value;
    const choices = new Set(eligible.flatMap(d => category === 'bibliography' ? [] : category === 'all' ? Object.values(d.issues) : [d.issues[category]]));
    reason.replaceChildren(new Option(label('any'), ''));
    for (const key of choices) reason.add(new Option(label(key), key));
    if (choices.has(previous)) reason.value = previous;
    reason.hidden = choices.size < 2;
    const groups = new Map();
    for (const doc of eligible) {
      const key = grouped ? doc[category] : doc.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(doc);
    }
    // 多份资料一起比对时，检索命中一份就保留整组上下文。
    const query = search.value.trim().normalize('NFKC').toLowerCase();
    const matches = [...groups.values()].filter(group => group.some(doc => {
      if (reason.value && !Object.values(doc.issues).includes(reason.value)) return false;
      if (!query) return true;
      if (/^#\d+$/.test(query)) return query === '#' + doc.id;
      return [doc.title, doc.filename, doc.researcher, doc.year, doc.academic_year, doc.path]
        .join(' ').normalize('NFKC').toLowerCase().includes(query);
    }));
    if (grouped) matches.sort((a, b) => b.length - a.length);
    else if (category === 'all' || category === 'parse') {
      const priority = ([d]) => ['empty_file','pending','invalid','partial','no_text']
        .indexOf(d.issues.parse) + (d.issues.parse ? 0 : 10);
      matches.sort((a, b) => priority(a) - priority(b) || Object.keys(b[0].issues).length - Object.keys(a[0].issues).length);
    }
    const pages = Math.max(1, Math.ceil(matches.length / pageSize));
    page = Math.min(page, pages);
    const files = matches.reduce((n, g) => n + g.length, 0);
    count.textContent = (grouped ? label('groups').replace('{count}', matches.length) + ' · ' : '') +
      label('files').replace('{count}', files);
    const shown = matches.slice((page - 1) * pageSize, page * pageSize);
    list.innerHTML = shown.map(group => grouped ?
      `<section class="quality-group"><h3>${escapeXml(label(category))} · #${escapeXml(group[0][category])}
       <span>${escapeXml(label('files').replace('{count}', group.length))}</span></h3>${group.map(fileRow).join('')}</section>`
      : fileRow(group[0])).join('');
    if (!shown.length) list.textContent = label('none');
    pager.hidden = pages <= 1;
    pager.querySelector('span').textContent = page + ' / ' + pages;
    pager.firstElementChild.disabled = page <= 1;
    pager.lastElementChild.disabled = page >= pages;
  }

  function clearSnapshot() {
    data = null;
    inbox.replaceChildren();
    tabs.replaceChildren();
    list.replaceChildren();
    count.textContent = '';
    document.getElementById('quality-total').textContent = '';
    document.getElementById('quality-hint').textContent = '';
    reason.hidden = pager.hidden = true;
  }

  async function refresh() {
    if (panel.hidden) return;
    loadStats();
    loadOverlayRecovery();
    const seq = ++request;
    panel.setAttribute('aria-busy', 'true');
    if (!data) list.textContent = t('app.loading');
    try {
      const response = await fetch('/api/quality', {cache: 'no-store'});
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (seq !== request) return;
      data = result;
      render();
    } catch {
      if (seq !== request) return;
      clearSnapshot();
      list.textContent = label('failed');
    } finally {
      if (seq === request) panel.removeAttribute('aria-busy');
    }
  }

  toggle.addEventListener('click', () => {
    if (panel.hidden) returnY = window.scrollY;
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
    document.getElementById('main').classList.toggle('checking', !panel.hidden);
    document.getElementById('detail-panel').classList.add('hidden');
    document.getElementById('researcher-panel').classList.add('hidden');
    window.scrollTo(0, panel.hidden ? returnY : 0);
    render();
    if (!panel.hidden) refresh();
    else {
      ++request;
      clearSnapshot();
      panel.removeAttribute('aria-busy');
    }
  });
  list.addEventListener('click', e => {
    const button = e.target.closest('[data-compare]');
    if (!button) return;
    search.value = '#' + button.closest('[data-file]').dataset.file;
    category = button.dataset.compare;
    reason.value = '';
    page = 1;
    render();
    window.scrollTo(0, 0);
    search.focus({preventScroll: true});
  });
  tabs.addEventListener('click', e => {
    const button = e.target.closest('[data-category]');
    if (!button) return;
    category = button.dataset.category;
    reason.value = '';
    page = 1;
    render();
    tabs.querySelector('[aria-pressed=true]').focus({preventScroll: true});
  });
  search.addEventListener('input', () => { page = 1; render(); });
  reason.addEventListener('change', () => { page = 1; render(); });
  document.getElementById('quality-refresh').addEventListener('click', refresh);
  document.getElementById('quality-reset').addEventListener('click', () => {
    search.value = reason.value = '';
    page = 1;
    render();
  });
  pager.addEventListener('click', e => {
    const button = e.target.closest('button');
    if (!button || button.disabled) return;
    page += Number(button.dataset.step);
    render();
    window.scrollTo(0, 0);
  });
  function select(key) {
    category = key;
    search.value = reason.value = '';
    page = 1;
    render();
    if (data) tabs.querySelector('[aria-pressed=true]').focus();
  }
  return {refresh, render, select};
})();
