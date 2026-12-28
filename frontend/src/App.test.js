import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { Simulate } from 'react-dom/test-utils';
import App from './App';
import client, { assistantApi, DATA_CHANGED_EVENT } from './api/client';

jest.mock('./api/client', () => ({ __esModule: true, default: { get: jest.fn() }, DATA_CHANGED_EVENT: 'foshoo:data-changed',
  assistantApi: { hints: jest.fn(), chat: jest.fn() } }));
jest.mock('./components/FinanceView', () => () => <div>finance</div>);
jest.mock('./components/CalendarView', () => () => <div>calendar</div>);
jest.mock('./components/PlanningView', () => ({ initialMonth, isAdmin }) => <div data-planning-month={initialMonth} data-admin={!!isAdmin}>planning</div>);
jest.mock('./components/NotificationsView', () => ({ isSuperAdmin }) => <div>{isSuperAdmin ? 'global settings' : 'group settings'}</div>);

let container, root;
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  window.Telegram = { WebApp: { ready: jest.fn(), expand: jest.fn() } };
  assistantApi.hints.mockResolvedValue(['Где посмотреть афишу?']);
  global.IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement('div'); document.body.appendChild(container);
  root = createRoot(container);
  client.get.mockImplementation((url, options) => {
    if (url === '/api/attendance/me') return Promise.resolve({ data: { month: options?.params?.month || '2026-12', days: [] } });
    if (url === '/api/links') return Promise.resolve({ data: { blocks: [
      { id: 'one', title: 'Таблицы', items: [{ label: 'Отзывы', url: 'https://example.test/1' }] },
      { id: 'two', title: 'Материалы', items: [{ label: 'Папка', url: 'https://example.test/2' }] },
    ] } });
    return Promise.resolve({ data: url.endsWith('/check') ? { allowed: true, is_admin: true, user_id: 42, username: 'actor' } : { assistant_enabled: false } });
  });
});
afterEach(() => { act(() => root.unmount()); container.remove(); delete window.Telegram; jest.clearAllMocks(); });

test('switching tabs preserves the assistant draft', async () => {
  const regular = client.get.getMockImplementation();
  client.get.mockImplementation(url => url.endsWith('app-config')
    ? Promise.resolve({ data: { assistant_enabled: true } }) : regular(url));
  await act(async () => root.render(<App />));
  await act(async () => Array.from(container.querySelectorAll('nav button')).find(b => b.textContent.includes('Ассистент')).click());
  const draft = container.querySelector('textarea');
  act(() => Simulate.change(draft, { target: { value: 'Клининг 5000' } }));
  const buttons = container.querySelectorAll('nav button');
  await act(async () => buttons[2].click());
  expect(draft.closest('section').hidden).toBe(true);
  act(() => buttons[0].click());
  expect(container.querySelector('textarea')).toBe(draft);
  expect(draft.value).toBe('Клининг 5000');
});

test('failed access check does not open the application', async () => {
  client.get.mockRejectedValue({ response: { data: { detail: 'Проверка доступа недоступна' } } });
  await act(async () => root.render(<App />));
  expect(container.querySelector('nav')).toBeNull();
  expect(container.textContent).toContain('Проверка доступа недоступна');
});

test('opens a planning deep link in the affiche tab after authorization', async () => {
  window.Telegram.WebApp.initDataUnsafe = { start_param: 'planning_2026-12' };
  await act(async () => root.render(<App />));
  expect(container.querySelector('[data-planning-month]').dataset.planningMonth).toBe('2026-12');
  expect(container.querySelector('nav button.active').textContent).toContain('Афиша');
});

test('a planning link cannot bypass application access checks', async () => {
  window.Telegram.WebApp.initDataUnsafe = { start_param: 'planning_2026-12' };
  client.get.mockRejectedValue({ response: { status: 403 } });
  await act(async () => root.render(<App />));
  expect(container.querySelector('[data-planning-month]')).toBeNull();
});

test('personal availability link selects its tab without a planning destination', async () => {
  window.Telegram.WebApp.initDataUnsafe = { start_param: 'availability' };
  await act(async () => root.render(<App />));
  expect(container.querySelector('nav button.active').textContent).toContain('Мои даты');
  expect(container.querySelector('[data-planning-month]')).toBeNull();
});

test('personal availability link still requires application access', async () => {
  window.Telegram.WebApp.initDataUnsafe = { start_param: 'availability' };
  client.get.mockRejectedValue({ response: { status: 403 } });
  await act(async () => root.render(<App />));
  expect(container.querySelector('[data-planning-month]')).toBeNull();
  expect(container.querySelector('nav')).toBeNull();
});

test('mutations refresh application configuration', async () => {
  await act(async () => root.render(<App />));
  const before = client.get.mock.calls.filter(([url]) => url.endsWith('app-config')).length;
  await act(async () => window.dispatchEvent(new Event(DATA_CHANGED_EVENT)));
  expect(client.get.mock.calls.filter(([url]) => url.endsWith('app-config')).length).toBe(before + 1);
});

test('self-revocation removes global controls while retaining group-admin settings', async () => {
  const regular = url => Promise.resolve({ data: url.endsWith('/check')
    ? { allowed: true, is_admin: true, user_id: 42 }
    : { assistant_enabled: true } });
  client.get.mockImplementation(url => url.endsWith('/check')
    ? Promise.resolve({ data: { allowed: true, is_admin: true, is_superadmin: true, user_id: 42 } }) : regular(url));
  await act(async () => root.render(<App />));
  expect(container.querySelector('nav').textContent).not.toContain('Настройки');
  await act(async () => Array.from(container.querySelectorAll('nav button')).find(b => b.textContent.includes('Ассистент')).click());
  act(() => container.querySelector('[aria-label="Настройки"]').click());
  expect(container.textContent).toContain('global settings');
  client.get.mockImplementation(regular);
  await act(async () => window.dispatchEvent(new Event(DATA_CHANGED_EVENT)));
  expect(container.textContent).not.toContain('global settings');
  expect(container.textContent).toContain('group settings');
});

test('without LLM the calendar opens without a separate settings tab', async () => {
  await act(async () => root.render(<App />));
  expect(container.textContent).not.toContain('Ассистент');
  expect(container.querySelector('input')).toBeNull();
  expect(container.querySelector('nav button.active').textContent).toContain('Календарь');
  expect(container.querySelector('nav').textContent).not.toContain('Настройки');
  expect(container.textContent).not.toContain('group settings');
});

test('ordinary members do not see administration settings', async () => {
  const regular = client.get.getMockImplementation();
  client.get.mockImplementation(url => url.endsWith('/check')
    ? Promise.resolve({ data: { allowed: true, is_admin: false, user_id: 42 } }) : regular(url));
  await act(async () => root.render(<App />));
  expect(container.textContent).not.toContain('Настройки');
  expect(container.textContent).not.toContain('group settings');
});

test('all members can open the assistant and resources independently of finance', async () => {
  client.get.mockImplementation(url => Promise.resolve({ data: url.endsWith('/check')
    ? { allowed: true, is_admin: false, can_finance: false, user_id: 42 }
    : { assistant_enabled: true } }));
  await act(async () => root.render(<App />));
  expect(container.textContent).not.toContain('Финансы');
  expect(Array.from(container.querySelectorAll('nav span'), e => e.textContent)).toEqual(['Ассистент', 'Календарь', 'Мои даты', 'Афиша']);
  await act(async () => container.querySelector('nav button').click());
  const input = container.querySelector('textarea');
  expect(input.placeholder).toContain('репетиция');
  assistantApi.chat.mockResolvedValueOnce({ reply: 'Во вторник.' });
  act(() => Simulate.change(input, { target: { value: 'Когда репетиция?' } }));
  await act(async () => container.querySelector('[aria-label="Отправить"]').click());
  expect(container.textContent).toContain('Во вторник.');
  window.Telegram.WebApp.openLink = jest.fn();
  const url = 'https://example.test/guests';
  assistantApi.chat.mockResolvedValueOnce({ reply: 'Вот список гостей.', resource_links: [{ label: 'Списки на вход', url }] });
  act(() => Simulate.change(container.querySelector('textarea'), { target: { value: 'Пришли ссылку на список гостей' } }));
  await act(async () => container.querySelector('[aria-label="Отправить"]').click());
  const link = container.querySelector('.chat-bubble a');
  expect(link.textContent).toContain('Списки на вход');
  expect(link.href).toBe(url);
  act(() => link.click());
  expect(window.Telegram.WebApp.openLink).toHaveBeenCalledWith(url);
  expect(assistantApi.chat.mock.calls[1][0].history).toHaveLength(2);
  expect(container.querySelector('[aria-label="Настройки"]')).toBeNull();
  expect(container.querySelector('.app-tools').textContent).toContain('Ресурсы');
});

test('resources next to settings open only the two link groups and return to the assistant', async () => {
  const regular = client.get.getMockImplementation();
  client.get.mockImplementation(url => url.endsWith('app-config') ? Promise.resolve({ data: { assistant_enabled: true } }) : regular(url));
  await act(async () => root.render(<App />));
  expect(Array.from(container.querySelectorAll('nav span'), e => e.textContent)).toEqual(['Ассистент', 'Календарь', 'Мои даты', 'Афиша', 'Финансы']);
  await act(async () => container.querySelector('nav button').click());
  expect(container.querySelector('.app-tools [aria-label="Настройки"]')).not.toBeNull();
  expect(client.get).not.toHaveBeenCalledWith('/api/links');
  await act(async () => container.querySelector('.app-tools button').click());
  const panel = container.querySelector('dialog[aria-label="Ресурсы"]');
  expect(panel.textContent).toContain('Отзывы');
  expect(panel.textContent).toContain('Папка');
  expect(panel.querySelector('input[type="file"]')).toBeNull();
  act(() => panel.querySelector('[aria-label="Назад"]').click());
  expect(container.querySelector('dialog')).toBeNull();
  expect(container.querySelector('nav button.active').textContent).toContain('Ассистент');
});

test('personal date survives visiting the separate planning tab in the selected month', async () => {
  window.Telegram.WebApp.initDataUnsafe = { start_param: 'availability' };
  await act(async () => root.render(<App />));
  expect(container.textContent).not.toContain('Планирование составов →');
  const tab = label => Array.from(container.querySelectorAll('nav button')).find(b => b.textContent.includes(label));
  await act(async () => container.querySelector('[aria-label="Следующий месяц"]').click());
  const date = container.querySelector('[data-date="2027-01-19"]');
  act(() => date.click());
  act(() => tab('Афиша').click());
  expect(container.querySelector('[data-planning-month]').dataset.planningMonth).toBe('2027-01');
  await act(async () => tab('Мои даты').click());
  expect(date.isConnected).toBe(true);
  expect(date.getAttribute('aria-pressed')).toBe('true');
});

test('existing member financial access does not require administration', async () => {
  client.get.mockResolvedValue({ data: { allowed: true, is_admin: false, can_finance: true, user_id: 42 } });
  await act(async () => root.render(<App />));
  expect(container.textContent).toContain('Финансы');
  expect(container.textContent).not.toContain('Настройки');
});


test('access timeout leaves loading and retry can open the app', async () => {
  const regular = client.get.getMockImplementation();
  client.get.mockRejectedValueOnce({ code: 'ECONNABORTED' });
  await act(async () => root.render(<App />));
  expect(container.textContent).not.toContain('Загрузка...');
  expect(container.querySelector('nav')).toBeNull();
  expect(client.get).toHaveBeenCalledWith('/api/auth/check', { timeout: 15000 });
  client.get.mockImplementation(regular);
  await act(async () => container.querySelector('button').click());
  expect(container.querySelector('nav')).not.toBeNull();
});

test('unavailable optional config does not revoke a successful login', async () => {
  const regular = client.get.getMockImplementation();
  client.get.mockImplementation(url => url.endsWith('app-config')
    ? Promise.reject({ code: 'ECONNABORTED' }) : regular(url));
  await act(async () => root.render(<App />));
  expect(container.querySelector('nav')).not.toBeNull();
});


test('slow Telegram SDK displays its stage and does not send unsigned auth requests', async () => {
  delete window.Telegram;
  await act(async () => root.render(<App />));
  expect(container.textContent).toContain('Подключение к Telegram');
  expect(client.get).not.toHaveBeenCalled();
  await act(async () => {
    window.Telegram = { WebApp: { ready: jest.fn(), expand: jest.fn() } };
    document.querySelector('script[src*="telegram.org"]').dispatchEvent(new Event('load'));
  });
  expect(container.querySelector('nav')).not.toBeNull();
  document.querySelector('script[src*="telegram.org"]').remove();
});

test('availability is a separate tab for an ordinary member without financial access', async () => {
  client.get.mockResolvedValueOnce({ data: { allowed: true, is_admin: false, can_finance: false, user_id: 42 } });
  await act(async () => root.render(<App />));
  const tab = [...container.querySelectorAll('nav button')].find(b => b.textContent.includes('Мои даты'));
  await act(async () => tab.click());
  expect(tab.className).toBe('active');
  expect(container.querySelector('.my-availability').closest('section').hidden).toBe(false);
  expect(container.querySelector('[data-planning-month]')).toBeNull();
  act(() => [...container.querySelectorAll('nav button')].find(b => b.textContent.includes('Афиша')).click());
  expect(container.querySelector('[data-planning-month]').dataset.admin).toBe('false');
});
