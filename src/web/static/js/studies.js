// 人工建立归属和出处。仅在打开资料袋时请求，不影响普通搜寻。
const studyView = (() => {
  const panel = document.getElementById('studies');
  const body = document.getElementById('study-body');
  let data, current, pending, pair = [], busy = false;
  const label = key => t('study', key);
  const button = (op, text, id='') =>
    `<button type="button" class="action-btn" data-op="${op}" data-file="${id}">${escapeXml(text)}</button>`;
  const bag = () => data?.bags.find(b => b.id === current);
  const entries = () => data.bags.filter(b => !b.archived).flatMap(b =>
    b.members.filter(m => m.included && m.available).map(m =>
      ({...m, key: b.id + '-' + m.file_id, bag: b.name, version:b.version})));
  const name = m => `#${m.file_id} · ${m.role || _docTypeLabel(m.doc_type) || ''} ${m.title || m.filename || label('missing')}`;
  const cited = note => Boolean(note?.value && note.location && note.quote);

  async function load(change) {
    if (busy) return;
    busy = true;
    body.inert = true;
    try {
      const response = await fetch('/api/studies', change ? {method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify(change)} : {});
      if (!response.ok) {
        showToast(response.status === 409 ? label('conflict') : t('app.error'), true);
        return;
      }
      const fresh = await response.json();
      data = fresh;
      current = fresh.selected || current;
      if (!bag()) current = fresh.bags.find(b => !b.archived)?.id || fresh.bags[0]?.id;
      if (change?.op === 'add') {
        pair = [current+'-'+change.file_id];
        if (pending === change.file_id) pending = null;
      }
      render();
      if (change && document.getElementById('result-view').value === 'study') doSearch();
      return true;
    } catch { showToast(t('app.error'), true); }
    finally { busy = false; body.inert = false; }
  }

  function render() {
    if (!panel.open || !data) return;
    const b = bag();
    let html = `<div class="study-tools"><select id="study-list">${data.bags.map(v =>
      `<option value="${v.id}" ${v.id === current ? 'selected' : ''}>${v.archived ? '↶ ' : ''}${escapeXml(v.name)}</option>`).join('')}</select>
      <input id="study-name" maxlength="120" placeholder="${escapeXml(label('bag'))}">
      ${button('create',label('create'))}${button('refresh',t('quality.refresh'))}
      ${b ? button(b.archived ? 'restore' : 'archive', label(b.archived ? 'restore' : 'archive')) : ''}</div>`;
    if (pending) html += `<p>#${pending} ${b && !b.archived ? button('add',label('add'),pending) : escapeXml(label('create'))}
      ${button('cancel',t('app.cancel'))}</p>`;
    if (b && !b.archived) {
      html += b.members.map(m =>
        `<div class="study-member"><span>${escapeXml(name(m))}</span>
          ${m.available ? `<button class="action-btn" data-action="detail" data-id="${m.file_id}">${escapeXml(label('source'))}</button>` : ''}
          ${m.included ? button('remove',label('remove'),m.file_id) :
            (m.available ? button('add',label('restore'),m.file_id) : '—')}</div>`).join('');
    }
    const all = entries();
    pair = pair.filter(k => all.some(m => m.key === k));
    const defaults = [...all.filter(m => m.bag_id === current), ...all];
    for (const m of defaults) if (pair.length < 2 && !pair.includes(m.key)) pair.push(m.key);
    if (all.length) {
      html += `<p>${escapeXml(label('hint'))}</p><div class="study-grid">${pair.map((key,i) => {
        const m = all.find(v => v.key === key);
        return `<article><select data-side="${i}">${all.map(v =>
          `<option value="${v.key}" ${key === v.key ? 'selected' : ''}>${escapeXml(v.bag+' / '+name(v))}</option>`).join('')}</select>
          <p>${escapeXml(m.path)} · ${escapeXml(m.hash?.slice(0,12) || '—')}</p>
          <button class="action-btn" data-action="openFileExternal" data-id="${m.file_id}">${escapeXml(t('detail.open_file'))}</button>
          <button class="action-btn" data-action="revealFile" data-id="${m.file_id}">${escapeXml(t('detail.open_folder'))}</button>
          ${data.fields.map(f => {
            const note = m.notes[f];
            return `<div class="study-row"><strong>${escapeXml(label(f))}</strong>
              ${button('edit', '✎', i+'-'+f)}
              <div>${escapeXml(note?.value || '')} ${cited(note) ? '' : escapeXml(label('pending'))}</div>
              <small>${escapeXml(note?.location || '')} ${escapeXml(note?.quote || '')}</small></div>`;
          }).join('')}</article>`;
      }).join('')}</div>${button('export',label('export'))}`;
    }
    body.innerHTML = html;
  }

  function edit(i, field) {
    const m = entries().find(v => v.key === pair[i]);
    const note = m.notes[field] || {};
    const dialog = document.createElement('dialog');
    dialog.className = 'study-editor';
    dialog.innerHTML = `<form method="dialog"><strong>${escapeXml(label(field))} · #${m.file_id}</strong>
      ${Object.entries({role:64,value:600,location:300,quote:2000}).map(([k,n]) =>
        `<label>${escapeXml(label(k === 'location' ? 'ref' : k))}<textarea name="${k}" maxlength="${n}"></textarea></label>`).join('')}
      <details><summary>${escapeXml(label('suggest'))}</summary>
        <p>${escapeXml(label('scope'))}</p>
        <label>${escapeXml(label('position'))}<input name="number" type="number" step="1" value="1"></label>
        <button type="button" class="action-btn" data-read>${escapeXml(label('read'))}</button>
        <div class="source-options" role="status"></div>
      </details>
      <div class="study-warning" role="alert"></div>
      <button class="action-btn" value="cancel">${escapeXml(t('app.cancel'))}</button>
      <button class="action-btn" value="save">${escapeXml(t('app.save'))}</button></form>`;
    document.body.append(dialog);
    const form = dialog.querySelector('form');
    for (const k of ['role','value','location','quote']) form.elements[k].value = k === 'role' ? m.role : note[k] || '';
    const read = form.querySelector('[data-read]');
    const out = form.querySelector('.source-options');
    read.onclick = async () => {
      read.disabled = true;
      out.textContent = t('app.loading');
      try {
        const response = await fetch('/api/studies/passage', {method:'POST',headers:{'Content-Type':'application/json'},
          body: JSON.stringify({file_id:m.file_id, bag_id:m.bag_id, hash:m.hash, field,
            number:form.elements.number.valueAsNumber})});
        if (!response.ok) {
          out.textContent = label(response.status === 409 ? 'changed' : 'unavailable');
          return;
        }
        const {options} = await response.json();
        out.textContent = options.length ? label('choose') : label('abstain');
        for (const item of options) {
          const option = document.createElement('button');
          option.className = 'action-btn';
          option.type = 'button';
          option.textContent = item.location + ' · ' + item.quote;
          option.onclick = () => {
            if ((form.elements.location.value || form.elements.quote.value) && !confirm(label('replace'))) return;
            form.elements.location.value = item.location;
            form.elements.quote.value = item.quote;
          };
          out.append(option);
        }
      } catch { out.textContent = t('app.error'); }
      finally { read.disabled = false; }
    };
    form.onsubmit = async event => {
      if (event.submitter?.value !== 'save') return;
      event.preventDefault();
      const input = new FormData(form);
      input.delete('number');
      event.submitter.disabled = true;
      const saved = await load({op:'note',bag_id:m.bag_id,version:m.version,
        file_id:m.file_id,field,...Object.fromEntries(input)});
      if (saved) dialog.close();
      else {
        event.submitter.disabled = false;
        form.querySelector('.study-warning').textContent = label('unsaved');
      }
    };
    dialog.onclose = () => dialog.remove();
    dialog.showModal();
  }

  function download() {
    const text = pair.map(key => {
      const m = entries().find(v => v.key === key);
      const lines = [m.bag, name(m), m.path, m.hash, label('hint')];
      for (const f of data.fields) {
        const n = m.notes[f];
        lines.push('', label(f), n?.value, cited(n) ? '' : label('pending'), n?.location, n?.quote);
      }
      return lines.join('\n');
    }).join('\n\n----------------------\n\n');
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([text], {type:'text/plain;charset=utf-8'}));
    link.download = 'Shiori-notes.txt';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1500);
  }

  body.addEventListener('change', e => {
    if (e.target.id === 'study-list') { current = Number(e.target.value); pair = []; }
    else if (e.target.dataset.side !== undefined) pair[Number(e.target.dataset.side)] = e.target.value;
    else return;
    render();
  });
  body.addEventListener('click', e => {
    const el = e.target.closest('[data-op]');
    if (!el) return;
    const {op,file} = el.dataset;
    if (op === 'edit') return edit(...file.split('-'));
    if (op === 'export') return download();
    if (op === 'cancel') { pending = null; return render(); }
    if (op === 'refresh') return load();
    if (op === 'create') {
      const name = document.getElementById('study-name').value.trim();
      if (name) { pair = []; load({op,name}); }
      return;
    }
    load({op,bag_id:current,version:bag().version,file_id:Number(file)});
  });
  panel.addEventListener('toggle', () => { if (panel.open) load(); });
  return {render, choose(id) {
    pending = id;
    if (panel.open) render();
    else panel.open = true;
    panel.scrollIntoView({block:'center'});
  }};
})();
