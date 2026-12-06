(() => {
  const controls = document.querySelector('[data-cage-controls]');
  if (!controls) return;

  const search = document.getElementById('cage-search');
  const purpose = document.getElementById('cage-purpose');
  const results = document.getElementById('cage-results');
  const cageEmpty = document.getElementById('cage-empty');
  const cageOnly = [...document.querySelectorAll('[data-caged-only]')];
  const cageSearch = { placeholder: search.placeholder, label: search.getAttribute('aria-label') };
  const buttons = [...controls.querySelectorAll('[data-species]')];
  const layoutButtons = [...controls.querySelectorAll('[data-layout]')];
  const layouts = [...document.querySelectorAll('[data-cage-layout]')];
  const sections = [...document.querySelectorAll('[data-species-section]')];
  const cards = [...document.querySelectorAll('[data-cage]')];
  const rows = new Map([...document.querySelectorAll('[data-cage-row]')].map(row => [row.dataset.cageRow, row]));
  const emptyCages = document.querySelector('[data-empty-cages]');
  const emptyLinks = [...document.querySelectorAll('[data-empty-cage]')];
  const withoutCage = document.getElementById('without-cage');
  const withoutCageList = withoutCage.querySelector('[data-without-cage-list]');
  const withoutCageEmpty = withoutCage.querySelector('[data-without-cage-empty]');
  const normalize = value => value.toLocaleLowerCase('ru').replace(/[авсенкмортх]/g, letter => (
    'abcehkmoptx'['авсенкмортх'.indexOf(letter)]
  ));
  const entries = [...cards, ...emptyLinks].map(item => ({ item, text: normalize(item.textContent) }));
  const unplaced = [...withoutCage.querySelectorAll('[data-without-cage-animal]')]
    .map(item => ({ item, text: normalize(item.dataset.search) }));
  const storageKey = 'vivalab-cage-layout';
  const searchQueries = { cages: '', unplaced: '' };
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
    const showUnplaced = species === 'without-cage';
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.species === species)));
    cageOnly.forEach(item => { item.hidden = showUnplaced; });
    search.placeholder = showUnplaced ? 'Номер животного или линия' : cageSearch.placeholder;
    search.setAttribute('aria-label', showUnplaced ? 'Поиск животных без клетки' : cageSearch.label);
    withoutCage.hidden = !showUnplaced;
    if (showUnplaced) {
      let total = 0;
      for (const { item, text } of unplaced) {
        item.hidden = !terms.every(term => text.includes(term));
        if (!item.hidden) total += Number(item.dataset.animalCount);
      }
      withoutCageList.hidden = total === 0;
      withoutCageEmpty.hidden = total > 0;
      results.textContent = `Животных: ${total}`;
      cageEmpty.hidden = true;
      return;
    }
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
    results.textContent = `Показано клеток: ${visible} из ${entries.length}`;
    cageEmpty.hidden = visible > 0 || (!entries.length && !filtering);
  }

  function selectTab(next, clearSearch = false) {
    searchQueries[species === 'without-cage' ? 'unplaced' : 'cages'] = search.value;
    species = next;
    search.value = clearSearch ? '' : searchQueries[species === 'without-cage' ? 'unplaced' : 'cages'];
    filter();
  }

  buttons.forEach(button => button.addEventListener('click', () => selectTab(button.dataset.species)));
  document.querySelector('[data-show-without-cage]')?.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    selectTab('without-cage', true);
    buttons.find(button => button.dataset.species === 'without-cage').focus();
  });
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
