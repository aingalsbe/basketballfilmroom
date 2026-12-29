import { useEffect, useState } from 'react';
import { ArrowLeft, ChevronRight, Shield, Target, Users } from 'lucide-react';
import { api } from '../../api/client';
import type { OpponentProfileDetail, OpponentProfileListItem } from '../../types';
import { LoadingSkeleton } from '../ui/Skeleton';
import { fmtPct, formatPlayerLabel, shooterPctBadgeClass } from './scoutHelpers';

interface Props {
  onOpenScout: (scoutId: string) => void;
}

export function OpponentProfilesPanel({ onOpenScout }: Props) {
  const [profiles, setProfiles] = useState<OpponentProfileListItem[]>([]);
  const [loadingList, setLoadingList] = useState(true);
  const [selectedTeam, setSelectedTeam] = useState<string | null>(null);
  const [detail, setDetail] = useState<OpponentProfileDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    api
      .listOpponentProfiles()
      .then((rows) => {
        if (!cancelled) {
          setProfiles(rows);
          setLoadingList(false);
        }
      })
      .catch((e) => {
        if (!cancelled) {
          setError(e instanceof Error ? e.message : 'Failed to load opponent profiles');
          setLoadingList(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!selectedTeam) return;
    let cancelled = false;
    api
      .getOpponentProfile(selectedTeam)
      .then((data) => {
        if (!cancelled) {
          setDetail(data);
          setLoadingDetail(false);
        }
      })
      .catch((e) => {
        if (!cancelled) {
          setError(e instanceof Error ? e.message : 'Failed to load opponent profile');
          setLoadingDetail(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedTeam]);

  function handleSelectTeam(name: string) {
    setError('');
    setDetail(null);
    setLoadingDetail(true);
    setSelectedTeam(name);
  }

  if (selectedTeam) {
    return (
      <div>
        <div style={{ marginBottom: 14 }}>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => {
              setSelectedTeam(null);
              setDetail(null);
            }}
          >
            <ArrowLeft size={14} /> All Opponent Profiles
          </button>
        </div>

        {error && <div className="callout callout-danger" style={{ marginBottom: 14 }}>{error}</div>}
        {loadingDetail || !detail ? (
          <LoadingSkeleton lines={6} />
        ) : (
          <>
            <section className="panel" style={{ marginBottom: 18 }}>
              <div className="panel-header">
                <div>
                  <div className="meta-row" style={{ marginBottom: 4 }}>
                    <span className="tag tag-accent">MULTI-GAME OPPONENT PROFILE</span>
                    <span className="tag mono">
                      {detail.games_scouted} {detail.games_scouted === 1 ? 'Game' : 'Games'} Scouted
                    </span>
                  </div>
                  <h2 className="panel-title" style={{ fontSize: 22 }}>
                    {detail.team_name}
                  </h2>
                </div>
                <div className="meta-row">
                  <span className="tag mono" style={{ fontWeight: 700, color: 'var(--hipfog-primary)', background: 'var(--accent-soft)' }}>
                    {detail.avg_points.toFixed(1)} PPG
                  </span>
                  {detail.efg_pct !== null && (
                    <span className="tag mono">eFG% {fmtPct(detail.efg_pct)}</span>
                  )}
                  {detail.ppp !== null && (
                    <span className="tag mono">{detail.ppp.toFixed(2)} PPP</span>
                  )}
                </div>
              </div>

              <div className="kpi-grid">
                <div className="kpi-card">
                  <span className="kpi-label">2PT Shooting</span>
                  <span className="kpi-value mono">{fmtPct(detail.two_pt_pct)}</span>
                  <span className="kpi-sub mono">
                    {detail.two_pt_made}/{detail.two_pt_attempted}
                  </span>
                </div>
                <div className="kpi-card">
                  <span className="kpi-label">3PT Shooting</span>
                  <span className="kpi-value mono">{fmtPct(detail.three_pt_pct)}</span>
                  <span className="kpi-sub mono">
                    {detail.three_pt_made}/{detail.three_pt_attempted} (3PAr {fmtPct(detail.three_pt_rate)})
                  </span>
                </div>
                <div className="kpi-card">
                  <span className="kpi-label">Four Factors</span>
                  <span className="kpi-value mono">{fmtPct(detail.efg_pct)} eFG</span>
                  <span className="kpi-sub mono">
                    OREB% {fmtPct(detail.oreb_pct)} • TOV% {fmtPct(detail.tov_pct)}
                  </span>
                </div>
                <div className="kpi-card">
                  <span className="kpi-label">Tempo &amp; Context</span>
                  <span className="kpi-value mono">{detail.ppp !== null ? `${detail.ppp.toFixed(2)} PPP` : '—'}</span>
                  <span className="kpi-sub mono">
                    Trans {detail.transition_points}p • 2nd {detail.second_chance_points}p
                  </span>
                </div>
              </div>
            </section>

            {/* Cumulative 3PT Shooters & Defenses Run */}
            <div className="form-grid" style={{ alignItems: 'start', marginBottom: 18 }}>
              <section className="panel" style={{ marginTop: 0 }}>
                <div className="panel-header" style={{ marginBottom: 12 }}>
                  <div>
                    <h3 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
                      <Target size={16} color="var(--hipfog-secondary)" /> Cumulative 3PT Shooters
                    </h3>
                    <p className="panel-subtitle">Combined across all {detail.games_scouted} scouted game(s).</p>
                  </div>
                </div>
                {detail.three_pt_shooters.length === 0 ? (
                  <div className="callout" style={{ fontSize: 13 }}>No 3PT shooters recorded across scouted films yet.</div>
                ) : (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Player</th>
                          <th>GP</th>
                          <th>3PM/A</th>
                          <th>3PT%</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detail.three_pt_shooters.map((p) => (
                          <tr key={`prof-3pt-${p.jersey_number}`}>
                            <td style={{ fontWeight: 700 }}>{formatPlayerLabel(p.jersey_number, p.player_name)}</td>
                            <td className="mono">{p.games_played}</td>
                            <td className="mono">
                              {p.three_pt_made}/{p.three_pt_attempted}
                            </td>
                            <td>
                              {p.three_pt_pct !== null ? (
                                <span className={`grade-badge ${shooterPctBadgeClass(p.three_pt_pct)}`}>
                                  {p.three_pt_pct.toFixed(1)}%
                                </span>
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
              </section>

              <section className="panel" style={{ marginTop: 0 }}>
                <div className="panel-header" style={{ marginBottom: 12 }}>
                  <div>
                    <h3 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 7 }}>
                      <Shield size={16} color="var(--hipfog-primary)" /> Defenses Run Across Films
                    </h3>
                    <p className="panel-subtitle">Combined defensive alignment distribution.</p>
                  </div>
                </div>
                {detail.defenses_run.length === 0 ? (
                  <div className="callout" style={{ fontSize: 13 }}>No defensive schemes logged for {detail.team_name}.</div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    {detail.defenses_run.map((d) => (
                      <div
                        key={d.scheme_name}
                        style={{
                          border: '1px solid var(--border-subtle)',
                          borderRadius: 'var(--radius-sm)',
                          padding: '10px 12px',
                          background: 'var(--bg-canvas)',
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                          <strong>{d.scheme_name}</strong>
                          <span className="tag tag-accent mono">
                            {d.estimated_share_pct.toFixed(0)}% ({d.occurrences})
                          </span>
                        </div>
                        <div className="progress-track" style={{ height: 6 }}>
                          <div className="progress-fill" style={{ width: `${Math.min(100, Math.max(6, d.estimated_share_pct))}%` }} />
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </div>

            {/* Cumulative Individual Player Box Score */}
            {detail.player_box_score.length > 0 && (
              <section className="panel" style={{ marginBottom: 18 }}>
                <div className="panel-header">
                  <div>
                    <h3 className="panel-title">Cumulative Player Box Score</h3>
                    <p className="panel-subtitle">Season-to-date totals &amp; per-game averages across scouted films.</p>
                  </div>
                </div>
                <div className="table-wrap">
                  <table className="data-table sticky-col">
                    <thead>
                      <tr>
                        <th>Player</th>
                        <th>GP</th>
                        <th>PTS</th>
                        <th>PPG</th>
                        <th>2PT</th>
                        <th>3PT</th>
                        <th>FT</th>
                        <th>REB</th>
                        <th>AST</th>
                        <th>STL</th>
                        <th>TOV</th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.player_box_score.map((p) => (
                        <tr key={`prof-box-${p.jersey_number}`}>
                          <td style={{ fontWeight: 700 }}>{formatPlayerLabel(p.jersey_number, p.player_name)}</td>
                          <td className="mono">{p.games_played}</td>
                          <td className="mono" style={{ fontWeight: 700 }}>{p.total_points}</td>
                          <td className="mono">{p.ppg.toFixed(1)}</td>
                          <td className="mono">
                            {p.two_pt_made}/{p.two_pt_attempted}
                          </td>
                          <td className="mono">
                            {p.three_pt_made}/{p.three_pt_attempted}
                          </td>
                          <td className="mono">
                            {p.ft_made}/{p.ft_attempted}
                          </td>
                          <td className="mono">{p.total_rebounds}</td>
                          <td className="mono">{p.assists}</td>
                          <td className="mono">{p.steals}</td>
                          <td className="mono">{p.turnovers}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {/* Scouted Games List */}
            <section className="panel">
              <div className="panel-header">
                <div>
                  <h3 className="panel-title">Scouted Game Films ({detail.games.length})</h3>
                  <p className="panel-subtitle">Click any game to open its full scouting report &amp; film clips.</p>
                </div>
              </div>
              <div className="session-list">
                {detail.games.map((g) => (
                  <div
                    key={g.scout_id}
                    className="session-row"
                    role="button"
                    tabIndex={0}
                    onClick={() => onOpenScout(g.scout_id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        onOpenScout(g.scout_id);
                      }
                    }}
                  >
                    <div className="session-row-main">
                      <div className="session-row-title">{g.title}</div>
                      <div className="meta-row">
                        {g.game_date && <span className="tag mono">{g.game_date}</span>}
                        <span className="tag mono">
                          {detail.team_name} {g.team_points} – {g.opponent_points} {g.opponent_name}
                        </span>
                        <span className="tag mono">2PT {fmtPct(g.two_pt_pct)}</span>
                        <span className="tag mono">3PT {fmtPct(g.three_pt_pct)}</span>
                        {g.efg_pct !== null && <span className="tag mono">eFG {fmtPct(g.efg_pct)}</span>}
                      </div>
                    </div>
                    <ChevronRight size={17} color="var(--text-muted)" />
                  </div>
                ))}
              </div>
            </section>
          </>
        )}
      </div>
    );
  }

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <h2 className="panel-title" style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <Users size={18} color="var(--hipfog-secondary)" /> Multi-Game Opponent Profiles
          </h2>
          <p className="panel-subtitle">
            Completed scouts automatically roll up by team name — combining shooting splits, Four Factors, player box scores, and defensive tendencies across multiple films.
          </p>
        </div>
      </div>

      {error && <div className="callout callout-danger" style={{ marginBottom: 14 }}>{error}</div>}

      {loadingList ? (
        <LoadingSkeleton lines={4} />
      ) : profiles.length === 0 ? (
        <div className="empty-state">
          <div className="empty-state-icon">
            <Users size={22} />
          </div>
          <h3>No Opponent Profiles Yet</h3>
          <p>Run at least one Opponent Scout to build automatic multi-game team profiles.</p>
        </div>
      ) : (
        <div className="session-list">
          {profiles.map((p) => (
            <div
              key={p.normalized_name}
              className="session-row"
              role="button"
              tabIndex={0}
              onClick={() => handleSelectTeam(p.team_name)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  handleSelectTeam(p.team_name);
                }
              }}
            >
              <div className="session-row-main">
                <div className="session-row-title">{p.team_name}</div>
                <div className="meta-row">
                  <span className="tag tag-accent mono">
                    {p.games_scouted} {p.games_scouted === 1 ? 'Game' : 'Games'}
                  </span>
                  <span className="tag mono">{p.avg_points.toFixed(1)} PPG</span>
                  <span className="tag mono">2PT {fmtPct(p.two_pt_pct)}</span>
                  <span className="tag mono">3PT {fmtPct(p.three_pt_pct)}</span>
                  {p.efg_pct !== null && <span className="tag mono">eFG {fmtPct(p.efg_pct)}</span>}
                  {p.ppp !== null && <span className="tag mono">{p.ppp.toFixed(2)} PPP</span>}
                  {p.top_defense && <span className="tag">Primary D: {p.top_defense}</span>}
                </div>
              </div>
              <ChevronRight size={17} color="var(--text-muted)" />
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
