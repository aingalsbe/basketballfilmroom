import { useState } from 'react';
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Check,
  CheckCircle2,
  Edit3,
  Play,
  Shield,
  Sparkles,
  Square,
  Trophy,
  Users,
} from 'lucide-react';
import type {
  FocusFinding,
  QuarterScoreRow,
  ScoreboardVerification,
  ScoreboardWindowAudit,
  TeamBoxStats,
} from '../../types';
import { fmtPct, formatPlayerLabel, shooterPctBadgeClass } from './scoutHelpers';

function TimestampChip({
  ts,
  onSeekTimestamp,
}: {
  ts: string;
  onSeekTimestamp?: (ts: string) => void;
}) {
  if (!onSeekTimestamp) {
    return (
      <span className="ts-chip" style={{ marginRight: 0 }}>
        {ts}
      </span>
    );
  }
  return (
    <button
      type="button"
      className="ts-chip"
      style={{
        marginRight: 0,
        cursor: 'pointer',
        border: 'none',
        display: 'inline-flex',
        alignItems: 'center',
        gap: 3,
      }}
      title="Jump to this moment on film"
      onClick={() => onSeekTimestamp(ts)}
    >
      <Play size={9} /> {ts}
    </button>
  );
}

export function ScoutProgressStepper({
  status,
  progressPct,
  statusMessage,
  onCancel,
  cancelling,
}: {
  status: string;
  progressPct: number;
  statusMessage: string;
  onCancel?: () => void;
  cancelling?: boolean;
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
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 8 }}>
        <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          <Sparkles size={16} color="var(--hipfog-secondary)" />
          {statusMessage || 'Watching film & charting stats…'}
        </strong>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <span className="mono" style={{ fontWeight: 700, color: 'var(--hipfog-primary)' }}>
            {progressPct}%
          </span>
          {onCancel && (
            <button
              type="button"
              className="btn btn-secondary btn-sm no-print"
              onClick={onCancel}
              disabled={cancelling}
            >
              <Square size={12} /> {cancelling ? 'Cancelling…' : 'Cancel Scout'}
            </button>
          )}
        </div>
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

export function QuarterScoringPanel({
  quarterScores,
  teamAName,
  teamBName,
  ptsA,
  ptsB,
}: {
  quarterScores: QuarterScoreRow[];
  teamAName: string;
  teamBName: string;
  ptsA: number;
  ptsB: number;
}) {
  if (!quarterScores.length) return null;
  return (
    <section className="panel" style={{ marginBottom: 18 }}>
      <div className="panel-header" style={{ marginBottom: 10 }}>
        <div>
          <h2 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <Activity size={17} color="var(--hipfog-secondary)" /> Quarter-by-Quarter Scoring
          </h2>
          <p className="panel-subtitle">Period scoring splits tallied from charted play-by-play events.</p>
        </div>
      </div>
      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>Team</th>
              {quarterScores.map((q) => (
                <th key={q.period} className="mono">
                  {q.period}
                </th>
              ))}
              <th className="mono">Total</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td style={{ fontWeight: 700 }}>{teamAName}</td>
              {quarterScores.map((q) => (
                <td key={`a-${q.period}`} className="mono">
                  {q.team_a_points}
                </td>
              ))}
              <td className="mono" style={{ fontWeight: 800, color: 'var(--hipfog-primary)' }}>
                {ptsA}
              </td>
            </tr>
            <tr>
              <td style={{ fontWeight: 700 }}>{teamBName}</td>
              {quarterScores.map((q) => (
                <td key={`b-${q.period}`} className="mono">
                  {q.team_b_points}
                </td>
              ))}
              <td className="mono" style={{ fontWeight: 800, color: 'var(--hipfog-primary)' }}>
                {ptsB}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function FourFactorsPanel({ teamA, teamB }: { teamA: TeamBoxStats; teamB: TeamBoxStats }) {
  const hasShotZones =
    (teamA.rim_paint_attempted || 0) +
      (teamB.rim_paint_attempted || 0) +
      (teamA.mid_range_attempted || 0) +
      (teamB.mid_range_attempted || 0) >
    0;
  const hasContextPts =
    (teamA.transition_points || 0) +
      (teamB.transition_points || 0) +
      (teamA.second_chance_points || 0) +
      (teamB.second_chance_points || 0) +
      (teamA.blob_slob_points || 0) +
      (teamB.blob_slob_points || 0) >
    0;

  const factorRows = [
    { label: 'Effective FG% (eFG%)', a: fmtPct(teamA.efg_pct), b: fmtPct(teamB.efg_pct), highlight: true },
    { label: 'True Shooting % (TS%)', a: fmtPct(teamA.ts_pct), b: fmtPct(teamB.ts_pct), highlight: false },
    {
      label: 'Points Per Possession (PPP)',
      a: teamA.ppp !== null && teamA.ppp !== undefined ? teamA.ppp.toFixed(2) : '—',
      b: teamB.ppp !== null && teamB.ppp !== undefined ? teamB.ppp.toFixed(2) : '—',
      highlight: true,
    },
    {
      label: 'Est. Possessions',
      a: teamA.est_possessions ? teamA.est_possessions.toFixed(1) : '—',
      b: teamB.est_possessions ? teamB.est_possessions.toFixed(1) : '—',
      highlight: false,
    },
    { label: 'Offensive Rebound % (OREB%)', a: fmtPct(teamA.oreb_pct), b: fmtPct(teamB.oreb_pct), highlight: false },
    { label: 'Turnover % (TOV%)', a: fmtPct(teamA.tov_pct), b: fmtPct(teamB.tov_pct), highlight: false },
    { label: '3PT Attempt Rate (3PAr)', a: fmtPct(teamA.three_pt_rate), b: fmtPct(teamB.three_pt_rate), highlight: false },
    { label: 'Free Throw Rate (FTr)', a: fmtPct(teamA.ft_rate), b: fmtPct(teamB.ft_rate), highlight: false },
    { label: 'Assist Rate (AST / FGM)', a: fmtPct(teamA.ast_pct), b: fmtPct(teamB.ast_pct), highlight: false },
  ];

  return (
    <section className="panel" style={{ marginBottom: 18 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h2 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <BarChart3 size={17} color="var(--hipfog-primary)" /> Four Factors &amp; Shot Profile
          </h2>
          <p className="panel-subtitle">
            Deterministic efficiency metrics, rim vs. mid-range shot zones, and transition / second-chance scoring.
          </p>
        </div>
        <span className="tag">Dean Oliver Analytics</span>
      </div>

      <div className="table-wrap">
        <table className="data-table">
          <thead>
            <tr>
              <th>Efficiency Metric</th>
              <th>{teamA.team_name}</th>
              <th>{teamB.team_name}</th>
            </tr>
          </thead>
          <tbody>
            {factorRows.map((row) => (
              <tr key={row.label}>
                <td style={{ fontWeight: row.highlight ? 700 : 500 }}>{row.label}</td>
                <td className="mono" style={{ fontWeight: row.highlight ? 700 : 500 }}>
                  {row.a}
                </td>
                <td className="mono" style={{ fontWeight: row.highlight ? 700 : 500 }}>
                  {row.b}
                </td>
              </tr>
            ))}
            {hasShotZones && (
              <>
                <tr>
                  <td style={{ fontWeight: 600 }}>Rim / Paint 2PT</td>
                  <td className="mono">
                    {teamA.rim_paint_made ?? 0}/{teamA.rim_paint_attempted ?? 0} ({fmtPct(teamA.rim_paint_pct)})
                  </td>
                  <td className="mono">
                    {teamB.rim_paint_made ?? 0}/{teamB.rim_paint_attempted ?? 0} ({fmtPct(teamB.rim_paint_pct)})
                  </td>
                </tr>
                <tr>
                  <td style={{ fontWeight: 600 }}>Mid-Range 2PT</td>
                  <td className="mono">
                    {teamA.mid_range_made ?? 0}/{teamA.mid_range_attempted ?? 0} ({fmtPct(teamA.mid_range_pct)})
                  </td>
                  <td className="mono">
                    {teamB.mid_range_made ?? 0}/{teamB.mid_range_attempted ?? 0} ({fmtPct(teamB.mid_range_pct)})
                  </td>
                </tr>
              </>
            )}
            {hasContextPts && (
              <>
                <tr>
                  <td>Transition / Fast-Break Points</td>
                  <td className="mono">{teamA.transition_points ?? 0} PTS</td>
                  <td className="mono">{teamB.transition_points ?? 0} PTS</td>
                </tr>
                <tr>
                  <td>Second-Chance Points</td>
                  <td className="mono">{teamA.second_chance_points ?? 0} PTS</td>
                  <td className="mono">{teamB.second_chance_points ?? 0} PTS</td>
                </tr>
                <tr>
                  <td>BLOB / SLOB Points</td>
                  <td className="mono">{teamA.blob_slob_points ?? 0} PTS</td>
                  <td className="mono">{teamB.blob_slob_points ?? 0} PTS</td>
                </tr>
              </>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function PlayerBoxScorePanel({
  stats,
  onSeekTimestamp,
}: {
  stats: TeamBoxStats;
  onSeekTimestamp?: (ts: string) => void;
}) {
  const players = stats.player_box_score || [];
  if (!players.length && !(stats.unattributed_points && stats.unattributed_points > 0)) return null;

  return (
    <section className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
            <Users size={16} color="var(--hipfog-primary)" /> {stats.team_name} — Individual Box Score
          </h3>
          <p className="panel-subtitle">
            All attributed players across scoring, rebounding, assists, steals, and turnovers.
          </p>
        </div>
        {stats.jersey_color && <span className="tag">{stats.jersey_color}</span>}
      </div>

      {players.length === 0 ? (
        <div className="callout" style={{ fontSize: 13 }}>
          No individual jersey numbers attributed yet.
        </div>
      ) : (
        <div className="table-wrap">
          <table className="data-table sticky-col">
            <thead>
              <tr>
                <th>Player</th>
                <th>PTS</th>
                <th>FG</th>
                <th>2PT</th>
                <th>3PT</th>
                <th>FT</th>
                <th>eFG%</th>
                <th>REB</th>
                <th>AST</th>
                <th>STL</th>
                <th>TOV</th>
                <th>Film</th>
              </tr>
            </thead>
            <tbody>
              {players.map((p) => (
                <tr key={`${stats.team_key}-pbox-${p.jersey_number}`}>
                  <td>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <strong className="mono">#{p.jersey_number}</strong>
                      {p.player_name && <span>{p.player_name}</span>}
                      {p.position && (
                        <span className="tag" style={{ fontSize: 10.5 }}>
                          {p.position}
                        </span>
                      )}
                      {p.roster_warning && (
                        <span
                          className="tag"
                          title={p.roster_warning}
                          style={{ background: 'var(--warning-bg)', color: 'var(--warning-text)', fontSize: 10.5 }}
                        >
                          Check #
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="mono" style={{ fontWeight: 700, color: 'var(--hipfog-primary)' }}>
                    {p.points}
                  </td>
                  <td className="mono">
                    {p.fg_made}/{p.fg_attempted}
                  </td>
                  <td className="mono">
                    {p.two_pt_made}/{p.two_pt_attempted}
                  </td>
                  <td className="mono">
                    {p.three_pt_made}/{p.three_pt_attempted}
                  </td>
                  <td className="mono">
                    {p.ft_made}/{p.ft_attempted}
                  </td>
                  <td className="mono">{fmtPct(p.efg_pct)}</td>
                  <td className="mono">{p.total_rebounds}</td>
                  <td className="mono">{p.assists}</td>
                  <td className="mono">{p.steals}</td>
                  <td className="mono">{p.turnovers}</td>
                  <td>
                    {p.key_timestamps.length > 0 ? (
                      <TimestampChip ts={p.key_timestamps[0]} onSeekTimestamp={onSeekTimestamp} />
                    ) : (
                      '—'
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {(stats.unattributed_points ?? 0) > 0 && (
        <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 10 }}>
          Unattributed scoring: <strong className="mono">{stats.unattributed_points} PTS</strong> had an unreadable jersey # on film (edit jersey #s in Play-by-Play to assign them).
        </div>
      )}
    </section>
  );
}

export function ShooterPanel({
  stats,
  onSeekTimestamp,
}: {
  stats: TeamBoxStats;
  onSeekTimestamp?: (ts: string) => void;
}) {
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
                <th>Player</th>
                <th>3PM / 3PA</th>
                <th>3PT %</th>
                <th>Made Timestamps</th>
              </tr>
            </thead>
            <tbody>
              {stats.three_pt_shooters.map((sh) => (
                <tr key={`${stats.team_key}-${sh.jersey_number}`}>
                  <td>
                    <span className="grade-badge grade-na mono" style={{ fontSize: 13.5 }}>
                      {formatPlayerLabel(sh.jersey_number, sh.player_name)}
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
                        <TimestampChip key={`${ts}-${i}`} ts={ts} onSeekTimestamp={onSeekTimestamp} />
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

export function TopScorersPanel({
  stats,
  onSeekTimestamp,
}: {
  stats: TeamBoxStats;
  onSeekTimestamp?: (ts: string) => void;
}) {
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
                <th>Player</th>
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
                    <span className="grade-badge grade-na mono" style={{ fontSize: 13.5 }}>
                      {formatPlayerLabel(sc.jersey_number, sc.player_name)}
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
                        <TimestampChip key={`${ts}-${i}`} ts={ts} onSeekTimestamp={onSeekTimestamp} />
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

export function DefensesRunPanel({
  stats,
  onSeekTimestamp,
}: {
  stats: TeamBoxStats;
  onSeekTimestamp?: (ts: string) => void;
}) {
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
                    <TimestampChip key={`${ts}-${i}`} ts={ts} onSeekTimestamp={onSeekTimestamp} />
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

export function TopReboundersPanel({
  stats,
  onSeekTimestamp,
}: {
  stats: TeamBoxStats;
  onSeekTimestamp?: (ts: string) => void;
}) {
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
                <th>Player</th>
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
                    <span className="grade-badge grade-na mono" style={{ fontSize: 13.5 }}>
                      {formatPlayerLabel(rb.jersey_number, rb.player_name)}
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
                        <TimestampChip key={`${ts}-${i}`} ts={ts} onSeekTimestamp={onSeekTimestamp} />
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
  onSeekTimestamp,
}: {
  findings: FocusFinding[];
  teamAName: string;
  teamBName: string;
  onSeekTimestamp?: (ts: string) => void;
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
                    <TimestampChip key={`${ts}-${i}`} ts={ts} onSeekTimestamp={onSeekTimestamp} />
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
                {verification.windows_rewatched} window{verification.windows_rewatched === 1 ? '' : 's'} auto-reconciled (3 FPS)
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
