import React, { useState, useEffect, useRef, useCallback } from 'react';
import { openUrl } from './openUrl';
import CalendarLinksResult from './CalendarLinksResult';
import { assistantApi, uploadAfisha } from '../api/client';

const AFISHA_SITE_URL = 'https://foshoo-theatre.ru/afisha';
const SHORT_CONFIRMATION = /^(да|давай|делай|газ|ок|ok|подтверждаю|выполняй)[.!\s]*$/i;

function chatHistory(messages) {
  return messages
    .filter(m => (m.role === 'user' || m.role === 'assistant') && m.content)
    .map(m => ({ role: m.role, content: m.historyContent || m.content }));
}

function calendarResult({ updated, events }) {
  const labels = {
    updated: 'изменено',
    conflict: 'пропущено, событие изменилось или недоступно',
    failed: 'Google отклонил изменение',
    uncertain: 'результат неизвестен, проверь в Google Календаре',
  };
  const summary = `Обновлено событий: ${updated} из ${events.length}.`;
  if (updated === events.length) return summary;
  return [summary, ...events.map(e => `${e.label} — ${labels[e.status] || labels.uncertain}`)].join('\n');
}

function useSessionId() {
  const [sid] = useState(() => {
    if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID();
    return `sess-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  });
  return sid;
}

function AfishaUploadCard({ preview, state, onDone, onCancel }) {
  const [file, setFile] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState('');
  const fileRef = useRef(null);
  const finished = state && state !== 'pending';

  const doUpload = async () => {
    if (!file) return;
    setUploading(true);
    setError('');
    try {
      await uploadAfisha(file);
      onDone(true);
      openUrl(AFISHA_SITE_URL);
    } catch (e) {
      setError(e.response?.data?.detail || e.message);
      onDone(false);
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className={`action-preview action-preview--${state || 'pending'}`}>
      <div className="action-preview__title">{preview.title}</div>
      <ul className="action-preview__lines">
        {(preview.lines || []).map((l, i) => <li key={i}>{l}</li>)}
      </ul>
      {!finished && (
        <>
          <div style={{ margin: '10px 0 6px' }}>
            <input
              ref={fileRef}
              type="file"
              accept="image/*,.pdf"
              style={{ display: 'none' }}
              onChange={e => { setFile(e.target.files?.[0] || null); e.target.value = ''; }}
            />
            <button
              className="btn-secondary"
              onClick={() => fileRef.current?.click()}
              disabled={uploading}
            >
              {file ? `📎 ${file.name}` : 'Выбрать файл'}
            </button>
          </div>
          {error && <div className="action-preview__warning">{error}</div>}
          <div className="action-preview__actions">
            <button
              className="btn-primary"
              onClick={doUpload}
              disabled={!file || uploading}
            >
              {uploading ? 'Загрузка…' : 'Загрузить'}
            </button>
            <button className="btn-secondary" onClick={onCancel}>Отмена</button>
          </div>
        </>
      )}
    </div>
  );
}

function ActionPreviewCard({ preview, toolName, state, onConfirm, onCancel, onAfishaResult }) {
  if (toolName === 'upload_afisha') {
    return (
      <AfishaUploadCard
        preview={preview}
        state={state}
        onDone={onAfishaResult}
        onCancel={onCancel}
      />
    );
  }

  const disabled = state && state !== 'pending';
  return (
    <div className={`action-preview action-preview--${state || 'pending'}`}>
      <div className="action-preview__title">{preview.title}</div>
      <ul className="action-preview__lines">
        {(preview.lines || []).map((l, i) => (
          <li key={i}>{l}</li>
        ))}
      </ul>
      {(preview.warnings || []).map((w, i) => (
        <div key={i} className="action-preview__warning">⚠️ {w}</div>
      ))}
      <div className="action-preview__actions">
        <button
          className="btn-primary"
          onClick={onConfirm}
          disabled={disabled}
        >
          {state === 'executing' ? 'Выполняю…'
            : state === 'done' ? 'Выполнено'
            : state === 'partial' ? 'Выполнено частично'
            : state === 'failed' ? 'Ошибка'
            : state === 'cancelled' ? 'Отменено'
            : 'Выполнить'}
        </button>
        {(!state || state === 'pending') && (
          <button className="btn-secondary" onClick={onCancel}>Отмена</button>
        )}
      </div>
    </div>
  );
}

export default function AssistantView({ userId, username, active = true, canFinance = false }) {
  const sessionId = useSessionId();
  const [messages, setMessages] = useState([]); // {role, content, error?}
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [hints, setHints] = useState([]);
  const listRef = useRef(null);
  const textareaRef = useRef(null);

  const loadHints = useCallback(async () => {
    try {
      const h = await assistantApi.hints();
      setHints(h);
    } catch (e) {
      // не критично
    }
  }, []);

  useEffect(() => { loadHints(); }, [loadHints]);

  // ротация подсказок каждые 6 сек, пока диалог пустой
  useEffect(() => {
    if (!active || messages.length > 0) return undefined;
    const id = setInterval(loadHints, 6000);
    return () => clearInterval(id);
  }, [active, messages.length, loadHints]);

  useEffect(() => {
    if (listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [messages]);

  // auto-grow textarea
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 160) + 'px';
  }, [input]);

  const send = async (text) => {
    const msg = (text ?? input).trim();
    if (!msg || sending) return;
    setInput('');
    const last = messages[messages.length - 1];
    if (last?.actionState === 'pending' && SHORT_CONFIRMATION.test(msg)) {
      // Only the rendered card can confirm a write. Keep its original token.
      setMessages(prev => prev.map(m => m === last ? { ...m, showHint: true } : m));
      return;
    }
    const userMsg = { role: 'user', content: msg };
    const historyForApi = chatHistory(messages);
    setMessages(m => [...m, userMsg]);
    setSending(true);
    try {
      const res = await assistantApi.chat({
        userId,
        username,
        sessionId,
        message: msg,
        history: historyForApi,
      });
      setMessages(m => [
        ...m,
        {
          role: 'assistant',
          content: res.reply,
          resourceLinks: res.resource_links,
          pendingAction: res.pending_action || null,
          actionState: res.pending_action ? 'pending' : null,
        },
      ]);
    } catch (e) {
      const detail = e.response?.data?.detail || 'Не получилось получить ответ';
      setMessages(m => [...m, { role: 'assistant', content: detail, error: true }]);
    } finally {
      setSending(false);
    }
  };

  const confirmAction = async (idx) => {
    const target = messages[idx];
    if (!target?.pendingAction || target.actionState !== 'pending') return;
    setMessages(m => m.map((x, i) => (i === idx ? { ...x, actionState: 'executing' } : x)));
    try {
      const res = await assistantApi.execute({
        userId,
        actionToken: target.pendingAction.action_token,
      });
      const batch = target.pendingAction.tool_name === 'update_events';
      const okText = batch ? calendarResult(res.result)
        : res.success ? 'Готово ✅' : `Не получилось: ${res.message || ''}`;
      const preview = target.pendingAction.preview;
      const resultMessage = {
        role: 'assistant', content: okText,
        historyContent: res.success
          ? `[Выполнено: ${preview.title || 'действие'} — ${(preview.lines || []).join('; ')}]`
          : null,
        calendarLinks: res.success ? res.result?.calendar_links : null,
      };
      const actionState = res.success ? 'done' : batch && res.result.updated > 0 ? 'partial' : 'failed';
      setMessages(m => m.map((x, i) => (i === idx ? { ...x, actionState } : x)));
      setMessages(m => [...m, resultMessage]);

      if (res.success && !batch && target.pendingAction.tool_name !== 'update_event') {
        // Автоматически продолжаем диалог — LLM предложит следующую операцию если она была.
        // Описываем что именно выполнено, чтобы LLM не повторила то же самое.
        const historySnapshot = chatHistory([...messages, resultMessage]);
        setSending(true);
        try {
          const followUp = await assistantApi.chat({
            userId, username, sessionId,
            message: 'Проверь историю. Операции, помеченные [Выполнено:], уже сделаны. Если в исходном запросе пользователя есть ещё невыполненные — предложи следующую. Если всё готово — ответь одной фразой «Всё готово!» без tool.',
            history: historySnapshot,
          });
          setMessages(m => [...m, {
            role: 'assistant',
            content: followUp.reply,
            resourceLinks: followUp.resource_links,
            pendingAction: followUp.pending_action || null,
            actionState: followUp.pending_action ? 'pending' : null,
          }]);
        } catch (_) {
          // автопродолжение некритично — молча игнорируем
        } finally {
          setSending(false);
        }
      }
    } catch (e) {
      const detail = e.response?.data?.detail || (target.pendingAction.tool_name === 'update_events'
        ? 'Нет ответа по изменениям. Проверь даты в Google Календаре перед повторным запросом.'
        : 'Не удалось выполнить');
      setMessages(m => m.map((x, i) => (i === idx ? { ...x, actionState: 'failed' } : x)));
      setMessages(m => [...m, { role: 'assistant', content: detail, error: true }]);
    }
  };

  const cancelAction = (idx) => {
    setMessages(m => m.map((x, i) => (i === idx ? { ...x, actionState: 'cancelled' } : x)));
    setMessages(m => [...m, { role: 'assistant', content: 'Ок, отменил.' }]);
  };

  const onKey = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  const applyHint = (h) => {
    setInput(h);
    textareaRef.current?.focus();
  };

  const empty = messages.length === 0;

  return (
    <div className={`assistant ${empty ? 'assistant-empty' : 'assistant-chat'}`}>
      {empty ? (
        <div className="assistant-landing">
          <div className="assistant-hero">
            <div className="assistant-logo">🎭</div>
            <h1 className="assistant-title">Помощник FoShoo</h1>
            <p className="assistant-subtitle">
              {canFinance ? 'Помогу с календарём, составами, ресурсами и финансами.' : 'Помогу найти репетицию, узнать состав или получить ссылку из ресурсов.'}
            </p>
          </div>
          <div className="assistant-input-wrap assistant-input-wrap--landing">
            <textarea
              ref={textareaRef}
              className="assistant-input"
              value={input}
              onChange={e => setInput(e.target.value)}
              onKeyDown={onKey}
              placeholder={canFinance ? 'Вчера потратил 500 на реквизит' : 'Когда следующая репетиция?'}
              rows={1}
            />
            <button
              className="assistant-send"
              onClick={() => send()}
              disabled={sending || !input.trim()}
              aria-label="Отправить"
            >
              {sending ? '…' : '↑'}
            </button>
          </div>
          <div className="assistant-hints">
            {hints.map((h, i) => (
              <button key={i} className="assistant-hint" onClick={() => applyHint(h)}>
                {h}
              </button>
            ))}
          </div>
        </div>
      ) : (
        <>
          <div className="assistant-messages" ref={listRef}>
            {messages.map((m, i) => (
              <React.Fragment key={i}>
                {m.content && (
                  <div className={`chat-bubble ${m.role === 'user' ? 'chat-bubble--user' : 'chat-bubble--assistant'} ${m.error ? 'chat-bubble--error' : ''}`}>
                    {m.content}
                    {m.resourceLinks?.map(({ label, url }) => (
                      <a key={url} className="chat-resource" href={url} target="_blank" rel="noopener noreferrer"
                         onClick={event => {
                           if (window.Telegram?.WebApp?.openLink) {
                             event.preventDefault();
                             openUrl(url);
                           }
                         }}>{label} ↗</a>
                    ))}
                  </div>
                )}
                {m.calendarLinks && <CalendarLinksResult links={m.calendarLinks} />}
                {m.showHint && m.actionState === 'pending' && (
                  <div className="chat-bubble chat-bubble--assistant" role="status">
                    {m.pendingAction.tool_name === 'upload_afisha'
                      ? 'Выбери файл и нажми «Загрузить».'
                      : 'Проверь данные и нажми «Выполнить». Сообщение само по себе ничего не меняет.'}
                  </div>
                )}
                {m.pendingAction && (
                  <ActionPreviewCard
                    preview={m.pendingAction.preview}
                    toolName={m.pendingAction.tool_name}
                    state={m.actionState}
                    onConfirm={() => confirmAction(i)}
                    onCancel={() => cancelAction(i)}
                    onAfishaResult={(success) => {
                      setMessages(prev => prev.map((x, j) =>
                        j === i ? { ...x, actionState: success ? 'done' : 'failed' } : x
                      ));
                      setMessages(prev => [...prev, {
                        role: 'assistant',
                        content: success ? 'Афиша обновлена ✅ Сайт должен открыться автоматически.' : 'Не удалось загрузить файл.',
                        error: !success,
                      }]);
                    }}
                  />
                )}
              </React.Fragment>
            ))}
            {sending && (
              <div className="chat-bubble chat-bubble--assistant chat-bubble--typing">
                <span></span><span></span><span></span>
              </div>
            )}
          </div>
          <div className="assistant-input-wrap assistant-input-wrap--sticky">
            <textarea
              ref={textareaRef}
              className="assistant-input"
              value={input}
              onChange={e => setInput(e.target.value)}
              onKeyDown={onKey}
              placeholder="Продолжи…"
              rows={1}
            />
            <button
              className="assistant-send"
              onClick={() => send()}
              disabled={sending || !input.trim()}
              aria-label="Отправить"
            >
              {sending ? '…' : '↑'}
            </button>
          </div>
        </>
      )}
    </div>
  );
}
