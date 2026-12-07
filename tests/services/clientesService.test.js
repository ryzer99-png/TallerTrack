import { beforeEach, describe, expect, test } from 'bun:test';
import { installLocalStorage } from '../helpers.js';
import { DEMO_STORAGE_KEY, writeDemoOrders } from '../../js/services/demoStore.js';
import { dedupeEquipmentNames, findReturningClients } from '../../js/services/clientesService.js';

beforeEach(() => {
  installLocalStorage();
  globalThis.window = { __TELERADIO_ENV__: {} };
});

describe('dedupeEquipmentNames', () => {
  test('elimina duplicados por mayúsculas, tildes y espacios conservando la primera variante', () => {
    expect(
      dedupeEquipmentNames([
        'Plancha',
        '  plancha ',
        'Batería',
        'Bateria',
        'TV LED',
        'tv   led',
        '',
        null,
      ])
    ).toEqual(['Plancha', 'Batería', 'TV LED']);
  });
});

describe('findReturningClients (modo demo)', () => {
  test('agrupa equipos únicos por cliente sin repetir variantes', async () => {
    writeDemoOrders([
      {
        id: '1',
        numero_orden: 4395,
        cliente_nombre: 'Yuli moya',
        cliente_telefono: '3244817999',
        tipo_equipo: 'Plancha',
      },
      {
        id: '2',
        numero_orden: 4396,
        cliente_nombre: 'Yuli moya',
        cliente_telefono: '3244817999',
        tipo_equipo: 'plancha',
      },
      {
        id: '3',
        numero_orden: 4397,
        cliente_nombre: 'Yuli moya',
        cliente_telefono: '3244817999',
        tipo_equipo: 'Secador',
      },
    ]);

    const matches = await findReturningClients('Yuli');
    expect(matches).toHaveLength(1);
    expect(matches[0]).toEqual({
      nombre: 'Yuli moya',
      telefono: '3244817999',
      equipos: ['Secador', 'plancha'],
      totalOrdenes: 3,
    });
  });

  test('devuelve vacío si la consulta tiene menos de 3 caracteres', async () => {
    localStorage.setItem(DEMO_STORAGE_KEY, '[]');
    await expect(findReturningClients('Yu')).resolves.toEqual([]);
  });
});
