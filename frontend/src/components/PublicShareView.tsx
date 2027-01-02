import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type { SharedPlayerLine, SharedView } from '../types';

interface Props {
  token: string;
}

function StatTable({ players, totals, teamName }: { players: SharedPlayerLine[]; totals?: Record<string, unknown>; teamName: string }) {
  return (
    <section className="panel">
      <h2>{teamName}</h2>
      {players.length === 0 ? (
        <p className="muted">No player lines available.</p>
      ) : (
        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Player</th>
                <th>PTS</th>
                <th>FGM</th>
                <th>FGA</th>
                <th>3PM</th>
                <th>3PA</th>
                <th>FTM</th>
                <th>FTA</th>
                <th>REB</th>
                <th>AST</th>
                <th>STL</th>
                <th>TO</th>
              </tr>
            </thead>
            <tbody>
              {players.map((p, idx) => {
                const stats = p.stats || p;
                return (
                  <tr key={`${p.jersey_number}-${p.player_name}-${idx}`}>
                    <td className="mono">{p.jersey_number || '—'}</td>
                    <td>{p.player_name || '—'}</td>
                    <td>{String(stats.points ?? p.points ?? '—')}</td>
                    <td>{String(stats.fg_made ?? '—')}</td>
                    <td>{String(stats.fg_attempted ?? '—')}</td>
                    <td>{String(stats.three_pt_made ?? '—')}</td>
                    <td>{String(stats.three_pt_attempted ?? '—')}</td>
                    <td>{String(stats.ft_made ?? '—')}</td>
                    <td>{String(stats.ft_attempted ?? '—')}</td>
                    <td>{String(stats.rebounds ?? stats.total_rebounds ?? '—')}</td>
                    <td>{String(stats.assists ?? '—')}</td>
                    <td>{String(stats.steals ?? '—')}</td>
                    <td>{String(stats.turnovers ?? '—')}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {totals && (
        <p className="muted" style={{ marginBottom: 0 }}>
          Team totals: PTS {String(totals.points ?? '—')} · REB {String(totals.rebounds ?? '—')} · AST{' '}
          {String(totals.assists ?? '—')} · TO {String(totals.turnovers ?? '—')}
        </p>
      )}
    </section>
  );
}

function ScoutShare({ view }: { view: SharedView }) {
  const sections = view.report_sections || {};
  const teamA = (view.team_a || {}) as { name?: string; players?: SharedPlayerLine[]; totals?: Record<string, unknown> };
  const teamB = (view.team_b || {}) as { name?: string; players?: SharedPlayerLine[]; totals?: Record<string, unknown> };
  return (
    <>
      <header className="share-hero">
        <p className="tag tag-accent">Opponent Scout</p>
        <h1>{view.title || 'Scouting report'}</h1>
        <p className="muted">
          {view.team_a_name} vs {view.team_b_name}
          {view.game_date ? ` · ${view.game_date}` : ''}
        </p>
      </header>
      {sections.executive_summary && (
        <section className="panel">
          <h2>Summary</h2>
          <p>{sections.executive_summary}</p>
        </section>
      )}
      <StatTable players={teamA.players || []} totals={teamA.totals} teamName={teamA.name || view.team_a_name || 'Team A'} />
      <StatTable players={teamB.players || []} totals={teamB.totals} teamName={teamB.name || view.team_b_name || 'Team B'} />
      {(sections.tendencies?.team_a?.length || sections.tendencies?.team_b?.length) && (
        <section className="panel">
          <h2>Tendencies</h2>
          <ul>
            {(sections.tendencies?.team_a || []).map((item) => (
              <li key={`a-${item}`}>{item}</li>
            ))}
            {(sections.tendencies?.team_b || []).map((item) => (
              <li key={`b-${item}`}>{item}</li>
            ))}
          </ul>
        </section>
      )}
      {(sections.sets || []).length > 0 && (
        <section className="panel">
          <h2>Sets &amp; focuses</h2>
          {(sections.sets || []).map((finding) => (
            <div key={finding.focus_title || finding.summary} style={{ marginBottom: 12 }}>
              <strong>{finding.focus_title}</strong>
              <p>{finding.summary}</p>
            </div>
          ))}
        </section>
      )}
      {(sections.who_to_key_on || []).length > 0 && (
        <section className="panel">
          <h2>Who to key on</h2>
          <ul>
            {(sections.who_to_key_on || []).map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function GameShare({ view }: { view: SharedView }) {
  const our = view.teams?.our_team;
  const opp = view.teams?.opponent;
  const score = view.game?.final_score;
  return (
    <>
      <header className="share-hero">
        <p className="tag tag-accent">Game box score</p>
        <h1>{view.title || 'Box score'}</h1>
        <p className="muted">
          {our?.name || 'Our team'} {score?.our_team ?? '—'} – {score?.opponent ?? '—'} {opp?.name || 'Opponent'}
          {view.game?.date ? ` · ${view.game.date}` : ''}
        </p>
      </header>
      {view.summary?.headline && (
        <section className="panel">
          <h2>Summary</h2>
          <p>{view.summary.headline}</p>
        </section>
      )}
      <StatTable players={our?.players || []} totals={our?.totals} teamName={our?.name || 'Our team'} />
      {(opp?.players || []).length > 0 && (
        <StatTable players={opp?.players || []} totals={opp?.totals} teamName={opp?.name || 'Opponent'} />
      )}
    </>
  );
}

export function PublicShareView({ token }: Props) {
  const [view, setView] = useState<SharedView | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    document.title = 'CourtIQ shared report';
    const meta = document.createElement('meta');
    meta.name = 'robots';
    meta.content = 'noindex';
    document.head.appendChild(meta);
    const referrer = document.createElement('meta');
    referrer.name = 'referrer';
    referrer.content = 'no-referrer';
    document.head.appendChild(referrer);
    return () => {
      document.head.removeChild(meta);
      document.head.removeChild(referrer);
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    api
      .getSharedView(token)
      .then((data) => {
        if (!cancelled) setView(data);
      })
      .catch(() => {
        if (!cancelled) setError('This share link is invalid, expired, or revoked.');
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  return (
    <div className="share-shell">
      <div className="share-brand">
        <img src="/brand/HipFogIcon.svg" alt="" className="brand-mark-img" />
        <span>CourtIQ shared view</span>
      </div>
      {error && (
        <section className="panel">
          <h1>Link unavailable</h1>
          <p>{error}</p>
        </section>
      )}
      {!error && !view && (
        <section className="panel">
          <p className="muted">Loading shared report…</p>
        </section>
      )}
      {view?.kind === 'scout' && <ScoutShare view={view} />}
      {view?.kind === 'game' && <GameShare view={view} />}
    </div>
  );
}
