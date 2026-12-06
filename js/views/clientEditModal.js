import { validateCustomerContact } from '../domain/orden.js';
import { updateOrder } from '../services/ordenesService.js';
import { escapeHtml, showToast } from '../utils.js';

/** Abre el modal rápido para corregir nombre y WhatsApp del cliente en una orden existente. */
export function openClientEditModal(order, onRefreshOrders) {
  const modalRoot = document.getElementById('modal-root');
  if (!modalRoot || !order) return;

  const initialName = String(order.cliente_nombre ?? '').trim();
  const initialPhone = String(order.cliente_telefono ?? '').trim();

  modalRoot.className = 'fixed inset-0 z-50 bg-slate-950/70 flex items-center justify-center p-3 sm:p-4';
  modalRoot.innerHTML = `
    <div class="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-md w-full max-h-[90vh] overflow-y-auto p-5 space-y-4">
      <div class="flex items-center justify-between gap-2">
        <div>
          <h3 class="text-lg sm:text-xl font-black text-slate-900">Editar Cliente · #${escapeHtml(order.numero_orden)}</h3>
          <p class="text-xs sm:text-sm font-semibold text-slate-500">${escapeHtml(order.tipo_equipo)}</p>
        </div>
        <button id="close-client-modal" type="button" class="touch-btn min-w-[44px] px-3 py-1 rounded-lg bg-slate-200 hover:bg-slate-300 font-black" aria-label="Cerrar">✕</button>
      </div>

      <form id="client-edit-form" class="space-y-4" novalidate>
        <div>
          <label for="edit-cliente-nombre" class="block text-xs font-black uppercase tracking-wider text-slate-700 mb-1.5">
            Nombre del Cliente <span class="text-red-600">*</span>
          </label>
          <input
            id="edit-cliente-nombre"
            type="text"
            required
            autocomplete="name"
            value="${escapeHtml(initialName)}"
            placeholder="Ej: Juan Pérez"
            class="w-full min-h-[48px] px-3.5 py-2.5 text-base font-semibold rounded-xl border-2 border-slate-300 bg-slate-50/70 focus:bg-white focus:border-blue-600 focus:ring-2 focus:ring-blue-500/20 focus:outline-none transition-all duration-150"
          />
        </div>

        <div>
          <label for="edit-cliente-telefono" class="block text-xs font-black uppercase tracking-wider text-slate-700 mb-1.5">
            WhatsApp / Teléfono <span class="text-red-600">*</span>
          </label>
          <input
            id="edit-cliente-telefono"
            type="tel"
            inputmode="tel"
            required
            autocomplete="tel"
            value="${escapeHtml(initialPhone)}"
            placeholder="Ej: 3001234567"
            class="w-full min-h-[48px] px-3.5 py-2.5 text-base font-semibold font-mono rounded-xl border-2 border-slate-300 bg-slate-50/70 focus:bg-white focus:border-blue-600 focus:ring-2 focus:ring-blue-500/20 focus:outline-none transition-all duration-150"
          />
        </div>

        <div class="flex gap-2 pt-1">
          <button id="cancel-client-modal" type="button" class="touch-btn flex-1 py-3 px-4 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 font-bold text-sm">
            Cancelar
          </button>
          <button id="save-client-btn" type="submit" class="touch-btn flex-1 py-3 px-4 rounded-xl bg-blue-700 hover:bg-blue-800 text-white font-black text-sm shadow-sm disabled:opacity-60">
            Guardar Cambios
          </button>
        </div>
      </form>
    </div>
  `;

  const closeModal = () => {
    modalRoot.removeEventListener('click', onBackdropClick);
    modalRoot.className = 'fixed inset-0 z-50 hidden';
    modalRoot.innerHTML = '';
  };

  const onBackdropClick = (e) => {
    if (e.target === modalRoot) closeModal();
  };
  modalRoot.addEventListener('click', onBackdropClick);

  const nameInput = modalRoot.querySelector('#edit-cliente-nombre');
  const phoneInput = modalRoot.querySelector('#edit-cliente-telefono');
  const saveBtn = modalRoot.querySelector('#save-client-btn');

  nameInput.focus();
  nameInput.select();

  modalRoot.querySelector('#close-client-modal').addEventListener('click', closeModal);
  modalRoot.querySelector('#cancel-client-modal').addEventListener('click', closeModal);

  modalRoot.querySelector('#client-edit-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const validation = validateCustomerContact({
      cliente_nombre: nameInput.value,
      cliente_telefono: phoneInput.value,
    });

    if (!validation.ok) {
      showToast(validation.errors[validation.firstField], 'error');
      (validation.firstField === 'cliente_nombre' ? nameInput : phoneInput).focus();
      return;
    }

    if (
      validation.data.cliente_nombre === initialName &&
      validation.data.cliente_telefono === initialPhone
    ) {
      closeModal();
      return;
    }

    saveBtn.disabled = true;
    saveBtn.textContent = 'Guardando...';
    try {
      await updateOrder(order.id, validation.data);
      showToast('Datos del cliente actualizados');
      closeModal();
      await onRefreshOrders?.();
    } catch (err) {
      showToast(`Error al actualizar: ${err.message}`, 'error');
      saveBtn.disabled = false;
      saveBtn.textContent = 'Guardar Cambios';
    }
  });
}
