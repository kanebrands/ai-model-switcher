/* Update operation progress without navigating or replacing forms in the page. */
(() => {
  const monitor = document.querySelector('[data-operation-monitor]');
  if (!monitor) return;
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
