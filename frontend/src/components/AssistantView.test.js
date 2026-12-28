import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { Simulate } from 'react-dom/test-utils';
import AssistantView from './AssistantView';
import { assistantApi } from '../api/client';

jest.mock('../api/client', () => ({ assistantApi: {
  hints: jest.fn(), chat: jest.fn(), execute: jest.fn(),
} }));

let container, root;
const button = label => [...container.querySelectorAll('button')].find(b => b.textContent === label);
const card = id => ({
  reply: 'Проверь изменения.',
  pending_action: {
    action_token: `token-${id}`, tool_name: 'update_event',
    preview: { title: `Обновить событие #${id}`, lines: [`Микрополь · 0${id}.01.2027 19:00`] },
  },
});

async function send(value) {
  await act(async () => Simulate.change(container.querySelector('textarea'), { target: { value } }));
  await act(async () => container.querySelector('[aria-label="Отправить"]').click());
}

beforeEach(async () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  assistantApi.hints.mockResolvedValue([]);
  await act(async () => root.render(<AssistantView userId={42} username="admin" />));
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  jest.resetAllMocks();
});

test('short replies only point to a real pending card and cannot confirm it', async () => {
  assistantApi.chat.mockResolvedValueOnce({ reply: 'Перенести на полчаса?' })
    .mockResolvedValueOnce(card(1)).mockResolvedValueOnce({ reply: 'Что перенести?' });
  await send('Сдвинь репетицию');
  expect(button('Выполнить')).toBeUndefined();
  await send('газ');
  expect(button('Выполнить')).toBeDefined();
  await send('делай!');
  await send('да');
  expect(assistantApi.chat).toHaveBeenCalledTimes(2);
  expect(container.querySelectorAll('.action-preview')).toHaveLength(1);
  expect(container.querySelector('[role=status]').textContent).toContain('Выполнить');
  await act(async () => button('Отмена').click());
  expect(container.querySelector('[role=status]')).toBeNull();
  await send('делай');
  expect(assistantApi.chat).toHaveBeenCalledTimes(3);
  expect(assistantApi.execute).not.toHaveBeenCalled();
});

const lines = [1, 2, 3, 4, 5].map(i => `Микрополь · 0${i}.01.2027 · 19:00–23:00 → 19:30–23:30`);
const batch = {
  reply: 'Проверь список.',
  pending_action: {
    action_token: 'batch-token', tool_name: 'update_events',
    preview: { title: 'Изменить события (5)', lines },
  },
};

test('five rehearsals have one review, one execute and no automatic second card', async () => {
  assistantApi.chat.mockResolvedValueOnce(batch);
  assistantApi.execute.mockResolvedValue({ success: true, result: {
    updated: 5, events: lines.map(label => ({ label, status: 'updated' })),
  } });
  await send('Сдвинь все репетиции Микрополя на полчаса');
  expect(container.querySelectorAll('.action-preview')).toHaveLength(1);
  expect([...container.querySelectorAll('.action-preview li')].map(e => e.textContent)).toEqual(lines);
  await send('газ');
  expect(assistantApi.execute).not.toHaveBeenCalled();
  await act(async () => button('Выполнить').click());
  expect(assistantApi.execute).toHaveBeenCalledTimes(1);
  expect(assistantApi.execute).toHaveBeenCalledWith({ userId: 42, actionToken: 'batch-token' });
  expect(assistantApi.chat).toHaveBeenCalledTimes(1);
  expect(button('Выполнить')).toBeUndefined();
  expect(container.textContent).toContain('Обновлено событий: 5 из 5');
  assistantApi.chat.mockResolvedValueOnce({ reply: 'Готово' });
  await send('Какие даты поменяли?');
  const { history } = assistantApi.chat.mock.calls[1][0];
  const done = history.find(m => m.content.startsWith('[Выполнено:'));
  lines.forEach(line => expect(done.content).toContain(line));
  expect(JSON.stringify(history)).not.toContain('batch-token');
});

test('partial calendar result names each unresolved date and never starts another request', async () => {
  assistantApi.chat.mockResolvedValueOnce(batch);
  assistantApi.execute.mockResolvedValue({ success: false, result: {
    updated: 2, events: ['updated', 'conflict', 'uncertain', 'failed', 'updated']
      .map((status, i) => ({ status, label: lines[i] })),
  } });
  await send('Перенеси все репетиции');
  await act(async () => button('Выполнить').click());
  expect(button('Выполнено частично').disabled).toBe(true);
  expect(container.textContent).toContain('Обновлено событий: 2 из 5');
  expect(container.textContent).toContain(lines[1] + ' — пропущено');
  expect(container.textContent).toContain(lines[2] + ' — результат неизвестен');
  expect(container.textContent).toContain(lines[3] + ' — Google отклонил');
  expect(assistantApi.execute).toHaveBeenCalledTimes(1);
  expect(assistantApi.chat).toHaveBeenCalledTimes(1);
});

test('cancel discards the entire list', async () => {
  assistantApi.chat.mockResolvedValueOnce(batch);
  await send('Перенеси все репетиции');
  await act(async () => button('Отмена').click());
  expect(button('Отменено').disabled).toBe(true);
  expect(assistantApi.execute).not.toHaveBeenCalled();
});
