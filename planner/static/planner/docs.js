(() => {
  const el = id => document.getElementById(id);
  const form = el('request');
  const fields = form.elements;
  const base = new URL('./', new URL(form.dataset.base, location.href)).href;
  const help = {
    events: el('help').textContent,
    'events/next': '默认在未来 366 天内取最近 1 条即将开始的事件，不含进行中的活动。',
    'events/{id}': '填写列表中的事件 ID。已发布的历史事件也可以查询，改期不改变 ID。',
    codes: '查询所选游戏当前可用的兑换码。即将到期的排在前面，有效期未知的排在最后。',
    games: '返回游戏 ID 和名称。通用事件不属于特定游戏。',
    types: '返回类型 ID、名称和标识。列表的 type 参数使用 code。',
    tags: '返回已发布日程使用的标签 ID 和名称，包含历史日程。'
  };
  let endpoint = 'events';
  let pending;
  function update() {
    pending?.abort();
    fields.days.disabled = el('filters').hidden || endpoint === 'codes' || (endpoint === 'events' && Boolean(fields.end.value));
    const params = new URLSearchParams();
    if (!el('filters').hidden) {
      for (const [k,v] of new FormData(form)) {
        if (v) params.append(k,v);
      }
      if (!el('shared').disabled && !el('shared').checked) params.set('shared','0');
    }
    const id = el('event-id').value;
    const url = base + endpoint.replace('{id}',id || '{id}') + (params.size ? '?' + params : '');
    el('url').value = url;
    el('open').href = url;
    const invalid = !form.checkValidity();
    el('open').hidden = invalid;
    el('copy').disabled = invalid;
    el('status').textContent = '等待发送';
    el('status').className = '';
    el('copy-json').hidden = true;
    el('output').textContent = '发送请求后，这里将显示实时返回的 JSON。';
  }
  function select(path) {
    endpoint = path;
    const codes = path === 'codes';
    const list = codes || path === 'events' || path === 'events/next';
    for (const button of el('methods').children) button.setAttribute('aria-pressed',button.dataset.path===path);
    el('path').textContent = new URL(base).pathname + path;
    el('help').textContent = help[path];
    el('filters').hidden = !list;
    el('single').hidden = path !== 'events/{id}';
    el('event-id').disabled = el('single').hidden;
    for (const label of form.querySelectorAll('.event-only')) label.hidden = codes;
    for (const label of form.querySelectorAll('.paged')) label.hidden = path === 'events/next';
    for (const label of form.querySelectorAll('.range')) label.hidden = path !== 'events';
    for (const input of el('filters').querySelectorAll('input,select')) {
      input.disabled = !list || input.closest('label').hidden;
    }
    el('code-guide').open = codes;
    el('event-guide').open = !codes;
    fields.limit.placeholder = path === 'events/next' ? '1' : '50';
    fields.days.placeholder = path === 'events' ? '42' : '366';
    update();
  }
  for (const button of el('methods').children) button.onclick = () => {
    select(button.dataset.path);
    history.replaceState(null, '', '#' + endpoint);
  };
  form.oninput = update;
  form.onreset = () => setTimeout(() => select(endpoint),0);
  form.onsubmit = async e => {
    e.preventDefault();
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    el('status').textContent = '请求中…';
    const start = performance.now();
    try {
      const response = await fetch(el('url').value,{credentials:'omit',signal:controller.signal});
      const data = await response.json();
      if (controller.signal.aborted) return;
      el('output').textContent = JSON.stringify(data,null,2);
      el('copy-json').hidden = false;
      const left = response.headers.get('X-RateLimit-Remaining');
      const wait = response.headers.get('Retry-After');
      el('status').className = response.ok ? 'ok' : 'error';
      el('status').textContent = response.status+' · '+Math.round(performance.now()-start)+' ms'
        + (left !== null ? ' · 本分钟剩余 '+left+' 次' : '') + (wait ? ' · '+wait+' 秒后重试' : '');
    } catch {
      if (controller.signal.aborted) return;
      el('status').textContent = '请求失败，请检查连接后重试';
      el('status').className = 'error';
      el('copy-json').hidden = true;
      el('output').textContent = '';
    }
  };
  function copy(button, target, label) {
    button.onclick = async () => {
      try {
        await navigator.clipboard.writeText(target.value ?? target.textContent);
        button.textContent = '已复制';
      } catch {
        if (target.select) target.select();
        else window.getSelection().selectAllChildren(target);
        button.textContent = '请手动复制';
      }
      setTimeout(()=>button.textContent=label,1800);
    };
  }
  copy(el('copy'), el('url'), '复制地址');
  copy(el('copy-json'), el('output'), '复制 JSON');
  function selectFromHash() {
    const hash = location.hash.slice(1);
    const path = Object.keys(help).find(key => key === hash || encodeURI(key) === hash);
    select(path || 'events');
  }
  window.addEventListener('hashchange', selectFromHash);
  selectFromHash();
})();
