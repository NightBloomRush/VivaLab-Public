(() => {
  const controls = document.querySelector('[data-cage-controls]');
  if (!controls) return;

  const search = document.getElementById('cage-search');
  const purpose = document.getElementById('cage-purpose');
  const buttons = [...controls.querySelectorAll('[data-species]')];
  const layoutButtons = [...controls.querySelectorAll('[data-layout]')];
  const layouts = [...document.querySelectorAll('[data-cage-layout]')];
  const sections = [...document.querySelectorAll('[data-species-section]')];
  const cards = [...document.querySelectorAll('[data-cage]')];
  const rows = new Map([...document.querySelectorAll('[data-cage-row]')].map(row => [row.dataset.cageRow, row]));
  const emptyCages = document.querySelector('[data-empty-cages]');
  const emptyLinks = [...document.querySelectorAll('[data-empty-cage]')];
  const normalize = value => value.toLocaleLowerCase('ru').replace(/[авсенкмортх]/g, letter => (
    'abcehkmoptx'['авсенкмортх'.indexOf(letter)]
  ));
  const entries = [...cards, ...emptyLinks].map(item => ({ item, text: normalize(item.textContent) }));
  const storageKey = 'vivalab-cage-layout';
  let species = 'all';

  function setLayout(layout) {
    for (const section of layouts) {
      const hasTable = section.parentElement.querySelector('[data-cage-layout="table"]');
      section.hidden = Boolean(hasTable) && section.dataset.cageLayout !== layout;
    }
    layoutButtons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.layout === layout)));
  }

  try {
    if (localStorage.getItem(storageKey) === 'table') setLayout('table');
  } catch {
    // Переключатель работает и при недоступном хранилище браузера.
  }
  layoutButtons.forEach(button => button.addEventListener('click', () => {
    setLayout(button.dataset.layout);
    try {
      localStorage.setItem(storageKey, button.dataset.layout);
    } catch {
      // В этом случае выбор действует на текущей странице.
    }
  }));

  function filter() {
    const terms = normalize(search.value.trim()).split(/\s+/);
    const filtering = Boolean(search.value.trim()) || purpose.value !== 'all';
    let visible = 0;
    for (const { item, text } of entries) {
      item.hidden = !(terms.every(term => text.includes(term))
        && (species === 'all' || item.dataset.species === species)
        && (purpose.value === 'all' || item.dataset[purpose.value] === 'true'
          || (purpose.value === 'empty' && item.hasAttribute('data-empty-cage'))));
      const row = rows.get(item.dataset.cage);
      if (row) row.hidden = item.hidden;
      if (!item.hidden) visible += 1;
    }
    for (const section of sections) {
      const visibleCards = [...section.querySelectorAll('[data-cage]')].filter(card => !card.hidden);
      section.hidden = (species !== 'all' && section.dataset.speciesSection !== species)
        || (visibleCards.length === 0 && (filtering || cards.length > 0));
      section.querySelector('[data-section-count]').textContent = visibleCards.length;
      section.querySelector('[data-section-animals]').textContent = `Животных: ${visibleCards.reduce((total, card) => total + Number(card.dataset.animalCount), 0)}`;
    }
    if (emptyCages) {
      const count = emptyLinks.filter(link => !link.hidden).length;
      emptyCages.hidden = count === 0;
      emptyCages.querySelector('[data-empty-count]').textContent = count;
      if (filtering && count) emptyCages.open = true;
    }
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.species === species)));
    document.getElementById('cage-results').textContent = `Показано клеток: ${visible} из ${entries.length}`;
    document.getElementById('cage-empty').hidden = visible > 0 || (!entries.length && !filtering);
  }

  buttons.forEach(button => button.addEventListener('click', () => {
    species = button.dataset.species;
    filter();
  }));
  search.addEventListener('input', filter);
  purpose.addEventListener('change', filter);
  document.getElementById('cage-reset').addEventListener('click', () => {
    species = 'all';
    search.value = '';
    purpose.value = 'all';
    filter();
    search.focus();
  });
  controls.hidden = false;
  filter();
})();
