(() => {
  const form = document.querySelector('#filters');
  const groups = [...form.querySelectorAll('.choices')].map(group => ({
    all: group.querySelector('button'),
    options: [...group.querySelectorAll('input[type=checkbox]')]
  }));
  const copy = document.querySelector('#copy');
  const field = document.querySelector('#share-link');
  const key = 'hoyo-next.timeline.v1';
  let pending, timer, refreshTimer, dueAt;

  const updates = document.querySelector('#updates');
  const dialog = document.querySelector('#changelog');
  const latest = dialog.querySelector('strong').textContent;
  const readKey = 'hoyo-next.changelog.read';
  function showUnread(unread) {
    updates.classList.toggle('unread', unread);
    updates.setAttribute('aria-label', unread ? '更新日志，有新内容' : '更新日志');
  }
  if (dialog.showModal) {
    updates.hidden = false;
    try { showUnread(localStorage.getItem(readKey) !== latest); } catch {}
    updates.onclick = () => {
      dialog.showModal();
      showUnread(false);
      try { localStorage.setItem(readKey, latest); } catch {}
    };
    dialog.onclick = event => {
      if (event.target !== dialog) return;
      const r = dialog.getBoundingClientRect();
      if (event.clientX < r.left || event.clientX > r.right ||
          event.clientY < r.top || event.clientY > r.bottom) dialog.close();
    };
    window.addEventListener('storage', e => {
      if (e.key === readKey) showUnread(e.newValue !== latest);
    });
  }

  // Local preferences stay outside the shared URL. Keep working if storage is blocked.
  const codePrefix = 'hoyo-next.codes.v1.';
  const codeMemory = new Map();
  function readCode(id) {
    if (codeMemory.has(id)) return codeMemory.get(id);
    try { return localStorage.getItem(codePrefix + id) === '1'; } catch { return false; }
  }
  function rememberCode(id, value) {
    try { localStorage.setItem(codePrefix + id, value ? '1' : '0'); }
    catch { codeMemory.set(id, value); }
  }
  function updateMarks() {
    const panel = document.querySelector('.redeem');
    if (!panel) return;
    let left = 0, soon = 0;
    for (const row of panel.querySelectorAll('.redeem-row')) {
      const copied = readCode(row.dataset.key);
      row.querySelector('.copied').hidden = !copied;
      if (!copied) {
        left++;
        if (row.classList.contains('soon')) soon++;
      }
    }
    panel.querySelector('.remaining').textContent = left ? left + ' 条未复制' : '已全部复制';
    const urgent = panel.querySelector('.urgent');
    urgent.hidden = !soon;
    urgent.textContent = soon + ' 条即将到期';
  }
  async function copyCode(event) {
    const row = event.currentTarget.closest('.redeem-row');
    const value = row.querySelector('code');
    const error = row.querySelector('.copy-error');
    const feedback = row.closest('.redeem').querySelector('.copy-feedback');
    error.hidden = true;
    try {
      await navigator.clipboard.writeText(value.textContent);
    } catch {
      error.hidden = false;
      feedback.textContent = error.textContent;
      if (row.isConnected) window.getSelection()?.selectAllChildren(value);
      return;
    }
    rememberCode(row.dataset.key, true);
    updateMarks();
    const mark = row.querySelector('.copied');
    feedback.textContent = value.textContent + ' 复制成功';
    mark.textContent = '✓ 复制成功';
    clearTimeout(mark.timer);
    mark.timer = setTimeout(() => { mark.textContent = '✓ 已复制'; }, 1100);
  }
  function initCodes() {
    const panel = document.querySelector('.redeem');
    if (!panel) return;
    panel.open = readCode('open');
    panel.ontoggle = () => {
      if (panel.isConnected) rememberCode('open', panel.open);
    };
    for (const button of panel.querySelectorAll('.copy-code')) {
      button.hidden = false;
      button.onclick = copyCode;
    }
    updateMarks();
  }
  initCodes();
  window.addEventListener('storage', event => {
    if (!event.key || event.key.startsWith(codePrefix)) updateMarks();
  });

  // Keep the editor outside the results so timed refreshes preserve drafts.
  const feedback = document.querySelector('#feedback');
  function initFeedbackLinks() {
    if (!feedback.showModal) return;
    for (const node of document.querySelectorAll('#open-feedback, .correct, .code-note')) node.hidden = false;
  }
  if (feedback.showModal) {
    const editor = feedback.querySelector('form');
    const fields = editor.elements;
    const message = fields.message;
    const target = fields.namedItem('target');
    const submit = editor.querySelector('[type=submit]');
    const error = editor.querySelector('.feedback-error');
    const count = editor.querySelector('#char-count');
    const sent = feedback.querySelector('.feedback-sent');
    const fieldset = editor.querySelector('fieldset');

    function addTargets(label, selector, describe, identify) {
      const rows = document.querySelectorAll('#results ' + selector);
      if (!rows.length) return;
      const group = document.createElement('optgroup');
      group.label = label;
      for (const row of rows) group.append(new Option(describe(row), identify(row)));
      target.append(group);
    }
    function targets(selected) {
      target.replaceChildren(new Option('不关联条目', ''));
      addTargets('兑换码', '.redeem-row',
        row => row.querySelector('.code-game').textContent + ' · ' + row.querySelector('code').textContent,
        row => 'code:' + row.dataset.key);
      addTargets('排期事件', '.event',
        row => [row.dataset.start, row.querySelector('.event-game').textContent,
                row.querySelector('strong').textContent].join(' · '),
        row => 'event:' + row.dataset.event);
      target.value = selected;
      if (target.selectedIndex < 0) target.value = '';
    }
    function updateForm() {
      const correction = fields.kind.value === 'correction';
      editor.querySelector('.feedback-target').hidden = !correction;
      editor.querySelector('label[for=message]').textContent = correction ? '错误说明' : '留言内容';
      message.placeholder = correction ? '哪里有误？如果知道正确的内容，也请一起告诉我。' : '有哪些建议，或想说的话？';
      submit.textContent = correction ? '提交纠错' : '提交反馈';
      // Count Unicode code points, matching the server even for emoji.
      const length = Array.from(message.value).length;
      count.textContent = length + ' / 2000';
      count.classList.toggle('over', length > 2000);
      submit.disabled = !message.value.trim() || length > 2000;
      error.textContent = length > 2000 ? '内容超过 2000 字，请删减后再提交。' : '';
    }
    editor.oninput = updateForm;
    document.addEventListener('click', event => {
      const button = event.target.closest('#open-feedback, .correct');
      if (!button) return;
      if (!message.value) editor.reset();
      const row = button.closest('.event');
      const codes = button.closest('.redeem')?.querySelectorAll('.redeem-row');
      if (row || codes) fields.kind.value = 'correction';
      let selected = target.value;
      if (row) selected = 'event:' + row.dataset.event;
      if (codes) selected = codes.length === 1 ? 'code:' + codes[0].dataset.key : '';
      targets(selected);
      updateForm();
      sent.hidden = true;
      editor.hidden = false;
      feedback.showModal();
      if (codes && !selected) target.focus();
      else if (row || codes) message.focus();
      else editor.querySelector(':checked').focus();
    });
    feedback.querySelector('.close').onclick = sent.querySelector('button').onclick = () => feedback.close();
    feedback.oncancel = event => { if (fieldset.disabled) event.preventDefault(); };
    editor.onsubmit = async event => {
      event.preventDefault();
      if (fieldset.disabled || submit.disabled) return;
      const kind = fields.kind.value;
      const data = {kind, message:message.value, target:kind === 'correction' ? target.value : ''};
      const close = feedback.querySelector('.close');
      fieldset.disabled = close.disabled = true;
      error.textContent = '';
      submit.textContent = '提交中…';
      try {
        const res = await fetch(editor.action, {
          method:'POST', credentials:'omit', mode:'same-origin',
          headers:{'Content-Type':'application/json', 'X-HoYo-Feedback':'1'},
          body:JSON.stringify(data), signal:AbortSignal.timeout(15000)
        });
        const result = await res.json();
        if (res.status !== 201 || !result.ok) {
          if (res.status === 409) targets('');
          error.textContent = result.detail || '提交失败，请稍后重试。';
          return;
        }
        editor.reset();
        editor.hidden = true;
        sent.hidden = false;
        sent.querySelector('button').focus();
      } catch {
        error.textContent = '未能确认提交结果，请稍后重试。';
      } finally {
        fieldset.disabled = close.disabled = false;
        submit.textContent = kind === 'correction' ? '提交纠错' : '提交反馈';
      }
    };
  }
  initFeedbackLinks();

  // Only request a new timeline at a time boundary. A sleeping tab catches up on return.
  function scheduleRefresh(seconds) {
    clearTimeout(refreshTimer);
    if (!Number.isFinite(seconds) || seconds <= 0) return;
    dueAt = Date.now() + seconds * 1000;
    refreshTimer = setTimeout(refreshIfDue, seconds * 1000 + 100);
  }
  function refreshIfDue() {
    if (!pending && !document.hidden && Date.now() >= dueAt) refresh(false, true);
  }

  // Always include a range. Even a link with all default options overrides saved preferences.
  function query() {
    const params = new URLSearchParams(new FormData(form));
    if (params.get('days') !== 'custom') {
      params.delete('start');
      params.delete('end');
    }
    if (!params.get('tag')) params.delete('tag');
    if (form.querySelector('[type=checkbox][name=shared]').checked) params.delete('shared');
    return '?' + params.toString();
  }
  function save() {
    if (!['7', '14', '42', '84', 'all'].includes(form.elements.days.value)) return;
    try { localStorage.setItem(key, query()); } catch {}
  }
  function sync() {
    for (const {all, options} of groups) {
      all.setAttribute('aria-pressed', !options.some(option => option.checked));
    }
    field.hidden = true;
    copy.querySelector('span').textContent = '分享日程';
  }
  async function refresh(remember = true, automatic = false) {
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    if (!automatic) sync();
    const url = form.action + query();
    const results = document.querySelector('#results');
    results.setAttribute('aria-busy', 'true');
    copy.disabled = true;
    try {
      const res = await fetch(url, {signal:controller.signal});
      if (!res.ok) throw Error();
      const page = new DOMParser().parseFromString(await res.text(), 'text/html');
      if (controller.signal.aborted) return;
      const fresh = page.querySelector('#results');
      // The server clears a tag if no selected game still uses it.
      const tags = page.querySelector('select[name=tag]');
      const selectedTag = tags.value;
      form.elements.tag.replaceChildren(...tags.options);
      form.elements.tag.value = selectedTag;
      const ongoing = fresh.querySelector('.ongoing');
      if (ongoing && results.querySelector('.ongoing')?.open) ongoing.open = true;
      if (automatic) {
        for (const row of results.querySelectorAll('.event[open]')) {
          const replacement = fresh.querySelector('[data-event="' + row.dataset.event + '"]');
          if (replacement) {
            replacement.open = true;
            if (ongoing?.contains(replacement)) ongoing.open = true;
          }
        }
      }
      results.replaceWith(fresh);
      initCodes();
      initFeedbackLinks();
      scheduleRefresh(Number(fresh.dataset.refreshAfter));
      document.querySelector('header p').textContent = page.querySelector('header p').textContent;
      if (remember) save();
      if (!automatic || location.search) history.replaceState(null, '', form.action + query());
    } catch {
      if (controller.signal.aborted) return;
      if (!automatic) location.assign(url);
      else {
        results.removeAttribute('aria-busy');
        scheduleRefresh(60);
      }
    } finally {
      if (!controller.signal.aborted) {
        pending = null;
        copy.disabled = false;
      }
    }
  }

  document.querySelector('#apply').hidden = true;
  scheduleRefresh(Number(document.querySelector('#results').dataset.refreshAfter));
  document.addEventListener('visibilitychange', refreshIfDue);
  copy.hidden = false;
  for (const {all, options} of groups) {
    all.hidden = false;
    all.onclick = () => {
      for (const option of options) option.checked = false;
      refresh();
    };
  }
  form.addEventListener('change', () => refresh());
  form.onsubmit = e => { e.preventDefault(); refresh(); };
  document.querySelector('#reset-filters').onsubmit = e => {
    e.preventDefault();
    for (const {options} of groups) {
      for (const option of options) option.checked = false;
    }
    form.elements.tag.value = '';
    form.elements.days.value = '42';
    form.elements.official.checked = false;
    form.querySelector('[type=checkbox][name=shared]').checked = true;
    refresh();
  };
  document.addEventListener('click', e => {
    if (!e.target.closest('#future') || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    form.elements.days.value = 'all';
    refresh();
  });
  copy.onclick = async () => {
    const url = form.action + query();
    const label = copy.querySelector('span');
    clearTimeout(timer);
    try {
      await navigator.clipboard.writeText(url);
      label.textContent = '已复制链接';
    } catch {
      field.value = url;
      field.hidden = false;
      field.select();
      label.textContent = '请复制链接';
    }
    timer = setTimeout(() => { label.textContent = '分享日程'; }, 2400);
  };
  // Never merge a shared URL with the visitor's local filters.
  if (!location.search) {
    let saved;
    try { saved = localStorage.getItem(key); } catch {}
    if (saved) {
      const params = new URLSearchParams(saved);
      for (const {options} of groups) {
        for (const option of options) option.checked = params.getAll(option.name).includes(option.value);
      }
      for (const select of form.querySelectorAll('select')) {
        if ([...select.options].some(o => o.value === params.get(select.name))) {
          select.value = params.get(select.name);
        }
      }
      form.elements.official.checked = params.has('official');
      form.querySelector('[type=checkbox][name=shared]').checked = params.get('shared') !== '0';
      if (query() !== '?days=42') refresh(false);
    }
  }
  sync();
  window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
})();
