import { useCallback, useState } from 'react';
import { Link2, Share2, Trash2 } from 'lucide-react';
import { api } from '../api/client';
import type { ShareLink } from '../types';
import { useToast } from './ui/toastContext';

interface Props {
  kind: 'scout' | 'game';
  targetId: string;
  disabled?: boolean;
}

export function SharePanel({ kind, targetId, disabled }: Props) {
  const { pushToast } = useToast();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [links, setLinks] = useState<ShareLink[]>([]);
  const [latestUrl, setLatestUrl] = useState('');

  const refresh = useCallback(async () => {
    try {
      const rows = await api.listShareLinks(kind, targetId);
      setLinks(rows.filter((row) => !row.revoked_at));
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Failed to load share links.', 'error');
    }
  }, [kind, targetId, pushToast]);

  async function handleToggle() {
    const next = !open;
    setOpen(next);
    if (next) await refresh();
  }

  async function handleCreate() {
    setBusy(true);
    try {
      const created = await api.createShareLink({ kind, target_id: targetId, expires_in_days: 30 });
      setLatestUrl(created.url);
      try {
        await navigator.clipboard.writeText(created.url);
        pushToast('Share link copied to clipboard.', 'success');
      } catch {
        pushToast('Share link created. Copy it from the panel.', 'info');
      }
      await refresh();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Failed to create share link.', 'error');
    } finally {
      setBusy(false);
    }
  }

  async function handleRevoke(id: string) {
    setBusy(true);
    try {
      await api.revokeShareLink(id);
      pushToast('Share link revoked.', 'info');
      await refresh();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Failed to revoke share link.', 'error');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="share-panel-wrap no-print">
      <button
        type="button"
        className="btn btn-secondary"
        disabled={disabled}
        onClick={() => void handleToggle()}
      >
        <Share2 size={15} /> Share
      </button>
      {open && (
        <section className="panel share-panel">
          <div className="panel-header">
            <h3 style={{ margin: 0 }}>Read-only share links</h3>
            <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={() => void handleCreate()}>
              <Link2 size={14} /> {busy ? 'Working…' : 'Create & copy link'}
            </button>
          </div>
          <p className="muted" style={{ marginTop: 0 }}>
            Anyone with a link can view this {kind === 'scout' ? 'scout report' : 'game box score'} only. Links expire
            after 30 days.
          </p>
          {latestUrl && (
            <p className="mono" style={{ wordBreak: 'break-all', fontSize: 12.5 }}>
              {latestUrl}
            </p>
          )}
          {links.length === 0 ? (
            <p className="muted">No active share links yet.</p>
          ) : (
            <ul className="share-link-list">
              {links.map((link) => (
                <li key={link.id}>
                  <span>
                    Created {new Date(link.created_at).toLocaleString()}
                    {link.expires_at ? ` · expires ${new Date(link.expires_at).toLocaleDateString()}` : ''}
                    {` · ${link.view_count} view${link.view_count === 1 ? '' : 's'}`}
                  </span>
                  <button
                    type="button"
                    className="btn btn-danger-ghost btn-sm"
                    disabled={busy}
                    onClick={() => void handleRevoke(link.id)}
                  >
                    <Trash2 size={13} /> Revoke
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}
