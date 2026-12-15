function renderReferences(doc) {
  if (doc.references === null) return `<p role="alert">${escapeXml(t('relation.invalid'))}</p>`;
  if (!doc.references?.length) return '';
  const rows = doc.references.map(item => {
    const label = !item.evidence ? 'ignored' : item.text.trim() !== item.evidence ? 'trimmed' : '';
    return `<li>${label ? `<strong>${escapeXml(t('relation.' + label))}</strong> ` : ''}
      ${escapeXml(item.text)}
      ${label === 'trimmed' ? `<p>${escapeXml(t('relation.kept'))} · ${escapeXml(item.evidence)}</p>` : ''}
    </li>`;
  });
  return `<details class="ref-list detail-section"><summary>${escapeXml(t('relation.raw'))} (${rows.length})</summary>
    <ol>${rows.join('')}</ol></details>`;
}

function matchReason(kind) {
  if (!['prefix', 'fragment', 'wrapped'].includes(kind)) return '';
  return t('relation.' + kind);
}

/* 引文确认只作用于当前引用方的一条参考文献。 */
function renderCitationChoices(fileId, relations) {
  const entries = new Map();
  for (const row of relations) {
    const e = row.citation_entry;
    if (e && e.reference_file_id === fileId && e.status !== 'unique') entries.set(e.entry_key, e);
  }
  if (!entries.size) return '';
  const groups = [...entries.values()].sort((a, b) => a.reference_number - b.reference_number);
  return '<div class="detail-section"><label>' + escapeXml(t('relation.review_entries')) + '</label>' +
    groups.map(e => {
      const options = e.candidates.map(c => {
        const selected = c.id === e.cited_file_id ? ' selected' : '';
        return `<option value="${escapeXml(c.id)}"${selected}>${escapeXml(['#' + c.id, matchReason(c.match_kind), c.title, c.path].filter(Boolean).join(' · '))}</option>`;
      }).join('');
      return `<div class="citation-choice" data-entry="${escapeXml(e.entry_key)}">
        <div class="rel-meta">[${escapeXml(e.reference_number)}] ${escapeXml(e.matched_ref)}</div>
        ${e.status === 'pending' ? `<div class="rel-meta">${escapeXml([...new Set(e.candidates.map(c => matchReason(c.match_kind)).filter(Boolean))].join(' · '))}</div>` : ''}
        <label><span>${escapeXml(t('relation.' + (e.status === 'confirmed' ? 'confirmed_file' : 'select_file')))}</span>
          <select style="max-width:100%"><option value="">${escapeXml(t('relation.select_file'))}</option>${options}</select>
        </label>
        <button class="action-btn save" data-id="${escapeXml(fileId)}" data-action="confirmCitation">${escapeXml(t('relation.confirm_file'))}</button>
        ${e.has_choice ? `<button class="action-btn" data-id="${escapeXml(fileId)}" data-action="undoCitation">${escapeXml(t('relation.undo_choice'))}</button>` : ''}
      </div>`;
    }).join('') + '</div>';
}

async function changeCitation(fileId, button, undo) {
  const group = button.closest('.citation-choice');
  const value = group.querySelector('select').value;
  if (!undo && !value) return showToast(t('relation.select_file'), true);
  button.disabled = true;
  try {
    const r = await fetch('/api/overlay/citation-choice', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({citing_file_id: fileId, entry_key: group.dataset.entry,
        target_file_id: undo ? null : Number(value)}),
    });
    if (!r.ok && r.status !== 409) throw new Error();
    showToast(t(r.ok ? 'overlay.save_success' : 'relation.choice_stale'), !r.ok);
    if (state.selectedDocId === fileId && !document.getElementById('detail-panel').classList.contains('hidden')) {
      await openDetail(fileId);
    }
    const panel = document.getElementById('researcher-panel');
    if (!panel.classList.contains('hidden')) await openResearcher(document.getElementById('researcher-title').textContent);
    await Promise.all([loadStats(), populateLineage()]);
  } catch {
    showToast(t('overlay.save_fail'), true);
  } finally {
    button.disabled = false;
  }
}
