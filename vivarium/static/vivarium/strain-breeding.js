(() => {
  const mode = document.querySelector('[data-breeding-mode]');
  if (!mode) return;

  const species = mode.form.querySelector('[data-line-kind]');
  const list = mode.form.querySelector('[data-breeding-lines]');
  const empty = list.querySelector('[data-breeding-empty]');
  const options = [...list.querySelectorAll('[data-breeding-option]')];

  function update() {
    list.hidden = mode.value !== 'True';
    list.disabled = list.hidden;
    for (const option of options) {
      const checkbox = option.querySelector('input');
      option.hidden = checkbox.dataset.lineSpecies !== species.value;
      checkbox.disabled = option.hidden;
    }
    empty.hidden = options.some(option => !option.hidden);
  }

  mode.addEventListener('change', update);
  species.addEventListener('change', update);
  update();
})();
