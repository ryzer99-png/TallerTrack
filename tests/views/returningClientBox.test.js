import { beforeEach, describe, expect, test } from 'bun:test';
import '../helpers.js';
import { bindReturningClientLookup } from '../../js/views/returningClientBox.js';

function createFakeInput(initialValue = '') {
  const listeners = new Map();
  return {
    value: initialValue,
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    emitInput(nextValue) {
      this.value = nextValue;
      for (const fn of listeners.get('input') || []) {
        fn({ target: this });
      }
    },
  };
}

function createFakeButton(dataset = {}) {
  const listeners = new Map();
  return {
    dataset,
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    click() {
      for (const fn of listeners.get('click') || []) {
        fn({ currentTarget: this, target: this });
      }
    },
  };
}

function createFakeReturningBox() {
  let html = '';
  let closeBtn = null;
  let clientBtns = [];

  const classSet = new Set(['hidden']);

  return {
    isConnected: true,
    classList: {
      add: (...cls) => cls.forEach((c) => classSet.add(c)),
      remove: (...cls) => cls.forEach((c) => classSet.delete(c)),
      contains: (c) => classSet.has(c),
    },
    get innerHTML() {
      return html;
    },
    set innerHTML(nextHtml) {
      html = String(nextHtml);
      closeBtn = html.includes('id="close-returning-box"') ? createFakeButton() : null;
      clientBtns = Array.from(html.matchAll(/data-pick-client="(\d+)"/g)).map((m) =>
        createFakeButton({ pickClient: m[1] })
      );
    },
    querySelector(selector) {
      if (selector === '#close-returning-box') return closeBtn;
      return null;
    },
    querySelectorAll(selector) {
      if (selector === '[data-pick-client]') return clientBtns;
      return [];
    },
  };
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

beforeEach(() => {
  globalThis.document = { getElementById: () => null };
});

describe('bindReturningClientLookup', () => {
  test('autocompleta solo nombre y teléfono sin sobrescribir el equipo ingresado', async () => {
    const returningBox = createFakeReturningBox();
    const container = {
      querySelector: (sel) => (sel === '#returning-client-suggestions' ? returningBox : null),
    };
    const clientNameInput = createFakeInput();
    const clientPhoneInput = createFakeInput();
    const eqInput = createFakeInput('Secador Gama');

    bindReturningClientLookup({
      container,
      clientNameInput,
      clientPhoneInput,
      lookupClients: async () => [
        {
          nombre: 'Yuli moya',
          telefono: '3244817999',
          equipos: ['Plancha', 'Licuadora'],
          totalOrdenes: 2,
        },
      ],
    });

    clientNameInput.emitInput('Yuli');
    await wait(270);

    expect(returningBox.classList.contains('hidden')).toBe(false);
    expect(returningBox.innerHTML).not.toContain('data-pick-client-eq');
    expect(returningBox.innerHTML).toContain('Historial: Plancha, Licuadora');

    const pickButtons = returningBox.querySelectorAll('[data-pick-client]');
    expect(pickButtons).toHaveLength(1);
    pickButtons[0].click();

    expect(clientNameInput.value).toBe('Yuli moya');
    expect(clientPhoneInput.value).toBe('3244817999');
    expect(eqInput.value).toBe('Secador Gama');
    expect(returningBox.classList.contains('hidden')).toBe(true);
    expect(returningBox.innerHTML).toBe('');
  });

  test('clearBox invalida búsquedas en vuelo para que no reabran sugerencias viejas', async () => {
    const returningBox = createFakeReturningBox();
    const container = {
      querySelector: (sel) => (sel === '#returning-client-suggestions' ? returningBox : null),
    };
    const clientNameInput = createFakeInput();
    const clientPhoneInput = createFakeInput();

    let resolveLookup;
    const { clearBox } = bindReturningClientLookup({
      container,
      clientNameInput,
      clientPhoneInput,
      lookupClients: () =>
        new Promise((resolve) => {
          resolveLookup = resolve;
        }),
    });

    clientNameInput.emitInput('Carlos');
    await wait(270);

    clearBox();
    resolveLookup?.([
      { nombre: 'Carlos Mendoza', telefono: '3004567890', equipos: ['TV'], totalOrdenes: 1 },
    ]);
    await wait(10);

    expect(returningBox.classList.contains('hidden')).toBe(true);
    expect(returningBox.innerHTML).toBe('');
  });
});
