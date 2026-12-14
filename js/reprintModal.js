import { updateOrder } from './services/ordenesService.js';
import { escapeHtml, showToast } from './utils.js';

/**
 * Abre un diálogo de confirmación antes de reenviar una orden a la cola de impresión,
 * protegiendo contra toques o clics accidentales.
 */
export function openReprintConfirmModal(order, { onConfirmed } = {}) {
  const modalRoot = document.getElementById('modal-root');
  if (!modalRoot) return;

  modalRoot.className = 'fixed inset-0 z-50 bg-slate-950/70 flex items-center justify-center p-3 sm:p-4';
  modalRoot.innerHTML = `
    <div class="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-md w-full p-5 sm:p-6 space-y-4">
      <div class="flex items-start justify-between gap-3">
        <div>
          <span class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-bold bg-blue-100 text-blue-800 border border-blue-300 mb-1.5">
            Confirmar Reimpresión
          </span>
          <h3 class="text-lg font-extrabold text-slate-900">
            ¿Reimprimir etiqueta de la orden #${escapeHtml(order.numero_orden)}?
          </h3>
          <p class="text-sm text-slate-600 mt-0.5">
            ${escapeHtml(order.cliente_nombre)} — ${escapeHtml(order.tipo_equipo)}
          </p>
        </div>
        <button
          type="button"
          data-action="close-reprint-modal"
          class="touch-btn min-w-[44px] min-h-[44px] text-slate-500 hover:text-slate-800 bg-slate-100 hover:bg-slate-200 rounded-lg font-bold text-lg px-2 leading-none flex items-center justify-center"
          aria-label="Cerrar"
        >✕</button>
      </div>

      <p class="text-xs text-slate-600 bg-slate-50 border border-slate-200 rounded-xl px-3 py-2.5">
        Se volverá a imprimir una etiqueta de <strong>70×35 mm</strong> en la impresora Honeywell conectada al servicio local.
      </p>

      <div class="flex gap-2 justify-end pt-1">
        <button
          type="button"
          data-action="close-reprint-modal"
          class="min-h-[44px] px-4 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 font-semibold text-sm transition-colors"
        >
          Cancelar
        </button>
        <button
          type="button"
          id="btn-confirm-reprint"
          class="min-h-[44px] px-5 rounded-xl bg-blue-700 hover:bg-blue-800 text-white font-bold text-sm shadow-sm transition-colors"
        >
          🖨️ Sí, reimprimir
        </button>
      </div>
    </div>
  `;

  const closeModal = () => {
    document.removeEventListener('keydown', onKeyDown);
    modalRoot.removeEventListener('click', onBackdropClick);
    modalRoot.className = 'fixed inset-0 z-50 hidden';
    modalRoot.innerHTML = '';
  };

  const onBackdropClick = (e) => {
    if (e.target === modalRoot) closeModal();
  };

  const onKeyDown = (e) => {
    if (e.key === 'Escape') closeModal();
  };

  modalRoot.querySelectorAll('[data-action="close-reprint-modal"]').forEach((btn) => {
    btn.addEventListener('click', closeModal);
  });
  modalRoot.addEventListener('click', onBackdropClick);
  document.addEventListener('keydown', onKeyDown);

  const confirmBtn = modalRoot.querySelector('#btn-confirm-reprint');
  confirmBtn?.addEventListener('click', async () => {
    confirmBtn.disabled = true;
    confirmBtn.textContent = 'Enviando...';
    try {
      await updateOrder(order.id, { impresa: false });
      closeModal();
      showToast(`Etiqueta #${order.numero_orden} enviada a la impresora`);
      await onConfirmed?.();
    } catch (err) {
      showToast(`Error al reimprimir: ${err.message}`, 'error');
      confirmBtn.disabled = false;
      confirmBtn.textContent = '🖨️ Sí, reimprimir';
    }
  });
}
