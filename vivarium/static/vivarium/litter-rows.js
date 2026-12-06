(() => {
  const form = document.querySelector('[data-litter-form]');
  if (!form) return;

  const controls = form.querySelector('[data-litter-row-control]');
  const count = form.querySelector('#litter-row-count');
  const status = form.querySelector('#litter-row-status');
  const body = form.querySelector('[data-litter-rows]');
  const template = form.querySelector('[data-litter-row]');
  const total = form.elements['form-TOTAL_FORMS'];
  const initial = form.elements['form-INITIAL_FORMS'];
  const initialCount = Number(initial.value);
  const rows = [...body.children];
  const hint = status.textContent;

  function syncManagement() {
    total.value = body.children.length;
    initial.value = Math.min(initialCount, body.children.length);
  }

  function resize() {
    const size = count.valueAsNumber;
    const shown = body.children.length;
    if (!Number.isInteger(size) || !count.validity.valid) {
      status.textContent = `Укажите число от 1 до ${count.max}.`;
      return;
    }
    const removed = rows.slice(size, shown);
    if (removed.some(row => {
      const field = row.querySelector('[name$="-count"]');
      return field.value || field.validity.badInput;
    })) {
      status.textContent = 'Чтобы убрать строку, сначала очистите в ней поле «Сколько».';
      return;
    }

    for (const row of removed) row.remove();
    for (let i = shown; i < size; i += 1) {
      if (rows[i]) {
        body.append(rows[i]);
        continue;
      }
      const row = template.content.firstElementChild.cloneNode(true);
      for (const field of row.querySelectorAll('[name]')) {
        field.name = field.name.replace('__prefix__', i);
        field.id = field.id.replace('__prefix__', i);
      }
      for (const label of row.querySelectorAll('label[for]')) label.htmlFor = label.htmlFor.replace('__prefix__', i);
      rows.push(row);
      body.append(row);
      row.dispatchEvent(new Event('vivalab:form-row-added', { bubbles: true }));
    }
    status.textContent = hint;
    syncManagement();
  }

  function finishResize() {
    resize();
    count.value = body.children.length;
  }

  count.addEventListener('input', resize);
  count.addEventListener('change', finishResize);
  count.addEventListener('keydown', event => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    finishResize();
  });

  syncManagement();
  controls.hidden = false;
})();
