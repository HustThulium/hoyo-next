(() => {
  const board = document.querySelector('#event-board');
  const get = id => document.getElementById(id);
  const toggle = get('show-official');
  const preference = 'hoyo-next:show-official';
  const entries = [...board.querySelectorAll('.entry')];
  const boxes = [...board.querySelectorAll('.pick input:not(:disabled)')];
  let picks = boxes;
  const groups = [...board.querySelectorAll('.event-group')].map(group => ({
    group, head: group.querySelector('.entry'),
    children: [...group.querySelectorAll('.child')],
    label: group.querySelector('.group-label'),
    button: group.querySelector('.group-pick'),
    disclosure: group.querySelector('.disclose'),
    tools: group.querySelector('.relation-tools'),
    boxes: [...group.querySelectorAll('.pick input:not(:disabled)')]
  }));
  const fields = ['official', 'published'];
  const selectors = fields.map(name => get('bulk-' + name));
  const selected = () => picks.filter(box => box.checked);
  const all = get('pick-all');
  const feedback = get('feedback');
  let busy = false;

  function updateFilter() {
    const show = toggle.checked;
    let hidden = 0;
    for (const row of entries) {
      const skip = !show && row.querySelector('[data-field=official]').getAttribute('aria-pressed') === 'true';
      row.classList.toggle('filtered', skip);
      if (skip) {
        hidden++;
        row.querySelector('.pick input').checked = false;
      }
      const tile = get('tile-' + row.dataset.id);
      if (tile) tile.hidden = skip;
    }
    // Filtering excludes records from bulk actions. Folding a group only changes layout.
    picks = boxes.filter(box => !box.closest('.filtered'));
    for (const g of groups) {
      g.rows = g.boxes.filter(box => !box.closest('.filtered'));
      const remaining = g.children.filter(row => !row.classList.contains('filtered'));
      const compact = g.head.classList.contains('filtered');
      g.group.hidden = compact && !remaining.length;
      if (!g.label) continue;
      if (compact && g.label.hidden) {
        g.label.prepend(g.disclosure);
        g.label.append(g.tools);
      } else if (!compact && !g.label.hidden) {
        g.head.querySelector('.identity').prepend(g.disclosure);
        g.head.querySelector('.identity small').append(g.tools);
      }
      g.label.hidden = !compact;
      g.tools.hidden = g.disclosure.hidden = !remaining.length;
      g.tools.querySelector('.relation-count').textContent = remaining.length;
      for (const child of g.children) child.classList.toggle('last-child', child === remaining.at(-1));
    }
    get('total').textContent = show ? entries.length+' 条日程' : '显示 '+(entries.length-hidden)+' / '+entries.length+' 条';
    get('hidden-events').hidden = hidden !== entries.length;
    if (get('hidden-versions')) get('hidden-versions').hidden = Boolean(document.querySelector('.tile:not([hidden])'));
  }

  function refreshDates() {
    const now = Date.now();
    for (const date of document.querySelectorAll('[data-expiry]')) {
      date.classList.toggle('expired', Boolean(date.dataset.expiry) && Number(date.dataset.expiry)*1000 <= now);
    }
  }

  function sync() {
    const n = selected().length;
    toggle.disabled = busy;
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
  get('bulk-edit').onsubmit = e => {
    const rows = selected().map(box => box.closest('.entry'));
    if (busy || !rows.length) return e.preventDefault();
    e.target.elements.selection.value = JSON.stringify(
      Object.fromEntries(rows.map(row => [row.dataset.id, row.dataset.revision]))
    );
  };
  for (const box of boxes) box.onchange = () => choose([box], box.checked);
  for (const group of groups) {
    if (group.button) group.button.onclick = () => choose(group.rows, !group.rows.every(box => box.checked));
  }
  selectors.forEach(s => s.onchange = () => {
    feedback.classList.remove('warn');
    feedback.textContent = selectors[0].value === '1' ? '设为已确认后会锁定已有时间' :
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
      button.textContent = field === 'official' ? (item.official ? '已确认' : '预测') :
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
      updateFilter();
      if (bulk) choose(picks, false);
      const n = data.events.filter(e => e.changed).length;
      feedback.textContent = n ? '已更新 '+n+' 条' : '所选状态没有变化';
      if (data.events.some(e => e.announcementChanged)) feedback.textContent += changes.official ?
        ' · 已锁定新确认的时间' : ' · 时间锁保持不变';
      if (data.batch) {
        const link = document.createElement('a');
        link.href = get('journal').href + data.batch + '/';
        link.textContent = ' 查看并撤销';
        feedback.append(link);
      }
      const reminders = get('pending');
      if (reminders) {
        for (const item of data.events) {
          const a = reminders.querySelector('[data-pending="'+item.id+'"]');
          if (a) {
            a.hidden = item.official;
            a.querySelector('small').hidden = item.published;
          }
        }
        const count = reminders.querySelectorAll('a:not([hidden])').length;
        reminders.querySelector('b').textContent = count;
        reminders.hidden = !count;
      }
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
  toggle.onchange = () => {
    try { localStorage.setItem(preference, String(toggle.checked)); } catch {}
    feedback.textContent = '';
    updateFilter();
    sync();
  };
  get('restore-official').onclick = () => toggle.click();
  try { toggle.checked = localStorage.getItem(preference) !== 'false'; } catch {}
  updateFilter();
  sync();
  refreshDates();
  setInterval(refreshDates, 30000);
  document.addEventListener('visibilitychange', refreshDates);
})();
