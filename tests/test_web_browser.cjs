// 运行 node --test tests/test_web_browser.cjs。仅需要 Playwright 和本机 Chromium。
// 所有 HTTP 请求均由内存夹具拦截；禁止回退到真实服务。
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const root = path.join(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const bad = '"\' & <img src=x onerror="window.injected=1">';
const name = 'O\'Neil ' + bad;
const doc = { id: 1, filename: bad, title: 'Match ' + bad, title_hl: '<em>Match</em> ' + bad,
  title_source: bad, keywords_source: bad, extension: bad, year: 2020, subtopic: bad,
  path: 'C:\\Test\\' + bad, authors: [bad], note: bad, abstract: bad, researcher: name };
const profile = { years: [2020], degree: bad, doc_count: 1, subtopics: [bad],
  documents: [{ academic_year: 2020, items: [{ ...doc, doc_type: bad }] }],
  lineage: { unknown: [{ researcher: name, relations: [{ type: 'citation', confidence: '确定' }] }] } };
const node = { researcher: name, academic_year: 2020, degree: 'M', file_count: bad,
  subtopics: [bad], titles: [bad] };
const edge = { source_researcher: name, source_year: 2020, target_researcher: 'B', target_year: 2021,
  relation_type: 'citation', confidence: '确定', strength: 1, source: 'auto', shared_topic: bad };
let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROME_BIN }); });
after(async () => { await browser?.close(); });

async function fixture(t) {
  const page = await browser.newPage();
  t.after(() => page.close());
  const calls = [];
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    calls.push({ p: decodeURIComponent(p), q: url.searchParams, body: route.request().postDataJSON() });
    const json = data => route.fulfill({ json: data });
    if (p === '/') return route.fulfill({ contentType: 'text/html', body: read('src/web/templates/index.html').replaceAll('{{ default_lang }}', 'ja') });
    if (p.startsWith('/static/')) return route.fulfill({ path: path.join(root, 'src/web', p.slice(1)) });
    if (p.startsWith('/api/i18n/')) return json(JSON.parse(read('locales/' + p.split('/').pop() + '.json')));
    if (p === '/api/config') return json({ topics: [], researchers:[name], doc_types:['thesis'], file_types: ['.pdf'], years: [1995, 2024], academic_years: [2018, 2023] });
    if (p === '/api/stats') return json({ total_docs: bad, by_extension: { [bad]: 2 } });
    if (p === '/api/lineage') return json({ years: [2020, 2021],
      researcher_nodes: [node, { ...node, researcher: 'B', academic_year: 2021 }],
      researcher_edges: [{ ...edge, direction: 'unknown' }, { ...edge, direction: 'cites' },
        { ...edge, direction: 'cites', source_researcher: 'B', source_year: 2021,
          target_researcher: name, target_year: 2020 }] });
    if (p === '/api/search') {
      const query = url.searchParams.get('q');
      if (query === 'error') return json({ error: bad });
      if (query === 'slow') await new Promise(resolve => setTimeout(resolve, 450));
      return json({ hits: [{ ...doc, keywords: bad }], total: 221, page: Number(url.searchParams.get('page')), pages: 12 });
    }
    if (p.startsWith('/api/document/')) return json({ ...doc, keywords: [bad] });
    if (p === '/api/relations/1') return json([{ id: 2, relation_type: bad, confidence: '候选', title: bad,
      note: bad, researcher: bad, source: 'auto', direction: null }]);
    if (p.startsWith('/api/researcher/')) return json(profile);
    if (p === '/api/overlay/recovery') return json([]);
    if (p.startsWith('/api/overlay/') || ['/api/open-file','/api/reveal-file'].includes(p)) return json({status:'ok'});
    return route.abort();
  });
  await page.goto('http://fixture.invalid/');
  assert.equal(await page.evaluate(() => {
    const ids = [...document.querySelectorAll('[id]')].map(el => el.id);
    return new Set(ids).size === ids.length;
  }), true);
  assert.equal(calls.some(c => c.p === '/api/lineage'), false);
  await page.locator('#lineage-section summary').click();
  await page.waitForSelector('.node-group');
  return { page, calls };
}
async function assertInert(page) {
  assert.equal(await page.locator('img, [onclick], [onerror], [onload]').count(), 0);
  assert.equal(await page.evaluate(() => window.injected), undefined);
}

test('results, detail, editing, copy and profile retain literal data and live actions', async t => {
  const {page, calls} = await fixture(t);
  assert.ok((await page.locator('#search-scope').textContent()).includes('.pdf'));
  await page.locator('.lang-btn[data-lang="zh"]').click();
  await page.waitForFunction(() => document.querySelector('#search-scope').textContent.includes('研究者'));
  await page.locator('#search-btn').click();
  assert.equal(await page.locator('.result-item em').textContent(), 'Match');
  assert.ok((await page.locator('.result-item').textContent()).includes(bad));
  await page.locator('.result-item').click();
  await page.waitForSelector('[data-action="copy"]');
  await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', {value:{writeText:v => window.copied=v}}));
  await page.locator('[data-action="copy"]').click();
  assert.equal(await page.evaluate(() => window.copied), doc.path);
  await page.locator('[data-action="openFileExternal"]').click();
  await page.waitForFunction(() => !document.querySelector('#toast').classList.contains('hidden'));
  assert.ok(calls.some(c => c.p === '/api/open-file' && c.body.file_id === 1));
  await page.locator('[data-field="title"]').click();
  assert.equal(await page.locator('.edit-input').inputValue(), doc.title);
  await page.locator('.edit-input').fill('edited');
  await page.locator('.edit-input').press('Enter');
  await page.waitForSelector('.rsh-link');
  await page.locator('.rsh-link').click();
  await page.waitForSelector('.rsh-doc');
  assert.ok(calls.some(c => c.p === '/api/researcher/' + name));
  assert.ok((await page.locator('.rsh-lin-title').textContent()).includes('未知'));
  await assertInert(page);
});

test('page navigation, filter/query reset, delayed replies and errors', async t => {
  const {page, calls} = await fixture(t);
  const active = page.locator('#pagination [aria-current="page"]');
  await page.locator('#search-btn').click();
  await page.locator('#pagination button').getByText('12', { exact: true }).click();
  await page.waitForFunction(() => document.querySelector('#pagination .active')?.textContent === '12');
  await page.click('#filter-toggle');
  await page.locator('#filter-type').selectOption('.pdf');
  assert.equal(await active.textContent(), '1');
  await page.locator('#pagination button').getByText('2', {exact:true}).click();
  await page.waitForFunction(() => document.querySelector('#pagination .active')?.textContent === '2');
  const input = page.locator('#search-input');
  await input.fill('slow');
  const pending = page.waitForRequest(r => r.url().includes('q=slow'));
  await input.press('Enter');
  await pending;
  await input.fill('error');
  await input.press('Enter');
  await page.waitForFunction(() => document.querySelector('#results-list').textContent.includes('onerror'));
  await page.waitForTimeout(500);
  assert.equal(await page.locator('#pagination button').count(), 0);
  assert.equal(await page.locator('#results-info').textContent(), '');
  assert.ok(calls.filter(c => c.q.get('q') === 'slow').every(c => c.q.get('page') === '1'));
  await assertInert(page);
});

test('document and academic years retain distinct filters across languages and pages', async t => {
  const {page} = await fixture(t);
  await page.click('#filter-toggle');
  const docYear = page.locator('#filter-year');
  const academic = page.locator('#filter-academic-year');
  async function searchAfter(action) {
    const request = page.waitForRequest(r => new URL(r.url()).pathname === '/api/search');
    await action();
    const {mode, ...args} = Object.fromEntries(new URL((await request).url()).searchParams);
    assert.equal(mode, 'literal');
    return args;
  }
  assert.deepEqual(await docYear.locator('option').evaluateAll(opts => opts.map(o => o.value)), ['', '1995', '2024']);
  assert.deepEqual(await academic.locator('option').evaluateAll(opts => opts.map(o => o.value)), ['', '2018', '2023']);
  assert.deepEqual(await searchAfter(() => docYear.selectOption('1995')), {year: '1995', page: '1'});
  assert.deepEqual(await searchAfter(() => academic.selectOption('2023')), {year: '1995', academic_year: '2023', page: '1'});
  const input = page.locator('#search-input');
  await searchAfter(() => input.fill('paper'));
  for (const [lang, docLabel, academicLabel] of [
    ['en', 'Document year', 'Academic year'], ['zh', '文档年份', '学年度'], ['ja', '文書年', '学年度']
  ]) {
    const q = await searchAfter(() => page.locator(`.lang-btn[data-lang="${lang}"]`).click());
    assert.deepEqual(q, {q:'paper', year:'1995', academic_year:'2023', page:'1'});
    assert.equal(await docYear.locator('..').locator('span').textContent(), docLabel);
    assert.equal(await academic.locator('..').locator('span').textContent(), academicLabel);
  }
  const q = await searchAfter(() => page.locator('#pagination button').getByText('2', {exact:true}).click());
  assert.deepEqual(q, {q:'paper', year:'1995', academic_year:'2023', page:'2'});
  assert.deepEqual(await searchAfter(() => docYear.selectOption('')), {q:'paper', academic_year:'2023', page:'1'});
  assert.deepEqual(await searchAfter(() => page.locator('#filter-clear').click()), {q:'paper', page:'1'});
  assert.equal(await academic.inputValue(), '');
});

test('title selection, invalidation and saved-pending retry', async t => {
  const { page } = await fixture(t);
  let relation;
  let pending = false;
  await page.route('**/api/search?*', r => r.fulfill({json:{hits:[
    {...doc, title: pending ? 'updated' : 'original', keywords:''}
  ],total:1,page:1,pages:1}}));
  await page.route('**/api/overlay/relation-targets/1?*', route => route.fulfill({json: [
    { id: 8, title: bad, path: 'folder A/p.pdf' }, { id: 9, title: bad, path: 'folder B/p.pdf' },
  ]}));
  await page.route('**/api/overlay/relation', route => {
    relation = route.request().postDataJSON();
    return route.fulfill({json: {status: 'ok'}});
  });
  await page.route('**/api/overlay/correct', route => {
    pending = true;
    return route.fulfill({status: 202, json: {status: 'pending'}});
  });
  await page.route('**/api/document/1', route => route.fulfill({json: {...doc, keywords: [], sync_pending: pending}}));
  await page.route('**/api/overlay/retry', route => {
    assert.equal(route.request().postDataJSON().file_id, 1);
    pending = false;
    return route.fulfill({json: {status: 'ok'}});
  });
  await page.locator('#search-btn').click();
  await page.locator('.result-item').click();
  const add = page.locator('[data-action="addRelation"]');
  const query = page.locator('#rel-query');
  const select = page.locator('#rel-target');
  await query.fill('same title');
  await page.waitForFunction(() => document.querySelector('#rel-target option[value="9"]'));
  assert.ok(await add.isDisabled());
  assert.ok((await select.textContent()).includes('folder B/p.pdf'));
  await select.selectOption('8');
  await query.fill('changed title');
  assert.ok(await add.isDisabled());
  await select.selectOption('9');
  await add.click();
  await page.waitForFunction(() => document.querySelector('#rel-query')?.value === '');
  assert.equal(relation.file_id_b, 9);
  await page.locator('[data-field="title"]').click();
  await page.locator('.edit-input').fill('updated');
  await page.locator('.edit-input').press('Enter');
  const retry = page.locator('#detail-body [data-action="retrySync"]');
  await retry.waitFor();
  assert.ok((await page.locator('#detail-body [role="status"]').textContent()).includes('同期待ち'));
  await page.waitForFunction(() => document.querySelector('.result-item .title')?.textContent.includes('updated'));
  await retry.click();
  await retry.waitFor({state: 'detached'});
  assert.equal(pending, false);
  await assertInert(page);
});

test('graph hover, both citation arrows, unknown direction and node double-click', async t => {
  const {page} = await fixture(t);
  const unknown = page.locator('.edge-line[data-direction="unknown"]');
  assert.equal(await page.locator('.edge-line[marker-end]').count(), 2);
  assert.equal(await unknown.getAttribute('marker-end'), null);
  await unknown.dispatchEvent('mouseenter');
  assert.ok((await page.locator('.tip-type').textContent()).includes('不明'));
  assert.ok(!(await page.locator('.tip-edge').textContent()).includes('→'));
  const g = page.locator('.node-group').first();
  await g.dispatchEvent('mouseenter');
  assert.equal(await page.locator('.tip-subtopics').textContent(), bad);
  await assertInert(page);
  await g.locator('circle').dblclick();
  await page.waitForSelector('.rsh-doc');
  assert.equal(await page.locator('#researcher-title').textContent(), name);
});

test('manual edits only report a committed change', async t => {
  const {page} = await fixture(t);
  const stored = [{ source: name, source_year: 2020, target: 'B', target_year: 2021 }];
  let readReply, writeReply;
  const writes = [];
  await page.route('**/api/lineage/manual-edges', route => route.fulfill(readReply));
  await page.route('**/api/lineage/edge', route => {
    writes.push(route.request().method());
    return route.fulfill(writeReply);
  });
  await page.locator('#lineage-edit-btn').click();
  for (const [list, writeStatus, body, method, success] of [
    [null, 200, {}, null, false],
    [[], 500, {status: 'added'}, 'POST', false],
    [[], 200, {status: 'exists'}, 'POST', false],
    [stored, 200, {status: 'not_found'}, 'DELETE', false],
    [stored, 500, {error: 'disk full'}, 'DELETE', false],
    [[], 200, {status: 'added'}, 'POST', true],
    [stored, 200, {status: 'removed'}, 'DELETE', true],
  ]) {
    readReply = list ? {json: list} : {status: 500, json: {error: 'damaged'}};
    writeReply = {status: writeStatus, json: body};
    writes.length = 0;
    await page.locator('#toast').evaluate(el => el.classList.add('hidden'));
    await page.locator('.node-group[data-year="2020"] circle').first().click();
    await page.locator('.node-group[data-year="2021"] circle').first().click();
    await page.waitForSelector('#toast:not(.hidden)');
    assert.deepEqual(writes, method ? [method] : []);
    assert.equal(await page.locator('#toast').evaluate(el => el.classList.contains('error')), !success);
    if (success) {
      assert.equal(await page.locator('#toast').textContent(), method === 'POST' ? '手动连线已添加' : '手动连线已删除');
    }
  }
});

test('confirm, change and undo one reference in the detail panel', async t => {
  const {page} = await fixture(t);
  let chosen = null;
  const changes = [];
  const entry = {reference_file_id: 1, entry_key: 'entry', reference_number: 41, matched_ref: bad,
    candidates: [{id: 2, path: 'A/paper.pdf'}, {id: 3, path: 'B/paper.pdf'}]};
  await page.route('**/api/relations/1', route => route.fulfill({json: [{
    id: chosen || 2, relation_type: 'citation', confidence: chosen ? '确定' : '候选',
    direction: chosen ? 'cites' : 'unknown', citation_entry: {...entry,
      status: chosen ? 'confirmed' : 'pending', has_choice: !!chosen, cited_file_id: chosen}
  }]}));
  await page.route('**/api/overlay/citation-choice', route => {
    const body = route.request().postDataJSON();
    assert.equal(body.entry_key, 'entry');
    assert.equal(body.citing_file_id, 1);
    chosen = body.target_file_id;
    changes.push(chosen);
    return route.fulfill({json: {status: 'ok'}});
  });
  let graphRefreshes = 0;
  await page.route('**/api/lineage', route => {
    graphRefreshes++;
    return route.fulfill({json: {years:[2020,2021], researcher_nodes:[
      node,{...node,researcher:'B',academic_year:2021}], researcher_edges:[
      {...edge, direction:chosen ? 'cites' : 'unknown',confidence:chosen ? '确定' : '候选'}]}});
  });
  await page.locator('#search-btn').click();
  const group = page.locator('.citation-choice');
  for (const [lang, label] of [['ja','選択したファイルを確定'], ['zh','确认所选文件'], ['en','Confirm selected file']]) {
    await page.locator('.lang-btn[data-lang="' + lang + '"]').click();
    await page.locator('.result-item').first().click();
    await group.getByRole('button',{name:label,exact:true}).waitFor();
    if (lang !== 'en') await page.locator('#detail-close').click();
  }
  for (const id of [3,2]) {
    const refreshed = page.waitForResponse(r => r.url().endsWith('/api/lineage'));
    await group.locator('select').selectOption(String(id));
    await group.locator('[data-action="confirmCitation"]').click();
    await refreshed;
    await page.waitForFunction(() => document.querySelectorAll('.edge-line[marker-end]').length === 1);
    await group.locator('[data-action="undoCitation"]').waitFor();
  }
  await group.locator('[data-action="undoCitation"]').click();
  await page.waitForFunction(() => !document.querySelector('.edge-line[marker-end]') &&
    !document.querySelector('[data-action="undoCitation"]'));
  assert.deepEqual(changes,[3,2,null]);
  assert.ok(graphRefreshes >= 3);
  await assertInert(page);
});

test('unchanged blur never saves and year changes refresh all projections', async t => {
  const {page, calls} = await fixture(t);
  await page.locator('#search-btn').click();
  await page.locator('.result-item').click();
  await page.locator('[data-field="title"]').click();
  await page.locator('.edit-input').press('Tab');
  await page.waitForSelector('.edit-input', {state:'detached'});
  assert.equal(calls.filter(c => c.p === '/api/overlay/correct').length, 0);
  await page.route('**/api/config', r => r.fulfill({json:{years:[2025], academic_years:[2023]}}));
  await page.route('**/api/overlay/1', r => r.fulfill({json:{corrections:[{field:'year'}]}}));
  const search = page.waitForRequest(r => r.url().includes('/api/search?'));
  const graph = page.waitForRequest(r => r.url().endsWith('/api/lineage'));
  await page.locator('[data-field="year"]').click();
  await page.locator('.edit-input').fill('2025');
  await page.locator('.edit-input').press('Enter');
  await Promise.all([search, graph]);
  assert.ok(!calls.some(c => c.p === '/api/stats'));
  await page.waitForSelector('#filter-year option[value="2025"]', {state:'attached'});
  assert.equal(await page.locator('#filter-year option').count(), 2);
  const restore = page.waitForRequest(r => r.url().endsWith('/api/overlay/restore'));
  await page.locator('[data-action="restore"]').click();
  assert.deepEqual((await restore).postDataJSON(), {file_id:1, field:'year'});
});

test('all related documents, filtering, score order and failed request', async t => {
  const {page} = await fixture(t);
  await page.route('**/api/relations/1', r => r.fulfill({json:Array.from({length:42}, (_, i) =>
    ({id:i+2, title:'Paper '+i, relation_type:i ? 'intro_similarity' : 'keyword',
      intro:i ? {cosine_sim:i/42} : null, confidence:'候选'}))}));
  await page.locator('#search-btn').click();
  await page.locator('.result-item').click();
  await page.locator('#relation-rows button').click();
  assert.equal(await page.locator('#relation-rows .relation-item').count(),42);
  await page.locator('#relation-options select').last().selectOption('score');
  assert.equal(await page.locator('#relation-rows .rel-title').first().textContent(),'Paper 41');
  await page.locator('#relation-options select').first().selectOption('keyword');
  assert.equal(await page.locator('#relation-rows .relation-item').count(),1);
  await page.route('**/api/relations/2', r => r.fulfill({status:500,json:{error:'unavailable'}}));
  await page.locator('#relation-rows .relation-item').click();
  await page.waitForSelector('#relation-rows[role="alert"]');
  assert.ok(await page.locator('#detail-body [data-field="title"]').isVisible());
});

test('one shared comparison links to its two source documents', async t => {
  const {page} = await fixture(t);
  await page.route('**/api/lineage', r => r.fulfill({json:{years:[2020,2021],
    researcher_nodes:[node,{...node,researcher:'B',academic_year:2021}],
    researcher_edges:[{...edge,relation_type:'intro_similarity',confidence:'候选',file_pairs:805,
      detail:{cosine_sim:0.8123},evidence:[{score:0.8123,files:[{id:1,filename:bad},{id:2,filename:'b.pdf'}]}]}]}}));
  await page.reload();
  await page.locator('#lineage-section summary').click();
  const line = page.locator('.edge-line[data-type="intro_similarity"]');
  await line.dispatchEvent('mouseenter');
  assert.ok((await page.locator('#lineage-tooltip').textContent()).includes('805'));
  await line.dispatchEvent('click');
  assert.equal(await page.locator('.evidence button').count(),2);
  assert.ok((await page.locator('.evidence').textContent()).includes('0.8123'));
  await assertInert(page);
  await page.locator('.evidence button').first().click();
  await page.waitForSelector('[data-field="title"]');
});

test('dashboard links missing years to the editable document', async t => {
  const {page} = await fixture(t);
  await page.route('**/api/stats', r => r.fulfill({json:{missing_year:1}}));
  await page.route('**/api/quality', r => r.fulfill({json:{total:1, documents:[{...doc,has_metadata:true,issues:{year:'missing_year'}}]}}));
  await page.reload();
  await page.click('#quality-toggle');
  await page.locator('.missing-year').click();
  await page.waitForSelector('[data-category=year][aria-pressed=true]');
  await page.locator('.quality-title').click();
  await page.waitForSelector('[data-field="year"]');
  await assertInert(page);
});

test('review shows raw references, automatic filtering and the reason to confirm', async t => {
  const {page} = await fixture(t);
  await page.route('**/api/quality', r => r.fulfill({json:{total:1,documents:[],references:[
    {...doc,has_metadata:true,ref_count:2,ref_issues:0,issues:{}}
  ]}}));
  await page.route('**/api/document/1', r => r.fulfill({json:{...doc, references:[
    {text:bad,evidence:''}, {text:'Test title',evidence:'Test title'}
  ]}}));
  await page.route('**/api/relations/1', r => r.fulfill({json:[{
    id:2, relation_type:'citation', confidence:'候选', direction:'unknown',
    citation_entry:{entry_key:'entry', reference_file_id:1, reference_number:2, matched_ref:'Test title',
      status:'pending', candidates:[{id:2, path:bad, title:bad, match_kind:'fragment'}]}
  }]}));
  await page.locator('.lang-btn[data-lang="zh"]').click();
  await page.click('#quality-toggle');
  await page.locator('.reference-review').click();
  await page.waitForSelector('[data-category=bibliography][aria-pressed=true]');
  await page.locator('.quality-title').click();
  await page.locator('.ref-list summary').click();
  assert.equal(await page.locator('.ref-list li').count(), 2);
  assert.equal(await page.locator('.ref-list strong').textContent(), '自动匹配已忽略');
  assert.ok((await page.locator('.citation-choice').textContent()).includes('可能仅匹配部分题名'));
  await assertInert(page);
});

test('quality loads on demand, paginates, keeps whole groups and preserves search', async t => {
  const {page, calls} = await fixture(t);
  page.setDefaultTimeout(4500);
  assert.ok(!calls.some(c => c.p === '/api/quality'));
  const documents = Array.from({length: 15}, (_, i) => ({
    ...doc, id: i + 1, has_metadata: i !== 2, issues: {year: 'missing_year'},
    ...(i < 2 ? {identical: 1, issues: {identical: 'same_hash'}} : {}),
    ...(i === 2 ? {issues: {parse: 'pending'}} : {})
  }));
  await page.route('**/api/quality', route => route.fulfill({json: {total: 16, documents}}));
  await page.fill('#search-input', 'preserve');
  await page.click('#quality-toggle');
  await page.waitForSelector('.quality-file');
  assert.equal(await page.locator('.quality-file').count(), 12);
  assert.equal(await page.locator('.quality-file').first().getAttribute('data-file'), '3');
  assert.equal(await page.locator('.quality-file[data-file="3"] [data-action=detail]').count(), 0);
  await page.click('#quality-pages [data-step="1"]');
  assert.equal(await page.locator('.quality-file').count(), 3);
  await page.selectOption('#quality-reason', 'pending');
  assert.equal(await page.locator('.quality-file').count(), 1);
  await page.click('#quality-reset');
  await page.click('[data-file="1"] [data-compare=identical]');
  assert.equal(await page.inputValue('#quality-query'), '#1');
  assert.equal(await page.locator('.quality-group .quality-file').count(), 2);
  await page.click('[data-category=identical]');
  await page.fill('#quality-query', '#２');
  assert.equal(await page.locator('.quality-group .quality-file').count(), 2);
  await page.click('[data-lang=zh].lang-btn');
  await page.waitForSelector('html[lang=zh]');
  assert.equal(await page.isVisible('#status-bar'), false);
  assert.match(await page.textContent('#quality-count'), /1 组.*2 份/);
  await assertInert(page);
  await page.click('.quality-file[data-file="1"] .quality-title');
  await page.waitForSelector('#detail-body .inline-edit');
  await page.click('#detail-close');
  await page.click('#quality-toggle');
  assert.equal(await page.inputValue('#search-input'), 'preserve');
  assert.ok(await page.isVisible('#search-section'));
});

test('quality fetch failure allows retry and display of empty results', async t => {
  const {page} = await fixture(t);
  page.setDefaultTimeout(4500);
  let attempts = 0;
  await page.route('**/api/quality', route => ++attempts === 1 ?
    route.fulfill({status: 503}) : route.fulfill({json: {total: 20, documents: []}}));
  await page.click('#quality-toggle');
  const locale = JSON.parse(read('locales/ja.json')).quality;
  await page.getByText(locale.failed, {exact: true}).waitFor();
  await page.click('#quality-refresh');
  await page.getByText(locale.none, {exact: true}).waitFor();
  assert.equal(await page.locator('#quality-pages').isVisible(), false);
});

test('document date evidence is literal, localized and separate from the editable year', async t => {
  const {page} = await fixture(t);
  page.setDefaultTimeout(5000);
  await page.route('**/api/document/1', route => route.fulfill({json:{
    ...doc, year: 2024, year_evidence: '令和５年３月 ' + bad
  }}));
  await page.click('#search-btn');
  await page.click('.result-item');
  for (const lang of ['ja', 'zh', 'en']) {
    if (lang === 'en') await page.setViewportSize({width: 390, height: 844});
    if (lang !== 'ja') await page.click(`.lang-btn[data-lang="${lang}"]`);
    const label = JSON.parse(read(`locales/${lang}.json`)).detail.year_evidence;
    await page.getByText(label + ' · 令和５年３月 ' + bad, {exact: true}).waitFor({timeout: 4000});
  }
  await page.click('.inline-edit[data-field=year]');
  assert.equal(await page.inputValue('.edit-input'), '2024');
  await assertInert(page);
});

test('literal evidence, researcher and role filters, related outage', async t => {
  const {page} = await fixture(t);
  await page.route('**/api/search?*', route => {
    const q = new URL(route.request().url()).searchParams;
    const offline = q.get('mode') === 'related';
    return route.fulfill({json:{offline, hits:offline ? [] : [{...doc,
      matches:[{term:bad, fields:['abstract'], excerpt:bad}]}], pages:1, total:1}});
  });
  await page.click('#filter-toggle');
  await page.selectOption('#filter-researcher', name);
  const req = page.waitForRequest(r => r.url().includes('doc_type=thesis'));
  await page.selectOption('#filter-doc-type', 'thesis');
  assert.equal(new URL((await req).url()).searchParams.get('researcher'), name);
  assert.ok((await page.locator('.match-line').textContent()).includes(bad));
  await page.selectOption('#search-mode', 'related');
  await page.waitForFunction(() => !document.querySelector('.match-line') && document.querySelector('#results-info').textContent);
  assert.equal(await page.locator('.result-item').count(), 0);
  await assertInert(page);
});

test('old manual values remain literal and review can be undone', async t => {
  const {page} = await fixture(t);
  page.setDefaultTimeout(4500);
  let reviewed = false;
  const posts = [];
  await page.route('**/api/quality', r => r.fulfill({json:{total:2, documents:[], revisions:[
    {id:2, prior_id:1, reviewed, title:'current', old_title:bad, corrections:{title:bad}, excluded:true}
  ]}}));
  await page.route('**/api/revisions/review', r => {
    const data = r.request().postDataJSON();
    posts.push(data); reviewed = data.reviewed;
    return r.fulfill({json:{status:'ok'}});
  });
  await page.click('#quality-toggle');
  assert.ok((await page.locator('#revision-inbox .revision').textContent()).includes(bad));
  await page.click('[data-reviewed=false]');
  await page.waitForSelector('[data-reviewed=true]', {state:'attached'});
  await page.click('#revision-inbox > details > summary');
  await page.click('#revision-inbox details details summary');
  await page.click('[data-reviewed=true]');
  await page.waitForSelector('[data-reviewed=false]');
  assert.deepEqual(posts,[true,false].map(reviewed=>({id:2, prior_id:1, reviewed})));
  await assertInert(page);
});

test('one-hop filter excludes neighbors of neighbors, full graph can be restored', async t => {
  const {page} = await fixture(t);
  page.setDefaultTimeout(5000);
  await page.route('**/api/lineage', route => route.fulfill({json:{years:[2020,2021,2022],
    researcher_nodes:[node,{...node,researcher:'B',academic_year:2021},{...node,researcher:'C',academic_year:2022}],
    researcher_edges:[edge,{...edge,source_researcher:'B',source_year:2021,target_researcher:'C',target_year:2022}]}}));
  await page.reload();
  await page.click('#lineage-section summary');
  await page.waitForSelector('.node-group[data-year="2022"]');
  await page.selectOption('#lineage-focus',JSON.stringify([name,2020]));
  assert.equal(await page.locator('.node-group').count(),2);
  assert.equal(await page.locator('.node-group[data-year="2022"]').count(),0);
  await page.selectOption('#lineage-focus','');
  assert.equal(await page.locator('.node-group').count(),3);
  await assertInert(page);
});

test('compact desktop keeps active conditions and opens studies without an engine', async t => {
  const {page, calls} = await fixture(t);
  await page.route('**/api/config', r => r.fulfill({json:{related_enabled:false, topics:[],
    researchers:['A'],doc_types:['thesis'],years:[2020],academic_years:[],file_types:['.pdf']}}));
  await page.route('**/api/studies', r => r.fulfill({json:{bags:[]}}));
  await page.reload();
  await page.waitForSelector('#status-bar', {state:'hidden'});
  assert.equal(await page.isVisible('#search-mode'), false);
  assert.equal(await page.isVisible('#filters'), false);
  assert.ok(!calls.some(c => c.p === '/api/stats' || c.p === '/api/overlay/recovery'));
  await page.click('#filter-toggle');
  await page.selectOption('#filter-year', '2020');
  await page.click('#filter-toggle');
  assert.match(await page.textContent('#filter-summary'), /2020/);
  await page.click('#study-toggle');
  await page.waitForSelector('#studies[open]');
  await page.click('#study-toggle');
  assert.equal(await page.isVisible('#studies'), false);
});

test('late researcher replies cannot overwrite a new selection or a closed panel', async t => {
  const {page} = await fixture(t);
  // 保留旧请求，精确控制响应顺序，覆盖成功与失败两条路径。
  await page.evaluate(async () => {
    const original = window.fetch;
    window.fetch = (url, options) => {
      if (url === '/api/researcher/A') {
        return new Promise((resolve, reject) => {
          window.finishOld = () => resolve(Response.json({researcher: 'A', years: [2019],
            doc_count: 1, documents: [{academic_year: 2019, items: [{id: 7, title: 'Paper A'}]}], lineage: {}}));
          window.serverError = () => resolve(Response.json({error: 'stale reply'}));
          window.failOld = () => reject(new Error('late failure'));
        });
      }
      return original(url, options);
    };
  });
  for (const finish of ['finishOld', 'serverError', 'failOld']) {
    await page.evaluate(async () => {
      window.previous = openResearcher('A');
      await openResearcher('B');
    });
    await page.waitForSelector('.rsh-doc');
    const expected = await page.textContent('#researcher-body');
    await page.evaluate(async k => { window[k](); await window.previous; }, finish);
    assert.equal(await page.textContent('#researcher-title'), 'B');
    assert.equal(await page.textContent('#researcher-body'), expected);
  }
  await page.evaluate(() => { window.previous = openResearcher('A'); });
  await page.click('#researcher-close');
  const closed = await page.textContent('#researcher-body');
  await page.evaluate(async () => { window.finishOld(); await window.previous; });
  assert.equal(await page.textContent('#researcher-body'), closed);
  assert.ok(await page.locator('#researcher-panel.hidden').count());
});
