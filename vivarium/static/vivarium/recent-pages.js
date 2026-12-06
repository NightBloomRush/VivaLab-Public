(() => {
  const drawer = document.querySelector('[data-recent-key]');
  if (!drawer) return;

  const toggle = drawer.querySelector('#recent-toggle');
  const panel = drawer.querySelector('#recent-panel');
  const empty = panel.querySelector('[data-recent-empty]');
  const list = panel.querySelector('[data-recent-list]');
  const key = drawer.dataset.recentKey;
  const limit = 8;

  function readPages() {
    try {
      const pages = JSON.parse(window.localStorage.getItem(key));
      if (!Array.isArray(pages)) return [];
      return pages.filter(page => {
        if (typeof page?.url !== 'string' || typeof page.title !== 'string' || typeof page.detail !== 'string') return false;
        const url = new URL(page.url, window.location.origin);
        return url.origin === window.location.origin && page.url === url.pathname + url.search + url.hash;
      });
    } catch {
      return [];
    }
  }

  function previousPages() {
    return readPages().filter(page => page.url.split(/[?#]/, 1)[0] !== window.location.pathname);
  }

  function rememberPage() {
    if (!drawer.hasAttribute('data-recent-page')) return;
    const url = new URL(window.location.href);
    if (url.searchParams.has('tour')) url.searchParams.delete('tour');
    const title = (drawer.dataset.recentPrefix || '') + document.title.replace(/ – VivaLab$/, '');
    const page = { url: url.pathname + url.search + url.hash, title, detail: drawer.dataset.recentDetail || '' };

    try {
      window.localStorage.setItem(key, JSON.stringify([page, ...previousPages().slice(0, limit)]));
    } catch {
      // Программа работает и при недоступном хранилище браузера.
    }
  }

  function renderPages() {
    const pages = previousPages().slice(0, limit);
    list.replaceChildren();
    for (const page of pages) {
      const item = document.createElement('li');
      const link = document.createElement('a');
      link.href = page.url;
      link.textContent = page.title;
      if (page.detail) {
        const detail = document.createElement('small');
        detail.textContent = page.detail;
        link.append(detail);
      }
      item.append(link);
      list.append(item);
    }
    list.hidden = !pages.length;
    empty.hidden = Boolean(pages.length);
  }

  function setOpen(open) {
    panel.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
  }

  toggle.addEventListener('click', () => {
    const open = panel.hidden;
    if (open) {
      renderPages();
      toggle.focus({ preventScroll: true });
    }
    setOpen(open);
  });
  for (const eventName of ['click', 'focusin']) {
    document.addEventListener(eventName, event => {
      if (!panel.hidden && !drawer.contains(event.target)) setOpen(false);
    });
  }
  drawer.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !panel.hidden) {
      event.preventDefault();
      setOpen(false);
      toggle.focus();
    }
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      if (panel.contains(document.activeElement)) toggle.focus({ preventScroll: true });
      setOpen(false);
      rememberPage();
    }
  });
  window.addEventListener('hashchange', rememberPage);

  rememberPage();
  drawer.hidden = false;
})();
