(() => {
  const strain = document.querySelector('[data-trait-strain]');
  if (!strain) return;

  const fields = [...strain.form.querySelectorAll('[data-trait-field]')];
  function update() {
    const names = strain.selectedOptions[0]?.dataset.traitFields?.split(' ') ?? [];
    for (const field of fields) {
      const name = field.dataset.traitField;
      field.hidden = !names.includes(name === 'gfp_note' ? 'gfp' : name);
      field.querySelector('select, input').disabled = field.hidden;
    }
  }

  strain.addEventListener('change', update);
  update();
})();
