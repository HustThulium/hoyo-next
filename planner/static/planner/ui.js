(() => {
  const presets = document.querySelector('#code-presets');
  if (presets) {
    const times = JSON.parse(presets.textContent);
    const controls = document.querySelector('#code-times');
    const fields = controls.closest('form').elements;
    const inputs = ['start_day', 'start_clock', 'end_day', 'end_clock'];
    const restore = document.querySelector('#use-preview');
    const clear = document.querySelector('#clear-times');
    const current = () => times[fields.game.value];
    function display() {
      controls.hidden = !current();
      restore.hidden = !!fields.preset_day.value;
      clear.hidden = inputs.every(key => !fields[key].value);
      controls.querySelector('span').textContent = fields.preset_day.value
        ? '已按创建当天的前瞻时间预填，可按公告修改。普通码可清空时间。'
        : '使用自定义时间，留空可立即生效或不设截止。';
    }
    function apply(values) {
      for (const key of inputs) fields[key].value = values?.[key] || '';
      fields.preset_day.value = values?.start_day || '';
      display();
    }
    for (const key of inputs) fields[key].addEventListener('input', () => {
      fields.preset_day.value = '';
      display();
    });
    fields.game.addEventListener('change', () => {
      if (fields.preset_day.value || inputs.every(key => !fields[key].value)) apply(current());
      else display();
    });
    restore.onclick = () => apply(current());
    clear.onclick = () => apply(null);
    display();
  }
  const add = document.querySelector('#code-add');
  if (add) {
    const count = document.querySelector('#id_codes-TOTAL_FORMS');
    const max = Number(document.querySelector('#id_codes-MAX_NUM_FORMS').value);
    const rows = document.querySelector('#code-rows');
    add.hidden = Number(count.value) >= max;
    add.onclick = () => {
      const template = document.querySelector('#code-empty');
      const index = rows.children.length;
      rows.insertAdjacentHTML('beforeend', template.innerHTML.replaceAll('__prefix__', String(index)));
      count.value = index + 1;
      add.hidden = Number(count.value) >= max;
      rows.lastElementChild.querySelector('input').focus();
    };
  }
  const form = document.querySelector('#plan');
  if (!form) return;
  const field = name => form.elements.namedItem(name);
  const preview = document.querySelector('#preview');
  if (preview) {
    if (form.dataset.action !== 'extend') preview.scrollIntoView({block:'nearest'});
    const invalidate = () => {
      preview.hidden = true;
      const submit = preview.querySelector('button');
      if (submit) submit.disabled = true;
    };
    form.addEventListener('input', invalidate);
    form.addEventListener('change', invalidate);
  }
  for (const group of form.querySelectorAll('.generate-options fieldset')) {
    const boxes = [...group.querySelectorAll('input[type=checkbox]')];
    if (!boxes.length) continue;
    const legend = group.querySelector('legend');
    const label = legend.textContent.trim();
    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'group-pick';
    legend.append(toggle);
    const refresh = () => {
      const count = boxes.filter(box => box.checked).length;
      const action = count === boxes.length ? '清空' : '全选';
      toggle.textContent = `${action}（${count}/${boxes.length}）`;
      toggle.setAttribute('aria-label', `${label} · ${action}`);
    };
    toggle.addEventListener('click', () => {
      const checked = boxes.some(box => !box.checked);
      for (const box of boxes) box.checked = checked;
      group.dispatchEvent(new Event('change', {bubbles:true}));
    });
    group.addEventListener('change', refresh);
    refresh();
  }
  for (const b of form.querySelectorAll('[data-weeks]')) {
    b.onclick = () => {
      field('duration').value = Number(b.dataset.weeks) * 7;
      field('duration').dispatchEvent(new Event('input', {bubbles:true}));
    };
  }
  if (field('end_mode')) {
    const sync = () => {
      const manual = field('end_mode').value === 'manual';
      const automatic = field('end_mode').value === 'auto';
      const hint = document.querySelector('#auto-finish');
      if (hint) {
        hint.hidden = !automatic;
        for (const name of ['end_day', 'end_clock', 'end_locked']) {
          document.querySelector('.f-' + name).hidden = automatic;
          field(name).disabled = automatic;
        }
      }
      document.querySelector('.f-end_offset').hidden = manual || automatic;
      field('end_day').readOnly = !manual && !field('end_locked').checked;
    };
    form.addEventListener('change',sync);
    sync();
  }
  const target = document.querySelector('#versions');
  if (!target) return;
  const anchors = JSON.parse(document.querySelector('#anchors').textContent);
  const posted = JSON.parse(document.querySelector('#posted').textContent);
  const ms = 86400000;
  const stamp = value => Date.parse(value+'T00:00:00Z');
  const iso = day => new Date(day).toISOString().slice(0,10);
  const weekday = d => Number.isFinite(d) ? '周'+'日一二三四五六'[new Date(d).getUTCDay()] : '待定';
  function build(restore) {
    const anchor = anchors[field('anchor').value];
    const [label, date] = anchor || [field('version').value, field('day').value];
    const n = Math.max(0,Math.min(24,+field('count').value));
    for (const name of ['version','day']) field(name).parentElement.hidden = Boolean(anchor);
    target.replaceChildren();
    let last = stamp(date);
    let previous;
    function redraw(from) {
      const rows = target.children;
      for (let i=from;i<rows.length;i++) {
        const row = rows[i], before = rows[i-1];
        let ts = stamp(row.querySelector('.date').value);
        if (i>from) {
          const gap = Math.round(+before.querySelector('.weeks').value * 7);
          ts = stamp(before.querySelector('.date').value)+gap*ms;
          row.querySelector('.date').value = Number.isFinite(ts) ? iso(ts) : '';
        }
        row.querySelector('small').textContent = weekday(ts);
      }
    }
    for (let i=0;i<=n;i++) {
      const row = document.createElement('div');
      row.className = 'version';
      row.innerHTML = '<label>版本号<input class="label" maxlength="24" required></label>'+
        '<label>更新日<input class="date" type="date" required></label><small></small>'+
        (i<n?'<label>持续周数<input type="number" class="weeks" min="0.14" max="104" step="any"></label>':'<span>末版</span>');
      const title = row.querySelector('.label'), day = row.querySelector('.date');
      const weeks = row.querySelector('.weeks');
      if (weeks) {
        weeks.value = field('weeks').value;
        weeks.oninput = () => redraw(i);
      }
      if (i===0) {
        title.value = label;
        day.value = date;
        title.readOnly = day.readOnly = true;
      } else {
        title.name = 'label_'+i;
        day.name = 'date_'+i;
        title.value = restore && posted[title.name] || label.replace(/\d+$/, num=>String(Number(num)+i));
        const d = restore && posted[day.name];
        day.value = d || (Number.isFinite(last)?iso(last + 7*ms*Number(field('weeks').value)):'');
        const prev = previous;
        const syncGap = () => {
          const diff = (stamp(day.value)-stamp(prev.querySelector('.date').value))/(ms*7);
          prev.querySelector('.weeks').value = Number.isFinite(diff)? +diff.toFixed(5):'';
        };
        day.onchange = () => {syncGap();redraw(i)};
        syncGap();
      }
      last = stamp(day.value);
      row.querySelector('small').textContent = weekday(last);
      target.append(row);
      previous = row;
    }
  }
  for (const key of ['version','anchor','day','count','weeks']) {
    field(key).addEventListener('input',()=>build(false));
  }
  build(true);
})();
