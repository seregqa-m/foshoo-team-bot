import React, { useRef, useState } from 'react';
import { uploadAfisha } from '../api/client';
import { openUrl } from './openUrl';

const AFISHA_SITE_URL = 'https://foshoo-theatre.ru/afisha';

export default function AfishaUpload() {
  const [file, setFile] = useState(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [done, setDone] = useState(false);
  const [error, setError] = useState('');
  const inputRef = useRef(null);

  const pickFile = () => {
    setError('');
    setDone(false);
    inputRef.current?.click();
  };

  const handleFileChange = (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    setFile(f);
    setConfirmOpen(true);
    e.target.value = '';
  };

  const doUpload = async () => {
    if (!file) return;
    setUploading(true);
    setError('');
    try {
      await uploadAfisha(file);
      setFile(null);
      setDone(true);
      // Открываем сайт автоматически
      openUrl(AFISHA_SITE_URL);
    } catch (e) {
      setError(e.response?.data?.detail || e.message);
    } finally {
      setUploading(false);
    }
  };

  const cancel = () => {
    setConfirmOpen(false);
    setFile(null);
    setDone(false);
    setError('');
  };

  return (
    <>
      <div className="card-white" style={{ padding: '12px 16px', marginBottom: 12, display: 'flex', alignItems: 'center', gap: 12 }}>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 13, color: '#555' }}>Изображение или PDF для foshoo-theatre.ru</div>
        </div>
        <button
          onClick={pickFile}
          style={{
            background: '#111', color: '#fff', border: 'none', borderRadius: 8,
            padding: '7px 14px', fontSize: 13, cursor: 'pointer', flexShrink: 0, fontWeight: 500,
          }}
        >
          Загрузить
        </button>
        <input
          ref={inputRef}
          type="file"
          accept="image/*,.pdf"
          style={{ display: 'none' }}
          onChange={handleFileChange}
        />
      </div>

      {confirmOpen && (
        <div style={{
          position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.45)',
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          zIndex: 1000, padding: '0 24px',
        }}>
          <div style={{
            background: '#fff', borderRadius: 16, padding: '24px 20px',
            width: '100%', maxWidth: 360, boxShadow: '0 8px 32px rgba(0,0,0,0.18)',
          }}>
            {done ? (
              <>
                <div style={{ fontSize: 22, marginBottom: 8 }}>✓</div>
                <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 6 }}>Афиша обновлена</div>
                <div style={{ fontSize: 13, color: '#555', marginBottom: 20 }}>
                  Сайт должен открыться автоматически. Если нет — нажми кнопку.
                </div>
                <div style={{ display: 'flex', gap: 10 }}>
                  <button
                    onClick={cancel}
                    style={{
                      flex: 1, padding: '10px 0', borderRadius: 10,
                      border: '1px solid #ddd', background: '#fff',
                      fontSize: 14, cursor: 'pointer', color: '#555',
                    }}
                  >
                    Закрыть
                  </button>
                  <button
                    onClick={() => openUrl(AFISHA_SITE_URL)}
                    style={{
                      flex: 1, padding: '10px 0', borderRadius: 10, border: 'none',
                      background: '#111', color: '#fff', fontSize: 14, cursor: 'pointer', fontWeight: 500,
                    }}
                  >
                    Открыть сайт
                  </button>
                </div>
              </>
            ) : (
              <>
                <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 8 }}>Обновить афишу?</div>
                <div style={{ fontSize: 13, color: '#444', marginBottom: 6, wordBreak: 'break-all' }}>
                  Файл <b>{file?.name}</b> станет новой афишей, текущая — архивной.
                </div>
                <div style={{ fontSize: 12, color: '#999', marginBottom: 20 }}>
                  После загрузки откроем сайт для проверки.
                </div>
                {error && (
                  <div style={{ fontSize: 12, color: '#c0392b', marginBottom: 12, background: '#fff5f5', borderRadius: 8, padding: '8px 10px' }}>
                    {error}
                  </div>
                )}
                <div style={{ display: 'flex', gap: 10 }}>
                  <button
                    onClick={cancel}
                    disabled={uploading}
                    style={{
                      flex: 1, padding: '10px 0', borderRadius: 10,
                      border: '1px solid #ddd', background: '#fff',
                      fontSize: 14, cursor: uploading ? 'not-allowed' : 'pointer', color: '#555',
                    }}
                  >
                    Отмена
                  </button>
                  <button
                    onClick={doUpload}
                    disabled={uploading}
                    style={{
                      flex: 1, padding: '10px 0', borderRadius: 10, border: 'none',
                      background: uploading ? '#999' : '#111', color: '#fff',
                      fontSize: 14, cursor: uploading ? 'not-allowed' : 'pointer', fontWeight: 500,
                    }}
                  >
                    {uploading ? 'Загрузка…' : 'Загрузить'}
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );
}
