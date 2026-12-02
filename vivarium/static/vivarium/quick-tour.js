(() => {
  const tip = document.querySelector('[data-tour-tip]');
  if (!tip) return;

  const spotlight = document.querySelector('[data-tour-spotlight]');
  const close = tip.querySelector('[data-tour-dismiss]');
  const fallback = document.querySelector('#main h1');
  const edge = 14;
  const gap = 12;
  let frame = null;

  function anchor() {
    return [...document.querySelectorAll(tip.dataset.target)].find(element => element.getClientRects().length) || fallback;
  }

  function position() {
    frame = null;
    if (tip.hidden) return;

    const width = document.documentElement.clientWidth;
    const height = window.innerHeight;
    const rect = anchor()?.getBoundingClientRect();
    const left = Math.max(4, (rect?.left ?? 0) - 5);
    const right = Math.min(width - 4, (rect?.right ?? 0) + 5);
    const top = Math.max(4, (rect?.top ?? 0) - 5);
    const bottom = Math.min(height - 4, (rect?.bottom ?? 0) + 5);
    const visible = Boolean(rect && right > left && bottom > top);
    const maxLeft = Math.max(edge, width - tip.offsetWidth - edge);
    const maxTop = Math.max(edge, height - tip.offsetHeight - edge);
    let x = maxLeft;
    let y = maxTop;

    spotlight.hidden = !visible;
    if (visible) {
      Object.assign(spotlight.style, { left: `${left}px`, top: `${top}px`, width: `${right - left}px`, height: `${bottom - top}px` });
      x = Math.max(edge, Math.min(left, maxLeft));
      if (bottom + gap <= maxTop) {
        y = bottom + gap;
      } else if (top - gap - tip.offsetHeight >= edge) {
        y = top - gap - tip.offsetHeight;
      } else if (right + gap <= maxLeft || left - gap - tip.offsetWidth >= edge) {
        x = right + gap <= maxLeft ? right + gap : left - gap - tip.offsetWidth;
        y = Math.max(edge, Math.min(top, maxTop));
      } else {
        y = top > height - bottom ? edge : maxTop;
      }
    }
    Object.assign(tip.style, { left: `${x}px`, top: `${y}px`, right: 'auto', bottom: 'auto' });
  }

  function schedule() {
    if (frame === null && !tip.hidden) frame = window.requestAnimationFrame(position);
  }

  function dismiss() {
    const returnFocus = tip.contains(document.activeElement);
    tip.hidden = true;
    spotlight.hidden = true;
    window.history.replaceState(window.history.state, '', close.href + window.location.hash);
    const target = anchor();
    const focus = target?.matches('a, input, button') ? target : document.getElementById('main');
    if (returnFocus) focus?.focus({ preventScroll: true });
  }

  tip.addEventListener('click', event => {
    if (event.target.closest('[data-tour-dismiss]') && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      dismiss();
    }
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented && !tip.hidden) {
      event.preventDefault();
      dismiss();
    }
  });
  window.addEventListener('resize', schedule);
  window.addEventListener('scroll', schedule, true);
  document.addEventListener('click', schedule);
  document.addEventListener('input', schedule);
  document.addEventListener('change', schedule);
  anchor()?.scrollIntoView({ block: 'center', inline: 'nearest' });
  position();
  tip.focus({ preventScroll: true });
})();
