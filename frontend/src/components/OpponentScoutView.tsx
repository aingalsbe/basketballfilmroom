import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ChevronRight,
  Crosshair,
  Download,
  Edit3,
  ExternalLink,
  FolderUp,
  Link2,
  Lock,
  Plus,
  RefreshCw,
  Save,
  Search,
  Shield,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Trophy,
  Upload,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  AppSettings,
  FocusFinding,
  FocusTargetTeam,
  HudlStreamInspectResponse,
  OpponentScoutDetail,
  OpponentScoutEvent,
  OpponentScoutListItem,
  ScoreboardVerification,
  ScoreboardWindowAudit,
  ScoutEventType,
  ScoutFocusTemplate,
  TeamBoxStats,
  TeamSide,
} from '../types';

interface Props {
  scouts: OpponentScoutListItem[];
  settings: AppSettings | null;
  onRefresh: () => void;
}

const RUNNING_STATUSES = ['queued', 'fetching_stream', 'watching', 'aggregating', 'synthesizing'];
const CORE_3_FOCUSES = ['three_pt_shooters', 'top_scorers', 'defenses_run'];

const ALWAYS_ON_STATS = [
  'Points (PTS)',
  '2PT %',
  '3PT %',
  'FT %',
  'Total Rebounds',
  'Offensive Rebounds',
  'Defensive Rebounds',
  'Assists',
  'Steals',
  'Turnovers',
];

const EVENT_LABELS: Record<ScoutEventType, string> = {
  two_pt_make: '2PT Make',
  two_pt_miss: '2PT Miss',
  three_pt_make: '3PT Make',
  three_pt_miss: '3PT Miss',
  ft_make: 'FT Make',
  ft_miss: 'FT Miss',
  offensive_rebound: 'Off. Rebound',
  defensive_rebound: 'Def. Rebound',
  turnover: 'Turnover',
  steal: 'Steal',
  assist: 'Assist',
};

function fmtDuration(sec: number): string {
  if (!sec || sec <= 0) return '';
  const total = Math.round(sec);
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (hrs > 0) return `${hrs}h ${mins}m`;
  return `${mins}m ${s}s`;
}

function fmtPct(pct: number | null | undefined): string {
  if (pct === null || pct === undefined || Number.isNaN(pct)) return '—';
  return `${pct.toFixed(1)}%`;
}

function shooterPctBadgeClass(pct: number): string {
  if (pct >= 40) return 'grade-a';
  if (pct >= 30) return 'grade-b';
  if (pct >= 20) return 'grade-c';
  return 'grade-df';
}

function teamInScope(teamKey: TeamSide, scope: FocusTargetTeam | undefined): boolean {
  if (!scope || scope === 'both') return true;
  return scope === teamKey;
}

// ---------------------------------------------------------------------------
// Reusable Sub-Panels for Scout Report Sections
// ---------------------------------------------------------------------------

function ShooterPanel({ stats }: { stats: TeamBoxStats }) {
  return (
    <div className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title">{stats.team_name} — 3PT Shooters</h3>
          <p className="panel-subtitle">
            Players with at least 1 made 3-pointer • Team 3PT:{' '}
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
          <table className="data-table">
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
          team 3PT attempt(s) (included in team 3PT% total; edit jersey # in the Play-by-Play log below if visible).
        </div>
      )}
    </div>
  );
}

function TopScorersPanel({ stats }: { stats: TeamBoxStats }) {
  const scorers = stats.top_scorers || [];
  return (
    <div className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
            <Trophy size={16} color="var(--accent)" /> {stats.team_name} — Top 2 Scorers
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
          <table className="data-table">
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

function DefensesRunPanel({ stats }: { stats: TeamBoxStats }) {
  const defenses = stats.defenses_run || [];
  return (
    <div className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
            <Shield size={16} color="var(--accent)" /> {stats.team_name} — Defenses Run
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

function TopReboundersPanel({ stats }: { stats: TeamBoxStats }) {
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
          <table className="data-table">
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

function FocusFindingsPanel({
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

// ---------------------------------------------------------------------------
// Reusable Configurable Focus Picker (Create Form & Edit/Re-Run Drawer)
// ---------------------------------------------------------------------------

interface FocusPickerProps {
  templates: ScoutFocusTemplate[];
  selectedSlugs: string[];
  onChangeSelected: (slugs: string[]) => void;
  targetTeam: FocusTargetTeam;
  onChangeTargetTeam: (target: FocusTargetTeam) => void;
  teamAName: string;
  teamBName: string;
  customNotes: string;
  onChangeCustomNotes: (notes: string) => void;
  onCreateTemplate: (name: string, promptInstructions: string) => Promise<void>;
  onDeleteTemplate: (templateId: string, slug: string) => Promise<void>;
}

function FocusPicker({
  templates,
  selectedSlugs,
  onChangeSelected,
  targetTeam,
  onChangeTargetTeam,
  teamAName,
  teamBName,
  customNotes,
  onChangeCustomNotes,
  onCreateTemplate,
  onDeleteTemplate,
}: FocusPickerProps) {
  const [showNewForm, setShowNewForm] = useState(false);
  const [newName, setNewName] = useState('');
  const [newPrompt, setNewPrompt] = useState('');
  const [savingNew, setSavingNew] = useState(false);

  const selectedSet = useMemo(() => new Set(selectedSlugs), [selectedSlugs]);

  function toggleSlug(slug: string) {
    if (selectedSet.has(slug)) {
      onChangeSelected(selectedSlugs.filter((s) => s !== slug));
    } else {
      onChangeSelected([...selectedSlugs, slug]);
    }
  }

  async function handleSaveCustomTemplate() {
    if (!newName.trim()) return;
    setSavingNew(true);
    try {
      await onCreateTemplate(newName.trim(), newPrompt.trim());
      setNewName('');
      setNewPrompt('');
      setShowNewForm(false);
    } finally {
      setSavingNew(false);
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* Always-On General Stats Banner */}
      <div
        style={{
          border: '1px solid var(--border-subtle)',
          borderLeft: '4px solid var(--accent)',
          borderRadius: 'var(--radius-md)',
          padding: '12px 15px',
          background: 'var(--bg-warm-tint)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
          <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13.5 }}>
            <Lock size={14} color="var(--accent)" /> General Team Stats — Always Included (Both Teams)
          </strong>
          <span className="tag tag-accent">Default On</span>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
          {ALWAYS_ON_STATS.map((stat) => (
            <span key={stat} className="tag" style={{ background: 'var(--bg-surface)', border: '1px solid var(--border-subtle)' }}>
              {stat}
            </span>
          ))}
        </div>
      </div>

      {/* Target Team Scope + Quick Presets */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text-secondary)' }}>Extra Focuses Target:</span>
          <div className="segmented" role="tablist" aria-label="Focus Target Team">
            <button
              type="button"
              className={targetTeam === 'both' ? 'active' : ''}
              onClick={() => onChangeTargetTeam('both')}
            >
              Both Teams
            </button>
            <button
              type="button"
              className={targetTeam === 'team_a' ? 'active' : ''}
              onClick={() => onChangeTargetTeam('team_a')}
            >
              {teamAName.trim() || 'Team A'}
            </button>
            <button
              type="button"
              className={targetTeam === 'team_b' ? 'active' : ''}
              onClick={() => onChangeTargetTeam('team_b')}
            >
              {teamBName.trim() || 'Team B'}
            </button>
          </div>
        </div>

        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => onChangeSelected(CORE_3_FOCUSES.filter((s) => templates.some((t) => t.slug === s)))}
          >
            Core 3
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => onChangeSelected(templates.map((t) => t.slug))}
          >
            Select All
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => onChangeSelected([])}
          >
            General Stats Only
          </button>
        </div>
      </div>

      {/* Selectable Focus Checkboxes Grid */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(270px, 1fr))',
          gap: 10,
        }}
      >
        {templates.map((tpl) => {
          const checked = selectedSet.has(tpl.slug);
          return (
            <label
              key={tpl.id}
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 10,
                padding: '12px 13px',
                borderRadius: 'var(--radius-md)',
                border: checked ? '1.5px solid var(--accent)' : '1px solid var(--border-subtle)',
                background: checked ? 'var(--accent-soft)' : 'var(--bg-canvas)',
                cursor: 'pointer',
                transition: 'border-color 140ms ease, background 140ms ease',
              }}
            >
              <input
                type="checkbox"
                checked={checked}
                onChange={() => toggleSlug(tpl.slug)}
                style={{ marginTop: 3, accentColor: 'var(--accent)' }}
              />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                  <span style={{ fontWeight: 700, fontSize: 13.5, color: 'var(--text-primary)' }}>{tpl.name}</span>
                  {!tpl.is_builtin && (
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-sm"
                      style={{ padding: '2px 5px' }}
                      title="Delete saved custom focus"
                      onClick={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        void onDeleteTemplate(tpl.id, tpl.slug);
                      }}
                    >
                      <Trash2 size={13} />
                    </button>
                  )}
                </div>
                {tpl.description && (
                  <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 3, lineHeight: 1.4 }}>
                    {tpl.description}
                  </div>
                )}
                {!tpl.is_builtin && (
                  <span className="tag" style={{ marginTop: 5, fontSize: 10.5 }}>
                    Saved Custom Focus
                  </span>
                )}
              </div>
            </label>
          );
        })}
      </div>

      {/* Inline "+ New Saved Focus" Reusable Builder */}
      <div>
        {!showNewForm ? (
          <button
            id="btn-new-saved-focus"
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setShowNewForm(true)}
          >
            <Plus size={14} /> New Saved Focus (Reusable for Future Scouts)
          </button>
        ) : (
          <div
            style={{
              border: '1px solid var(--border-strong)',
              borderRadius: 'var(--radius-md)',
              padding: 14,
              background: 'var(--bg-canvas)',
              display: 'flex',
              flexDirection: 'column',
              gap: 10,
            }}
          >
            <div style={{ fontWeight: 700, fontSize: 13.5 }}>Save a Reusable Custom Scout Focus</div>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="new-focus-name">Focus Name</label>
                <input
                  id="new-focus-name"
                  className="input"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="e.g., BLOB & SLOB Plays"
                />
              </div>
              <div className="field">
                <label htmlFor="new-focus-prompt">What Should the AI Watch For?</label>
                <input
                  id="new-focus-prompt"
                  className="input"
                  value={newPrompt}
                  onChange={(e) => setNewPrompt(e.target.value)}
                  placeholder="e.g., Chart baseline/sideline inbound formations, primary cutters, and who inbounds."
                />
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <button
                id="btn-save-custom-focus"
                type="button"
                className="btn btn-dark btn-sm"
                disabled={savingNew || !newName.trim()}
                onClick={handleSaveCustomTemplate}
              >
                <Save size={14} /> {savingNew ? 'Saving…' : 'Save & Select Focus'}
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setShowNewForm(false)}>
                Cancel
              </button>
            </div>
          </div>
        )}
      </div>

      {/* General Free-Text Focus Notes Box */}
      <div className="field">
        <label htmlFor="scout-custom-focus-notes">Other Focuses / Specific Questions for This Game (Optional)</label>
        <textarea
          id="scout-custom-focus-notes"
          className="textarea"
          value={customNotes}
          onChange={(e) => onChangeCustomNotes(e.target.value)}
          placeholder="e.g., Watch how they guard high ball screens, whether #14 can finish with their left hand, and who handles the ball against full-court pressure..."
        />
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Scoreboard Verification & Discrepancy Drill-Down Banner
// ---------------------------------------------------------------------------

function ScoreboardVerificationBanner({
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
  const calloutClass = isVerified ? 'callout callout-success' : 'callout';
  const warningStyle = isWarning
    ? { borderColor: 'var(--accent)', background: 'rgba(217, 119, 6, 0.08)' }
    : undefined;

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
    <div className={calloutClass} style={{ marginBottom: 18, alignItems: 'flex-start', ...warningStyle }}>
      {isVerified ? (
        <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 2 }} />
      ) : (
        <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2, color: isWarning ? 'var(--accent)' : undefined }} />
      )}
      <div style={{ flex: 1 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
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
              <span className="tag" style={{ borderColor: 'var(--danger)', color: 'var(--danger)' }}>
                {verification.failed_windows} failed window{verification.failed_windows === 1 ? '' : 's'}
              </span>
            )}
          </div>

          {!editingScore && (
            <button type="button" className="btn btn-ghost btn-sm" onClick={openEditor}>
              <Edit3 size={13} /> {verification.source === 'coach_override' ? 'Edit Official Score' : 'Set Official Score'}
            </button>
          )}
        </div>

        <div style={{ fontSize: 13, marginTop: 4 }}>{verification.summary}</div>

        {editingScore && (
          <div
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
          <div style={{ marginTop: 10 }}>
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

// ---------------------------------------------------------------------------
// Main OpponentScoutView Component
// ---------------------------------------------------------------------------

export function OpponentScoutView({ scouts, settings, onRefresh }: Props) {
  const [activeScoutId, setActiveScoutId] = useState<string | null>(null);
  const [detail, setDetail] = useState<OpponentScoutDetail | null>(null);

  // Reusable Scout Focus Library
  const [focusTemplates, setFocusTemplates] = useState<ScoutFocusTemplate[]>([]);
  const [selectedFocuses, setSelectedFocuses] = useState<string[]>(CORE_3_FOCUSES);
  const [focusTargetTeam, setFocusTargetTeam] = useState<FocusTargetTeam>('both');
  const [customFocusNotes, setCustomFocusNotes] = useState('');

  // Create form state
  const [hudlUrl, setHudlUrl] = useState('');
  const [inspecting, setInspecting] = useState(false);
  const [streamInfo, setStreamInfo] = useState<HudlStreamInspectResponse | null>(null);
  const [title, setTitle] = useState('');
  const [gameDate, setGameDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [teamAName, setTeamAName] = useState('');
  const [teamAColor, setTeamAColor] = useState('');
  const [teamBName, setTeamBName] = useState('');
  const [teamBColor, setTeamBColor] = useState('');
  const [startTs, setStartTs] = useState('');
  const [endTs, setEndTs] = useState('');
  const [localFile, setLocalFile] = useState<File | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [uploadStatus, setUploadStatus] = useState('');
  const [uploadPct, setUploadPct] = useState<number | null>(null);
  const [formError, setFormError] = useState('');

  // Detail state
  const [detailError, setDetailError] = useState('');
  const [publishing, setPublishing] = useState(false);
  const [publishMsg, setPublishMsg] = useState<{ text: string; url?: string } | null>(null);
  const [eventTeamFilter, setEventTeamFilter] = useState<'all' | TeamSide>('all');
  const [eventCatFilter, setEventCatFilter] = useState<'all' | '3pt' | '2pt' | 'ft' | 'reb' | 'tov_stl' | 'ast'>('all');
  const [timeWindowFilter, setTimeWindowFilter] = useState<{ startSec: number; endSec: number; label: string } | null>(null);
  const [editMode, setEditMode] = useState(false);
  const [draftEvents, setDraftEvents] = useState<OpponentScoutEvent[]>([]);
  const [savingEvents, setSavingEvents] = useState(false);

  // Edit Focuses & Re-Run drawer state in Detail view
  const [editingFocuses, setEditingFocuses] = useState(false);
  const [editFocusSlugs, setEditFocusSlugs] = useState<string[]>([]);
  const [editFocusTarget, setEditFocusTarget] = useState<FocusTargetTeam>('both');
  const [editFocusNotes, setEditFocusNotes] = useState('');
  const [savingFocuses, setSavingFocuses] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .listScoutFocusTemplates()
      .then((list) => {
        if (cancelled) return;
        setFocusTemplates(list);
        const defaults = list.filter((t) => t.default_enabled).map((t) => t.slug);
        if (defaults.length > 0) {
          setSelectedFocuses(defaults);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const loadDetail = useCallback(
    async (id: string) => {
      try {
        const data = await api.getOpponentScout(id);
        setDetail(data);
        if (!editMode && data.events_json) {
          setDraftEvents(data.events_json);
        }
      } catch (e) {
        setDetailError(e instanceof Error ? e.message : 'Failed to load opponent scout');
      }
    },
    [editMode],
  );

  function openScoutDetail(id: string) {
    setDetailError('');
    setPublishMsg(null);
    setEditMode(false);
    setEditingFocuses(false);
    setTimeWindowFilter(null);
    setDetail(null);
    setActiveScoutId(id);
  }

  function closeScoutDetail() {
    setActiveScoutId(null);
    setDetail(null);
    setDetailError('');
    setPublishMsg(null);
    setEditMode(false);
    setEditingFocuses(false);
    setTimeWindowFilter(null);
  }

  useEffect(() => {
    if (!activeScoutId) return;
    let cancelled = false;
    api
      .getOpponentScout(activeScoutId)
      .then((data) => {
        if (cancelled) return;
        setDetail(data);
        if (data.events_json) {
          setDraftEvents(data.events_json);
        }
      })
      .catch((e) => {
        if (!cancelled) {
          setDetailError(e instanceof Error ? e.message : 'Failed to load opponent scout');
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeScoutId]);

  const detailStatus = detail?.status;
  useEffect(() => {
    if (!activeScoutId || !detailStatus) return;
    if (RUNNING_STATUSES.includes(detailStatus)) {
      const timer = setInterval(() => {
        void loadDetail(activeScoutId);
      }, 1500);
      return () => clearInterval(timer);
    }
  }, [activeScoutId, detailStatus, loadDetail]);

  async function handleCreateFocusTemplate(name: string, promptInstructions: string, applyToEdit = false) {
    const created = await api.createScoutFocusTemplate({
      name,
      description: promptInstructions || name,
      prompt_instructions: promptInstructions || name,
      default_enabled: false,
    });
    setFocusTemplates((prev) => [...prev, created]);
    if (applyToEdit) {
      setEditFocusSlugs((prev) => (prev.includes(created.slug) ? prev : [...prev, created.slug]));
    } else {
      setSelectedFocuses((prev) => (prev.includes(created.slug) ? prev : [...prev, created.slug]));
    }
  }

  async function handleDeleteFocusTemplate(templateId: string, slug: string) {
    await api.deleteScoutFocusTemplate(templateId);
    setFocusTemplates((prev) => prev.filter((t) => t.id !== templateId));
    setSelectedFocuses((prev) => prev.filter((s) => s !== slug));
    setEditFocusSlugs((prev) => prev.filter((s) => s !== slug));
  }

  async function handleInspectStream() {
    if (!hudlUrl.trim()) {
      setFormError('Paste a Hudl Fan watch URL (e.g., https://fan.hudl.com/.../watch?b=...) first.');
      return;
    }
    setFormError('');
    setInspecting(true);
    try {
      const info = await api.inspectHudlStream(hudlUrl.trim());
      setStreamInfo(info);
      if (info.title) setTitle(info.title);
      if (info.game_date) setGameDate(info.game_date);
      if (info.suggested_team_a) setTeamAName(info.suggested_team_a);
      if (info.suggested_team_b) setTeamBName(info.suggested_team_b);
    } catch (e) {
      setFormError(e instanceof Error ? e.message : 'Could not inspect Hudl stream URL.');
      setStreamInfo(null);
    } finally {
      setInspecting(false);
    }
  }

  async function handleCreateAndLaunch(e: React.FormEvent) {
    e.preventDefault();
    setFormError('');
    const effectiveTeamA = teamAName.trim() || 'Team A';
    const effectiveTeamB = teamBName.trim() || 'Team B';
    const effectiveTitle = title.trim() || `${effectiveTeamA} vs ${effectiveTeamB}`;

    if (!hudlUrl.trim() && !localFile && settings?.gemini_configured) {
      setFormError('Paste a Hudl stream URL or attach a local MP4 video to analyze live film.');
      return;
    }

    setSubmitting(true);
    try {
      const created = await api.createOpponentScout({
        title: effectiveTitle,
        game_date: gameDate,
        hudl_url: hudlUrl.trim(),
        team_a_name: effectiveTeamA,
        team_a_color: teamAColor.trim(),
        team_b_name: effectiveTeamB,
        team_b_color: teamBColor.trim(),
        start_ts: startTs.trim(),
        end_ts: endTs.trim(),
        focus_target_team: focusTargetTeam,
        selected_focuses: selectedFocuses,
        custom_focus_notes: customFocusNotes.trim(),
      });

      if (localFile) {
        const useGcs = Boolean(settings?.gcs_enabled);
        const totalMb = (localFile.size / (1024 * 1024)).toFixed(0);
        setUploadPct(0);
        setUploadStatus(`Uploading ${localFile.name} (0 / ${totalMb} MB)…`);
        await api.uploadOpponentScoutVideo(
          created.id,
          localFile,
          (pct, loaded, total) => {
            setUploadPct(pct);
            const loadedMb = (loaded / (1024 * 1024)).toFixed(0);
            const totMb = (total / (1024 * 1024)).toFixed(0);
            setUploadStatus(`Uploading MP4${useGcs ? ' → GCS' : ''}… ${pct}% (${loadedMb} / ${totMb} MB)`);
          },
          useGcs,
        );
      }

      setUploadStatus('Starting Opponent Scout…');
      await api.runOpponentScout(created.id);
      onRefresh();
      openScoutDetail(created.id);
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Could not launch Opponent Scout.');
    } finally {
      setSubmitting(false);
      setUploadStatus('');
      setUploadPct(null);
    }
  }

  async function handleDeleteScout(e: React.MouseEvent, id: string) {
    e.stopPropagation();
    await api.deleteOpponentScout(id);
    if (activeScoutId === id) {
      closeScoutDetail();
    }
    onRefresh();
  }

  async function handleRerun() {
    if (!detail) return;
    setDetailError('');
    await api.runOpponentScout(detail.id);
    await loadDetail(detail.id);
  }

  function openEditFocuses() {
    if (!detail) return;
    const current =
      detail.selected_focuses_json ??
      detail.report_json?.selected_focus_keys ??
      ['three_pt_shooters'];
    setEditFocusSlugs([...current]);
    setEditFocusTarget(detail.focus_target_team || detail.report_json?.focus_target_team || 'both');
    setEditFocusNotes(detail.custom_focus_notes || detail.report_json?.custom_focus_notes || '');
    setEditingFocuses(true);
  }

  async function handleSaveFocusesAndRerun() {
    if (!detail) return;
    setSavingFocuses(true);
    setDetailError('');
    try {
      await api.updateOpponentScoutFocuses(detail.id, {
        focus_target_team: editFocusTarget,
        selected_focuses: editFocusSlugs,
        custom_focus_notes: editFocusNotes.trim(),
      });
      await api.runOpponentScout(detail.id);
      setEditingFocuses(false);
      await loadDetail(detail.id);
      onRefresh();
    } catch (e) {
      setDetailError(e instanceof Error ? e.message : 'Failed to update focuses & re-run');
    } finally {
      setSavingFocuses(false);
    }
  }

  async function handlePublishDrive() {
    if (!detail) return;
    setPublishing(true);
    setDetailError('');
    try {
      const res = await api.publishOpponentScoutDrive(detail.id);
      setPublishMsg({ text: res.message, url: res.doc_url || res.folder_url || undefined });
      await loadDetail(detail.id);
    } catch (e) {
      setDetailError(e instanceof Error ? e.message : 'Publish failed');
    } finally {
      setPublishing(false);
    }
  }

  async function handleDeleteVideo() {
    if (!detail) return;
    const updated = await api.deleteOpponentScoutVideo(detail.id);
    setDetail(updated);
  }

  async function handleSaveEditedEvents() {
    if (!detail) return;
    setSavingEvents(true);
    setDetailError('');
    try {
      const updated = await api.updateOpponentScoutEvents(detail.id, draftEvents);
      setDetail(updated);
      setDraftEvents(updated.events_json || []);
      setEditMode(false);
      onRefresh();
    } catch (e) {
      setDetailError(e instanceof Error ? e.message : 'Failed to recalculate stats');
    } finally {
      setSavingEvents(false);
    }
  }

  async function handleSaveOfficialScore(a: number | null, b: number | null) {
    if (!detail) return;
    setDetailError('');
    try {
      const updated = await api.updateOpponentScoutOfficialScore(detail.id, {
        official_score_team_a: a,
        official_score_team_b: b,
      });
      setDetail(updated);
    } catch (e) {
      setDetailError(e instanceof Error ? e.message : 'Failed to save official score');
    }
  }

  function handleInspectWindow(win: ScoreboardWindowAudit) {
    setEventTeamFilter('all');
    setEventCatFilter('all');
    setTimeWindowFilter({
      startSec: Math.max(0, win.start_sec - 4),
      endSec: win.end_sec + 4,
      label: `${win.start_ts}–${win.end_ts}`,
    });
    const el = document.getElementById('scout-play-by-play');
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  function addManualEvent() {
    setDraftEvents((prev) => [
      ...prev,
      {
        timestamp: timeWindowFilter ? timeWindowFilter.label.split('–')[0] || '00:00' : '00:00',
        timestamp_sec: timeWindowFilter ? timeWindowFilter.startSec : 0,
        team: 'team_a',
        event_type: 'two_pt_make',
        player_jersey: '',
        jersey_color_seen: '',
        confidence: 'high',
        description: 'Manual coach entry',
      },
    ]);
  }

  const filteredEvents = useMemo(() => {
    const src = editMode ? draftEvents : detail?.events_json || [];
    return src
      .map((ev, origIdx) => ({ ev, origIdx }))
      .filter(({ ev }) => {
        if (timeWindowFilter && (ev.timestamp_sec < timeWindowFilter.startSec || ev.timestamp_sec > timeWindowFilter.endSec)) {
          return false;
        }
        if (eventTeamFilter !== 'all' && ev.team !== eventTeamFilter) return false;
        if (eventCatFilter === '3pt') return ev.event_type === 'three_pt_make' || ev.event_type === 'three_pt_miss';
        if (eventCatFilter === '2pt') return ev.event_type === 'two_pt_make' || ev.event_type === 'two_pt_miss';
        if (eventCatFilter === 'ft') return ev.event_type === 'ft_make' || ev.event_type === 'ft_miss';
        if (eventCatFilter === 'reb') return ev.event_type === 'offensive_rebound' || ev.event_type === 'defensive_rebound';
        if (eventCatFilter === 'tov_stl') return ev.event_type === 'turnover' || ev.event_type === 'steal';
        if (eventCatFilter === 'ast') return ev.event_type === 'assist';
        return true;
      });
  }, [editMode, draftEvents, detail?.events_json, eventTeamFilter, eventCatFilter, timeWindowFilter]);

  const templateNameBySlug = useMemo(() => {
    const map: Record<string, string> = {};
    for (const t of focusTemplates) map[t.slug] = t.name;
    return map;
  }, [focusTemplates]);

  // -------------------------------------------------------------------------
  // Detail View
  // -------------------------------------------------------------------------
  if (activeScoutId) {
    if (!detail) {
      return (
        <div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={closeScoutDetail}>
            <ArrowLeft size={14} /> Back to Opponent Scouts
          </button>
          <div className="panel" style={{ marginTop: 12 }}>
            {detailError || 'Loading Opponent Scout…'}
          </div>
        </div>
      );
    }

    const isRunning = RUNNING_STATUSES.includes(detail.status);
    const report = detail.report_json;
    const teamA = report?.team_a;
    const teamB = report?.team_b;
    const brief = report?.scouting_brief;
    const sbVerification = report?.scoreboard_verification;
    const activeKeys = new Set(
      report?.selected_focus_keys ?? detail.selected_focuses_json ?? ['three_pt_shooters'],
    );
    const activeTarget: FocusTargetTeam = report?.focus_target_team || detail.focus_target_team || 'both';
    const focusLabels =
      report?.selected_focus_labels ||
      (detail.selected_focuses_json || []).map((slug) => templateNameBySlug[slug] || slug);

    const ptsA = teamA ? (teamA.points ?? teamA.two_pt_made * 2 + teamA.three_pt_made * 3 + (teamA.ft_made ?? 0)) : 0;
    const ptsB = teamB ? (teamB.points ?? teamB.two_pt_made * 2 + teamB.three_pt_made * 3 + (teamB.ft_made ?? 0)) : 0;
    const ftMadeA = teamA?.ft_made ?? 0;
    const ftAttA = teamA?.ft_attempted ?? 0;
    const ftPctA = teamA?.ft_pct !== undefined ? teamA.ft_pct : ftAttA > 0 ? Math.round((ftMadeA / ftAttA) * 1000) / 10 : null;
    const ftMadeB = teamB?.ft_made ?? 0;
    const ftAttB = teamB?.ft_attempted ?? 0;
    const ftPctB = teamB?.ft_pct !== undefined ? teamB.ft_pct : ftAttB > 0 ? Math.round((ftMadeB / ftAttB) * 1000) / 10 : null;

    const statRows =
      teamA && teamB
        ? [
            {
              label: 'Total Points (PTS)',
              a: `${ptsA} PTS`,
              b: `${ptsB} PTS`,
              highlight: true,
            },
            {
              label: '2PT %',
              a: `${teamA.two_pt_made}/${teamA.two_pt_attempted} (${fmtPct(teamA.two_pt_pct)})`,
              b: `${teamB.two_pt_made}/${teamB.two_pt_attempted} (${fmtPct(teamB.two_pt_pct)})`,
              highlight: true,
            },
            {
              label: '3PT %',
              a: `${teamA.three_pt_made}/${teamA.three_pt_attempted} (${fmtPct(teamA.three_pt_pct)})`,
              b: `${teamB.three_pt_made}/${teamB.three_pt_attempted} (${fmtPct(teamB.three_pt_pct)})`,
              highlight: true,
            },
            {
              label: 'Free Throws (FT %)',
              a: `${ftMadeA}/${ftAttA} (${fmtPct(ftPctA)})`,
              b: `${ftMadeB}/${ftAttB} (${fmtPct(ftPctB)})`,
              highlight: true,
            },
            {
              label: 'Total Rebounds',
              a: String(teamA.total_rebounds),
              b: String(teamB.total_rebounds),
              highlight: false,
            },
            {
              label: 'Offensive Rebounds',
              a: String(teamA.offensive_rebounds),
              b: String(teamB.offensive_rebounds),
              highlight: false,
            },
            {
              label: 'Defensive Rebounds',
              a: String(teamA.defensive_rebounds),
              b: String(teamB.defensive_rebounds),
              highlight: false,
            },
            {
              label: 'Assists',
              a: String(teamA.assists),
              b: String(teamB.assists),
              highlight: false,
            },
            {
              label: 'Steals',
              a: String(teamA.steals),
              b: String(teamB.steals),
              highlight: false,
            },
            {
              label: 'Turnovers',
              a: String(teamA.turnovers),
              b: String(teamB.turnovers),
              highlight: false,
            },
          ]
        : [];

    return (
      <div>
        <div style={{ marginBottom: 14 }}>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => {
              closeScoutDetail();
              onRefresh();
            }}
          >
            <ArrowLeft size={14} /> All Opponent Scouts
          </button>
        </div>

        <div className="page-header">
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4, flexWrap: 'wrap' }}>
              <span className="tag tag-accent">OPPONENT SCOUT</span>
              {detail.game_date && <span className="tag mono">{detail.game_date}</span>}
              <span className="tag">{detail.execution_mode === 'live' ? 'Live Gemini' : 'Demo Mode'}</span>
              {detail.duration_sec > 0 && <span className="tag mono">{fmtDuration(detail.duration_sec)}</span>}
              {(detail.start_ts || detail.end_ts) && (
                <span className="tag mono">
                  Clip: {detail.start_ts || '00:00'}–{detail.end_ts || 'End'}
                </span>
              )}
              {activeTarget !== 'both' && (
                <span className="tag">
                  Focus Target: {activeTarget === 'team_a' ? detail.team_a_name : detail.team_b_name}
                </span>
              )}
            </div>
            <h1>{detail.title}</h1>
            <p>
              <strong>{detail.team_a_name}</strong>
              {detail.team_a_color ? ` (${detail.team_a_color})` : ''} vs{' '}
              <strong>{detail.team_b_name}</strong>
              {detail.team_b_color ? ` (${detail.team_b_color})` : ''}
              {detail.hudl_url && (
                <>
                  {' '}
                  •{' '}
                  <a href={detail.hudl_url} target="_blank" rel="noreferrer" style={{ color: 'var(--accent-text)' }}>
                    Hudl Stream <ExternalLink size={12} style={{ verticalAlign: 'middle' }} />
                  </a>
                </>
              )}
            </p>
            {focusLabels.length > 0 && (
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 8 }}>
                <span className="tag">General Stats</span>
                {focusLabels.map((lbl) => (
                  <span key={lbl} className="tag tag-accent">
                    {lbl}
                  </span>
                ))}
                {detail.custom_focus_notes && <span className="tag">+ Custom Note</span>}
              </div>
            )}
          </div>

          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            {detail.video_filename && !isRunning && (
              <button type="button" className="btn btn-danger-ghost btn-sm" onClick={handleDeleteVideo}>
                Delete Video (Free Disk)
              </button>
            )}
            <button type="button" className="btn btn-secondary" onClick={openEditFocuses} disabled={isRunning}>
              <SlidersHorizontal size={15} /> Edit Focuses
            </button>
            <button type="button" className="btn btn-secondary" onClick={handleRerun} disabled={isRunning}>
              <RefreshCw size={15} /> Re-Run Scout
            </button>
            {report && (
              <>
                <a href={`/api/opponent-scouts/${detail.id}/export-csv`} className="btn btn-secondary" download>
                  <Download size={15} /> Box Score CSV
                </a>
                <a
                  href={`/api/opponent-scouts/${detail.id}/export-play-by-play-csv`}
                  className="btn btn-secondary"
                  download
                >
                  <Download size={15} /> Play-by-Play CSV
                </a>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={handlePublishDrive}
                  disabled={publishing || isRunning}
                >
                  <FolderUp size={15} /> {publishing ? 'Publishing…' : 'Publish Google Doc'}
                </button>
              </>
            )}
          </div>
        </div>

        {/* Inline Edit Focuses & Re-Run Drawer */}
        {editingFocuses && (
          <section className="panel" style={{ marginBottom: 18, borderColor: 'var(--accent)' }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Edit Scout Focuses &amp; Re-Run</h2>
                <p className="panel-subtitle">
                  Change which focuses to chart for this game—reuses your already-staged video cache when available.
                </p>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditingFocuses(false)}>
                  Cancel
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={handleSaveFocusesAndRerun}
                  disabled={savingFocuses}
                >
                  <RefreshCw size={14} /> {savingFocuses ? 'Starting Re-Run…' : 'Save Focuses & Re-Run'}
                </button>
              </div>
            </div>
            <FocusPicker
              templates={focusTemplates}
              selectedSlugs={editFocusSlugs}
              onChangeSelected={setEditFocusSlugs}
              targetTeam={editFocusTarget}
              onChangeTargetTeam={setEditFocusTarget}
              teamAName={detail.team_a_name}
              teamBName={detail.team_b_name}
              customNotes={editFocusNotes}
              onChangeCustomNotes={setEditFocusNotes}
              onCreateTemplate={(name, prompt) => handleCreateFocusTemplate(name, prompt, true)}
              onDeleteTemplate={handleDeleteFocusTemplate}
            />
          </section>
        )}

        {(detailError || detail.status === 'failed' || detail.error_message) && (
          <div className="callout callout-danger" style={{ marginBottom: 16 }}>
            <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
            <div>
              <strong>{detail.status === 'failed' ? 'Opponent Scout Failed' : 'Error'}</strong>
              <div className="mono" style={{ marginTop: 4, fontSize: 12.5, wordBreak: 'break-word' }}>
                {detailError || detail.error_message || detail.status_message}
              </div>
            </div>
          </div>
        )}

        {publishMsg && (
          <div className="callout callout-success" style={{ marginBottom: 16 }}>
            <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 2 }} />
            <div>
              <span>{publishMsg.text}</span>
              {publishMsg.url && (
                <div style={{ marginTop: 4 }}>
                  <a href={publishMsg.url} target="_blank" rel="noreferrer" style={{ fontWeight: 700, color: 'inherit' }}>
                    Open in Google Drive <ExternalLink size={12} style={{ verticalAlign: 'middle' }} />
                  </a>
                </div>
              )}
            </div>
          </div>
        )}

        {isRunning && (
          <section className="panel" style={{ marginBottom: 18 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
              <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                <Sparkles size={16} color="var(--accent)" />
                {detail.status_message || 'Watching Hudl film & charting stats…'}
              </strong>
              <span className="mono" style={{ fontWeight: 700 }}>
                {detail.progress_pct}%
              </span>
            </div>
            <div className="progress-track">
              <div className="progress-fill" style={{ width: `${Math.max(5, detail.progress_pct)}%` }} />
            </div>
          </section>
        )}

        {report && teamA && teamB && (
          <>
            {/* Scoreboard Verification & Discrepancy Drill-Down */}
            <ScoreboardVerificationBanner
              verification={
                sbVerification || {
                  status: 'no_scoreboard',
                  source: 'none',
                  scoreboard_team_a: null,
                  scoreboard_team_b: null,
                  scoreboard_start_team_a: null,
                  scoreboard_start_team_b: null,
                  charted_team_a: ptsA,
                  charted_team_b: ptsB,
                  delta_team_a: 0,
                  delta_team_b: 0,
                  windows_checked: 0,
                  windows_rewatched: 0,
                  gaps_backfilled: 0,
                  failed_windows: 0,
                  summary: 'Enter an official final score to check it against the charted box score.',
                  unresolved_windows: [],
                }
              }
              teamAName={teamA.team_name}
              teamBName={teamB.team_name}
              officialA={detail.official_score_team_a}
              officialB={detail.official_score_team_b}
              onSaveOfficialScore={handleSaveOfficialScore}
              onInspectWindow={handleInspectWindow}
            />

            {/* Always-On General Team Stats Comparison */}
            <section className="panel">
              <div className="panel-header">
                <div>
                  <h2 className="panel-title">General Team Stats Comparison</h2>
                  <p className="panel-subtitle">
                    Always charted for both teams from {report.total_events_logged} film events.
                  </p>
                </div>
                <span className="tag mono">General Stats (Both Teams)</span>
              </div>

              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th style={{ width: '32%' }}>Stat Category</th>
                      <th style={{ width: '34%' }}>
                        {teamA.team_name}
                        {teamA.jersey_color ? ` (${teamA.jersey_color})` : ''}
                      </th>
                      <th style={{ width: '34%' }}>
                        {teamB.team_name}
                        {teamB.jersey_color ? ` (${teamB.jersey_color})` : ''}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {statRows.map((row) => (
                      <tr key={row.label}>
                        <td style={{ fontWeight: row.highlight ? 700 : 600 }}>{row.label}</td>
                        <td className="mono" style={{ fontWeight: row.highlight ? 700 : 600, fontSize: row.highlight ? 14.5 : 13.5 }}>
                          {row.a}
                        </td>
                        <td className="mono" style={{ fontWeight: row.highlight ? 700 : 600, fontSize: row.highlight ? 14.5 : 13.5 }}>
                          {row.b}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            {/* Focus: Identify 3PT Shooters */}
            {activeKeys.has('three_pt_shooters') && (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))',
                  gap: 18,
                  marginTop: 18,
                }}
              >
                {teamInScope('team_a', activeTarget) && <ShooterPanel stats={teamA} />}
                {teamInScope('team_b', activeTarget) && <ShooterPanel stats={teamB} />}
              </div>
            )}

            {/* Focus: Top 2 Scorers */}
            {activeKeys.has('top_scorers') && (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))',
                  gap: 18,
                  marginTop: 18,
                }}
              >
                {teamInScope('team_a', activeTarget) && <TopScorersPanel stats={teamA} />}
                {teamInScope('team_b', activeTarget) && <TopScorersPanel stats={teamB} />}
              </div>
            )}

            {/* Focus: Defenses Run */}
            {activeKeys.has('defenses_run') && (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))',
                  gap: 18,
                  marginTop: 18,
                }}
              >
                {teamInScope('team_a', activeTarget) && <DefensesRunPanel stats={teamA} />}
                {teamInScope('team_b', activeTarget) && <DefensesRunPanel stats={teamB} />}
              </div>
            )}

            {/* Focus: Top Rebounders */}
            {activeKeys.has('top_rebounders') && (
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))',
                  gap: 18,
                  marginTop: 18,
                }}
              >
                {teamInScope('team_a', activeTarget) && <TopReboundersPanel stats={teamA} />}
                {teamInScope('team_b', activeTarget) && <TopReboundersPanel stats={teamB} />}
              </div>
            )}

            {/* Focus: Tactical & Custom Focus Findings (Offensive Sets, Transition, Ball Handlers, Custom Saved & Free-Text) */}
            {brief?.focus_findings && brief.focus_findings.length > 0 && (
              <FocusFindingsPanel
                findings={brief.focus_findings}
                teamAName={teamA.team_name}
                teamBName={teamB.team_name}
              />
            )}

            {/* AI Scouting Brief */}
            {brief && (
              <section className="panel" style={{ marginTop: 18 }}>
                <div className="panel-header">
                  <div>
                    <h2 className="panel-title">Scouting Brief &amp; Game Plan</h2>
                    <p className="panel-subtitle">
                      Actionable summary grounded in the computed stats ({settings?.report_style === 'detailed' ? 'Detailed' : 'Clipboard'} style).
                    </p>
                  </div>
                </div>

                {brief.executive_summary && (
                  <div className="coach-notes-box" style={{ marginBottom: 16 }}>
                    <div
                      style={{
                        fontWeight: 700,
                        fontSize: 12.5,
                        textTransform: 'uppercase',
                        letterSpacing: '0.04em',
                        color: 'var(--accent-text)',
                        marginBottom: 4,
                      }}
                    >
                      Executive Summary
                    </div>
                    <p style={{ margin: 0 }}>{brief.executive_summary}</p>
                  </div>
                )}

                <div className="form-grid" style={{ gap: 18 }}>
                  {brief.perimeter_threat_notes.length > 0 && (
                    <div>
                      <h4 style={{ margin: '0 0 8px', fontSize: 13.5, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-muted)' }}>
                        3PT Perimeter Threats
                      </h4>
                      <ul style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 6 }}>
                        {brief.perimeter_threat_notes.map((n, i) => (
                          <li key={i}>{n}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {brief.game_plan_keys.length > 0 && (
                    <div>
                      <h4 style={{ margin: '0 0 8px', fontSize: 13.5, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-muted)' }}>
                        Game Plan Keys
                      </h4>
                      <ol style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 6 }}>
                        {brief.game_plan_keys.map((k, i) => (
                          <li key={i}>{k}</li>
                        ))}
                      </ol>
                    </div>
                  )}
                </div>

                {(brief.team_a_tendencies.length > 0 || brief.team_b_tendencies.length > 0) && (
                  <div className="form-grid" style={{ gap: 18, marginTop: 16, paddingTop: 16, borderTop: '1px solid var(--border-subtle)' }}>
                    <div>
                      <h4 style={{ margin: '0 0 8px', fontSize: 13.5 }}>{teamA.team_name} Tendencies</h4>
                      <ul style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 5 }}>
                        {brief.team_a_tendencies.map((t, i) => (
                          <li key={i}>{t}</li>
                        ))}
                      </ul>
                    </div>
                    <div>
                      <h4 style={{ margin: '0 0 8px', fontSize: 13.5 }}>{teamB.team_name} Tendencies</h4>
                      <ul style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 5 }}>
                        {brief.team_b_tendencies.map((t, i) => (
                          <li key={i}>{t}</li>
                        ))}
                      </ul>
                    </div>
                  </div>
                )}
              </section>
            )}

            {/* Charted Play-by-Play Verification & Coach Correction Table */}
            <section id="scout-play-by-play" className="panel" style={{ marginTop: 18 }}>
              <div className="panel-header">
                <div>
                  <h2 className="panel-title">Charted Play-by-Play Log ({filteredEvents.length})</h2>
                  <p className="panel-subtitle">
                    Verify any shot, jersey #, or stat — edits immediately recalculate General Stats, Points, Scoreboard Verification, 3PT Shooters, Top 2 Scorers, and Top Rebounders.
                  </p>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {!editMode ? (
                    <>
                      <a
                        href={`/api/opponent-scouts/${detail.id}/export-play-by-play-csv`}
                        className="btn btn-secondary btn-sm"
                        download
                      >
                        <Download size={14} /> Export Play-by-Play CSV
                      </a>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() => {
                          setDraftEvents(detail.events_json || []);
                          setEditMode(true);
                        }}
                      >
                        <Edit3 size={14} /> Edit / Verify Stats
                      </button>
                    </>
                  ) : (
                    <>
                      <button type="button" className="btn btn-secondary btn-sm" onClick={addManualEvent}>
                        <Plus size={14} /> Add Play
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        onClick={() => {
                          setDraftEvents(detail.events_json || []);
                          setEditMode(false);
                        }}
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={handleSaveEditedEvents}
                        disabled={savingEvents}
                      >
                        <Save size={14} /> {savingEvents ? 'Recalculating…' : 'Save & Recalculate Stats'}
                      </button>
                    </>
                  )}
                </div>
              </div>

              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center', marginBottom: 14 }}>
                <div className="segmented">
                  <button type="button" className={eventTeamFilter === 'all' ? 'active' : ''} onClick={() => setEventTeamFilter('all')}>
                    Both Teams
                  </button>
                  <button type="button" className={eventTeamFilter === 'team_a' ? 'active' : ''} onClick={() => setEventTeamFilter('team_a')}>
                    {teamA.team_name}
                  </button>
                  <button type="button" className={eventTeamFilter === 'team_b' ? 'active' : ''} onClick={() => setEventTeamFilter('team_b')}>
                    {teamB.team_name}
                  </button>
                </div>

                <select
                  className="select"
                  style={{ width: 'auto', minWidth: 180 }}
                  value={eventCatFilter}
                  onChange={(e) => setEventCatFilter(e.target.value as typeof eventCatFilter)}
                >
                  <option value="all">All Stat Events</option>
                  <option value="3pt">3PT Shots Only</option>
                  <option value="2pt">2PT Shots Only</option>
                  <option value="ft">Free Throws Only</option>
                  <option value="reb">Rebounds Only</option>
                  <option value="tov_stl">Turnovers &amp; Steals</option>
                  <option value="ast">Assists Only</option>
                </select>

                {timeWindowFilter && (
                  <button
                    type="button"
                    className="tag tag-accent mono"
                    style={{ cursor: 'pointer' }}
                    onClick={() => setTimeWindowFilter(null)}
                    title="Clear time window filter"
                  >
                    Window: {timeWindowFilter.label} ×
                  </button>
                )}
              </div>

              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Team</th>
                      <th>Stat</th>
                      <th>Player #</th>
                      <th>Play Description</th>
                      {editMode && <th />}
                    </tr>
                  </thead>
                  <tbody>
                    {filteredEvents.map(({ ev, origIdx }) => (
                      <tr key={`${origIdx}-${ev.timestamp}-${ev.event_type}`}>
                        <td className="mono">
                          {editMode ? (
                            <input
                              className="input mono"
                              style={{ width: 84, padding: '5px 8px' }}
                              value={ev.timestamp}
                              onChange={(e) =>
                                setDraftEvents((prev) =>
                                  prev.map((item, idx) => (idx === origIdx ? { ...item, timestamp: e.target.value, timestamp_sec: 0 } : item)),
                                )
                              }
                            />
                          ) : (
                            <span className="ts-chip">{ev.timestamp}</span>
                          )}
                        </td>
                        <td>
                          {editMode ? (
                            <select
                              className="select"
                              style={{ padding: '5px 8px', minWidth: 130 }}
                              value={ev.team}
                              onChange={(e) =>
                                setDraftEvents((prev) =>
                                  prev.map((item, idx) => (idx === origIdx ? { ...item, team: e.target.value as TeamSide } : item)),
                                )
                              }
                            >
                              <option value="team_a">{teamA.team_name}</option>
                              <option value="team_b">{teamB.team_name}</option>
                            </select>
                          ) : (
                            <strong>{ev.team === 'team_a' ? teamA.team_name : teamB.team_name}</strong>
                          )}
                        </td>
                        <td>
                          {editMode ? (
                            <select
                              className="select"
                              style={{ padding: '5px 8px', minWidth: 130 }}
                              value={ev.event_type}
                              onChange={(e) =>
                                setDraftEvents((prev) =>
                                  prev.map((item, idx) =>
                                    idx === origIdx ? { ...item, event_type: e.target.value as ScoutEventType } : item,
                                  ),
                                )
                              }
                            >
                              {Object.entries(EVENT_LABELS).map(([k, lbl]) => (
                                <option key={k} value={k}>
                                  {lbl}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <span className={`tag ${ev.event_type === 'three_pt_make' ? 'tag-accent' : ''}`}>
                              {EVENT_LABELS[ev.event_type] || ev.event_type}
                            </span>
                          )}
                        </td>
                        <td className="mono">
                          {editMode ? (
                            <input
                              className="input mono"
                              style={{ width: 72, padding: '5px 8px' }}
                              value={ev.player_jersey}
                              placeholder="#"
                              onChange={(e) =>
                                setDraftEvents((prev) =>
                                  prev.map((item, idx) => (idx === origIdx ? { ...item, player_jersey: e.target.value } : item)),
                                )
                              }
                            />
                          ) : ev.player_jersey ? (
                            <strong>#{ev.player_jersey}</strong>
                          ) : (
                            <span style={{ color: 'var(--text-muted)' }}>—</span>
                          )}
                        </td>
                        <td style={{ color: 'var(--text-secondary)' }}>
                          {editMode ? (
                            <input
                              className="input"
                              style={{ padding: '5px 8px' }}
                              value={ev.description}
                              onChange={(e) =>
                                setDraftEvents((prev) =>
                                  prev.map((item, idx) => (idx === origIdx ? { ...item, description: e.target.value } : item)),
                                )
                              }
                            />
                          ) : (
                            ev.description || '—'
                          )}
                        </td>
                        {editMode && (
                          <td>
                            <button
                              type="button"
                              className="btn btn-danger-ghost btn-sm"
                              onClick={() => setDraftEvents((prev) => prev.filter((_, idx) => idx !== origIdx))}
                              aria-label="Remove event"
                            >
                              <Trash2 size={14} />
                            </button>
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </div>
    );
  }

  // -------------------------------------------------------------------------
  // Hub & New Opponent Scout Form
  // -------------------------------------------------------------------------
  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Opponent Scout</h1>
          <p>
            Watch any Hudl stream to chart General Stats for both teams plus your selected scouting focuses—3PT shooters,
            top scorers, defenses run, sets, and custom notes.
          </p>
        </div>
        <span className="tag tag-accent">
          <Crosshair size={13} /> Customizable Hudl Stream Scouting
        </span>
      </div>

      {formError && (
        <div className="callout callout-danger" style={{ marginBottom: 16 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{formError}</span>
        </div>
      )}

      <form onSubmit={handleCreateAndLaunch}>
        {/* Section 1: Hudl Stream & Teams */}
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">1. Hudl Stream &amp; Matchup</h2>
              <p className="panel-subtitle">
                Paste a public <span className="mono">fan.hudl.com</span> watch link, vCloud embed link, or direct{' '}
                <span className="mono">.m3u8</span> / MP4 URL.
              </p>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
            <div className="field" style={{ flex: '1 1 380px' }}>
              <label htmlFor="scout-hudl-url">Hudl Stream URL</label>
              <input
                id="scout-hudl-url"
                type="url"
                className="input mono"
                value={hudlUrl}
                onChange={(e) => setHudlUrl(e.target.value)}
                placeholder="https://fan.hudl.com/usa/ks/.../watch?b=QnJvYWRjYXN0...&shared=true"
              />
            </div>
            <button
              id="btn-inspect-hudl-stream"
              type="button"
              className="btn btn-dark"
              onClick={handleInspectStream}
              disabled={inspecting || !hudlUrl.trim()}
            >
              <Search size={15} /> {inspecting ? 'Inspecting Stream…' : 'Inspect Hudl Stream'}
            </button>
          </div>

          {streamInfo && (
            <div
              className={`callout ${streamInfo.warning ? 'callout-warn' : 'callout-success'}`}
              style={{ marginTop: 14, flexDirection: 'column', gap: 6 }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontWeight: 700 }}>
                {streamInfo.resolved_stream_url ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
                <span>{streamInfo.title}</span>
                {streamInfo.site_name && <span className="tag">{streamInfo.site_name}</span>}
                {streamInfo.duration_sec > 0 && <span className="tag mono">{fmtDuration(streamInfo.duration_sec)}</span>}
                {streamInfo.height > 0 && (
                  <span className="tag mono">
                    {streamInfo.width}×{streamInfo.height} HLS
                  </span>
                )}
                {streamInfo.status && <span className="tag">{streamInfo.status}</span>}
              </div>
              {streamInfo.warning && <div style={{ fontSize: 13 }}>{streamInfo.warning}</div>}
            </div>
          )}

          <div style={{ marginTop: 16, paddingTop: 16, borderTop: '1px solid var(--border-subtle)' }}>
            <div className="form-grid" style={{ marginBottom: 14 }}>
              <div className="field">
                <label htmlFor="scout-title">Scout Title</label>
                <input
                  id="scout-title"
                  className="input"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Perry Lecompton vs Doniphan West"
                />
              </div>
              <div className="field">
                <label htmlFor="scout-date">Game Date</label>
                <input
                  id="scout-date"
                  type="date"
                  className="input"
                  value={gameDate}
                  onChange={(e) => setGameDate(e.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="scout-start-ts">Start Time (Optional — for multi-game streams)</label>
                <input
                  id="scout-start-ts"
                  className="input mono"
                  value={startTs}
                  onChange={(e) => setStartTs(e.target.value)}
                  placeholder="e.g. 02:15:00"
                />
              </div>
              <div className="field">
                <label htmlFor="scout-end-ts">End Time (Optional)</label>
                <input
                  id="scout-end-ts"
                  className="input mono"
                  value={endTs}
                  onChange={(e) => setEndTs(e.target.value)}
                  placeholder="e.g. 03:30:00"
                />
              </div>
            </div>

            <div className="form-grid" style={{ marginBottom: 14 }}>
              <div className="field">
                <label htmlFor="scout-team-a-name">Team A Name</label>
                <input
                  id="scout-team-a-name"
                  className="input"
                  value={teamAName}
                  onChange={(e) => setTeamAName(e.target.value)}
                  placeholder="e.g., Perry Lecompton"
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="scout-team-a-color">Team A Uniform Color (Recommended)</label>
                <input
                  id="scout-team-a-color"
                  className="input"
                  value={teamAColor}
                  onChange={(e) => setTeamAColor(e.target.value)}
                  placeholder="e.g., Blue or White"
                />
              </div>
              <div className="field">
                <label htmlFor="scout-team-b-name">Team B Name</label>
                <input
                  id="scout-team-b-name"
                  className="input"
                  value={teamBName}
                  onChange={(e) => setTeamBName(e.target.value)}
                  placeholder="e.g., Doniphan West"
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="scout-team-b-color">Team B Uniform Color (Recommended)</label>
                <input
                  id="scout-team-b-color"
                  className="input"
                  value={teamBColor}
                  onChange={(e) => setTeamBColor(e.target.value)}
                  placeholder="e.g., Red or Black"
                />
              </div>
            </div>

            <div className="dropzone">
              <div>
                <div style={{ fontWeight: 700, fontSize: 13.5, display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <Link2 size={14} /> Optional Local MP4 Upload (only needed if Hudl stream is private/paywalled)
                </div>
                <div style={{ fontSize: 12.5, color: 'var(--text-muted)', marginTop: 2 }}>
                  {localFile
                    ? `${localFile.name} (${(localFile.size / (1024 * 1024)).toFixed(1)} MB) attached`
                    : 'Leave empty to capture film directly from the Hudl stream URL above.'}
                </div>
              </div>
              <label className="btn btn-secondary btn-sm" style={{ cursor: 'pointer' }}>
                <Upload size={14} /> {localFile ? 'Change MP4' : 'Attach Local MP4'}
                <input
                  type="file"
                  accept="video/mp4,video/*"
                  style={{ display: 'none' }}
                  onChange={(e) => setLocalFile(e.target.files?.[0] || null)}
                />
              </label>
            </div>
          </div>
        </section>

        {/* Section 2: Configurable What to Scout */}
        <section className="panel" style={{ marginTop: 18 }}>
          <div className="panel-header">
            <div>
              <h2 className="panel-title">2. What to Scout</h2>
              <p className="panel-subtitle">
                General Stats are always included. Pick any combination of extra focuses, save custom focuses for future
                games, or add one-off notes below.
              </p>
            </div>
            <span className="tag mono">
              General Stats + {selectedFocuses.length} focus{selectedFocuses.length === 1 ? '' : 'es'}
            </span>
          </div>

          <FocusPicker
            templates={focusTemplates}
            selectedSlugs={selectedFocuses}
            onChangeSelected={setSelectedFocuses}
            targetTeam={focusTargetTeam}
            onChangeTargetTeam={setFocusTargetTeam}
            teamAName={teamAName}
            teamBName={teamBName}
            customNotes={customFocusNotes}
            onChangeCustomNotes={setCustomFocusNotes}
            onCreateTemplate={(name, prompt) => handleCreateFocusTemplate(name, prompt, false)}
            onDeleteTemplate={handleDeleteFocusTemplate}
          />

          {uploadPct !== null && (
            <div style={{ marginTop: 14 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12.5, marginBottom: 6 }}>
                <strong>{uploadStatus || 'Uploading MP4…'}</strong>
                <span className="mono">{uploadPct}%</span>
              </div>
              <div className="progress-track">
                <div className="progress-fill" style={{ width: `${Math.max(4, uploadPct)}%` }} />
              </div>
            </div>
          )}

          <div className="cost-bar" style={{ marginTop: 18 }}>
            <div>
              <div style={{ fontWeight: 700, fontSize: 14 }}>
                General Stats (Both Teams) + {selectedFocuses.length} Selected Focus{selectedFocuses.length === 1 ? '' : 'es'}
                {customFocusNotes.trim() ? ' + Custom Note' : ''}
              </div>
              <div style={{ fontSize: 12.5, opacity: 0.8 }}>
                Focus Target:{' '}
                {focusTargetTeam === 'both'
                  ? 'Both Teams'
                  : focusTargetTeam === 'team_a'
                    ? teamAName.trim() || 'Team A'
                    : teamBName.trim() || 'Team B'}
              </div>
            </div>
            <button
              id="btn-launch-opponent-scout"
              type="submit"
              className="btn btn-primary"
              disabled={submitting}
            >
              <Crosshair size={15} /> {submitting ? uploadStatus || 'Launching Scout…' : 'Launch Opponent Scout'}
            </button>
          </div>
        </section>
      </form>

      {/* Saved Opponent Scouts */}
      <section className="panel" style={{ marginTop: 18 }}>
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Recent Opponent Scouts ({scouts.length})</h2>
            <p className="panel-subtitle">Click any scouting report to review stats, focus findings, or edit focuses &amp; re-run.</p>
          </div>
        </div>

        {scouts.length === 0 ? (
          <div style={{ textAlign: 'center', padding: '28px 16px', color: 'var(--text-muted)' }}>
            No opponent scouts yet. Paste a Hudl stream link above, pick your focuses, and click{' '}
            <strong>Launch Opponent Scout</strong>.
          </div>
        ) : (
          <div className="session-list">
            {scouts.map((s) => (
              <div
                key={s.id}
                className="session-item"
                role="button"
                tabIndex={0}
                onClick={() => openScoutDetail(s.id)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') openScoutDetail(s.id);
                }}
              >
                <div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4, flexWrap: 'wrap' }}>
                    <span className="tag tag-accent">SCOUT</span>
                    {s.game_date && <span className="tag mono">{s.game_date}</span>}
                    <span className="tag">{s.status}</span>
                    {(s.selected_focuses || []).slice(0, 3).map((slug) => (
                      <span key={slug} className="tag">
                        {templateNameBySlug[slug] || slug}
                      </span>
                    ))}
                    {(s.selected_focuses || []).length > 3 && (
                      <span className="tag">+{(s.selected_focuses || []).length - 3} more</span>
                    )}
                  </div>
                  <div style={{ fontSize: 16, fontWeight: 700 }}>{s.title}</div>
                  <div style={{ fontSize: 13, color: 'var(--text-secondary)', marginTop: 2 }}>
                    {s.team_a_name}
                    {s.team_a_three_pt_pct !== null ? ` (2PT ${fmtPct(s.team_a_two_pt_pct)} • 3PT ${fmtPct(s.team_a_three_pt_pct)})` : ''}{' '}
                    vs {s.team_b_name}
                    {s.team_b_three_pt_pct !== null ? ` (2PT ${fmtPct(s.team_b_two_pt_pct)} • 3PT ${fmtPct(s.team_b_three_pt_pct)})` : ''}
                  </div>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <button
                    type="button"
                    className="btn btn-danger-ghost btn-sm"
                    aria-label={`Delete ${s.title}`}
                    onClick={(e) => handleDeleteScout(e, s.id)}
                  >
                    <Trash2 size={14} />
                  </button>
                  <ChevronRight size={18} color="var(--text-muted)" />
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
