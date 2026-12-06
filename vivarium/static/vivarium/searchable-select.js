(() => {
  const key = text => text.toLocaleLowerCase('ru').replace(/[авсенкмортх]/g, letter => (
    'abcehkmoptx'['авсенкмортх'.indexOf(letter)]
  ));

  document.querySelectorAll('select').forEach(enhance);
  document.addEventListener('vivalab:form-row-added', event => event.target.querySelectorAll('select').forEach(enhance));

  function enhance(select) {
    if (select.disabled || select.multiple || select.size > 1 || !select.id || !select.options.length) return;
    if (!select.hasAttribute('data-searchable-select') && select.options.length < 10) return;
    const id = select.id;
    const input = document.createElement('input');
    const field = document.createElement('span');
    const results = document.createElement('span');
    const status = document.createElement('span');
    const options = [...select.options].filter(option => !option.disabled && (option.value || !select.required)).map((option, index) => {
      const item = document.createElement('span');
      item.id = `${id}-choice-${index}`;
      item.setAttribute('role', 'option');
      if (option.hasAttribute('data-create-cage')) item.classList.add('select-create-cage');
      const text = option.text.trim();
      const unavailable = option.hasAttribute('data-unavailable');
      const displayText = !option.value && (!text || /^-+$/.test(text)) ? 'Не выбрано' : text;
      const details = option.dataset.animalDetails;
      if (details) {
        item.classList.add('animal-option-fields');
        item.setAttribute('aria-label', displayText);
        for (const [kind, value] of JSON.parse(details)) {
          const part = document.createElement('span');
          part.className = `animal-option-field animal-option-${kind}`;
          part.textContent = value;
          item.append(part);
        }
      } else {
        item.textContent = displayText;
      }
      const notice = option.dataset.unavailable;
      const suffix = ` · ${notice}`;
      if (notice && (details || text.endsWith(suffix))) {
        const badge = document.createElement('span');
        badge.className = 'badge warn select-option-note';
        badge.textContent = notice;
        if (!details) item.textContent = `${text.slice(0, -suffix.length)} `;
        item.append(badge);
      }
      const label = key(option.dataset.searchLabel || '').replace(/\s/g, '');
      return { option, item, text: key(displayText), label, unavailable };
    });
    field.className = 'searchable-select';
    input.type = 'text';
    input.id = id;
    input.autocomplete = 'off';
    input.placeholder = select.dataset.searchableSelect || 'Начните вводить';
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-expanded', 'false');
    input.setAttribute('aria-controls', `${id}-choices`);
    if (select.required) input.setAttribute('aria-required', 'true');
    for (const attr of ['aria-label', 'aria-labelledby', 'aria-describedby', 'aria-invalid']) {
      if (select.hasAttribute(attr)) input.setAttribute(attr, select.getAttribute(attr));
    }
    results.id = `${id}-choices`;
    results.className = 'select-options';
    results.hidden = true;
    results.setAttribute('role', 'listbox');
    status.className = 'sr-only';
    status.setAttribute('role', 'status');
    field.append(input, results, status);
    select.id = `${id}-native`;
    select.after(field);
    select.hidden = true;

    let matches = [];
    let active = -1;

    function restore() {
      const text = select.selectedOptions[0]?.text.trim() || '';
      input.value = !select.value && /^-+$/.test(text) ? '' : text;
    }

    function position(event) {
      if (event?.target === results) return;
      const rect = input.getBoundingClientRect();
      const below = window.innerHeight - rect.bottom - 8;
      const above = rect.top - 8;
      const openAbove = below < 160 && above > below;
      results.style.left = `${rect.left}px`;
      results.style.width = `${rect.width}px`;
      results.style.maxHeight = `${Math.min(240, Math.max(0, openAbove ? above : below))}px`;
      results.style.top = openAbove ? 'auto' : `${rect.bottom + 4}px`;
      results.style.bottom = openAbove ? `${window.innerHeight - rect.top + 4}px` : 'auto';
    }

    function close() {
      results.hidden = true;
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
      status.textContent = '';
      restore();
    }

    function highlight(index, scroll = false) {
      matches[active]?.item.classList.remove('active');
      active = index;
      if (index === -1) {
        input.removeAttribute('aria-activedescendant');
        return;
      }
      const { item } = matches[index];
      input.setAttribute('aria-activedescendant', item.id);
      item.classList.add('active');
      if (scroll) item.scrollIntoView({ block: 'nearest' });
    }

    function show(query = '') {
      const search = key(query.trim());
      const words = search.split(/\s+/);
      const compactQuery = words.join('');
      matches = options.filter(({ option }) => !option.hidden);
      if (search) {
        const rank = ({ label, text }) => {
          if (label === compactQuery || text === search) return 0;
          if (label.startsWith(compactQuery) || text.startsWith(search)) return 1;
          if (label.includes(compactQuery)) return 2;
          return 3;
        };
        matches = matches.filter(({ label, text }) => label.includes(compactQuery) || words.every(word => text.includes(word)));
        matches.sort((a, b) => Number(a.unavailable) - Number(b.unavailable) || rank(a) - rank(b));
      }
      results.replaceChildren(...matches.map(({ option, item }) => {
        item.classList.remove('active');
        item.setAttribute('aria-selected', String(option.selected));
        return item;
      }));
      status.textContent = matches.length ? `Вариантов найдено ${matches.length}` : 'Ничего не найдено';
      if (!matches.length) {
        const empty = document.createElement('span');
        empty.textContent = status.textContent;
        empty.setAttribute('role', 'presentation');
        results.append(empty);
      }
      results.hidden = false;
      results.scrollTop = 0;
      position();
      window.addEventListener('resize', position);
      window.addEventListener('scroll', position, true);
      input.setAttribute('aria-expanded', 'true');
      active = -1;
      highlight(query && matches.length ? 0 : matches.findIndex(({ option }) => option.selected));
    }

    function choose(option) {
      select.value = option.value;
      input.setCustomValidity('');
      input.removeAttribute('aria-invalid');
      select.dispatchEvent(new Event('change', { bubbles: true }));
      close();
    }

    results.addEventListener('mousedown', event => {
      if (event.target.closest('[role=option]')) event.preventDefault();
    });
    options.forEach(({ option, item }) => item.addEventListener('click', () => choose(option)));
    input.addEventListener('focus', () => { input.select(); show(); });
    input.addEventListener('click', () => { if (results.hidden) { input.select(); show(); } });
    input.addEventListener('input', () => show(input.value));
    input.addEventListener('blur', close);
    input.addEventListener('keydown', event => {
      if (event.isComposing) return;
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        if (results.hidden) show();
        if (!matches.length) return;
        const step = event.key === 'ArrowDown' ? 1 : -1;
        highlight(active < 0 ? (step > 0 ? 0 : matches.length - 1) : Math.min(Math.max(active + step, 0), matches.length - 1), true);
      } else if (event.key === 'Enter' && !results.hidden) {
        event.preventDefault();
        if (active >= 0) choose(matches[active].option);
      } else if (event.key === 'Escape' && !results.hidden) {
        event.preventDefault();
        close();
      }
    });
    select.addEventListener('invalid', event => {
      event.preventDefault();
      input.setCustomValidity('Выберите вариант из списка.');
      input.setAttribute('aria-invalid', 'true');
      input.focus();
      input.reportValidity();
    });
    select.addEventListener('change', restore);
    select.form?.addEventListener('reset', () => setTimeout(() => {
      input.setCustomValidity('');
      input.removeAttribute('aria-invalid');
      close();
    }));
    restore();
  }
})();
