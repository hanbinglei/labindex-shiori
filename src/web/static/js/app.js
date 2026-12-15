/* ============================================================
   LabIndex Shiori — Frontend Application (Batch 2)
   ============================================================ */

// --- State ---
const state = {
  lang: document.documentElement.lang || 'ja',
  config: null,
  i18n: {},
  currentPage: 1,
  currentQuery: '',
  filters: { year: '', academic_year: '', subtopic: '', type: '' },
  selectedDocId: null,
};

// --- i18n ---
async function loadI18n(lang) {
  const r = await fetch(`/api/i18n/${lang}`);
  state.i18n = await r.json();
  state.lang = lang;
  document.documentElement.lang = lang;
  document.documentElement.dataset.lang = lang;
  translateUI();
  document.querySelectorAll('.lang-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.lang === lang);
  });
}

function t(...keys) {
  let val = state.i18n;
  const path = keys.length === 1 && keys[0].includes('.') ? keys[0].split('.') : keys;
  for (const k of path) {
    if (val && typeof val === 'object') val = val[k];
    else return keys.join('.');
  }
  return typeof val === 'string' ? val : keys.join('.');
}

function showSearchFormats() {
  const types = state.config?.file_types || [];
  document.getElementById('search-formats').textContent = types.length
    ? t('search.formats').replace('{types}', () => types.join(', ')) : '';
}

function translateUI() {
  showSearchFormats();
  document.querySelectorAll('[data-i18n]').forEach(el => {
    const keys = el.dataset.i18n.split('.');
    el.textContent = t(...keys);
  });
  document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
    const keys = el.dataset.i18nPlaceholder.split('.');
    el.placeholder = t(...keys);
  });
  // Update year select labels (data-i18n-title)
  document.querySelectorAll('[data-i18n-title]').forEach(el => {
    const keys = el.dataset.i18nTitle.split('.');
    el.title = t(...keys);
  });
  qualityView.render();
  studyView.render();
}

// --- Config ---
async function loadConfig() {
  const r = await fetch('/api/config');
  state.config = await r.json();
  document.getElementById('upgrade-notice').hidden = !state.config.relation_upgrade;
  showSearchFormats();
  const local = state.config.related_enabled === false;
  const mode = document.getElementById('search-mode');
  mode.hidden = local;
  if (local) mode.value = 'literal';
  document.getElementById('maintenance').hidden = local;
  populateFilters();
  populateLineage();
}

// --- 概要ダッシュボード ---
let statsCache = null;
let statsSequence = 0;
async function loadStats() {
  const seq = ++statsSequence;
  try {
    const data = await fetch('/api/stats').then(r => r.json());
    if (seq !== statsSequence) return;
    statsCache = data;
  } catch (e) { return; }
  renderStats();
}
function renderStats() {
  const el = document.getElementById('stats-section');
  if (!el || !statsCache) return;
  const s = statsCache;
  const span = (s.year_min && s.year_max) ? `${s.year_min}–${s.year_max}` : '--';
  const exts = Object.entries(s.by_extension || {})
    .map(([k, v]) => `${k.replace('.', '')} ${v}`).join(' · ');
  const card = (num, lbl, sub) =>
    `<div class="stat-card"><div class="stat-num">${escapeXml(num)}</div>` +
    `<div class="stat-lbl">${escapeXml(lbl)}</div>${sub ? `<div class="stat-sub">${escapeXml(sub)}</div>` : ''}</div>`;
  el.innerHTML =
    card(s.total_docs, t('stats.total_docs'), exts) +
    (s.missing_year ? `<button class="stat-card missing-year" type="button">
      <span class="stat-num">${escapeXml(s.missing_year)}</span>
      <span class="stat-lbl">${escapeXml(t('stats.missing_year'))} →</span></button>` : '') +
    card(s.researchers, t('stats.researchers')) +
    card(span, t('stats.year_span')) +
    `<button type="button" class="stat-card reference-review">
      <span class="stat-num">${escapeXml(s.ref_coverage_pct)}%</span>
      <span class="stat-lbl">${escapeXml(t('stats.ref_coverage'))} →</span>
      <span class="stat-sub">${escapeXml(s.docs_with_refs)}/${escapeXml(s.total_docs)}</span></button>` +
    card(s.scanned_pdf, t('stats.scanned_pdf')) +
    card(s.relations_total, t('stats.relations'), s.intro_comparisons ?
      t('stats.intro_comparisons').replace('{count}', s.intro_comparisons) : '');
  el.querySelector('.missing-year')?.addEventListener('click', () => qualityView.select('year'));
  el.querySelector('.reference-review').addEventListener('click', () => qualityView.select('bibliography'));
}

function showActiveFilters() {
  const labels = [];
  for (const sel of document.querySelectorAll('#filters select')) {
    if (!sel.value) continue;
    const prefix = sel.closest('label')?.querySelector('span')?.textContent;
    labels.push([prefix, sel.selectedOptions[0].textContent].filter(Boolean).join(' '));
  }
  document.getElementById('filter-summary').textContent = labels.join(' · ');
}

document.getElementById('filter-toggle').addEventListener('click', event => {
  const filters = document.getElementById('filters');
  filters.hidden = !filters.hidden;
  event.currentTarget.setAttribute('aria-expanded', String(!filters.hidden));
});

document.getElementById('study-toggle').addEventListener('click', () => {
  if (!document.getElementById('quality-panel').hidden) document.getElementById('quality-toggle').click();
  const panel = document.getElementById('studies');
  panel.open = !panel.open;
  if (panel.open) panel.scrollIntoView({block:'nearest'});
});
document.getElementById('studies').addEventListener('toggle', event => {
  document.getElementById('study-toggle').setAttribute('aria-expanded', String(event.target.open));
});

function refreshChoices() {
  for (const key of ['year', 'academic_year', 'researcher', 'doc_type']) {
    const sel = document.getElementById('filter-' + key.replace('_', '-'));
    const value = sel.value;
    sel.replaceChildren(sel.options[0]);
    for (const item of state.config[key + 's'] || []) {
      sel.add(new Option(key === 'doc_type' ? _docTypeLabel(item) : item, item));
    }
    sel.value = value;
    if (!sel.value) sel.value = '';
    state.filters[key] = sel.value;
  }
  showActiveFilters();
}

function populateFilters() {
  const yearSel = document.getElementById('filter-year');
  const academicYearSel = document.getElementById('filter-academic-year');
  const subSel = document.getElementById('filter-subtopic');
  const typeSel = document.getElementById('filter-type');
  const researcher = document.getElementById('filter-researcher');
  const role = document.getElementById('filter-doc-type');
  refreshChoices();
  researcher.addEventListener('change', onFilterChange);
  role.addEventListener('change', onFilterChange);
  document.getElementById('search-mode').addEventListener('change', () => {
    const help = document.getElementById('mode-info');
    help.dataset.i18n = 'search.' + document.getElementById('search-mode').value + '_help';
    help.textContent = t(...help.dataset.i18n.split('.'));
    doSearch();
  });

  if (state.config && state.config.topics) {
    for (const topic of state.config.topics) {
      for (const st of topic.subtopics) {
        const opt = document.createElement('option');
        opt.value = st.name;
        opt.textContent = st[`display_name_${state.lang}`] || st.name;
        opt.dataset.nameJa = st.display_name_ja;
        opt.dataset.nameZh = st.display_name_zh;
        opt.dataset.nameEn = st.display_name_en;
        subSel.appendChild(opt);
      }
    }
  }

  if (state.config && state.config.file_types) {
    for (const ft of state.config.file_types) {
      const opt = document.createElement('option');
      opt.value = ft;
      opt.textContent = ft;
      typeSel.appendChild(opt);
    }
  }

  document.getElementById('filter-clear').addEventListener('click', () => {
    for (const select of [yearSel, academicYearSel, subSel, typeSel, researcher, role]) select.value = '';
    onFilterChange();
  });
  yearSel.addEventListener('change', onFilterChange);
  academicYearSel.addEventListener('change', onFilterChange);
  subSel.addEventListener('change', onFilterChange);
  typeSel.addEventListener('change', onFilterChange);
}

function updateFilterLabels() {
  const subSel = document.getElementById('filter-subtopic');
  for (const opt of subSel.options) {
    if (!opt.value) continue;
    const name = opt.dataset[`name${state.lang.charAt(0).toUpperCase() + state.lang.slice(1)}`];
    if (name) opt.textContent = name;
  }
  translateUI();
  refreshChoices();
}

// --- Search ---
let searchTimeout = null;
let searchSequence = 0;
document.getElementById('result-view').addEventListener('change', () => doSearch());
document.getElementById('check-index').addEventListener('click', async event => {
  const button = event.currentTarget;
  const out = document.getElementById('index-status');
  button.disabled = true;
  const seq = searchSequence;
  out.textContent = t('app.loading');
  try {
    const response = await fetch('/api/index-status', {cache:'no-store'});
    if (!response.ok) throw new Error();
    const data = await response.json();
    out.textContent = seq === searchSequence ?
      t('search', 'status_' + data.status).replace('{count}', data.visible) : '';
  } catch { out.textContent = t('app.error'); }
  finally { button.disabled = false; }
});
document.getElementById('search-input').addEventListener('input', () => {
  clearTimeout(searchTimeout);
  searchSequence++;
  searchTimeout = setTimeout(doSearch, 300);
});
document.getElementById('search-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') doSearch();
});
document.getElementById('search-btn').addEventListener('click', () => doSearch());

function onFilterChange() {
  showActiveFilters();
  state.filters.year = document.getElementById('filter-year').value;
  state.filters.academic_year = document.getElementById('filter-academic-year').value;
  state.filters.subtopic = document.getElementById('filter-subtopic').value;
  state.filters.researcher = document.getElementById('filter-researcher').value;
  state.filters.doc_type = document.getElementById('filter-doc-type').value;
  state.filters.type = document.getElementById('filter-type').value;
  doSearch();
}

async function doSearch(page = 1) {
  clearTimeout(searchTimeout);
  const sequence = ++searchSequence;
  const q = document.getElementById('search-input').value.trim();
  state.currentQuery = q;
  state.currentPage = page;
  document.getElementById('results-info').textContent = '';
  document.getElementById('pagination').replaceChildren();

  const params = new URLSearchParams();
  document.getElementById('index-status').textContent = '';
  if (document.getElementById('result-view').value === 'study') params.set('view', 'study');
  params.set('mode', document.getElementById('search-mode').value);
  if (state.filters.researcher) params.set('researcher', state.filters.researcher);
  if (state.filters.doc_type) params.set('doc_type', state.filters.doc_type);
  if (q) params.set('q', q);
  if (state.filters.year) params.set('year', state.filters.year);
  if (state.filters.academic_year) params.set('academic_year', state.filters.academic_year);
  if (state.filters.subtopic) params.set('subtopic', state.filters.subtopic);
  if (state.filters.type) params.set('type', state.filters.type);
  params.set('page', state.currentPage);

  document.getElementById('results-list').innerHTML = '<div class="loading">' + escapeXml(t('app.loading')) + '</div>';

  try {
    const r = await fetch(`/api/search?${params}`);
    const data = await r.json();
    if (sequence !== searchSequence) return;
    if (data.error) {
      if (data.error_i18n_key) {
        document.getElementById('results-list').innerHTML = `<div class="loading" style="color:var(--text-secondary)">⚠️ ${escapeXml(t(...data.error_i18n_key.split('.')) || data.error)}</div>`;
      } else {
        document.getElementById('results-list').innerHTML = `<div class="loading">${escapeXml(data.error)}</div>`;
      }
      return;
    }
    renderResults(data);
    renderPagination(data);
  } catch (e) {
    if (sequence !== searchSequence) return;
    document.getElementById('results-list').innerHTML = `<div class="loading">${escapeXml(t('app.error'))}</div>`;
  }
}

function renderResults(data) {
  const list = document.getElementById('results-list');
  const info = document.getElementById('results-info');
  if (data.offline) {
    info.textContent = t('search.unavailable');
    list.replaceChildren();
    return;
  }
  const suffix = data.mode === 'related'
      ? ' · ' + t('search.literal') + ' ' + data.literal_total : '';
  if (!data.groups?.length && data.hits.length === 0) {
    info.textContent = t('search.no_results') + suffix;
    list.innerHTML = `<div class="loading">${escapeXml(t('search.no_results'))}</div>`;
    return;
  }
  info.textContent = t('search.results').replace('{count}', data.total) + suffix;
  if (data.groups) {
    list.innerHTML = data.groups.map(g => {
      if (!g.bag_id) return g.matches.map(resultCard).join('');
      const attachments = g.attached.map(m =>
        `<button class="action-btn" data-action="detail" data-id="${escapeXml(m.id)}">${escapeXml(m.role)} · ${escapeXml(m.title)}</button>`).join('');
      return `<article class="result-group"><h3>${escapeXml(g.name)} · ${escapeXml(t('study.matched'))} ${g.matches.length}</h3>
        ${g.matches.map(resultCard).join('')}
        ${attachments ? `<details><summary>${escapeXml(t('study.attached'))} · ${g.attached.length}</summary>${attachments}</details>` : ''}</article>`;
    }).join('');
  } else list.innerHTML = data.hits.map(resultCard).join('');
}

function resultCard(doc) {
    const title = highlightedTitle(doc);
    const evidence = (doc.matches || []).map(match => {
      const fields = match.fields.map(key => t('search', 'field_' + key)).join(' / ');
      return `<div class="match-line"><b>${escapeXml(match.term)} · ${escapeXml(fields)}</b> ${escapeXml(match.excerpt)}</div>`;
    }).join('');
    const kw = doc.keywords ? doc.keywords.slice(0, 80) : '';
    const ext = doc.extension || '';
    const sub = topicLabel(doc.subtopic);
    const kwSource = doc.keywords_source;
    const titleSource = doc.title_source;
    const kwTag = sourceTag(kwSource);
    const titleTag = sourceTag(titleSource);
    return `<div class="result-item" data-action="detail" data-id="${escapeXml(doc.id)}">
      <div class="title">${title} ${titleTag}</div>
      <div class="meta">
        <span>${escapeXml(ext)}</span>
        ${doc.filename && doc.title && doc.title !== doc.filename ? `<span class="result-filename">${escapeXml(doc.filename)}</span>` : ''}
        ${doc.related_reason ? `<span>${escapeXml(t('search',doc.related_reason))}</span>` : ''}
        ${doc.researcher ? `<span>${escapeXml(doc.researcher)}</span>` : ''}
        ${doc.doc_type ? `<span>${escapeXml(_docTypeLabel(doc.doc_type))}</span>` : ''}
        <span>${escapeXml(t('filter.year'))} ${escapeXml(doc.year || '--')}</span>
        <span>${escapeXml(t('filter.academic_year'))} ${escapeXml(doc.academic_year || '--')}</span>
        ${sub ? `<span>${escapeXml(sub)}</span>` : ''}
        ${kw ? `<span class="kw">${escapeXml(kw)}</span> ${kwTag}` : ''}
      </div>
      ${evidence}
      <button type="button" class="action-btn" data-action="study" data-id="${escapeXml(doc.id)}">＋ ${escapeXml(t('study.bag'))}</button>
    </div>`;
}

function renderPagination(data) {
  const pg = document.getElementById('pagination');
  pg.replaceChildren();
  if (data.pages <= 1) return;
  const pages = new Set([1, data.pages]);
  for (let i = Math.max(1, data.page - 3); i <= Math.min(data.pages, data.page + 3); i++) pages.add(i);
  let prev = 0;
  for (const i of [...pages].sort((a, b) => a - b)) {
    if (i > prev + 1) pg.append('…');
    const button = document.createElement('button');
    button.textContent = i;
    if (i === data.page) {
      button.className = 'active';
      button.setAttribute('aria-current', 'page');
    }
    button.addEventListener('click', () => doSearch(i));
    pg.append(button);
    prev = i;
  }
}

// 固定动作由程序注册，名字、路径和 ID 永远不拼入 JS。
document.addEventListener('click', event => {
  const el = event.target.closest('[data-action]');
  if (!el) return;
  const { action, id, name, field } = el.dataset;
  if (action === 'researcher') return openResearcher(name);
  const fileId = Number(id);
  if (!Number.isSafeInteger(fileId) || fileId < 1) return;
  switch (action) {
    case 'study': return studyView.choose(fileId);
    case 'detail': return openDetail(fileId);
    case 'restore': return submitOverlay('restore', fileId, {field});
    case 'edit': return editField(fileId, field, el);
    case 'openFileExternal': return openFileExternal(fileId);
    case 'revealFile': return revealFile(fileId);
    case 'includeFile': return includeFile(fileId);
    case 'excludeFile': return excludeFile(fileId);
    case 'confirmCitation': return changeCitation(fileId, el, false);
    case 'undoCitation': return changeCitation(fileId, el, true);
    case 'addRelation': return addRelation(fileId);
    case 'retrySync': return submitOverlay('retry', fileId);
  }
});

// --- Detail Panel ---
let detailSequence = 0;
async function openDetail(fileId) {
  const sequence = ++detailSequence;
  state.selectedDocId = fileId;
  const panel = document.getElementById('detail-panel');
  panel.classList.remove('hidden');
  document.getElementById('detail-body').innerHTML = '<div class="loading">' + escapeXml(t('app.loading')) + '</div>';
  try {
    const [docR, overlayR, relR] = await Promise.all([
      fetch(`/api/document/${fileId}`).then(r => r.json()),
      fetch(`/api/overlay/${fileId}`).then(r => r.json()),
      fetch(`/api/relations/${fileId}`).then(r => r.ok ? r.json() : null).catch(() => null),
    ]);
    if (sequence !== detailSequence || state.selectedDocId !== fileId || panel.classList.contains('hidden')) return;
    if (docR.error) {
      document.getElementById('detail-body').innerHTML = `<div class="loading">${escapeXml(docR.error)}</div>`;
      return;
    }
    document.getElementById('detail-title').textContent = docR.title || docR.filename;
    renderDetail(docR, overlayR, relR);
  } catch (e) {
    if (sequence !== detailSequence || state.selectedDocId !== fileId || panel.classList.contains('hidden')) return;
    document.getElementById('detail-body').innerHTML = `<div class="loading">${escapeXml(t('app.error'))}</div>`;
  }
}

document.getElementById('detail-close').addEventListener('click', () => {
  document.getElementById('detail-panel').classList.add('hidden');
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') document.getElementById('detail-panel').classList.add('hidden');
});

function renderDetail(doc, overlay, relations) {
  const failed = !Array.isArray(relations);
  if (failed) relations = [];
  const body = document.getElementById('detail-body');
  const kwSource = doc.keywords_source;
  const titleSource = doc.title_source;
  const kwTag = sourceTag(kwSource);
  const titleTag = sourceTag(titleSource);
  body.innerHTML = `
    ${doc.parse_pending ? `<p class="revision" role="status">${escapeXml(t('revisions.pending'))}</p>` : ''}
    ${doc.last_success ? `<div class="quality-meta">${escapeXml(t('study.parsed'))} · ${escapeXml(doc.last_success.parsed_at)} · ${escapeXml(doc.last_success.hash.slice(0,12))}</div>` : ''}
    ${doc.versions?.length ? `<details><summary>${escapeXml(t('revisions.history'))} · ${doc.versions.length}</summary>
      ${doc.versions.map(v => revisionCard(v)).join('')}</details>` : ''}
    ${doc.sync_pending ? `<div role="status">${escapeXml(t('overlay.sync_pending'))}
      <button class="action-btn" data-action="retrySync" data-id="${escapeXml(doc.id)}">${escapeXml(t('overlay.retry'))}</button></div>` : ''}
    <div class="detail-section">
      <label>${escapeXml(t('detail.title'))}</label>
      <div class="value inline-edit" data-field="title" data-action="edit" data-id="${escapeXml(doc.id)}">${escapeXml(doc.title || '--')} ${titleTag}</div>
    </div>
    <div class="detail-section">
      <label>${escapeXml(t('detail.keywords'))}</label>
      <div class="value inline-edit" data-field="keywords" data-action="edit" data-id="${escapeXml(doc.id)}">${escapeXml((doc.keywords||[]).join(', ') || '--')} ${kwTag}</div>
    </div>
    <div class="detail-section">
      <label>${escapeXml(t('detail.year'))}</label>
      <div class="value inline-edit" data-field="year" data-action="edit" data-id="${escapeXml(doc.id)}">${escapeXml(doc.year || '--')}</div>
      ${doc.year_evidence ? `<div class="year-evidence">${escapeXml(t('detail.year_evidence'))} · ${escapeXml(doc.year_evidence)}</div>` : ''}
    </div>
    <div class="detail-section"><label>${escapeXml(t('filter.academic_year'))}</label>
      <div class="value">${escapeXml(doc.academic_year || '--')}</div>
    </div>
    <div class="detail-section">
      <label>${escapeXml(t('detail.subtopic'))}</label>
      <div class="value inline-edit" data-field="subtopic" data-action="edit" data-id="${escapeXml(doc.id)}">${escapeXml(topicLabel(doc.subtopic) || '--')}</div>
    </div>
    ${doc.researcher ? `<div class="detail-section"><label>${escapeXml(t('detail.researcher'))}</label><div class="value rsh-link" data-action="researcher" data-name="${escapeXml(doc.researcher)}">${escapeXml(doc.researcher)} →</div></div>` : ''}
    ${doc.authors && doc.authors.length ? `<div class="detail-section"><label>${escapeXml(t('detail.authors'))}</label><div class="value">${escapeXml(doc.authors.join(', '))}</div></div>` : ''}
    <div class="detail-section"><label>${escapeXml(t('detail.file_type'))}</label><div class="value">${escapeXml(doc.extension || '--')}</div></div>
    <div class="detail-section"><label>${escapeXml(t('detail.file_path'))}</label><div class="value" style="font-size:0.75rem;color:var(--text-muted);font-family:var(--font-mono)">${escapeXml(doc.path || '--')}</div></div>
    <div class="detail-section"><label>${escapeXml(t('detail.file_size'))}</label><div class="value">${escapeXml(doc.file_size || '--')}</div></div>
    ${doc.note ? `<div class="detail-section"><label>${escapeXml(t('app.note'))}</label><div class="value" style="color:var(--warning)">${escapeXml(doc.note)}</div></div>` : ''}
    ${doc.abstract ? `<div class="detail-section"><label>${escapeXml(t('detail.abstract'))}</label><div class="value" style="font-size:0.85rem">${escapeXml(doc.abstract.slice(0,500))}</div></div>` : ''}
    <div class="detail-section">
      <label>${escapeXml(t('app.actions'))}</label>
      <div class="detail-actions">
        <button class="action-btn" data-action="openFileExternal" data-id="${escapeXml(doc.id)}">${escapeXml(t('detail.open_file'))}</button>
        <button class="action-btn" data-action="revealFile" data-id="${escapeXml(doc.id)}">${escapeXml(t('detail.open_folder'))}</button>
        <button class="action-btn" data-action="copy">${escapeXml(t('detail.copy_path'))}</button>
        ${doc.excluded ? `<button class="action-btn" data-action="includeFile" data-id="${escapeXml(doc.id)}">${escapeXml(t('overlay.include_file'))}</button>` : `<button class="action-btn danger" data-action="excludeFile" data-id="${escapeXml(doc.id)}">${escapeXml(t('overlay.exclude_file'))}</button>`}
      </div>
    </div>
    ${renderReferences(doc)}
    ${renderCitationChoices(doc.id, relations)}
    <div class="detail-section" id="relations-section">
      <label>${escapeXml(t('relation.title'))}${relations.length ? ' (' + relations.length + ')' : ''}</label>
      <div id="relation-options"></div>
      <div id="relation-rows"></div>
    </div>
    <div class="detail-section">
      <label>${escapeXml(t('overlay.add_relation'))}</label>
      <input type="search" id="rel-query" aria-label="${escapeXml(t('overlay.find_title'))}" placeholder="${escapeXml(t('overlay.find_title'))}">
      <select id="rel-target" aria-label="${escapeXml(t('overlay.choose_target'))}" style="max-width:100%" disabled>
        <option value="">${escapeXml(t('overlay.choose_target'))}</option>
      </select>
      <div style="display:flex;gap:6px">
        <input type="text" id="rel-note" placeholder="Note" style="flex:1;background:var(--bg-primary);border:1px solid var(--border);color:var(--text-primary);padding:4px 8px;border-radius:var(--radius)">
        <button class="action-btn save" data-action="addRelation" data-id="${escapeXml(doc.id)}" disabled>${escapeXml(t('common.add')||'Add')}</button>
      </div>
    </div>
  `;
  body.querySelector('[data-action="copy"]').addEventListener('click', () => copyPath(doc.path));
  bindRelationPicker(body, doc.id);
  for (const correction of overlay.corrections || []) {
    const field = correction.field;
    const editable = [...body.querySelectorAll('.inline-edit')].find(el => el.dataset.field === field);
    const label = editable?.parentElement.querySelector('label') ||
      (field === 'researcher' && body.querySelector('.rsh-link')?.parentElement.querySelector('label'));
    if (!label) continue;
    const button = document.createElement('button');
    button.className = 'action-btn';
    Object.assign(button.dataset, {action: 'restore', field, id: doc.id});
    button.textContent = t('overlay.manual_source') + ' · ' + t('overlay.restore');
    label.append(' ', button);
  }
  renderRelationList(body, relations, failed);
}

function renderRelationList(body, relations, failed) {
  const rows = body.querySelector('#relation-rows');
  if (!relations.length) {
    rows.textContent = t(failed ? 'relation.load_error' : 'relation.no_relation');
    if (failed) rows.setAttribute('role', 'alert');
    return;
  }
  const options = body.querySelector('#relation-options');
  const filter = document.createElement('select');
  filter.add(new Option(t('relation.all'), ''));
  for (const kind of new Set(relations.map(r => r.relation_type))) {
    filter.add(new Option(relationTypeLabel(kind), kind));
  }
  const order = document.createElement('select');
  order.add(new Option(t('relation.confidence'), 'default'));
  order.add(new Option(t('relation.similarity'), 'score'));
  if (filter.length > 2) options.append(filter);
  if (relations.some(r => r.intro)) options.append(order);
  const draw = (expanded = false) => {
    const visible = relations.filter(r => !filter.value || filter.value === r.relation_type);
    if (order.value === 'score') visible.sort((a, b) => (b.intro?.cosine_sim ?? -1) - (a.intro?.cosine_sim ?? -1));
    const page = expanded ? visible : visible.slice(0, 40);
    rows.innerHTML = page.map(r => {
      const typeLabel = relationTypeLabel(r.direction === 'unknown' ? 'citation' : r.direction || r.relation_type);
      const isCertain = (r.confidence === '确定' || r.confidence === '確定');
      const confLabel = r.citation_entry?.status === 'confirmed' ? t('relation.confirmed_file') : r.source === 'overlay' ? t('lineage.relation_type_manual') : t('lineage.confidence_' + (isCertain ? 'certain' : 'candidate'));
      const meta = [r.researcher, r.year].filter(Boolean).join(' · ');
      return `<div class="relation-item" data-action="detail" data-id="${escapeXml(r.id)}">
        <div class="rel-head">
          <span class="rsh-rel ${isCertain ? 'certain' : 'candidate'}">${escapeXml(typeLabel)}</span>
          <span class="rel-conf ${isCertain ? 'certain' : 'candidate'}">${escapeXml(confLabel)}</span>
        </div>
        <div class="rel-title">${escapeXml(r.title || r.filename || ('ID:' + r.id))}</div>
        ${meta ? `<div class="rel-meta">${escapeXml(meta)}</div>` : ''}
        ${r.direction === 'unknown' ? `<div class="rel-meta">${escapeXml(t(r.citation_entry?.status === 'pending' ? 'relation.file_pending' : 'lineage.direction_unknown'))}</div>` : ''}
        ${r.matched_ref ? `<div class="rel-meta">${escapeXml(r.matched_ref)}</div>` : ''}
        ${r.evidence_error ? `<div class="rel-meta">${escapeXml(t('relation.invalid'))}</div>` : ''}
        ${r.intro ? `<div class="rel-meta">${escapeXml(t('relation.similarity'))} ${escapeXml(r.intro.cosine_sim)} · ${escapeXml((r.intro.representatives || []).map(f => '#' + f.id).join(' ↔ '))}</div>` : ''}
        ${r.note ? `<div class="rel-meta">${escapeXml(r.note)}</div>` : ''}
      </div>`;
    }).join('');
    if (visible.length > page.length) {
      const more = document.createElement('button');
      more.className = 'action-btn';
      more.textContent = t('relation.more') + ' (+' + (visible.length - page.length) + ')';
      more.onclick = () => draw(true);
      rows.append(more);
    }
  };
  filter.onchange = order.onchange = () => draw();
  draw();
}

function bindRelationPicker(body, fileId) {
  const query = body.querySelector('#rel-query');
  const targets = body.querySelector('#rel-target');
  const add = body.querySelector('[data-action="addRelation"]');
  let generation = 0;
  let timer;
  targets.addEventListener('change', () => { add.disabled = !targets.value; });
  query.addEventListener('input', () => {
    const current = ++generation;
    const term = query.value.trim();
    clearTimeout(timer);
    targets.replaceChildren(new Option(t('overlay.choose_target'), ''));
    targets.disabled = add.disabled = true;
    if (!term) return;
    timer = setTimeout(async () => {
      try {
        const r = await fetch(`/api/overlay/relation-targets/${fileId}?q=${encodeURIComponent(term)}`);
        if (!r.ok) throw new Error();
        const rows = await r.json();
        if (current !== generation || !query.isConnected) return;
        if (!rows.length) targets.options[0].text = t('search.no_results');
        for (const row of rows) targets.add(new Option(`${row.title} · ${row.path}`, row.id));
        targets.disabled = !rows.length;
      } catch {
        if (current === generation && query.isConnected) showToast(t('app.error'), true);
      }
    }, 180);
  });
}

// --- Overlay Editing ---
function editField(fileId, field, el) {
  if (el.querySelector('input')) return;
  const current = el.firstChild.textContent.trim();
  const input = document.createElement('input');
  input.type = 'text';
  input.className = 'edit-input';
  input.value = current === '--' ? '' : current;
  input.dataset.field = field;
  const original = [...el.childNodes];
  const cancel = () => { finished = true; el.replaceChildren(...original); };
  let finished = false;
  const save = async () => {
    const v = input.value.trim();
    if (finished) return;
    if (!v || v === current) return cancel();
    input.readOnly = true;
    finished = true;
    if (!await saveCorrection(fileId, field, v)) {
      finished = false;
      input.readOnly = false;
    }
  };
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') save();
    if (e.key === 'Escape') { e.stopPropagation(); if (!finished) cancel(); }
  });
  input.addEventListener('blur', () => save());
  el.innerHTML = '';
  el.appendChild(input);
  input.focus();
}
function saveCorrection(fileId, field, value) {
  if (field === 'keywords') value = JSON.stringify(value.split(',').map(k => k.trim()).filter(k => k));
  return submitOverlay('correct', fileId, {field, value});
}
function excludeFile(fileId) { return submitOverlay('exclude', fileId); }
function includeFile(fileId) { return submitOverlay('include', fileId); }
let recoveryRequest = 0;
async function loadOverlayRecovery() {
  const requestId = ++recoveryRequest;
  try {
    const r = await fetch('/api/overlay/recovery');
    if (!r.ok) throw new Error();
    const rows = await r.json();
    if (requestId !== recoveryRequest) return;
    const list = document.getElementById('recovery-list');
    list.innerHTML = rows.map(row => `<div>
      <button class="action-btn" data-action="detail" data-id="${escapeXml(row.id)}">${escapeXml(row.title)} · ${escapeXml(row.path)}</button>
      ${row.pending ? `<button class="action-btn" data-action="retrySync" data-id="${escapeXml(row.id)}">${escapeXml(t('overlay.retry'))}</button>` : ''}
    </div>`).join('');
    document.getElementById('overlay-recovery').hidden = !rows.length;
  } catch { showToast(t('app.error'), true); }
}
let refreshSequence = 0;
async function refreshLibrary() {
  const seq = ++refreshSequence;
  qualityView.refresh();
  populateLineage();
  if (!document.getElementById('researcher-panel').classList.contains('hidden')) {
    openResearcher(document.getElementById('researcher-title').textContent);
  }
  try {
    const config = await fetch('/api/config').then(r => r.json());
    if (seq !== refreshSequence) return;
    state.config = config;
    refreshChoices();
  } catch { showToast(t('app.error'), true); }
  if (seq === refreshSequence) doSearch();
}

async function submitOverlay(action, fileId, fields = {}) {
  try {
    if (action !== 'retry') showToast(t('app.loading'));
    const r = await fetch('/api/overlay/' + action, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ file_id: fileId, ...fields }) });
    const result = await r.json();
    if (result.status !== 'ok' && result.status !== 'pending') {
      showToast(result.message_key ? t(result.message_key) : result.message || t('overlay.save_fail'), true);
      return false;
    }
    const pending = result.status === 'pending';
    if (!result.unchanged) showToast(t(pending ? 'overlay.sync_pending' : result.local_only ? 'app.saved' : 'overlay.synced'), pending);
    if (state.selectedDocId === fileId && !document.getElementById('detail-panel').classList.contains('hidden')) openDetail(fileId);
    refreshLibrary();
    return true;
  } catch { showToast(t('app.error'), true); return false; }
}
async function addRelation(fileId) {
  const targetId = parseInt(document.getElementById('rel-target').value);
  const note = document.getElementById('rel-note').value;
  if (!targetId) return;
  try {
    const r = await fetch('/api/overlay/relation', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ file_id_a: fileId, file_id_b: targetId, note }) });
    const result = await r.json();
    if (result.status === 'ok') { showToast(t('overlay.add_relation') + ' ✅'); openDetail(fileId); populateLineage(); }
    else showToast(result.message || t('app.error'), true);
  } catch (e) { showToast(t('app.error'), true); }
}

// ============================================================
// 研究者面板：文档及其引用、年度关联
// ============================================================
let researcherSequence = 0;
async function openResearcher(name) {
  if (!name) return;
  const panel = document.getElementById('researcher-panel');
  const sequence = ++researcherSequence;
  // 切换、关闭或重新选择同一研究者后，不再显示旧请求的结果或错误。
  const isCurrent = () => sequence === researcherSequence && !panel.classList.contains('hidden');
  panel.classList.remove('hidden');
  document.getElementById('researcher-title').textContent = name;
  document.getElementById('researcher-body').innerHTML = '<div class="loading">' + escapeXml(t('app.loading')) + '</div>';
  try {
    const p = await fetch(`/api/researcher/${encodeURIComponent(name)}`).then(r => r.json());
    if (!isCurrent()) return;
    if (p.error) { document.getElementById('researcher-body').innerHTML = `<div class="loading">${escapeXml(p.error)}</div>`; return; }
    renderResearcher(p);
  } catch (e) {
    if (!isCurrent()) return;
    document.getElementById('researcher-body').innerHTML = `<div class="loading">${escapeXml(t('app.error'))}</div>`;
  }
}

function relationTypeLabel(type) {
  const key = `lineage.relation_type_${type}`;
  const label = t(key);
  return label === key ? type : label;
}

function topicLabel(value) {
  const label = String(value || '');
  return ['未分类','未分類','unclassified','Unclassified'].includes(label)
    ? state.config?.unclassified?.[state.lang] || t('app.unclassified') : label;
}

function _docTypeLabel(dt) {
  if (!dt) return '';
  const key = `doc_type.${dt}`;
  const label = t(key);
  return label === key ? dt : label;
}


function renderResearcher(p) {
  const body = document.getElementById('researcher-body');
  const degree = p.degree ? `<span class="rsh-badge">${escapeXml(p.degree)}</span>` : '';
  const yearsLabel = (p.years && p.years.length) ? `${p.years[0]}–${p.years[p.years.length - 1]}` : '--';
  const subs = (p.subtopics || []).filter(s => s && s !== '未分类' && s !== '未分類' && s !== 'unclassified' && s !== 'Unclassified');

  // 文書（年度別）
  let docsHtml = '';
  for (const grp of (p.documents || [])) {
    const items = grp.items.map(it => `
      <div class="rsh-doc" data-action="detail" data-id="${escapeXml(it.id)}">
        <span class="rsh-doc-type">${escapeXml(_docTypeLabel(it.doc_type))}</span>
        <span class="rsh-doc-title">${escapeXml(it.title || '')}</span>
        <span class="rsh-doc-ext">${escapeXml(it.extension || '')}</span>
      </div>`).join('');
    docsHtml += `<div class="rsh-year-group">
      <div class="rsh-year-head">${escapeXml(grp.academic_year || '?')} <span class="rsh-year-count">${grp.items.length}</span></div>
      ${items}
    </div>`;
  }

  // 引用方向与文档年度是不同的分组依据。
  const lineageBlock = (title, list, citationDirection) => {
    if (!list || !list.length) return '';
    const rows = list.map(r => {
      const rels = (r.relations || []).map(rel => {
        const typeLabel = relationTypeLabel(rel.type === 'citation' && citationDirection ? citationDirection : rel.type);
        const manual = rel.source === 'overlay';
        const conf = (rel.confidence === '确定' || rel.confidence === '確定') ? 'certain' : 'candidate';
        const labels = [typeLabel, t(manual ? 'lineage.relation_type_manual' : 'lineage.confidence_' + conf)];
        if (rel.citation_status === 'pending') labels.push(t('relation.file_pending'));
        else if (rel.citation_status === 'confirmed') labels.push(t('relation.confirmed_file'));
        else if (!rel.source) labels.push(t('researcher.unspecified_source'));
        return `<span class="rsh-rel ${conf}">${escapeXml(labels.join(' · '))}</span>`;
      }).join('');
      return `<div class="rsh-lin-item" data-action="researcher" data-name="${escapeXml(r.researcher)}">
        <span class="rsh-lin-name">${escapeXml(r.researcher)}</span>
        <span class="rsh-lin-year">${escapeXml(r.academic_year || '?')}</span>
        <span class="rsh-rels">${rels}</span>
      </div>`;
    }).join('');
    return `<div class="rsh-lin-block"><div class="rsh-lin-title">${escapeXml(title)}</div>${rows}</div>`;
  };

  body.innerHTML = `
    <div class="rsh-summary">
      ${degree}
      <span class="rsh-stat">${escapeXml(yearsLabel)}</span>
      <span class="rsh-stat">${escapeXml(p.doc_count)} ${escapeXml(t('lineage.documents'))}</span>
      ${subs.length ? `<span class="rsh-stat">${escapeXml(subs.join(', '))}</span>` : ''}
    </div>
    <p class="lineage-note">${escapeXml(t('researcher.evidence_note'))}</p>
    ${lineageBlock(t('researcher.predecessors'), p.lineage.predecessors, 'cites')}
    ${lineageBlock(t('researcher.successors'), p.lineage.successors, 'cited_by')}
    ${lineageBlock(t('researcher.peers'), p.lineage.peers)}
    ${lineageBlock(t('researcher.unknown'), p.lineage.unknown)}
    <div class="rsh-docs-title">${escapeXml(t('researcher.documents_title'))}</div>
    ${docsHtml || `<div style="color:var(--text-muted);font-size:0.85rem">${escapeXml(t('search.no_results'))}</div>`}
  `;
}

document.getElementById('researcher-close').addEventListener('click', () => {
  document.getElementById('researcher-panel').classList.add('hidden');
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') document.getElementById('researcher-panel').classList.add('hidden');
});

// --- 原ファイルを開く / 場所を表示 / パスをコピー ---
async function openFileExternal(fileId) {
  try {
    const res = await fetch('/api/open-file', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ file_id: fileId }) }).then(r => r.json());
    if (res.status === 'ok') showToast(t('detail.open_file') + ' ✅');
    else showToast(res.error_i18n_key ? t(...res.error_i18n_key.split('.')) : (res.message || t('app.error')), true);
  } catch (e) { showToast(t('app.error'), true); }
}
async function revealFile(fileId) {
  try {
    const res = await fetch('/api/reveal-file', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ file_id: fileId }) }).then(r => r.json());
    if (res.status === 'ok') showToast(t('detail.open_folder') + ' ✅');
    else showToast(res.error_i18n_key ? t(...res.error_i18n_key.split('.')) : (res.message || t('app.error')), true);
  } catch (e) { showToast(t('app.error'), true); }
}
async function copyPath(path) {
  if (!path) return;
  try {
    await navigator.clipboard.writeText(path);
    showToast(t('detail.copy_path') + ' ✅');
  } catch (e) {
    // clipboard API が使えない場合のフォールバック
    const ta = document.createElement('textarea');
    ta.value = path; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); showToast(t('detail.copy_path') + ' ✅'); }
    catch (_) { showToast(t('app.error'), true); }
    document.body.removeChild(ta);
  }
}

// ============================================================
// M11: 研究系譜図（Batch 2 — 缩放/筛选/高亮/防重叠/分支染色）
// ============================================================
let lineageEditMode = false;
let lineageEditSource = null;
const LINEAGE_RULE_TYPES = ['citation', 'bibliographic_coupling', 'title_succession', 'manual', 'intro_similarity', 'keyword'];
let lineageToggles = {};
let lineageHighlightNode = null; // 当前高亮的节点key
let lineageData = null;          // 缓存的完整数据（用于年范围筛选）
let lineageFullYears = [];       // 完整年份列表
let lineageNaturalViewBox = null; // 初始viewBox

// === 分支染色调色板（高区分度, 20色）===
const BRANCH_PALETTE = [
  '#c0392b', '#2980b9', '#27ae60', '#8e44ad', '#f39c12',
  '#16a085', '#d35400', '#2c3e50', '#7f8c8d', '#e67e22',
  '#1abc9c', '#3498db', '#9b59b6', '#e74c3c', '#34495e',
  '#f1c40f', '#2ecc71', '#95a5a6', '#c0392b', '#2980b9'
];
function getBranchColor(idx) { return BRANCH_PALETTE[idx % BRANCH_PALETTE.length]; }

function initLineageToggles() {
  const tg = document.getElementById('lineage-toggles');
  if (!tg) return;
  tg.querySelectorAll('.layer-toggle input[type=checkbox]').forEach(cb => {
    const type = cb.closest('.layer-toggle').dataset.type;
    if (type) lineageToggles[type] = cb.checked;
  });
}

let lineageSequence = 0;
const focusSelect = document.getElementById('lineage-focus');
const graphKey = (name, year) => JSON.stringify([name, year]);
focusSelect.addEventListener('change', () => {
  document.getElementById('lineage-year-start').selectedIndex = 0;
  document.getElementById('lineage-year-end').selectedIndex = Math.max(0, lineageFullYears.length - 1);
  renderLineage();
});
const graphPanel = document.getElementById('lineage-section');
graphPanel.addEventListener('toggle', populateLineage);
async function populateLineage() {
  if (!graphPanel.open) { lineageSequence++; return; }
  const sequence = ++lineageSequence;
  const container = document.getElementById('lineage-chart');
  const tooltip = document.getElementById('lineage-tooltip');
  lineageEditSource = null;
  try {
    const r = await fetch('/api/lineage');
    const data = await r.json();
    if (!r.ok || data.error) throw new Error(data.error || t('app.error'));
    if (sequence !== lineageSequence) return;
    lineageData = data;
    const focus = focusSelect.value;
    focusSelect.replaceChildren(new Option(t('study.all'), ''));
    for (const n of data.researcher_nodes || []) {
      focusSelect.add(new Option(`${n.academic_year} · ${n.researcher}`, graphKey(n.researcher,n.academic_year)));
    }
    focusSelect.value = focus;
    if (focusSelect.selectedIndex < 0) focusSelect.selectedIndex = 0;
    lineageFullYears = data.years || [];
    populateYearRangeSelectors();
    if (!data.researcher_nodes || data.researcher_nodes.length === 0) {
      container.innerHTML = `<div class="loading">${escapeXml(t('lineage.no_data'))}</div>`;
      return;
    }
    renderLineage();
  } catch (e) {
    if (sequence === lineageSequence) container.textContent = e.message || t('app.error');
  }
}

function populateYearRangeSelectors() {
  const selStart = document.getElementById('lineage-year-start');
  const selEnd = document.getElementById('lineage-year-end');
  if (!selStart || !selEnd) return;
  const years = lineageFullYears;
  const start = selStart.selectedIndex > 0 ? Number(selStart.value) : null;
  const end = selEnd.selectedIndex < selEnd.length - 1 ? Number(selEnd.value) : null;
  for (const sel of [selStart, selEnd]) {
    sel.replaceChildren(...years.map(y => new Option(y, y)));
  }
  selStart.value = years.includes(start) ? start : years[0];
  selEnd.value = years.includes(end) ? end : years.at(-1);
}

function getFilteredLineageData() {
  const selStart = document.getElementById('lineage-year-start');
  const selEnd = document.getElementById('lineage-year-end');
  const yearStart = selStart ? parseInt(selStart.value) || lineageFullYears[0] : (lineageFullYears[0] || 0);
  const yearEnd = selEnd ? parseInt(selEnd.value) || lineageFullYears[lineageFullYears.length - 1] : (lineageFullYears[lineageFullYears.length - 1] || 0);
  if (!lineageData) return null;
  const years = lineageFullYears.filter(y => y >= yearStart && y <= yearEnd);
  let nodes = lineageData.researcher_nodes.filter(n => n.academic_year >= yearStart && n.academic_year <= yearEnd);
  if (focusSelect.value) {
    const focus = focusSelect.value;
    const neighbors = new Set([focus]);
    const edges = lineageData.researcher_edges.filter(e => {
      const a = graphKey(e.source_researcher,e.source_year);
      const b = graphKey(e.target_researcher,e.target_year);
      if (a !== focus && b !== focus) return false;
      neighbors.add(a);
      neighbors.add(b);
      return true;
    });
    nodes = nodes.filter(n => neighbors.has(graphKey(n.researcher,n.academic_year)));
    return {researcher_nodes:nodes, researcher_edges:edges, years:[...new Set(nodes.map(n=>n.academic_year))].sort()};
  }
  return { researcher_nodes: nodes, researcher_edges: lineageData.researcher_edges, years };
}

function renderLineage() {
  const container = document.getElementById('lineage-chart');
  const tooltip = document.getElementById('lineage-tooltip');
  const data = getFilteredLineageData();
  if (!data || !data.years.length || !data.researcher_nodes.length) {
    container.innerHTML = `<div class="loading">${escapeXml(t('lineage.no_data'))}</div>`;
    return;
  }
  const { researcher_nodes, researcher_edges, years } = data;

  // ---- レイアウト定数 ----
  const TOP_MARGIN = 68;
  const LEFT_MARGIN = 36;
  const RIGHT_MARGIN = 36;
  const COL_WIDTH = 210;
  const ROW_HEIGHT = 64;
  const BAND_GAP = 28;
  const NODE_R = 11;
  const DEGREE_ORDER = ["D", "M", "B"];

  // ---- 学位×年度 で研究者を分類 ----
  const degreeYears = {};
  DEGREE_ORDER.forEach(d => { degreeYears[d] = {}; });
  years.forEach(y => { DEGREE_ORDER.forEach(d => { degreeYears[d][y] = []; }); });
  researcher_nodes.forEach(n => {
    const deg = n.degree || "B";
    if (degreeYears[deg] && degreeYears[deg][n.academic_year]) degreeYears[deg][n.academic_year].push(n);
  });

  // 各行の高さ
  const bandHeights = {};
  DEGREE_ORDER.forEach(d => {
    let max = 1;
    years.forEach(y => { const cnt = (degreeYears[d][y] || []).length; if (cnt > max) max = cnt; });
    bandHeights[d] = max * ROW_HEIGHT;
  });

  // ---- ノード位置計算（防重叠：每个格子里纵向均匀排列）----
  let yOffset = TOP_MARGIN;
  const bandY = {};
  DEGREE_ORDER.forEach(d => {
    const h = bandHeights[d];
    bandY[d] = { top: yOffset, bottom: yOffset + h, mid: yOffset + h / 2 };
    yOffset += h + BAND_GAP;
  });
  const svgH = yOffset;
  const svgW = LEFT_MARGIN + years.length * COL_WIDTH + RIGHT_MARGIN;

  // 节点位置映射
  const nodePos = {};    // key: "researcher_year" → {x, y, node, yi, deg}
  const posToKey = {};   // key: "x_y" → researcher_year (用于高亮查找)
  DEGREE_ORDER.forEach(d => {
    const bandTop = bandY[d].top;
    years.forEach((year, yi) => {
      const list = degreeYears[d][year] || [];
      // 本格内纵向均匀排列（防重叠关键）
      const cellH = bandHeights[d];
      const nodeCount = list.length;
      // 如果本格节点较少，居中；如果较多，均匀分布
      const spacing = Math.max(ROW_HEIGHT, (nodeCount > 0) ? Math.min(cellH / nodeCount, ROW_HEIGHT * 1.5) : ROW_HEIGHT);
      const totalHeight = nodeCount * spacing;
      const startY = bandTop + (cellH - totalHeight) / 2;
      list.forEach((n, ri) => {
        const x = LEFT_MARGIN + yi * COL_WIDTH + COL_WIDTH / 2;
        const y = startY + ri * spacing + spacing / 2;
        const key = `${n.researcher}_${n.academic_year}`;
        nodePos[key] = { x, y, node: n, yi, deg: d };
        posToKey[`${Math.round(x)}_${Math.round(y)}`] = key;
      });
    });
  });

  // ---- エッジの表示判定バッファ ----
  const visibleEdges = [];
  researcher_edges.forEach(e => {
    const relType = e.relation_type;
    if (lineageToggles[relType] === false || (e.source === 'overlay' && lineageToggles.manual === false)) return;
    const srcKey = `${e.source_researcher}_${e.source_year}`;
    const tgtKey = `${e.target_researcher}_${e.target_year}`;
    const src = nodePos[srcKey];
    const tgt = nodePos[tgtKey];
    if (!src || !tgt) return;
    // 高亮过滤：如果某个节点被高亮，只保留与此节点相连的边
    if (lineageHighlightNode) {
      const hlKey = lineageHighlightNode;
      if (srcKey !== hlKey && tgtKey !== hlKey) return; // 不相关边跳过
    }
    visibleEdges.push({ e, src, tgt, srcKey, tgtKey });
  });

  // ---- 分支染色：基于当前显示的实线边（citation/bibliographic_coupling/title_succession/manual）----
  const solidTypes = new Set(['citation', 'bibliographic_coupling', 'title_succession', 'manual']);
  // Union-Find
  const ufParent = {};
  const allResearcherKeys = Object.keys(nodePos);
  allResearcherKeys.forEach(k => { ufParent[k] = k; });
  function ufFind(x) { while (ufParent[x] !== x) { ufParent[x] = ufParent[ufParent[x]]; x = ufParent[x]; } return x; }
  function ufUnion(a, b) { ufParent[ufFind(a)] = ufFind(b); }
  visibleEdges.forEach(({ e, srcKey, tgtKey }) => {
    if (solidTypes.has(e.relation_type) && e.confidence && (e.confidence === '确定' || e.confidence === '確定')) {
      ufUnion(srcKey, tgtKey);
    }
  });
  // 计算颜色映射
  const compColors = {};
  const compIds = {};
  allResearcherKeys.forEach(k => {
    const root = ufFind(k);
    if (!(root in compIds)) compIds[root] = Object.keys(compIds).length;
  });
  allResearcherKeys.forEach(k => {
    const root = ufFind(k);
    compColors[k] = getBranchColor(compIds[root]);
  });

  // ---- SVG 構築 ----
  let svg = `<svg class="lineage-svg" width="100%" viewBox="0 0 ${svgW} ${svgH}" preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">`;
  svg += '<defs><marker id="citation-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 L8 4 L0 8 Z" fill="context-stroke"/></marker></defs>';
  svg += `<rect class="svg-bg" x="0" y="0" width="${svgW}" height="${svgH}" fill="transparent"/>`;

  // 学位バンドの背景
  DEGREE_ORDER.forEach(d => {
    const { top, bottom } = bandY[d];
    svg += `<rect class="degree-band" x="${LEFT_MARGIN}" y="${top}" width="${years.length * COL_WIDTH}" height="${bottom - top}" rx="3"/>`;
  });

  // 年区切り縦線
  years.forEach((year, yi) => {
    const x = LEFT_MARGIN + yi * COL_WIDTH + COL_WIDTH / 2;
    svg += `<line class="year-tick" x1="${x}" y1="${TOP_MARGIN - 8}" x2="${x}" y2="${svgH}" />`;
  });

  // 年ラベル
  years.forEach((year, yi) => {
    const x = LEFT_MARGIN + yi * COL_WIDTH + COL_WIDTH / 2;
    svg += `<text class="year-label" x="${x}" y="${TOP_MARGIN - 18}">${escapeXml(year)}</text>`;
  });

  // 学位ラベル
  const DEGREE_NAMES = { "D": "D", "M": "M", "B": "B" };
  DEGREE_ORDER.forEach(d => {
    const y = bandY[d].mid;
    svg += `<text class="deg-label" x="${LEFT_MARGIN - 8}" y="${y + 5}" text-anchor="end">${DEGREE_NAMES[d]}</text>`;
  });

  // 同一对端点的不同证据各占一条曲线，互引的两个方向均可悬停。
  const pairCounts = new Map();
  const pairLanes = new Map();
  const pairKey = (a, b) => JSON.stringify([a, b].sort());
  for (const { srcKey, tgtKey } of visibleEdges) {
    const pair = pairKey(srcKey, tgtKey);
    pairCounts.set(pair, (pairCounts.get(pair) || 0) + 1);
  }
  visibleEdges.forEach(({ e, src, tgt, srcKey, tgtKey }) => {
    const isDefinite = e.confidence === '确定' || e.confidence === '確定';
    const isSolid = e.source === 'overlay' || e.relation_type === 'manual' || (solidTypes.has(e.relation_type) && isDefinite);
    const lineClass = isSolid ? 'solid-edge' : 'dashed-edge';
    const gap = Math.abs(e.target_year - e.source_year);
    const pair = pairKey(srcKey, tgtKey);
    const lane = pairLanes.get(pair) || 0;
    pairLanes.set(pair, lane + 1);
    const bend = (lane - (pairCounts.get(pair) - 1) / 2) * 36;
    const midX = (src.x + tgt.x) / 2 + (src.x === tgt.x ? bend : 0);
    const midY = (src.x === tgt.x ? (src.y + tgt.y) / 2 : Math.min(src.y, tgt.y)) - (gap > 0 ? 20 : 0) + (src.x === tgt.x ? 0 : bend);
    const angle = Math.atan2(tgt.y - midY, tgt.x - midX);
    const directed = e.direction === 'cites';
    const endX = directed ? tgt.x - NODE_R * Math.cos(angle) : tgt.x;
    const endY = directed ? tgt.y - NODE_R * Math.sin(angle) : tgt.y;
    const d = `M${src.x},${src.y} Q${midX},${midY} ${endX},${endY}`;
    const topicClass = /^[a-zA-Z0-9_-]+$/.test(e.shared_topic || '') ? `edge-topic-${e.shared_topic}` : '';
    // 分支色
    const branchColor = (isSolid && srcKey in compColors) ? compColors[srcKey] : null;

    // 高亮模式CSS类
    let extraClass = '';
    if (lineageHighlightNode) {
      const hlKey = lineageHighlightNode;
      if (srcKey === hlKey || tgtKey === hlKey) extraClass = ' edge-highlighted-chain';
      else extraClass = ' edge-dimmed-all';
    }

    svg += `<path class="edge-line ${lineClass} ${topicClass}${extraClass}" d="${d}" `;
    if (directed) svg += 'marker-end="url(#citation-arrow)" ';
    if (branchColor) {
      svg += `stroke="${escapeXml(branchColor)}" `;
    }
    svg += `data-src-res="${escapeXml(e.source_researcher)}" data-src-year="${escapeXml(e.source_year)}" `;
    svg += `data-tgt-res="${escapeXml(e.target_researcher)}" data-tgt-year="${escapeXml(e.target_year)}" `;
    svg += `data-source="${escapeXml(e.source)}" data-direction="${escapeXml(e.direction)}" data-citation-status="${escapeXml(e.detail?.status || '')}" data-type="${escapeXml(e.relation_type)}" data-confidence="${escapeXml(e.confidence)}" data-strength="${escapeXml(e.strength || 1)}" data-topic="${escapeXml(e.shared_topic || '')}" data-gap="${gap}"/>`;
  });

  // ---- ノード ----
  Object.values(nodePos).forEach(({ x, y, node }) => {
    const key = `${node.researcher}_${node.academic_year}`;
    const branchColor = (key in compColors && compColors[key]) || null;
    const nodeFill = branchColor || 'var(--accent)';
    // 高亮模式CSS类
    let extraClass = '';
    if (lineageHighlightNode) {
      if (key === lineageHighlightNode) extraClass = ' node-highlighted-chain';
      else {
        // 检查是否与高亮节点直接相连
        const connected = visibleEdges.some(({ srcKey, tgtKey }) =>
          (srcKey === key && tgtKey === lineageHighlightNode) ||
          (tgtKey === key && srcKey === lineageHighlightNode)
        );
        extraClass = connected ? ' node-highlighted-chain' : ' node-dimmed-all';
      }
    }
    svg += `<g class="node-group${extraClass}" data-researcher="${escapeXml(node.researcher)}" data-year="${escapeXml(node.academic_year)}" data-filecount="${escapeXml(node.file_count)}">`;
    svg += `  <circle class="node-circle" cx="${x}" cy="${y}" r="${NODE_R}" fill="${escapeXml(nodeFill)}" stroke="${escapeXml(branchColor || 'var(--bg-card)')}" stroke-width="2"/>`;
    svg += `  <text class="node-name" x="${x}" y="${y + NODE_R + 20}" text-anchor="middle">${escapeXml(node.researcher)}</text>`;
    svg += `</g>`;
  });

  svg += '</svg>';
  container.innerHTML = svg;

  // 保存自然viewBox
  const svgEl = container.querySelector('svg');
  if (svgEl) {
    lineageNaturalViewBox = `0 0 ${svgW} ${svgH}`;
    if (!svgEl.dataset.zoomInit) {
      svgEl.dataset.zoomInit = '1';
      svgEl.setAttribute('viewBox', lineageNaturalViewBox);
    }
  }

  // ---- インタラクション ----
  attachLineageInteractions(container, researcher_nodes, tooltip, NODE_R, visibleEdges);

  // 取消高亮（点击空白处）
  const bg = container.querySelector('.svg-bg');
  if (bg) {
    bg.addEventListener('click', () => {
      if (lineageHighlightNode) {
        lineageHighlightNode = null;
        renderLineage();
      }
    });
  }
}

// ---- SVG インタラクション（イベントアタッチ）----
function attachLineageInteractions(container, researcher_nodes, tooltip, NODE_R, visibleEdges) {
  const svgEl = container.querySelector('svg');
  if (!svgEl) return;

  // === 缩放 + 平移（viewBox操作）===
  let isPanning = false;
  let panStart = null;
  let vbStart = null;

  function getViewBox() {
    const vb = svgEl.getAttribute('viewBox');
    if (!vb) return { x: 0, y: 0, w: 100, h: 100 };
    const parts = vb.split(/[,\s]+/).map(Number);
    return { x: parts[0] || 0, y: parts[1] || 0, w: parts[2] || 100, h: parts[3] || 100 };
  }
  function setViewBox(vb) {
    svgEl.setAttribute('viewBox', `${vb.x} ${vb.y} ${vb.w} ${vb.h}`);
  }

  // 滚轮缩放
  svgEl.addEventListener('wheel', (e) => {
    e.preventDefault();
    const rect = svgEl.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const vb = getViewBox();
    // 鼠标在viewBox中的位置
    const vx = vb.x + (mx / rect.width) * vb.w;
    const vy = vb.y + (my / rect.height) * vb.h;
    const factor = e.deltaY > 0 ? 1.12 : 0.88; // 滚轮下=缩小，上=放大
    const newW = Math.max(vb.w * factor, 100);  // 最小宽度限制
    const newH = Math.max(vb.h * factor, 100);
    // 保持鼠标位置不变
    const newX = vx - (mx / rect.width) * newW;
    const newY = vy - (my / rect.height) * newH;
    setViewBox({ x: newX, y: newY, w: newW, h: newH });
  }, { passive: false });

  // 拖拽平移
  svgEl.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return; // 只接受左键
    // 如果点在节点上则不启动平移（节点点击由节点处理）
    if (e.target.closest('.node-group')) return;
    isPanning = true;
    panStart = { x: e.clientX, y: e.clientY };
    vbStart = getViewBox();
    svgEl.style.cursor = 'grabbing';
  });
  window.addEventListener('mousemove', (e) => {
    if (!isPanning) return;
    const rect = svgEl.getBoundingClientRect();
    const dx = e.clientX - panStart.x;
    const dy = e.clientY - panStart.y;
    const vb = vbStart;
    vb.x -= (dx / rect.width) * vb.w;
    vb.y -= (dy / rect.height) * vb.h;
    setViewBox(vb);
    panStart = { x: e.clientX, y: e.clientY };
    vbStart = getViewBox();
  });
  window.addEventListener('mouseup', () => {
    if (isPanning) {
      isPanning = false;
      if (svgEl) svgEl.style.cursor = '';
    }
  });

  // 重置视图
  const resetBtn = document.getElementById('lineage-reset-view');
  if (resetBtn) {
    const newBtn = resetBtn.cloneNode(true);
    resetBtn.parentNode.replaceChild(newBtn, resetBtn);
    newBtn.addEventListener('click', () => {
      if (lineageNaturalViewBox) {
        svgEl.setAttribute('viewBox', lineageNaturalViewBox);
      }
    });
  }

  // === ノードインタラクション ===
  const allNodes = container.querySelectorAll('.node-group');
  allNodes.forEach(g => {
    g.addEventListener('click', (e) => {
      const researcher = g.dataset.researcher;
      const year = g.dataset.year;
      if (!researcher) return;

      // 编辑模式
      if (lineageEditMode) {
        e.stopPropagation();
        const yearInt = parseInt(year);
        if (!lineageEditSource) {
          lineageEditSource = { researcher, year: yearInt, element: g };
          g.classList.add('node-edit-source');
        } else {
          const src = lineageEditSource;
          g.classList.remove('node-edit-source');
          lineageEditSource = null;
          toggleManualEdge(src.researcher, src.year, researcher, yearInt);
        }
        return;
      }

      // 高亮模式：点击节点切换关联链高亮
      const key = `${researcher}_${year}`;
      if (lineageHighlightNode === key) {
        lineageHighlightNode = null; // 再次点击取消高亮
      } else {
        lineageHighlightNode = key;
      }
      // 保留节点元素，使浏览器能将连续两次点击识别为 dblclick。
      const neighbors = new Set([key]);
      container.querySelectorAll('.edge-line').forEach(edge => {
        const src = `${edge.dataset.srcRes}_${edge.dataset.srcYear}`;
        const tgt = `${edge.dataset.tgtRes}_${edge.dataset.tgtYear}`;
        const connected = src === key || tgt === key;
        if (connected) { neighbors.add(src); neighbors.add(tgt); }
        edge.style.display = lineageHighlightNode && !connected ? 'none' : '';
        edge.classList.toggle('edge-highlighted-chain', Boolean(lineageHighlightNode && connected));
      });
      allNodes.forEach(node => {
        const connected = neighbors.has(`${node.dataset.researcher}_${node.dataset.year}`);
        node.classList.toggle('node-highlighted-chain', Boolean(lineageHighlightNode && connected));
        node.classList.toggle('node-dimmed-all', Boolean(lineageHighlightNode && !connected));
      });
    });

    // 双击节点 → 打开研究者経緯パネル
    g.addEventListener('dblclick', (e) => {
      e.stopPropagation();
      if (g.dataset.researcher) openResearcher(g.dataset.researcher);
    });

    g.addEventListener('mouseenter', (e) => {
      const researcher = g.dataset.researcher;
      const year = parseInt(g.dataset.year);
      const node = researcher_nodes.find(n => n.researcher === researcher && n.academic_year === year);
      if (!node) return;
      const circle = g.querySelector('.node-circle');
      if (circle) {
        circle.setAttribute('r', NODE_R * 1.6);
        circle.classList.add('highlighted');
      }
      let html = `<div class="tip-name">${escapeXml(node.researcher)} (${escapeXml(year)})</div>`;
      html += `<div class="tip-count">${escapeXml(node.file_count)} ${escapeXml(t('lineage.documents'))}</div>`;
      if (node.subtopics && node.subtopics.length > 0) html += `<div class="tip-subtopics">${escapeXml(node.subtopics.join(', '))}</div>`;
      if (node.titles && node.titles.length > 0) {
        const shown = node.titles.slice(0, 4);
        html += `<div class="tip-titles">${shown.map(s => escapeXml(s.substring(0, 50))).join('<br/>')}</div>`;
        if (node.titles.length > 4) html += '<div style="color:#999;font-size:0.75rem">...</div>';
      }
      tooltip.innerHTML = html;
      tooltip.classList.remove('hidden');
    });
    g.addEventListener('mousemove', (e) => {
      tooltip.style.left = (e.clientX + 16) + 'px';
      tooltip.style.top = (e.clientY - 12) + 'px';
    });
    g.addEventListener('mouseleave', () => {
      const circle = g.querySelector('.node-circle');
      if (circle) {
        circle.setAttribute('r', NODE_R);
        circle.classList.remove('highlighted');
      }
      tooltip.classList.add('hidden');
    });
  });

  // エッジ hover
  const allPaths = container.querySelectorAll('.edge-line');
  function clearHighlights() {
    allPaths.forEach(ep => ep.classList.remove('edge-dimmed', 'edge-highlighted'));
    allNodes.forEach(en => en.classList.remove('node-dimmed', 'node-highlighted'));
  }
  allPaths.forEach((p, i) => {
    const edge = visibleEdges[i].e;
    p.addEventListener('click', () => {
      if (lineageEditMode) return;
      tooltip.classList.add('hidden');
      showEdgeEvidence(edge);
    });
    p.addEventListener('mouseenter', () => {
      const srcRes = p.dataset.srcRes;
      const tgtRes = p.dataset.tgtRes;
      const type = p.dataset.type;
      const confidence = p.dataset.confidence;
      const strength = parseInt(p.dataset.strength || '1');
      const typeLabel = relationTypeLabel(type);
      const confLabel = type === 'manual' || p.dataset.source === 'overlay' ? t('lineage.relation_type_manual') : confidence === '确定' || confidence === '確定'
        ? t('lineage.confidence_certain') : t('lineage.confidence_candidate');
      tooltip.innerHTML = `
        <div class="tip-edge">${escapeXml(srcRes)} ${p.dataset.direction === 'cites' ? '→' : '—'} ${escapeXml(tgtRes)}</div>
        <div class="tip-type">${escapeXml(typeLabel)}${p.dataset.citationStatus === 'confirmed' ? ' · ' + escapeXml(t('relation.confirmed_file')) : p.dataset.direction === 'unknown' ? ' · ' + escapeXml(t(p.dataset.citationStatus === 'pending' ? 'relation.file_pending' : 'lineage.direction_unknown')) : ''}</div>
        <div class="tip-confidence">${escapeXml(confLabel)}${strength > 1 ? ' (×' + strength + ')' : ''}</div>
        ${edge.relation_type === 'intro_similarity' ? `<div>${escapeXml(t('relation.similarity'))} ${escapeXml(edge.detail?.cosine_sim)} · ${escapeXml(t('relation.file_pairs'))} ${escapeXml(edge.file_pairs)}</div>` : ''}
        <div>${escapeXml(t('relation.inspect'))}</div>`;
      tooltip.classList.remove('hidden');
      clearHighlights();
      p.classList.add('edge-highlighted');
      allNodes.forEach(en => {
        const res = en.dataset.researcher;
        if (res === srcRes || res === tgtRes) en.classList.add('node-highlighted');
        else en.classList.add('node-dimmed');
      });
      allPaths.forEach(ep => { if (ep !== p) ep.classList.add('edge-dimmed'); });
    });
    p.addEventListener('mousemove', (e) => {
      tooltip.style.left = (e.clientX + 16) + 'px';
      tooltip.style.top = (e.clientY - 12) + 'px';
    });
    p.addEventListener('mouseleave', () => {
      tooltip.classList.add('hidden');
      clearHighlights();
    });
  });
}

function showEdgeEvidence(edge) {
  ++detailSequence;
  state.selectedDocId = null;
  document.getElementById('researcher-panel').classList.add('hidden');
  document.getElementById('detail-panel').classList.remove('hidden');
  document.getElementById('detail-title').textContent =
    [edge.source_researcher, edge.target_researcher].join(edge.direction === 'cites' ? ' → ' : ' — ');
  const body = document.getElementById('detail-body');
  const intro = edge.relation_type === 'intro_similarity';
  const metric = intro ? t('relation.similarity') : edge.relation_type === 'keyword' ? 'Jaccard' : 'Dice';
  body.innerHTML = `<h3>${escapeXml(relationTypeLabel(edge.relation_type))}</h3>
    <p>${escapeXml(t(edge.source !== 'auto' ? 'lineage.relation_type_manual' :
      edge.confidence === '确定' ? 'lineage.confidence_certain' : 'lineage.confidence_candidate'))}</p>
    ${intro ? `<p>${escapeXml(t('relation.representatives'))} · ${escapeXml(t('relation.file_pairs'))} ${escapeXml(edge.file_pairs)}</p>` : ''}
    ${(edge.evidence || []).map(item => `<section class="detail-section evidence">
      ${item.error || !item.files.length ? escapeXml(t('relation.invalid')) : ''}
      ${item.match_kind ? `<div>${escapeXml([t('relation.origin') + ' #' + item.reference_file_id, matchReason(item.match_kind)].filter(Boolean).join(' · '))}</div>` : ''}
      ${item.score != null ? `<strong>${escapeXml(metric)} ${escapeXml(item.score)}</strong>` : ''}
      ${item.files.map(file => `<button class="action-btn" data-action="detail" data-id="${escapeXml(file.id)}">#${escapeXml(file.id)} · ${escapeXml(file.filename)}</button>`).join('')}
      ${item.shared_refs ? `<div>${escapeXml(relationTypeLabel('bibliographic_coupling'))} × ${escapeXml(item.shared_refs)}</div>` : ''}
      <div>${escapeXml(item.matched_ref || item.note || item.marker || item.keywords?.join(', ') || '')}</div>
    </section>`).join('')}`;
}

// HTML / SVG 的文本或带引号的属性值。事件和样式不接收外部代码。
function escapeXml(value) {
  return String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// 只重建搜索服务插入的裸 <em> 标记，原始文档中的字符按文本显示。
function highlightedTitle(doc) {
  const raw = doc.title || doc.filename || '';
  const formatted = doc.title_hl;
  if (typeof formatted !== 'string' || formatted.replace(/<\/?em>/g, '') !== raw)
    return escapeXml(raw);
  return formatted.split(/(<em>|<\/em>)/).map(part =>
    part === '<em>' || part === '</em>' ? part : escapeXml(part)).join('');
}

function sourceTag(source) {
  if (!source) return '';
  const cls = ['annotated', 'inferred'].includes(source) ? source : '';
  return '<span class="source-tag ' + cls + '">' + escapeXml(source === 'overlay' ? t('overlay.manual_source') : source) + '</span>';
}

// ---- Lineage manual edge editing ----
async function toggleManualEdge(srcRes, srcYear, tgtRes, tgtYear) {
  try {
    const r = await fetch('/api/lineage/manual-edges');
    const manualEdges = await r.json();
    if (!r.ok || !Array.isArray(manualEdges)) {
      throw new Error(manualEdges?.error || t('app.error'));
    }
    const existing = manualEdges.find(e =>
      e.source === srcRes && e.source_year === srcYear &&
      e.target === tgtRes && e.target_year === tgtYear
    );
    const response = await fetch('/api/lineage/edge', {
      method: existing ? 'DELETE' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ source: srcRes, source_year: srcYear, target: tgtRes, target_year: tgtYear }),
    });
    const result = await response.json();
    if (!response.ok || result.status !== (existing ? 'removed' : 'added')) {
      throw new Error(result.error || t('app.error'));
    }
    showToast(existing ? '手动连线已删除' : '手动连线已添加');
    populateLineage();
  } catch (e) {
    console.error('Toggle edge failed:', e);
    showToast(e.message || t('app.error'), true);
  }
}

// ---- 年筛选变更 ----
function onLineageYearRangeChange() {
  lineageHighlightNode = null;
  renderLineage();
}

// ---- DOMContentLoaded ----
document.addEventListener('DOMContentLoaded', () => {
  initLineageToggles();

  // 规则开关
  const toggleGroup = document.getElementById('lineage-toggles');
  if (toggleGroup) {
    toggleGroup.querySelectorAll('.layer-toggle input[type=checkbox]').forEach(cb => {
      cb.addEventListener('change', () => {
        const type = cb.closest('.layer-toggle').dataset.type;
        if (type) {
          lineageToggles[type] = cb.checked;
          lineageHighlightNode = null;
          renderLineage();
        }
      });
    });
  }

  // Edit按钮
  const btn = document.getElementById('lineage-edit-btn');
  if (btn) {
    btn.addEventListener('click', () => {
      lineageEditMode = !lineageEditMode;
      btn.textContent = lineageEditMode ? 'Done' : 'Edit';
      btn.classList.toggle('active', lineageEditMode);
      document.querySelectorAll('.node-edit-source').forEach(el => el.classList.remove('node-edit-source'));
      lineageEditSource = null;
      if (!lineageEditMode) {
        lineageHighlightNode = null;
        renderLineage();
      }
    });
  }

  // 年范围筛选
  const yearStart = document.getElementById('lineage-year-start');
  const yearEnd = document.getElementById('lineage-year-end');
  if (yearStart) yearStart.addEventListener('change', onLineageYearRangeChange);
  if (yearEnd) yearEnd.addEventListener('change', onLineageYearRangeChange);
});

// --- Language Switching ---
document.querySelectorAll('.lang-btn').forEach(btn => {
  btn.addEventListener('click', async () => {
    await loadI18n(btn.dataset.lang);
    updateFilterLabels();
    if (!document.getElementById('detail-panel').classList.contains('hidden') && state.selectedDocId) openDetail(state.selectedDocId);
    if (!document.getElementById('researcher-panel').classList.contains('hidden')) openResearcher(document.getElementById('researcher-title').textContent);
    doSearch();
    setTimeout(populateLineage, 100);
    if (!document.getElementById("quality-panel").hidden) {
      renderStats();
      loadOverlayRecovery();
    }
  });
});

// --- Toast ---
let toastTimeout = null;
function showToast(msg, isError = false) {
  const toast = document.getElementById('toast');
  toast.textContent = msg;
  toast.classList.remove('hidden', 'error');
  if (isError) toast.classList.add('error');
  clearTimeout(toastTimeout);
  toastTimeout = setTimeout(() => toast.classList.add('hidden'), 3000);
}

// 页头会随语言和窗口宽度换行，详情面板始终留出操作区。
const header = document.getElementById('header');
new ResizeObserver(() => {
  document.documentElement.style.setProperty('--header-height', header.offsetHeight + 'px');
}).observe(header);

// --- Init ---
async function init() {
  await loadI18n(state.lang);
  await loadConfig();
  document.getElementById('status-bar').hidden = true;
  document.getElementById('search-input').focus();
}

init();
