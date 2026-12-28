import React, { useEffect, useRef, useState } from 'react';
import LinksView from './LinksView';
import NotificationsView from './NotificationsView';

export default function AppTools({ userId, isAdmin, isSuperAdmin }) {
  const [panel, setPanel] = useState(null);
  const dialog = useRef(null);
  const settings = panel === 'settings';
  const title = settings ? 'Настройки' : 'Ресурсы';

  useEffect(() => {
    if (!panel) return;
    if (settings && !isAdmin) {
      setPanel(null);
      return;
    }
    const element = dialog.current;
    element.showModal();
    return () => element.close();
  }, [panel, settings, isAdmin]);

  return <div className="app-tools">
    <button type="button" aria-haspopup="dialog" onClick={() => setPanel('resources')}>
      <span aria-hidden="true">📂</span> Ресурсы
    </button>
    {isAdmin && <button type="button" aria-label="Настройки" aria-haspopup="dialog" onClick={() => setPanel('settings')}>⚙️</button>}
    {panel && <dialog className="settings-overlay" aria-label={title} ref={dialog} onCancel={() => setPanel(null)}>
      <div className="settings-overlay__header">
        <button type="button" className="settings-overlay__back" onClick={() => setPanel(null)} aria-label="Назад">←</button>
        <h1 className="settings-overlay__title">{title}</h1>
      </div>
      <div className="settings-overlay__body">
        {settings ? isAdmin && <NotificationsView userId={userId} isSuperAdmin={isSuperAdmin} /> : <LinksView />}
      </div>
    </dialog>}
  </div>;
}
