/* Poll the active engine without reloading model controls. */
(() => {
  const model = document.querySelector('[data-model-selector]');
  const engine = document.querySelector('[data-engine-selector]');
  const engineNote = document.querySelector('[data-engine-note]');
  if (model && engine && engineNote) {
    const labels = {llama_cpp: 'llama.cpp', strata: 'Strata', vllm: 'vLLM'};
    function updateEngineChoices() {
      const selected = model.selectedOptions[0];
      if (!selected) return;
      const names = (selected.dataset.engines || '').split(',').filter(Boolean);
      const current = selected.dataset.currentEngine;
      engine.replaceChildren(...names.map(name => {
        const option = document.createElement('option');
        option.value = name;
        option.textContent = labels[name] || name;
        option.selected = name === current;
        return option;
      }));
      engine.disabled = names.length < 2;
      const link = engineNote.querySelector('a');
      engineNote.textContent = selected.dataset.engineNote || '';
      if (link) {
        engineNote.append(' ');
        engineNote.append(link);
      }
    }
    model.addEventListener('change', updateEngineChoices);
    updateEngineChoices();
  }
  const panel = document.querySelector('[data-engine-metrics]');
  if (!panel) return;
  const status = panel.querySelector('[data-engine-status]');
  const values = panel.querySelector('[data-engine-values]');
  const initial = panel.querySelector('h2').textContent.startsWith('Strata') ? 'strata' : 'llama_cpp';
  const percent = new Set(['strata:last_hit_rate', 'strata:gpu_util', 'vllm:kv_cache_usage_perc']);
  async function poll() {
    if (!document.hidden) {
      try {
        const response = await fetch('/engine/metrics', {cache: 'no-store', credentials: 'same-origin'});
        if (!response.ok) throw new Error('Metrics request failed');
        const data = await response.json();
        if (data.engine !== initial) {
          panel.hidden = true;
          return;
        }
        status.textContent = data.status;
        values.replaceChildren();
        Object.entries(data.metrics || {}).forEach(([name, item]) => {
          const card = document.createElement('div');
          card.className = 'engine-metric';
          const label = document.createElement('span');
          label.textContent = item.label;
          const value = document.createElement('strong');
          const number = Number(item.value);
          value.textContent = Number.isFinite(number)
            ? (percent.has(name) ? `${(number <= 1 ? number * 100 : number).toFixed(1)}%`
              : name.endsWith('ram_used_bytes') ? `${(number / 1073741824).toFixed(2)} GiB`
              : new Intl.NumberFormat(undefined, {maximumFractionDigits: 1}).format(number)) : '—';
          card.append(label, value);
          values.append(card);
        });
      } catch (_) {
        status.textContent = 'Engine metrics are temporarily unavailable.';
      }
    }
    setTimeout(poll, 5000);
  }
  poll();
})();
