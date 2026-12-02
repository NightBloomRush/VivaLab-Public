(() => {
  let pendingButton = null;
  let originalLabel = '';
  let preparing = new WeakSet();

  document.addEventListener('submit', event => {
    if (event.defaultPrevented || !event.target.matches('form[data-cloud-action]')) return;
    if (pendingButton) {
      event.preventDefault();
      return;
    }

    const button = event.submitter;
    if (!button) return;
    pendingButton = button;
    originalLabel = button.textContent;
    button.textContent = 'Подождите…';
    button.setAttribute('aria-disabled', 'true');
  });

  window.addEventListener('pageshow', event => {
    if (!event.persisted) return;
    preparing = new WeakSet();
    if (!pendingButton) return;
    pendingButton.textContent = originalLabel;
    pendingButton.removeAttribute('aria-disabled');
    pendingButton = null;
  });

  const workspace = document.querySelector('[data-save-ready]');
  workspace?.addEventListener('submit', async event => {
    const form = event.target;
    const csrf = form.querySelector('[name="csrfmiddlewaretoken"]');
    if (event.defaultPrevented || form.method !== 'post' || !csrf) return;
    event.preventDefault();
    if (preparing.has(form)) return;
    preparing.add(form);
    form.querySelector('[data-save-error]')?.remove();

    let message = 'Не удалось начать правку. Попробуйте сохранить ещё раз.';
    try {
      const response = await fetch(workspace.dataset.saveReady, {
        method: 'POST',
        headers: { 'X-CSRFToken': csrf.value },
      });
      if (response.status === 204) {
        // Проверка полей и подтверждение уже прошли при первом нажатии.
        HTMLFormElement.prototype.submit.call(form);
        return;
      }
      if (response.status === 409) message = (await response.json()).message;
    } catch {
      // Исходная форма остаётся на экране и при разрыве связи с программой.
    }
    preparing.delete(form);
    const error = document.createElement('p');
    error.dataset.saveError = '';
    error.className = 'alert warn';
    error.setAttribute('role', 'alert');
    error.tabIndex = -1;
    error.textContent = `Данные остались в форме. ${message}`;
    form.append(error);
    error.focus();
  });

  const details = document.querySelector('[data-cloud-details]');
  const banner = document.querySelector('[data-cloud-banner-url]');
  const statusUrl = details?.dataset.url || banner?.dataset.cloudBannerUrl;
  if (!statusUrl) return;
  const loading = details?.querySelector('[data-cloud-loading]');
  const retry = details?.querySelector('[data-cloud-retry]');
  if (loading) loading.hidden = false;
  if (retry) retry.hidden = true;

  let pollTimer;
  let polling = false;
  const csrfInput = '[name="csrfmiddlewaretoken"]';

  function statusMarkup(panel) {
    const copy = panel.cloneNode(true);
    // Маска CSRF меняется при каждом запросе, даже когда статус тот же.
    copy.querySelectorAll(csrfInput).forEach(input => input.removeAttribute('value'));
    return copy.innerHTML.trim();
  }

  function updateStatus(panel, incoming) {
    if (!panel.querySelector('input[type="checkbox"]:checked') && statusMarkup(panel) !== statusMarkup(incoming)) {
      panel.replaceChildren(...incoming.childNodes);
      return;
    }
    const token = incoming.querySelector(csrfInput);
    if (token) panel.querySelectorAll(csrfInput).forEach(input => { input.value = token.value; });
  }

  async function loadStatus() {
    window.clearTimeout(pollTimer);
    if (pendingButton || polling || document.hidden) return;
    polling = true;
    let delay = 3000;
    try {
      const response = await fetch(statusUrl, { cache: 'no-store', signal: AbortSignal.timeout(10000) });
      if (!response.ok || response.redirected) throw new Error('Не удалось загрузить сведения');
      const html = await response.text();
      if (pendingButton) return;
      const incoming = document.createElement('div');
      incoming.innerHTML = html;
      const bannerFragment = incoming.querySelector('[data-cloud-banner-fragment]');
      if (!bannerFragment) throw new Error('В ответе нет статуса облака');
      if (!bannerFragment.hasAttribute('data-cloud-pending')) delay = 12000;
      const incomingBanner = bannerFragment.content.firstElementChild;
      bannerFragment.remove();
      if (banner && incomingBanner) {
        const returnUrl = incomingBanner.querySelector('[name="next"]');
        if (returnUrl) returnUrl.setAttribute('value', window.location.pathname + window.location.search);
        updateStatus(banner, incomingBanner);
      } else if (banner) {
        banner.replaceChildren();
      }
      if (details) updateStatus(details, incoming);
    } catch {
      if (loading && details.contains(loading)) {
        loading.textContent = 'Не удалось загрузить сведения об облаке.';
        retry.hidden = false;
      }
    } finally {
      polling = false;
      if (!pendingButton && !document.hidden) pollTimer = window.setTimeout(loadStatus, delay);
    }
  }

  document.addEventListener('visibilitychange', loadStatus);
  window.addEventListener('pageshow', event => { if (event.persisted) loadStatus(); });
  loadStatus();
})();
