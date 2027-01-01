(() => {
  const view = document.getElementById('today');
  const pages = view.querySelectorAll('[data-only]');
  const buttons = view.querySelectorAll('[data-pick]');
  let today;
  const main = view.querySelector('.main');

  // Share the tallest natural height for each row across this week. Empty
  // rows still occupy their slot, including on rest days and short workouts.
  function sizeTiles() {
    if (!main.clientWidth) return;
    const week = view.querySelector('.week:not([hidden])');
    if (!week) return;
    const active = Array.from(pages).filter(page => week.querySelector(`[data-pick="${page.dataset.only}"]`));
    main.classList.add('measuring');
    const tallest = selector => Math.ceil(Math.max(0, ...active.flatMap(page =>
      Array.from(page.querySelectorAll(selector), el => el.getBoundingClientRect().height))));
    const heights = ['.sport', 'h1', '.target', '.numbers', '.action'].map(tallest);
    main.style.setProperty('--switch-height', tallest('.sessions') + 'px');
    main.style.setProperty('--tile-rows', heights.map(h => `minmax(${h}px, auto)`).join(' '));
    main.classList.remove('measuring');
  }
  window.addEventListener('resize', sizeTiles);
  document.fonts.ready.then(sizeTiles);

  function select(date) {
    let found = false;
    for (const page of pages) {
      page.hidden = page.dataset.only !== date;
      if (page.hidden) continue;
      found = true;
      page.querySelector('.weekday').hidden = ![0, 86400000].includes(Date.parse(date) - Date.parse(today));
      page.querySelector('.relative').textContent = date === today ? 'Today' :
        Date.parse(date) - Date.parse(today) === 86400000 ? 'Tomorrow' :
        new Date(date).toLocaleDateString('en', {weekday: 'long', timeZone: 'UTC'});
    }
    view.querySelector('#no-day').hidden = found;
    for (const button of buttons) {
      button.setAttribute('aria-pressed', button.dataset.pick === date);
    }
    for (const week of view.querySelectorAll('.week')) {
      week.hidden = !week.querySelector('[aria-current="date"]');
      week.querySelector('.jump').hidden = date === today;
      week.querySelector('.meta').hidden = date !== today;
    }
    // Morning metrics belong to the snapshot, never to a preview or a later day.
    for (const section of view.querySelectorAll('[data-snapshot]')) {
      section.hidden = date !== today || date !== section.dataset.snapshot;
    }
  }

  window.coachToday = (date = today) => {
    today = date;
    for (const page of pages) {
      page.querySelector('.recorded').hidden = page.dataset.only > today;
    }
    for (const button of buttons) {
      if (button.dataset.pick === today) button.setAttribute('aria-current', 'date');
      else button.removeAttribute('aria-current');
    }
    select(today);
    sizeTiles();
  };

  for (const button of buttons) {
    button.onclick = () => {
      select(button.dataset.pick);
      const layout = view.querySelector('.layout');
      if (layout.getBoundingClientRect().top < 0) layout.scrollIntoView({block: 'start'});
    };
  }
  for (const back of view.querySelectorAll('.jump')) {
    back.onclick = () => {
      select(today);
      view.querySelector('[aria-current="date"]')?.focus();
    };
  }
  for (const button of view.querySelectorAll('[data-session]')) {
    button.onclick = () => {
      const plan = button.closest('.plan');
      if (button.getAttribute('aria-pressed') === 'true') return;
      const open = plan.querySelector('.action[aria-expanded="true"]');
      if (open) open.click();
      for (const other of plan.querySelectorAll('[data-session]')) {
        other.setAttribute('aria-pressed', String(other === button));
        document.getElementById(other.dataset.session).hidden = other !== button;
      }
    };
  }
  for (const button of view.querySelectorAll('button[aria-controls]')) {
    const panel = document.getElementById(button.getAttribute('aria-controls'));
    button.onclick = () => {
      panel.hidden = !panel.hidden;
      button.setAttribute('aria-expanded', String(!panel.hidden));
      if (button.classList.contains('more')) button.firstChild.textContent = panel.hidden ? 'View all' : 'Show less';
    };
  }

  // Crop the shared illustration around the sun and the rider on narrow screens.
  const crop = new ResizeObserver(entries => {
    for (const {target, contentRect} of entries) {
      if (!contentRect.height) continue;
      const width = Math.min(720, 300 * contentRect.width / contentRect.height);
      target.setAttribute('viewBox', [Math.min(720 - width, 550 - width * .77), 0, width, 300].join(' '));
    }
  });
  for (const art of view.querySelectorAll('.art')) crop.observe(art);
})();
