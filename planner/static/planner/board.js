(() => {
  const board = document.querySelector('#event-board');
  const get = id => document.getElementById(id);
  const picks = [...board.querySelectorAll('.pick input:not(:disabled)')];
  const groups = [...board.querySelectorAll('.event-group')].map(group => ({
    rows: picks.filter(box => group.contains(box)),
    button: group.querySelector('.group-pick')
  }));
  const fields = ['official', 'published'];
  const selectors = fields.map(name => get('bulk-' + name));
  const selected = () => picks.filter(box => box.checked);
  const all = get('pick-all');
  const feedback = get('feedback');
  let busy = false;

  function sync() {
    const n = selected().length;
    all.checked = n > 0 && n === picks.length;
    all.indeterminate = n > 0 && n < picks.length;
    all.disabled = busy || !picks.length;
    get('picked').textContent = '已选 ' + n + ' 条';
    get('bulk-options').hidden = !n;
    get('hint').hidden = n > 0 || Boolean(feedback.textContent);
    if (!n) selectors.forEach(s => s.value = '');
    get('apply-bulk').disabled = busy || !n || !selectors.some(s => s.value);
    for (const {rows, button} of groups) {
      if (!button) continue;
      const count = rows.filter(box => box.checked).length;
      button.disabled = busy || !rows.length;
      button.textContent = count && count === rows.length ? '取消整组' : count ? '选整组 ('+count+'/'+rows.length+')' : '选整组';
    }
  }
  function choose(rows, checked) {
    for (const box of rows) box.checked = checked;
    feedback.textContent = '';
    sync();
  }
  all.onchange = () => choose(picks, all.checked);
  get('clear-picks').onclick = () => choose(picks, false);
  for (const box of picks) box.onchange = () => choose([box], box.checked);
  for (const {rows, button} of groups) {
    if (button) button.onclick = () => choose(rows, !rows.every(box => box.checked));
  }
  selectors.forEach(s => s.onchange = () => {
    feedback.classList.remove('warn');
    feedback.textContent = selectors[0].value === '1' ? '新官宣会锁定已有时间' :
      selectors[0].value === '0' ? '改回预测保留时间锁' : '';
    sync();
  });
  for (const b of board.querySelectorAll('.disclose')) {
    b.onclick = () => {
      const close = b.getAttribute('aria-expanded') === 'true';
      for (const child of b.closest('.event-group').querySelectorAll('.child')) child.hidden = close;
      b.setAttribute('aria-expanded', String(!close));
      b.textContent = close ? '▸' : '▾';
    };
  }

  function render(item) {
    const row = get('entry-'+item.id);
    row.dataset.revision = item.revision;
    for (const field of fields) {
      const button = row.querySelector('[data-field='+field+']');
      button.setAttribute('aria-pressed', String(item[field]));
      button.textContent = field === 'official' ? (item.official ? '已官宣' : '预测') :
        (item.published ? '已发布' : '草稿');
    }
    const locks = row.querySelector('.locks');
    locks.textContent = item.locked ? (item.endLocked ? '起止锁定' : '开始锁定') :
      (item.endLocked ? '结束锁定' : locks.dataset.free);
    const badge = get('tile-lock-'+item.id);
    if (badge) badge.hidden = !item.locked;
  }

  async function save(rows, changes, bulk) {
    if (busy || !rows.length) return;
    const revisions = Object.fromEntries(rows.map(r => [r.dataset.id, r.dataset.revision]));
    const controls = [...board.querySelectorAll('button:enabled,select:enabled,input[type=checkbox]:enabled')];
    const focus = document.activeElement;
    busy = true;
    controls.forEach(c => c.disabled = true);
    feedback.classList.remove('warn');
    feedback.textContent = '保存中…';
    sync();
    try {
      const response = await fetch(board.dataset.url, {
        method: 'POST', mode: 'same-origin',
        headers: {'Content-Type':'application/json','X-CSRFToken':board.querySelector('[name=csrfmiddlewaretoken]').value},
        body: JSON.stringify({revisions, changes})
      });
      if (response.redirected || response.status === 403) throw Error('请刷新页面并重新登录。');
      const data = await response.json();
      if (!response.ok) throw Error(data.error || '未能保存，请刷新后重试。');
      data.events.forEach(render);
      if (bulk) choose(picks, false);
      const n = data.events.filter(e => e.changed).length;
      feedback.textContent = n ? '已更新 '+n+' 条' : '所选状态没有变化';
      if (data.events.some(e => e.announcementChanged)) feedback.textContent += changes.official ?
        ' · 新官宣时间已锁定' : ' · 时间锁保持不变';
    } catch (err) {
      feedback.classList.add('warn');
      feedback.textContent = err instanceof SyntaxError || err instanceof TypeError ?
        '无法确认保存结果，请刷新列表核对。' : err.message;
    } finally {
      busy = false;
      controls.forEach(c => c.disabled = false);
      sync();
      if (focus && focus.matches('[data-field]')) focus.focus({preventScroll:true});
    }
  }
  for (const b of board.querySelectorAll('[data-field]')) {
    b.onclick = () => save([b.closest('.entry')], {[b.dataset.field]:b.getAttribute('aria-pressed') !== 'true'}, false);
  }
  get('apply-bulk').onclick = () => {
    const changes = {};
    selectors.forEach((s,i) => { if (s.value) changes[fields[i]] = s.value === '1'; });
    save(selected().map(box => box.closest('.entry')), changes, true);
  };
  sync();
})();
