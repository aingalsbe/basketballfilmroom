import { useState } from 'react';
import { AlertTriangle, Check, CheckCircle2, Edit3, Shield, Sparkles, Trophy } from 'lucide-react';
import type {
  FocusFinding,
  ScoreboardVerification,
  ScoreboardWindowAudit,
  TeamBoxStats,
} from '../../types';
import { fmtPct, shooterPctBadgeClass } from './scoutHelpers';

export function ScoutProgressStepper({
  status,
  progressPct,
  statusMessage,
}: {
  status: string;
  progressPct: number;
  statusMessage: string;
}) {
  const steps = [
    { key: 'fetching_stream', label: '1. Film Prep' },
    { key: 'watching', label: '2. Watching & Audit' },
    { key: 'aggregating', label: '3. Verifying Stats' },
    { key: 'synthesizing', label: '4. Scouting Brief' },
  ];
  const order = ['queued', 'fetching_stream', 'watching', 'aggregating', 'synthesizing', 'ready'];
  const currentIdx = Math.max(0, order.indexOf(status));

  return (
    <section className="panel" style={{ marginBottom: 18 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
        <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          <Sparkles size={16} color="var(--hipfog-secondary)" />
          {statusMessage || 'Watching film & charting stats…'}
        </strong>
        <span className="mono" style={{ fontWeight: 700, color: 'var(--hipfog-primary)' }}>
          {progressPct}%
        </span>
      </div>
      <div className="progress-track">
        <div className="progress-fill" style={{ width: `${Math.max(5, progressPct)}%` }} />
      </div>
      <div className="stepper" aria-label="Scout Progress Steps">
        {steps.map((s, idx) => {
          const stepOrderIdx = idx + 1;
          const isDone = currentIdx > stepOrderIdx;
          const isActive = currentIdx === stepOrderIdx || (currentIdx === 0 && idx === 0);
          return (
            <div key={s.key} className={`stepper-step ${isDone ? 'done' : isActive ? 'active' : ''}`}>
              <span className="stepper-dot">{isDone ? <Check size={12} /> : idx + 1}</span>
              <span>{s.label}</span>
            </div>
          );
        })}
      </div>
    </section>
  );
}

export function ShooterPanel({ stats }: { stats: TeamBoxStats }) {
  return (
    <div className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title">{stats.team_name} — 3PT Shooters</h3>
          <p className="panel-subtitle">
            Players with 1+ made 3PT • Team 3PT:{' '}
            <strong className="mono">
              {stats.three_pt_made}/{stats.three_pt_attempted} ({fmtPct(stats.three_pt_pct)})
            </strong>
          </p>
        </div>
        {stats.jersey_color && <span className="tag">{stats.jersey_color}</span>}
      </div>

      {stats.three_pt_shooters.length === 0 ? (
        <div className="callout" style={{ fontSize: 13 }}>
          <span>No players identified with a made 3-point shot on film.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table className="data-table sticky-col">
            <thead>
              <tr>
                <th>Player #</th>
                <th>3PM / 3PA</th>
                <th>3PT %</th>
                <th>Made Timestamps</th>
              </tr>
            </thead>
            <tbody>
              {stats.three_pt_shooters.map((sh) => (
                <tr key={`${stats.team_key}-${sh.jersey_number}`}>
                  <td>
                    <span className="grade-badge grade-na mono" style={{ fontSize: 14 }}>
                      #{sh.jersey_number}
                    </span>
                  </td>
                  <td className="mono" style={{ fontWeight: 700 }}>
                    {sh.three_pt_made} / {sh.three_pt_attempted}
                  </td>
                  <td>
                    <span className={`grade-badge ${shooterPctBadgeClass(sh.three_pt_pct)}`}>
                      {sh.three_pt_pct.toFixed(1)}%
                    </span>
                  </td>
                  <td>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                      {sh.made_timestamps.map((ts, i) => (
                        <span key={`${ts}-${i}`} className="ts-chip" style={{ marginRight: 0 }}>
                          {ts}
                        </span>
                      ))}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {stats.unattributed_three_pt_attempted > 0 && (
        <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 10 }}>
          Unreadable jersey # on {stats.unattributed_three_pt_made}/{stats.unattributed_three_pt_attempted} additional
          team 3PT attempt(s) (included in team 3PT% total; edit jersey # in the Play-by-Play tab if visible).
        </div>
      )}
    </div>
  );
}

export function TopScorersPanel({ stats }: { stats: TeamBoxStats }) {
  const scorers = stats.top_scorers || [];
  return (
    <div className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
            <Trophy size={16} color="var(--hipfog-secondary)" /> {stats.team_name} — Top 2 Scorers
          </h3>
          <p className="panel-subtitle">Exact points computed from 2PT (×2), 3PT (×3), and Free Throws (×1).</p>
        </div>
        {stats.jersey_color && <span className="tag">{stats.jersey_color}</span>}
      </div>

      {scorers.length === 0 ? (
        <div className="callout" style={{ fontSize: 13 }}>
          <span>No scorers attributed by jersey # on film.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table className="data-table sticky-col">
            <thead>
              <tr>
                <th>Player #</th>
                <th>PTS</th>
                <th>2PT</th>
                <th>3PT</th>
                <th>FT</th>
                <th>Timestamps</th>
              </tr>
            </thead>
            <tbody>
              {scorers.map((sc) => (
                <tr key={`${stats.team_key}-sc-${sc.jersey_number}`}>
                  <td>
                    <span className="grade-badge grade-na mono" style={{ fontSize: 14 }}>
                      #{sc.jersey_number}
                    </span>
                  </td>
                  <td>
                    <span className="grade-badge grade-a mono" style={{ fontSize: 14 }}>
                      {sc.points} PTS
                    </span>
                  </td>
                  <td className="mono">
                    {sc.two_pt_made}/{sc.two_pt_attempted}
                  </td>
                  <td className="mono">
                    {sc.three_pt_made}/{sc.three_pt_attempted}
                  </td>
                  <td className="mono">
                    {sc.ft_made}/{sc.ft_attempted}
                  </td>
                  <td>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                      {sc.scoring_timestamps.slice(0, 5).map((ts, i) => (
                        <span key={`${ts}-${i}`} className="ts-chip" style={{ marginRight: 0 }}>
                          {ts}
                        </span>
                      ))}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function DefensesRunPanel({ stats }: { stats: TeamBoxStats }) {
  const defenses = stats.defenses_run || [];
  return (
    <div className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
            <Shield size={16} color="var(--hipfog-primary)" /> {stats.team_name} — Defenses Run
          </h3>
          <p className="panel-subtitle">Observed half-court &amp; full-court defensive schemes with usage share.</p>
        </div>
        {stats.jersey_color && <span className="tag">{stats.jersey_color}</span>}
      </div>

      {defenses.length === 0 ? (
        <div className="callout" style={{ fontSize: 13 }}>
          <span>No defensive schemes logged for {stats.team_name}.</span>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {defenses.map((d) => (
            <div
              key={`${stats.team_key}-def-${d.scheme_name}`}
              style={{
                border: '1px solid var(--border-subtle)',
                borderRadius: 'var(--radius-sm)',
                padding: '12px 14px',
                background: 'var(--bg-canvas)',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 6 }}>
                <strong style={{ fontSize: 14.5 }}>{d.scheme_name}</strong>
                <span className="tag tag-accent mono">
                  {d.estimated_share_pct.toFixed(0)}% ({d.occurrences} {d.occurrences === 1 ? 'possession' : 'possessions'})
                </span>
              </div>
              <div className="progress-track" style={{ height: 6, marginBottom: 8 }}>
                <div className="progress-fill" style={{ width: `${Math.min(100, Math.max(6, d.estimated_share_pct))}%` }} />
              </div>
              {d.notes.length > 0 && (
                <ul style={{ margin: '0 0 8px', paddingLeft: 18, fontSize: 13, color: 'var(--text-secondary)', display: 'flex', flexDirection: 'column', gap: 3 }}>
                  {d.notes.map((n, i) => (
                    <li key={i}>{n}</li>
                  ))}
                </ul>
              )}
              {d.timestamps.length > 0 && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {d.timestamps.slice(0, 8).map((ts, i) => (
                    <span key={`${ts}-${i}`} className="ts-chip" style={{ marginRight: 0 }}>
                      {ts}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function TopReboundersPanel({ stats }: { stats: TeamBoxStats }) {
  const rebs = stats.top_rebounders || [];
  return (
    <div className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title">{stats.team_name} — Top Rebounders</h3>
          <p className="panel-subtitle">
            Team Rebounds:{' '}
            <strong className="mono">
              {stats.total_rebounds} ({stats.offensive_rebounds} OFF / {stats.defensive_rebounds} DEF)
            </strong>
          </p>
        </div>
        {stats.jersey_color && <span className="tag">{stats.jersey_color}</span>}
      </div>

      {rebs.length === 0 ? (
        <div className="callout" style={{ fontSize: 13 }}>
          <span>No individual rebounders attributed by jersey # on film.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table className="data-table sticky-col">
            <thead>
              <tr>
                <th>Player #</th>
                <th>Total REB</th>
                <th>OFF</th>
                <th>DEF</th>
                <th>Timestamps</th>
              </tr>
            </thead>
            <tbody>
              {rebs.map((rb) => (
                <tr key={`${stats.team_key}-rb-${rb.jersey_number}`}>
                  <td>
                    <span className="grade-badge grade-na mono" style={{ fontSize: 14 }}>
                      #{rb.jersey_number}
                    </span>
                  </td>
                  <td className="mono" style={{ fontWeight: 700 }}>
                    {rb.total_rebounds}
                  </td>
                  <td className="mono">{rb.offensive_rebounds}</td>
                  <td className="mono">{rb.defensive_rebounds}</td>
                  <td>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                      {rb.rebound_timestamps.slice(0, 5).map((ts, i) => (
                        <span key={`${ts}-${i}`} className="ts-chip" style={{ marginRight: 0 }}>
                          {ts}
                        </span>
                      ))}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function FocusFindingsPanel({
  findings,
  teamAName,
  teamBName,
}: {
  findings: FocusFinding[];
  teamAName: string;
  teamBName: string;
}) {
  if (!findings.length) return null;
  return (
    <section className="panel" style={{ marginTop: 18 }}>
      <div className="panel-header">
        <div>
          <h2 className="panel-title">Tactical &amp; Custom Focus Findings</h2>
          <p className="panel-subtitle">Film-backed observations answering your selected focuses and custom instructions.</p>
        </div>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        {findings.map((f, idx) => (
          <div
            key={`${f.focus_key}-${idx}`}
            style={{
              border: '1px solid var(--border-subtle)',
              borderRadius: 'var(--radius-md)',
              padding: '15px 18px',
              background: 'var(--bg-canvas)',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap', marginBottom: 6 }}>
              <strong style={{ fontSize: 15 }}>{f.focus_title}</strong>
              {f.timestamps.length > 0 && (
                <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                  {f.timestamps.slice(0, 6).map((ts, i) => (
                    <span key={`${ts}-${i}`} className="ts-chip" style={{ marginRight: 0 }}>
                      {ts}
                    </span>
                  ))}
                </div>
              )}
            </div>
            {f.summary && <p style={{ margin: '0 0 10px', fontSize: 13.5, color: 'var(--text-secondary)' }}>{f.summary}</p>}
            {(f.team_a_notes.length > 0 || f.team_b_notes.length > 0) && (
              <div className="form-grid" style={{ gap: 14 }}>
                {f.team_a_notes.length > 0 && (
                  <div>
                    <div style={{ fontSize: 12, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-muted)', marginBottom: 5 }}>
                      {teamAName}
                    </div>
                    <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5, display: 'flex', flexDirection: 'column', gap: 4 }}>
                      {f.team_a_notes.map((n, i) => (
                        <li key={i}>{n}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {f.team_b_notes.length > 0 && (
                  <div>
                    <div style={{ fontSize: 12, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-muted)', marginBottom: 5 }}>
                      {teamBName}
                    </div>
                    <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5, display: 'flex', flexDirection: 'column', gap: 4 }}>
                      {f.team_b_notes.map((n, i) => (
                        <li key={i}>{n}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}

export function ScoreboardVerificationBanner({
  verification,
  teamAName,
  teamBName,
  officialA,
  officialB,
  onSaveOfficialScore,
  onInspectWindow,
}: {
  verification: ScoreboardVerification;
  teamAName: string;
  teamBName: string;
  officialA: number | null | undefined;
  officialB: number | null | undefined;
  onSaveOfficialScore: (a: number | null, b: number | null) => Promise<void>;
  onInspectWindow: (win: ScoreboardWindowAudit) => void;
}) {
  const [editingScore, setEditingScore] = useState(false);
  const [scoreAInput, setScoreAInput] = useState('');
  const [scoreBInput, setScoreBInput] = useState('');
  const [saving, setSaving] = useState(false);

  function openEditor() {
    setScoreAInput(
      officialA !== null && officialA !== undefined
        ? String(officialA)
        : verification.scoreboard_team_a !== null
          ? String(verification.scoreboard_team_a)
          : '',
    );
    setScoreBInput(
      officialB !== null && officialB !== undefined
        ? String(officialB)
        : verification.scoreboard_team_b !== null
          ? String(verification.scoreboard_team_b)
          : '',
    );
    setEditingScore(true);
  }

  async function handleSave() {
    const aTrim = scoreAInput.trim();
    const bTrim = scoreBInput.trim();
    const parsedA = aTrim === '' ? null : Number.parseInt(aTrim, 10);
    const parsedB = bTrim === '' ? null : Number.parseInt(bTrim, 10);
    if ((parsedA !== null && Number.isNaN(parsedA)) || (parsedB !== null && Number.isNaN(parsedB))) {
      return;
    }
    setSaving(true);
    try {
      await onSaveOfficialScore(parsedA, parsedB);
      setEditingScore(false);
    } finally {
      setSaving(false);
    }
  }

  async function handleClearOverride() {
    setSaving(true);
    try {
      await onSaveOfficialScore(null, null);
      setEditingScore(false);
    } finally {
      setSaving(false);
    }
  }

  const isVerified = verification.status === 'verified';
  const isWarning = verification.status === 'close' || verification.status === 'mismatch';
  const calloutClass = isVerified ? 'callout callout-success' : isWarning ? 'callout callout-warn' : 'callout';

  const badgeTitle = isVerified
    ? verification.source === 'coach_override'
      ? 'Official Score Verified'
      : 'Scoreboard Verified'
    : verification.status === 'close'
      ? 'Scoreboard Check: Minor Variance'
      : verification.status === 'mismatch'
        ? 'Scoreboard Discrepancy Detected'
        : 'Scoreboard Check';

  return (
    <div className={calloutClass} style={{ marginBottom: 18, alignItems: 'flex-start' }}>
      {isVerified ? (
        <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 2 }} />
      ) : (
        <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
      )}
      <div style={{ flex: 1 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <div className="meta-row">
            <strong>{badgeTitle}</strong>
            {verification.scoreboard_team_a !== null && verification.scoreboard_team_b !== null && (
              <span className="tag mono" style={{ fontWeight: 700 }}>
                {verification.source === 'coach_override' ? 'Official' : 'Scoreboard'}: {verification.scoreboard_team_a}–
                {verification.scoreboard_team_b}
              </span>
            )}
            <span className="tag mono">
              Charted: {verification.charted_team_a}–{verification.charted_team_b}
            </span>
            {verification.windows_rewatched > 0 && (
              <span className="tag">
                {verification.windows_rewatched} window{verification.windows_rewatched === 1 ? '' : 's'} auto-reconciled
              </span>
            )}
            {verification.gaps_backfilled > 0 && (
              <span className="tag">
                {verification.gaps_backfilled} skipped gap{verification.gaps_backfilled === 1 ? '' : 's'} backfilled
              </span>
            )}
            {verification.failed_windows > 0 && (
              <span className="tag" style={{ color: 'var(--danger-text)', background: 'var(--danger-bg)' }}>
                {verification.failed_windows} failed window{verification.failed_windows === 1 ? '' : 's'}
              </span>
            )}
          </div>

          {!editingScore && (
            <button type="button" className="btn btn-ghost btn-sm no-print" onClick={openEditor}>
              <Edit3 size={13} /> {verification.source === 'coach_override' ? 'Edit Official Score' : 'Set Official Score'}
            </button>
          )}
        </div>

        <div style={{ fontSize: 13, marginTop: 4 }}>{verification.summary}</div>

        {editingScore && (
          <div
            className="no-print"
            style={{
              display: 'flex',
              gap: 8,
              alignItems: 'center',
              flexWrap: 'wrap',
              marginTop: 10,
              paddingTop: 10,
              borderTop: '1px solid var(--border-subtle)',
            }}
          >
            <label style={{ fontSize: 12.5, fontWeight: 600 }}>{teamAName}:</label>
            <input
              type="number"
              min={0}
              max={250}
              className="input mono"
              style={{ width: 78, padding: '5px 8px' }}
              value={scoreAInput}
              onChange={(e) => setScoreAInput(e.target.value)}
              placeholder="PTS"
            />
            <label style={{ fontSize: 12.5, fontWeight: 600 }}>{teamBName}:</label>
            <input
              type="number"
              min={0}
              max={250}
              className="input mono"
              style={{ width: 78, padding: '5px 8px' }}
              value={scoreBInput}
              onChange={(e) => setScoreBInput(e.target.value)}
              placeholder="PTS"
            />
            <button type="button" className="btn btn-primary btn-sm" onClick={handleSave} disabled={saving}>
              {saving ? 'Saving…' : 'Verify Score'}
            </button>
            {verification.source === 'coach_override' && (
              <button type="button" className="btn btn-secondary btn-sm" onClick={handleClearOverride} disabled={saving}>
                Use Auto Scoreboard
              </button>
            )}
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditingScore(false)}>
              Cancel
            </button>
          </div>
        )}

        {verification.unresolved_windows.length > 0 && (
          <div style={{ marginTop: 10 }} className="no-print">
            <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-muted)', marginBottom: 6 }}>
              Windows with remaining score variance (click to inspect in Play-by-Play):
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {verification.unresolved_windows.map((win) => {
                const bits: string[] = [];
                if (win.diff_a !== 0) {
                  bits.push(`${teamAName} ${win.diff_a > 0 ? `+${win.diff_a}` : win.diff_a}`);
                }
                if (win.diff_b !== 0) {
                  bits.push(`${teamBName} ${win.diff_b > 0 ? `+${win.diff_b}` : win.diff_b}`);
                }
                return (
                  <button
                    key={`${win.window_index}-${win.start_ts}`}
                    type="button"
                    className="ts-chip"
                    style={{ cursor: 'pointer', border: '1px solid var(--border-strong)' }}
                    onClick={() => onInspectWindow(win)}
                    title={win.note || 'Filter Play-by-Play to this time window'}
                  >
                    {win.start_ts}–{win.end_ts} • {bits.join(', ')}
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
