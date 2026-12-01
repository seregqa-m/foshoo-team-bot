import React, { useEffect, useState } from 'react';
import client from '../api/client';
import './TheaterPanel.css';
import ChatMembers from './ChatMembers';

const endpoint = '/api/admin/theater';
const errorText = error => typeof error.response?.data?.detail === 'string'
  ? error.response.data.detail : 'Не удалось сохранить. Попробуйте ещё раз.';

function ShowRow({ show, busy, save }) {
  const [name, setName] = useState(show.name);
  const [chatId, setChatId] = useState(String(show.telegram_chat_id ?? ''));
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const formId = `show-chat-${show.id}`;
  useEffect(() => {
    setName(show.name);
    setChatId(String(show.telegram_chat_id ?? ''));
  }, [show.name, show.telegram_chat_id, show.revision]);
  const changed = name.trim() !== show.name || chatId.trim() !== String(show.telegram_chat_id ?? '');

  const submit = async event => {
    event.preventDefault();
    if (busy || !changed || !name.trim()) return;
    setError(''); setSaved(false);
    const value = chatId.trim();
    const id = value ? Number(value) : null;
    if (value && (!/^-\d+$/.test(value) || !Number.isSafeInteger(id) || id >= 0 || id < -(2 ** 52 - 1))) {
      setError('Введите ID группы: отрицательное целое число.');
      return;
    }
    try {
      await save(show, name.trim(), id);
      setSaved(true);
    } catch (e) { setError(errorText(e)); }
  };

  return <tr>
    <td>
      <input className="form-input" aria-label={`Название: ${show.name}`} form={formId}
        value={name} required maxLength={200} disabled={busy}
        onChange={event => { setName(event.target.value); setSaved(false); }} />
      {show.calendar_only && <small>Календарный проект · без афиши и опросов</small>}
    </td>
    <td>
      <form id={formId} aria-label={`Настройки спектакля ${show.name}`} onSubmit={submit}>
        <input className="form-input" aria-label={`ID чата: ${show.name}`} value={chatId}
          placeholder={show.calendar_only ? 'Без опросов' : 'Не назначен'} disabled={busy || show.calendar_only} autoComplete="off" spellCheck={false}
          onChange={event => { setChatId(event.target.value); setSaved(false); }} />
        <button className="btn btn-secondary" type="submit" disabled={busy || !changed || !name.trim()}>Сохранить</button>
        {error && <div className="theater-table__error" role="alert">{error}</div>}
        {saved && <div className="theater-table__saved" role="status">Сохранено</div>}
      </form>
    </td>
  </tr>;
}

export default function TheaterPanel() {
  const [data, setData] = useState(null);
  const [name, setName] = useState('');
  const [calendarOnly, setCalendarOnly] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [reload, setReload] = useState(0);
  const [membersChat, setMembersChat] = useState('');

  useEffect(() => {
    let active = true;
    setLoading(true); setError('');
    client.get(endpoint)
      .then(({ data: result }) => { if (active) setData(result); })
      .catch(e => { if (active) { setError(errorText(e)); setData(null); } })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [reload]);

  const run = async (operation, success) => {
    if (busy || loading) return;
    setBusy(true); setError(''); setMessage('');
    try {
      const result = await operation();
      setMessage(success(result.data));
      setReload(value => value + 1);
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  };

  const save = async (show, value, target) => {
    setBusy(true);
    try {
      const { data: updated } = await client.put(`${endpoint}/shows/${show.id}`, {
        name: value, telegram_chat_id: target, expected_revision: show.revision,
      });
      setData(previous => ({ ...previous, shows: previous.shows.map(item => item.id === show.id ? updated : item) }));
    } catch (e) {
      if (e.response?.status === 409) setReload(value => value + 1);
      throw e;
    } finally { setBusy(false); }
  };

  return <section aria-label="Спектакли и чаты" className="card-white theater-panel">
    <h3>Спектакли и чаты</h3>
    <p>Календарный проект, например «Вдовы», можно включать в календарные подписки без ролей, афиши и опросов. При добавлении выберите «Только календарь»; события называйте просто именем проекта.</p>
    <p>Спектакль можно добавить без чата — в том числе внешний показ. Оставьте ID пустым: название будет распознаваться в календаре, а опросы в чат отправляться не будут.</p>
    <p>Для спектаклей с опросами укажите ID чата и сохраните строку. Пустое поле снимает привязку.</p>
    <p>Бот должен быть администратором группы с правом закреплять сообщения.</p>
    <p>Чтобы узнать ID, отправьте /chatid в нужную группу. Скопируйте число из ответа этого бота целиком, вместе с минусом.</p>
    <p className="theater-panel__note">Опросы репетиций и напоминания отправляются в чат указанного спектакля. В названии репетиции укажите спектакль и [Реп], например «Урод [Реп]».</p>
    {error && <div className="alert alert-error" role="alert">{error}</div>}
    {message && <div className="alert alert-success" role="status">{message}</div>}
    {loading && <p role="status">Загружаем спектакли…</p>}
    {data && <>
      <button className="btn btn-secondary" disabled={busy || loading} onClick={() => run(
        () => client.post(`${endpoint}/shows/import`), result => `Добавлено спектаклей: ${result.added}.`
      )}>Импортировать спектакли из таблицы</button>
      <table className="theater-table" aria-label="Спектакли и ID чатов">
        <thead><tr><th scope="col">Спектакль</th><th scope="col">ID чата</th></tr></thead>
        <tbody>
          {data.shows.map(show => <ShowRow key={show.id} show={show} busy={busy || loading} save={save} />)}
          {!data.shows.length && <tr><td colSpan={2}>Импортируйте спектакли из таблицы или добавьте название ниже.</td></tr>}
        </tbody>
      </table>
      <details>
        <summary>Участники подключённых групп</summary>
        <select className="select-input" aria-label="Группа для списка участников" value={membersChat}
          onChange={event => setMembersChat(event.target.value)}>
          <option value="">Выберите группу</option>
          {[...new Set(data.shows.map(show => show.telegram_chat_id).filter(Boolean))].map(id =>
            <option key={id} value={id}>{data.chats?.find(chat => chat.telegram_chat_id === id)?.title || id}</option>)}
        </select>
        {membersChat && <ChatMembers key={membersChat} chatId={membersChat} />}
      </details>
      <details className="theater-panel__add">
        <summary>Добавить спектакль или календарный проект</summary>
        <form aria-label="Добавить спектакль" onSubmit={event => {
          event.preventDefault();
          if (name.trim()) run(() => client.post(`${endpoint}/shows`, { name: name.trim(), calendar_only: calendarOnly }), result => {
            setName(''); setCalendarOnly(false);
            return result.added ? (calendarOnly ? 'Календарный проект добавлен.' : 'Спектакль добавлен.') : 'Это название уже есть в каталоге.';
          });
        }}>
          <input className="form-input" aria-label="Новый спектакль" value={name} required maxLength={200}
            placeholder="Название спектакля" disabled={busy || loading} onChange={event => setName(event.target.value)} />
          <label><input type="checkbox" checked={calendarOnly} disabled={busy || loading}
            onChange={event => setCalendarOnly(event.target.checked)} /> Только календарь — без ролей, афиши и опросов</label>
          <button type="submit" className="btn btn-secondary" disabled={busy || loading || !name.trim()}>Добавить</button>
        </form>
      </details>
    </>}
    {error && <button className="btn btn-secondary" disabled={busy || loading}
      onClick={() => setReload(value => value + 1)}>Повторить загрузку</button>}
  </section>;
}
