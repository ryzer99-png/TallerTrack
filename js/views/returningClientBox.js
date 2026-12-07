import { findReturningClients } from '../services/clientesService.js';
import { escapeHtml, showToast } from '../utils.js';

/** Conecta la búsqueda debounced de clientes frecuentes al escribir nombre o teléfono. */
export function bindReturningClientLookup({
  container,
  clientNameInput,
  clientPhoneInput,
  lookupClients = findReturningClients,
}) {
  const returningBox = container.querySelector('#returning-client-suggestions');
  let timer = null;
  let requestSeq = 0;

  function clearBox() {
    clearTimeout(timer);
    requestSeq += 1;
    returningBox.classList.add('hidden');
    returningBox.innerHTML = '';
  }

  function scheduleLookup(rawValue) {
    clearTimeout(timer);
    const val = String(rawValue || '').trim();
    if (val.length < 3) return clearBox();

    timer = setTimeout(async () => {
      const seq = ++requestSeq;
      try {
        const matches = await lookupClients(val);
        if (seq !== requestSeq || !returningBox.isConnected) return;
        if (!matches.length) return clearBox();

        returningBox.classList.remove('hidden');
        returningBox.innerHTML = `
          <div class="flex items-center justify-between gap-2">
            <span class="text-[11px] font-extrabold uppercase tracking-wider text-blue-800">Clientes registrados (1 toque para autocompletar)</span>
            <button id="close-returning-box" type="button" class="min-w-[44px] min-h-[44px] flex items-center justify-center text-sm font-bold text-slate-500 hover:text-slate-800" aria-label="Cerrar sugerencias">✕</button>
          </div>
          <div class="flex flex-col gap-2">
            ${matches.map((c, idx) => `
              <button
                type="button"
                data-pick-client="${idx}"
                class="w-full text-left flex items-center justify-between gap-3 p-2.5 rounded-xl border border-slate-200 bg-slate-50/80 hover:border-blue-400 hover:bg-blue-50/70 transition-colors min-h-[44px]"
              >
                <div class="min-w-0 flex-1">
                  <span class="font-bold text-sm text-slate-900 block truncate">${escapeHtml(c.nombre)}</span>
                  <span class="font-mono text-xs text-slate-600 block">${escapeHtml(c.telefono)} · ${c.totalOrdenes} servicio(s)</span>
                  ${c.equipos.length > 0 ? `<span class="text-[11px] font-medium text-slate-500 block truncate">Historial: ${escapeHtml(c.equipos.slice(0, 3).join(', '))}</span>` : ''}
                </div>
                <span class="shrink-0 px-2.5 py-1 rounded-lg bg-blue-100 text-blue-800 text-xs font-bold">Usar</span>
              </button>`).join('')}
          </div>
        `;

        returningBox.querySelector('#close-returning-box')?.addEventListener('click', clearBox);
        returningBox.querySelectorAll('[data-pick-client]').forEach((btn) =>
          btn.addEventListener('click', () => {
            const picked = matches[Number(btn.dataset.pickClient)];
            if (!picked) return;
            clientNameInput.value = picked.nombre;
            clientPhoneInput.value = picked.telefono;
            clearBox();
            showToast(`Cliente "${picked.nombre}" cargado`);
          })
        );
      } catch {
        if (seq === requestSeq) clearBox();
      }
    }, 240);
  }

  clientNameInput.addEventListener('input', (e) => scheduleLookup(e.target.value));
  clientPhoneInput.addEventListener('input', (e) => scheduleLookup(e.target.value));

  return { clearBox };
}
