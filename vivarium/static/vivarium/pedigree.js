(() => {
  const toggle = document.querySelector('[data-pedigree-toggle]');
  if (!toggle) return;

  const tree = document.getElementById(toggle.getAttribute('aria-controls'));
  const older = tree.querySelectorAll('[data-pedigree-older]');
  const showLabel = toggle.querySelector('[data-pedigree-show]');
  const hideLabel = toggle.querySelector('[data-pedigree-hide]');

  function setExpanded(expanded) {
    older.forEach(group => { group.hidden = !expanded; });
    showLabel.hidden = expanded;
    hideLabel.hidden = !expanded;
    toggle.setAttribute('aria-expanded', String(expanded));
  }

  setExpanded(false);
  toggle.hidden = false;
  toggle.addEventListener('click', () => setExpanded(toggle.getAttribute('aria-expanded') === 'false'));
})();
