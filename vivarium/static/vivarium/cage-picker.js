(() => {
  document.querySelectorAll('[data-cage-picker]').forEach(enhance);
  document.addEventListener('vivalab:form-row-added', event => {
    event.target.querySelectorAll('[data-cage-picker]').forEach(enhance);
  });

  function enhance(picker) {
    const select = picker.querySelector('select');
    const number = picker.querySelector('[data-cage-number]');
    const input = number.querySelector('input');
    const strain = select.hasAttribute('data-filter-cage-by-strain') ? select.form.querySelector('[data-housing-strain]') : null;

    strain?.addEventListener('change', () => {
      const species = strain.selectedOptions[0]?.dataset.strainSpecies;
      for (const option of select.options) {
        if (option.dataset.cageSpecies) option.hidden = option.dataset.cageSpecies !== species;
      }
      if (select.selectedOptions[0]?.hidden) {
        select.value = '';
        select.dispatchEvent(new Event('change', { bubbles: true }));
      }
    });

    function showNumber(focus = false) {
      const creating = select.selectedOptions[0]?.hasAttribute('data-create-cage');
      number.hidden = !creating;
      input.disabled = !creating;
      input.required = Boolean(creating);
      if (creating && focus) input.focus();
    }

    if (!select.value && input.value) {
      select.value = select.querySelector('[data-create-cage]').value;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    }
    showNumber();
    select.addEventListener('change', () => showNumber(true));
  }
})();
