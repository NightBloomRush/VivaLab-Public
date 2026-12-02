(() => {
  const count = document.querySelector('[data-move-count]');
  if (count) {
    const preview = document.querySelector('[data-move-preview]');
    const confirmation = count.form.elements.namedItem('confirm');
    const update = () => {
      const left = Number(count.max) - count.valueAsNumber;
      preview.textContent = count.validity.valid
        ? (left ? `В исходной клетке из этой записи останется ${left}.` : 'Будут перенесены все животные из записи.')
        : '';
    };
    count.addEventListener('input', () => {
      if (confirmation) confirmation.checked = false;
      update();
    });
    update();
  }

  const area = document.querySelector('[data-move-area]');
  if (!area) return;

  const cages = [...area.querySelectorAll('[data-destination]')];
  let moving = null;
  let over = null;

  function setOver(target) {
    if (over === target) return;
    over?.classList.remove('drop-over');
    target?.classList.add('drop-over');
    over = target;
  }

  function destinationFor(event) {
    const target = event.target.closest('[data-destination]');
    return target?.classList.contains('drop-ready') ? target : null;
  }

  function end() {
    moving = null;
    setOver(null);
    cages.forEach(cage => cage.classList.remove('drop-ready'));
  }

  area.addEventListener('dragstart', event => {
    const link = event.target.closest('[data-move-link]');
    const source = link?.closest('[data-destination]');
    if (!source || !event.dataTransfer) return;
    moving = { link, source };
    event.dataTransfer.clearData();
    event.dataTransfer.setData('text/plain', 'VivaLab');
    event.dataTransfer.effectAllowed = 'move';
    for (const cage of cages) {
      cage.classList.toggle(
        'drop-ready',
        cage.dataset.species === source.dataset.species && cage.dataset.destination !== source.dataset.destination,
      );
    }
    const empty = area.querySelector('[data-empty-cages]');
    if (empty) empty.open = true;
  });
  area.addEventListener('dragover', event => {
    if (!moving) return;
    const target = destinationFor(event);
    setOver(target);
    if (target) {
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
    }
  });
  area.addEventListener('dragleave', event => {
    if (!over?.contains(event.relatedTarget)) setOver(null);
  });
  area.addEventListener('drop', event => {
    if (!moving) return;
    event.preventDefault();
    const target = destinationFor(event);
    const { link, source } = moving;
    end();
    if (!target) return;
    const url = new URL(link.href);
    url.searchParams.set('source', source.dataset.destination);
    url.searchParams.set('target', target.dataset.destination);
    window.location.assign(url.href);
  });
  area.addEventListener('dragend', end);
})();
