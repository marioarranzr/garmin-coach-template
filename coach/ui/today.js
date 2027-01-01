(() => {
  const view = document.getElementById('today');
  const pages = view.querySelectorAll('[data-only]');
  const buttons = view.querySelectorAll('[data-pick]');
  let today;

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
      const upcoming = button.dataset.pick > today;
      const empty = button.querySelector('.log .empty-log');
      if (empty) {
        const label = upcoming ? 'Upcoming' : 'No activities recorded';
        empty.textContent = label;
        button.dataset.done = button.dataset.done.replace(/(Upcoming|No activities recorded)$/, label);
        if (view.classList.contains('show-done')) button.setAttribute('aria-label', button.dataset.done);
      }
      if (button.dataset.pick === today) button.setAttribute('aria-current', 'date');
      else button.removeAttribute('aria-current');
    }
    select(today);
  };

  for (const mode of view.querySelectorAll('[data-mode]')) {
    mode.onclick = () => {
      const done = mode.dataset.mode === 'done';
      view.classList.toggle('show-done', done);
      for (const other of view.querySelectorAll('[data-mode]')) {
        other.setAttribute('aria-pressed', other.dataset.mode === mode.dataset.mode);
      }
      for (const button of buttons) {
        button.setAttribute('aria-label', done ? button.dataset.done : button.dataset.plan);
      }
    };
  }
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
