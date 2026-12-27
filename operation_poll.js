/* Update operation progress without navigating or replacing forms in the page. */
(() => {
  const monitor = document.querySelector('[data-operation-monitor]');
  if (!monitor || monitor.dataset.polling) return;
  monitor.dataset.polling = 'true';
  function updateDownloads(downloads) {
    const jobs = new Map(downloads.map(job => [job.id, job]));
    for (const row of document.querySelectorAll('[data-job-row]')) {
      const job = jobs.get(row.dataset.jobRow);
      if (!job) continue;
      row.cells[1].textContent = job.status;
      row.cells[2].textContent = job.stage;
      row.cells[3].textContent = job.error || '—';
    }
    for (const label of document.querySelectorAll('[data-download]')) {
      const job = jobs.get(label.dataset.download);
      if (!job) {
        label.textContent = 'Status unavailable. Refresh to check the installation.';
        continue;
      }
      const done = job.status === 'completed';
      const retry = ['failed', 'interrupted', 'cancelled'].includes(job.status);
      label.textContent = done ? 'Installed' : [job.status, job.error || job.stage].filter(Boolean).join(' · ');
      const button = (label.closest('form') || label.closest('tr')).querySelector('form[action$="/install"] button[type="submit"]');
      if (button) {
        button.disabled = !retry;
        button.textContent = done ? 'Installed' : retry ? 'Retry download' : job.status;
      }
    }
  }
  const endpoint = monitor.dataset.operationMonitor;
  let timer;
  async function poll() {
    if (document.hidden) {
      timer = setTimeout(poll, 5000);
      return;
    }
    try {
      const response = await fetch(endpoint, {cache: 'no-store', credentials: 'same-origin'});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const state = await response.json();
      const progress = document.getElementById('engine-progress');
      if (progress && state.engineProgress) {
        const next = new DOMParser().parseFromString(state.engineProgress, 'text/html').getElementById('engine-progress');
        if (next) progress.replaceChildren(...next.childNodes);
        if (!state.active) {
          const page = await fetch('/models?tab=system', {cache: 'no-store'});
          const engine = new DOMParser().parseFromString(await page.text(), 'text/html').getElementById('engine');
          if (engine) document.getElementById('engine').replaceWith(engine);
        }
      }
      if (state.downloads) updateDownloads(state.downloads);
      monitor.replaceChildren(document.createTextNode(state.message || 'Checking operation status…'));
      if (state.active) {
        timer = setTimeout(poll, 5000);
      } else {
        const link = document.createElement('a');
        link.href = window.location.href;
        link.textContent = 'Show updated results';
        monitor.append(document.createTextNode(' · '), link);
      }
    } catch (error) {
      monitor.textContent = 'Status unavailable; retrying…';
      timer = setTimeout(poll, 10000);
    }
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && timer) {
      clearTimeout(timer);
      timer = setTimeout(poll, 0);
    }
  });
  poll();
})();

/* Find Models tabs keep their forms in place while changing the visible role. */
(() => {
  const tabs = [...document.querySelectorAll('[data-tab-target]')];
  if (!tabs.length) return;
  const root = document.documentElement;
  const allowed = tabs.map(tab => tab.dataset.tabTarget);
  function activate(which) {
    if (!allowed.includes(which)) which = 'system';
    root.dataset.modelTab = which;
    try { sessionStorage.setItem('model-tab', which); } catch (_) {}
    tabs.forEach(tab => {
      const selected = tab.dataset.tabTarget === which;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
    });
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => activate(tab.dataset.tabTarget));
    tab.addEventListener('keydown', event => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 :
        (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
      activate(tabs[next].dataset.tabTarget);
      tabs[next].focus();
    });
  });
  let saved = '';
  try { saved = sessionStorage.getItem('model-tab') || ''; } catch (_) {}
  activate(new URLSearchParams(location.search).get('tab') || saved || 'system');
  const recent = [...document.querySelectorAll('[data-recent-target]')];
  function selectRecent(which) {
    root.dataset.recentTab = which;
    recent.forEach(tab => tab.setAttribute('aria-selected', String(tab.dataset.recentTarget === which)));
  }
  recent.forEach(tab => tab.addEventListener('click', () => selectRecent(tab.dataset.recentTarget)));
  selectRecent('all');
})();

/* Switch task profiles without replacing their model tables and forms. */
(() => {
  const root = document.querySelector('.profile-tabs-card');
  if (!root) return;
  const tabs = [...root.querySelectorAll('[data-profile-tab]')];
  const panels = [...root.querySelectorAll('.profile-panel')];
  function select(tab, focus = false) {
    try { sessionStorage.setItem('profile-tab', tab.dataset.profileTab); } catch (_) {}
    tabs.forEach(item => {
      const selected = item === tab;
      item.setAttribute('aria-selected', String(selected));
      item.tabIndex = selected ? 0 : -1;
    });
    panels.forEach(panel => {
      panel.hidden = panel.id !== 'profile-panel-' + tab.dataset.profileTab;
    });
    if (focus) tab.focus();
  }
  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => select(tab));
    tab.addEventListener('keydown', event => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 :
        (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
      select(tabs[next], true);
    });
  });
  let saved = '';
  try { saved = sessionStorage.getItem('profile-tab') || ''; } catch (_) {}
  if (tabs.length) select(tabs.find(tab => tab.dataset.profileTab === saved) ||
                          tabs.find(tab => tab.getAttribute('aria-selected') === 'true') || tabs[0]);
})();

/* Keep the hero honest while a selected model loads, exits, or becomes ready. */
(() => {
  const badge = document.querySelector('[data-workload-badge]');
  if (!badge) return;
  const label = document.querySelector('[data-workload-label]');
  const detail = document.querySelector('[data-workload-detail]');
  const labels = {ready: 'Ready to use', loading: 'Loading model', failed: 'Model failed',
                  idle: 'No active workload', unavailable: 'Status unavailable'};
  document.querySelectorAll('[data-copy-field]').forEach(field => {
    field.addEventListener('focus', () => field.select());
    field.addEventListener('click', () => field.select());
  });
  async function pollWorkload() {
    if (document.hidden) {
      setTimeout(pollWorkload, 5000);
      return;
    }
    let state = 'unavailable';
    let next = 10000;
    try {
      const response = await fetch('/workload/status', {cache: 'no-store', credentials: 'same-origin'});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const result = await response.json();
      state = result.state in labels ? result.state : 'unavailable';
      badge.textContent = labels[state];
      label.textContent = result.label || 'No model running';
      detail.textContent = result.detail || '';
      if (state === 'loading') next = 3000;
    } catch (error) {
      badge.textContent = labels.unavailable;
      detail.textContent = 'Could not check model readiness; retrying…';
    }
    badge.classList.toggle('is-ready', state === 'ready');
    badge.classList.toggle('is-failed', state === 'failed');
    setTimeout(pollWorkload, next);
  }
  pollWorkload();
})();

/* Shared live queue on the main page and Task Profiles. */
(() => {
  const root = document.querySelector('[data-live-queue]');
  if (!root) return;
  const body = root.querySelector('[data-queue-rows]');
  const error = root.querySelector('[data-queue-error]');
  let previous = '';
  const columns = (row, values) => values.forEach(value => {
    const cell = document.createElement('td');
    cell.textContent = value == null ? '—' : String(value);
    row.append(cell);
  });
  async function refresh(schedule = true) {
    if (!document.hidden) {
      try {
        const response = await fetch('/profiles/queue', {cache: 'no-store', credentials: 'same-origin'});
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        error.textContent = data.error || '';
        const snapshot = JSON.stringify(data.jobs);
        if (snapshot === previous) {
          if (schedule) setTimeout(refresh, 3000);
          return;
        }
        previous = snapshot;
        const rows = data.jobs.map(item => {
          const row = document.createElement('tr');
          columns(row, [item.created_at, item.source, item.name, item.status, item.stage, item.position]);
          const action = document.createElement('td');
          if (['queued', 'running'].includes(item.status)) {
            const form = document.createElement('form');
            form.method = 'post';
            form.action = '/profiles/cancel';
            for (const [key, value] of Object.entries({token: root.dataset.csrf, source: item.source, id: item.id})) {
              const hidden = document.createElement('input');
              hidden.type = 'hidden'; hidden.name = key; hidden.value = value;
              form.append(hidden);
            }
            const button = document.createElement('button');
            button.type = 'submit'; button.textContent = 'Cancel';
            form.append(button);
            form.addEventListener('submit', async event => {
              event.preventDefault();
              button.disabled = true;
              button.textContent = 'Requesting cancellation…';
              try {
                const reply = await fetch(form.action, {method: 'POST', body: new URLSearchParams(new FormData(form)),
                                                         credentials: 'same-origin', redirect: 'manual'});
                if (reply.status !== 303 && reply.type !== 'opaqueredirect') throw new Error(`HTTP ${reply.status}`);
                error.textContent = 'Cancellation requested.';
                await refresh(false);
              } catch (_) {
                error.textContent = 'Could not cancel this job. Refresh and try again.';
                button.disabled = false;
                button.textContent = 'Cancel';
              }
            });
            action.append(form);
          } else {
            action.textContent = item.status === 'cancel_requested' ? 'Cancellation requested' : 'Finishing';
          }
          row.append(action);
          return row;
        });
        if (!rows.length) {
          const empty = document.createElement('tr');
          const cell = document.createElement('td');
          cell.colSpan = 7;
          cell.textContent = 'No jobs are running or queued.';
          empty.append(cell); rows.push(empty);
        }
        body.replaceChildren(...rows);
      } catch (_) {
        error.textContent = 'Live queue status is temporarily unavailable.';
      }
    }
    if (schedule) setTimeout(refresh, 3000);
  }
  refresh();
})();

/* Recent task and model download history, including expandable failures. */
(() => {
  const root = document.querySelector('[data-recent-jobs]');
  if (!root) return;
  const body = root.querySelector('[data-recent-rows]');
  let previous = '';
  async function refresh() {
    if (!document.hidden) {
      try {
        const response = await fetch('/profiles/recent', {cache: 'no-store', credentials: 'same-origin'});
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        const snapshot = JSON.stringify(data.jobs);
        if (snapshot !== previous) {
          previous = snapshot;
          const open = new Set([...body.querySelectorAll('tr[data-recent-id]')]
            .filter(row => row.querySelector('details[open]')).map(row => row.dataset.recentId));
          const rows = data.jobs.map(item => {
            const row = document.createElement('tr');
            row.dataset.recentId = item.id;
            for (const value of [item.created_at, item.source, item.name]) {
              const cell = document.createElement('td'); cell.textContent = value || '—'; row.append(cell);
            }
            const status = document.createElement('td');
            if (item.status === 'failed') {
              const details = document.createElement('details');
              details.open = open.has(item.id);
              const summary = document.createElement('summary'); summary.textContent = 'Failed'; details.append(summary);
              const reason = document.createElement('p');
              reason.textContent = 'Reason: ' + (item.error || 'No error detail was recorded for this job.');
              details.append(reason);
              for (const [key, label] of [['source_url', 'Model source'], ['download_url', 'Attempted download URL']]) {
                const value = item[key];
                if (!value) continue;
                try {
                  const url = new URL(value);
                  if (url.protocol !== 'https:' || !['huggingface.co', 'civitai.com'].includes(url.hostname)) continue;
                  const line = document.createElement('p');
                  line.textContent = label + ': ';
                  const link = document.createElement('a'); link.href = url.href; link.textContent = url.href;
                  link.target = '_blank'; link.rel = 'noopener noreferrer'; line.append(link); details.append(line);
                } catch (_) {}
              }
              if (item.filename) {
                const file = document.createElement('p'); file.textContent = 'File: ' + item.filename; details.append(file);
              }
              status.append(details);
            } else status.textContent = item.status;
            row.append(status);
            const stage = document.createElement('td'); stage.textContent = item.stage || '—'; row.append(stage);
            return row;
          });
          if (!rows.length) {
            const row = document.createElement('tr'); const cell = document.createElement('td');
            cell.colSpan = 5; cell.textContent = 'No recent jobs.'; row.append(cell); rows.push(row);
          }
          body.replaceChildren(...rows);
        }
      } catch (_) {
        // Keep the last successful history visible during a transient read failure.
      }
    }
    setTimeout(refresh, 5000);
  }
  refresh();
})();

// A language search finishes separately from downloads. Replace only its result area.
(() => {
  if (!document.getElementById('tab-language') || document.documentElement.dataset.searchBound) return;
  document.documentElement.dataset.searchBound = 'true';
  document.addEventListener('submit', event => {
    const form = event.target;
    if (!form.matches('form[action$="/search"], form[action="/models/refresh"]')) return;
    const button = form.querySelector('button[type="submit"]');
    if (button) button.textContent = 'Searching…';
  });
  for (const id of ['specific-search', 'catalog-results']) {
    const area = document.getElementById(id);
    const status = area?.querySelector('[data-search-state="running"]');
    if (!status) continue;
    async function update() {
      try {
        const response = await fetch('/operations/status?scope=models', {cache: 'no-store'});
        if (!response.ok) throw new Error();
        const state = await response.json();
        if (state.searchRunning) return setTimeout(update, 2000);
        const page = await fetch(location.href, {cache: 'no-store'});
        if (!page.ok) throw new Error();
        const next = new DOMParser().parseFromString(await page.text(), 'text/html').getElementById(id);
        if (!next) throw new Error();
        if (next.querySelector('[data-search-state="running"]')) return setTimeout(update, 2500);
        const table = area.querySelector('[data-search-state]');
        table.replaceWith(next.querySelector('[data-search-state]'));
        area.querySelector('.scroll').replaceWith(next.querySelector('.scroll'));
        area.querySelector('nav[aria-label="Search result pages"]')?.remove();
        const pager = next.querySelector('nav[aria-label="Search result pages"]');
        if (pager) area.querySelector('.scroll').after(pager);
      } catch {
        status.textContent = 'Could not refresh results. Reload to retry.';
      }
    }
    setTimeout(update, 1500);
  }
})();

document.querySelectorAll('.adapter-list').forEach(list => {
  const base = list.closest('form').elements.namedItem(list.dataset.base);
  function refresh() {
    let count = 0;
    for (const row of list.querySelectorAll('[data-matches]')) {
      const match = JSON.parse(row.dataset.matches)[base?.value] || 'Choose a base model';
      const toggle = row.querySelector('input[type=checkbox]');
      const incompatible = !base || match.startsWith('Mismatch');
      toggle.disabled = incompatible && !toggle.checked;
      toggle.setCustomValidity(incompatible && toggle.checked ? 'Disable this adapter or change the base model.' : '');
      if (toggle.checked) count++;
      if (toggle.checked && incompatible) list.open = true;
      row.toggleAttribute('data-warning', !match.startsWith('Likely'));
      row.querySelector('small').textContent = match;
    }
    list.querySelector('summary').textContent = 'LoRA adapters · ' + count + ' enabled';
  }
  list.querySelectorAll('[data-pair-base]').forEach(button => {
    button.addEventListener('click', () => {
      if (!base) return;
      base.value = button.dataset.pairBase;
      const toggle = button.closest('.adapter-row').querySelector('input[type=checkbox]');
      toggle.checked = true;
      base.dispatchEvent(new Event('change', {bubbles: true}));
      toggle.focus();
    });
  });
  base?.addEventListener('change', refresh);
  list.addEventListener('change', refresh);
  refresh();
});
