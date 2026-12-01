import { useState } from 'react';
import { AlertTriangle, Camera, CheckCircle2, ExternalLink, Plus, Trash2, Upload } from 'lucide-react';
import { api } from '../api/client';
import type { Player } from '../types';

const VISUAL_CUE_CHIPS = [
  'Bright shoes',
  'White arm sleeve',
  'Headband',
  'Tall post',
  'Lefty',
  'Knee brace',
];

interface Props {
  players: Player[];
  onRefresh: () => void;
}

export function RosterView({ players, onRefresh }: Props) {
  const [fullName, setFullName] = useState('');
  const [gameJersey, setGameJersey] = useState('');
  const [practiceJersey, setPracticeJersey] = useState('');
  const [position, setPosition] = useState('');
  const [visualNotes, setVisualNotes] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [importing, setImporting] = useState(false);
  const [adding, setAdding] = useState(false);
  const [photoBump, setPhotoBump] = useState(0);

  const photoCount = players.filter((p) => Boolean(p.photo_path)).length;

  function appendVisualChip(chip: string) {
    setVisualNotes((prev) => {
      const cleaned = prev.trim();
      if (cleaned.toLowerCase().includes(chip.toLowerCase())) return prev;
      return cleaned ? `${cleaned}, ${chip}` : chip;
    });
  }

  async function handleAdd(e: React.FormEvent) {
    e.preventDefault();
    if (!fullName.trim() || !gameJersey.trim()) return;
    setError('');
    setAdding(true);
    try {
      await api.createPlayer({
        full_name: fullName.trim(),
        game_jersey: gameJersey.trim(),
        practice_jersey: practiceJersey.trim(),
        position: position.trim(),
        grad_year: '',
        visual_notes: visualNotes.trim(),
        player_email: '',
        active: true,
      });
      setFullName('');
      setGameJersey('');
      setPracticeJersey('');
      setPosition('');
      setVisualNotes('');
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to add player.');
    } finally {
      setAdding(false);
    }
  }

  async function handleImportCsv(file: File) {
    setError('');
    setNotice('');
    setImporting(true);
    try {
      const res = await api.importRosterCsv(file);
      setNotice(
        `Imported ${res.imported} new players and updated ${res.updated} (${res.total_candidates} found in ${file.name}). Add practice jersey numbers, visual cues, or photos below.`,
      );
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to import roster CSV.');
    } finally {
      setImporting(false);
    }
  }

  async function handlePhotoUpload(playerId: string, file: File) {
    setError('');
    try {
      await api.uploadPlayerPhoto(playerId, file);
      setPhotoBump((n) => n + 1);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to upload player photo.');
    }
  }

  async function inlinePatch(id: string, patch: Partial<Player>) {
    setError('');
    try {
      await api.updatePlayer(id, patch);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update player.');
    }
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Team Roster &amp; Visual ID Key</h1>
          <p>
            Maintain separate <strong>Game #</strong>, <strong>Practice #</strong>, sideline visual cues, and optional player
            photos so the Swarm accurately distinguishes players on Hudl film.
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          {photoCount > 0 && (
            <a
              id="link-preview-visual-key"
              className="btn btn-secondary"
              href={`/api/roster/visual-key?v=${photoBump}`}
              target="_blank"
              rel="noreferrer"
            >
              <ExternalLink size={15} /> Preview Visual Key ({photoCount})
            </a>
          )}
          <label className="btn btn-dark" style={{ cursor: 'pointer', opacity: importing ? 0.65 : 1 }}>
            <Upload size={15} /> {importing ? 'Importing CSV…' : 'Import Roster from GameStats.csv'}
            <input
              id="input-roster-import-csv"
              type="file"
              accept=".csv,text/csv,.tsv,.txt"
              style={{ display: 'none' }}
              disabled={importing}
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = '';
                if (f) handleImportCsv(f);
              }}
            />
          </label>
        </div>
      </div>

      {error && (
        <div className="callout callout-danger" style={{ marginBottom: 16 }}>
          <AlertTriangle size={17} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{error}</span>
        </div>
      )}

      {notice && (
        <div className="callout callout-success" style={{ marginBottom: 16 }}>
          <CheckCircle2 size={17} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{notice}</span>
        </div>
      )}

      <section className="panel" style={{ marginBottom: 18 }}>
        <h2 className="panel-title" style={{ marginBottom: 12 }}>Add Player</h2>
        <form onSubmit={handleAdd} className="form-grid" style={{ alignItems: 'end' }}>
          <div className="field">
            <label>Player Name</label>
            <input className="input" value={fullName} onChange={(e) => setFullName(e.target.value)} placeholder="Chase Miller" required />
          </div>
          <div className="field">
            <label>Game Jersey #</label>
            <input className="input mono" value={gameJersey} onChange={(e) => setGameJersey(e.target.value)} placeholder="24" required />
          </div>
          <div className="field">
            <label>Practice Jersey #</label>
            <input className="input mono" value={practiceJersey} onChange={(e) => setPracticeJersey(e.target.value)} placeholder="45" />
          </div>
          <div className="field">
            <label>Position</label>
            <input className="input" value={position} onChange={(e) => setPosition(e.target.value)} placeholder="G / F / C" />
          </div>
          <div className="field">
            <label>Visual Cues (Shoes, Sleeve, Height, Hair)</label>
            <input className="input" value={visualNotes} onChange={(e) => setVisualNotes(e.target.value)} placeholder="e.g., neon shoes, white sleeve, 6'4" />
          </div>
          <button type="submit" className="btn btn-primary" disabled={adding}>
            <Plus size={15} /> Add Player
          </button>
        </form>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 10, alignItems: 'center' }}>
          <span style={{ fontSize: 12, color: 'var(--text-muted)', fontWeight: 600 }}>Quick visual cues:</span>
          {VISUAL_CUE_CHIPS.map((chip) => (
            <button
              key={chip}
              type="button"
              className="btn btn-ghost btn-sm"
              style={{ padding: '3px 8px', fontSize: 12 }}
              onClick={() => appendVisualChip(chip)}
            >
              + {chip}
            </button>
          ))}
        </div>
      </section>

      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Active Roster ({players.length})</h2>
            <p className="panel-subtitle">
              Click any cell to edit inline. Uploading player photos auto-builds a 1-image{' '}
              <strong>Roster Visual Key</strong> attached to Stage 1 video watchers.
            </p>
          </div>
        </div>
        {players.length === 0 ? (
          <p style={{ color: 'var(--text-muted)', margin: 0 }}>
            No players yet. Click <strong>Import Roster from GameStats.csv</strong> above to seed all players in one click.
          </p>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th style={{ width: 72 }}>Photo</th>
                  <th>Player</th>
                  <th style={{ width: 96 }}>Game #</th>
                  <th style={{ width: 108 }}>Practice #</th>
                  <th style={{ width: 96 }}>Pos</th>
                  <th>Visual Cues (Far-Sideline ID)</th>
                  <th style={{ width: 64 }}></th>
                </tr>
              </thead>
              <tbody>
                {players.map((p) => (
                  <tr key={p.id}>
                    <td>
                      <label
                        title="Upload player reference photo for Visual Key"
                        style={{
                          display: 'inline-flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          width: 40,
                          height: 40,
                          borderRadius: 8,
                          overflow: 'hidden',
                          cursor: 'pointer',
                          border: '1px solid var(--border-subtle)',
                          background: 'var(--surface-sunken)',
                          color: 'var(--text-muted)',
                        }}
                      >
                        {p.photo_path ? (
                          <img
                            src={`/api/roster/${p.id}/photo?v=${photoBump}`}
                            alt={p.full_name}
                            style={{ width: '100%', height: '100%', objectFit: 'cover' }}
                          />
                        ) : (
                          <Camera size={16} />
                        )}
                        <input
                          type="file"
                          accept="image/jpeg,image/png,image/webp"
                          style={{ display: 'none' }}
                          onChange={(e) => {
                            const f = e.target.files?.[0];
                            e.target.value = '';
                            if (f) handlePhotoUpload(p.id, f);
                          }}
                        />
                      </label>
                    </td>
                    <td style={{ fontWeight: 600 }}>{p.full_name}</td>
                    <td>
                      <input
                        className="input mono"
                        style={{ padding: '5px 8px', width: 70 }}
                        defaultValue={p.game_jersey}
                        onBlur={(e) => {
                          if (e.target.value !== p.game_jersey) inlinePatch(p.id, { game_jersey: e.target.value });
                        }}
                      />
                    </td>
                    <td>
                      <input
                        className="input mono"
                        style={{ padding: '5px 8px', width: 70 }}
                        defaultValue={p.practice_jersey}
                        placeholder={p.game_jersey}
                        onBlur={(e) => {
                          if (e.target.value !== p.practice_jersey) inlinePatch(p.id, { practice_jersey: e.target.value });
                        }}
                      />
                    </td>
                    <td>
                      <input
                        className="input"
                        style={{ padding: '5px 8px', width: 74 }}
                        defaultValue={p.position}
                        placeholder="G/F"
                        onBlur={(e) => {
                          if (e.target.value !== p.position) inlinePatch(p.id, { position: e.target.value });
                        }}
                      />
                    </td>
                    <td>
                      <input
                        className="input"
                        style={{ padding: '5px 8px' }}
                        defaultValue={p.visual_notes}
                        placeholder="Shoes, height, sleeve, lefty…"
                        onBlur={(e) => {
                          if (e.target.value !== p.visual_notes) inlinePatch(p.id, { visual_notes: e.target.value });
                        }}
                      />
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-danger-ghost btn-sm"
                        aria-label={`Delete ${p.full_name}`}
                        onClick={() => api.deletePlayer(p.id).then(onRefresh)}
                      >
                        <Trash2 size={14} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
