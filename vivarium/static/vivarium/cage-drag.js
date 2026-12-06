(() => {
  const count = document.querySelector('[data-move-count]');
  if (count) {
    const form = count.form;
    const preview = document.querySelector('[data-move-preview]');
    const verdicts = document.querySelector('[data-move-verdicts]');
    const confirmation = form.querySelector('[data-move-confirmation]');
    const submit = form.querySelector('[data-move-submit]');
    const submittedCount = count.valueAsNumber;
    const submitLabel = submit.textContent;
    const critical = submit.classList.contains('danger');
    const confirmInput = form.elements.namedItem('confirm');
    const risk = form.elements.namedItem('confirm_risk');
    const update = () => {
      const left = Number(count.max) - count.valueAsNumber;
      preview.textContent = count.validity.valid
        ? (left ? `В исходной записи останется ${left}.` : 'Будут перенесены все животные из записи.')
        : '';
    };
    count.addEventListener('input', () => {
      const countChanged = count.valueAsNumber !== submittedCount;
      if (verdicts) verdicts.hidden = countChanged;
      if (confirmation) {
        confirmation.hidden = confirmation.disabled = countChanged;
        submit.textContent = countChanged ? submit.dataset.moveSubmit : submitLabel;
        submit.classList.toggle('danger', critical && !countChanged);
      }
      if (confirmInput?.type === 'checkbox') confirmInput.checked = false;
      if (risk) risk.value = '';
      update();
    });
    update();
  }

  const area = document.querySelector('[data-move-area]');
  if (!area) return;

  const cages = [...area.querySelectorAll('[data-destination]')];
  const allowMixed = area.hasAttribute('data-allow-mixed-species');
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
    const species = link.dataset.animalSpecies || source.dataset.species;
    for (const cage of cages) {
      cage.classList.toggle(
        'drop-ready',
        (allowMixed || cage.dataset.species === species) && cage.dataset.destination !== source.dataset.destination,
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
