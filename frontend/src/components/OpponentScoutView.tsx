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
  Plus,
  RefreshCw,
  Save,
  Search,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  AppSettings,
  HudlStreamInspectResponse,
  OpponentScoutDetail,
  OpponentScoutEvent,
  OpponentScoutListItem,
  ScoutEventType,
  TeamBoxStats,
  TeamSide,
} from '../types';

interface Props {
  scouts: OpponentScoutListItem[];
  settings: AppSettings | null;
  onRefresh: () => void;
}

const RUNNING_STATUSES = ['queued', 'fetching_stream', 'watching', 'aggregating', 'synthesizing'];

const EVENT_LABELS: Record<ScoutEventType, string> = {
  two_pt_make: '2PT Make',
  two_pt_miss: '2PT Miss',
  three_pt_make: '3PT Make',
  three_pt_miss: '3PT Miss',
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

function ShooterPanel({ stats }: { stats: TeamBoxStats }) {
  return (
    <div className="panel" style={{ marginTop: 0 }}>
      <div className="panel-header" style={{ marginBottom: 12 }}>
        <div>
          <h3 className="panel-title">
            {stats.team_name} — 3PT Shooters
          </h3>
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

export function OpponentScoutView({ scouts, settings, onRefresh }: Props) {
  const [activeScoutId, setActiveScoutId] = useState<string | null>(null);
  const [detail, setDetail] = useState<OpponentScoutDetail | null>(null);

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
  const [formError, setFormError] = useState('');

  // Detail state
  const [detailError, setDetailError] = useState('');
  const [publishing, setPublishing] = useState(false);
  const [publishMsg, setPublishMsg] = useState<{ text: string; url?: string } | null>(null);
  const [eventTeamFilter, setEventTeamFilter] = useState<'all' | TeamSide>('all');
  const [eventCatFilter, setEventCatFilter] = useState<'all' | '3pt' | '2pt' | 'reb' | 'tov_stl' | 'ast'>('all');
  const [editMode, setEditMode] = useState(false);
  const [draftEvents, setDraftEvents] = useState<OpponentScoutEvent[]>([]);
  const [savingEvents, setSavingEvents] = useState(false);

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
    setDetail(null);
    setActiveScoutId(id);
  }

  function closeScoutDetail() {
    setActiveScoutId(null);
    setDetail(null);
    setDetailError('');
    setPublishMsg(null);
    setEditMode(false);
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
      });

      if (localFile) {
        await api.uploadOpponentScoutVideo(created.id, localFile);
      }

      await api.runOpponentScout(created.id);
      onRefresh();
      openScoutDetail(created.id);
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Could not launch Opponent Scout.');
    } finally {
      setSubmitting(false);
    }
  }

  async function handleDeleteScout(e: React.MouseEvent, id: string) {
    e.stopPropagation();
    await api.deleteOpponentScout(id);
    if (activeScoutId === id) {
      setActiveScoutId(null);
      setDetail(null);
    }
    onRefresh();
  }

  async function handleRerun() {
    if (!detail) return;
    setDetailError('');
    await api.runOpponentScout(detail.id);
    await loadDetail(detail.id);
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

  function addManualEvent() {
    setDraftEvents((prev) => [
      ...prev,
      {
        timestamp: '00:00',
        timestamp_sec: 0,
        team: 'team_a',
        event_type: 'three_pt_make',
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
        if (eventTeamFilter !== 'all' && ev.team !== eventTeamFilter) return false;
        if (eventCatFilter === '3pt') return ev.event_type === 'three_pt_make' || ev.event_type === 'three_pt_miss';
        if (eventCatFilter === '2pt') return ev.event_type === 'two_pt_make' || ev.event_type === 'two_pt_miss';
        if (eventCatFilter === 'reb') return ev.event_type === 'offensive_rebound' || ev.event_type === 'defensive_rebound';
        if (eventCatFilter === 'tov_stl') return ev.event_type === 'turnover' || ev.event_type === 'steal';
        if (eventCatFilter === 'ast') return ev.event_type === 'assist';
        return true;
      });
  }, [editMode, draftEvents, detail?.events_json, eventTeamFilter, eventCatFilter]);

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

    const statRows =
      teamA && teamB
        ? [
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
              setActiveScoutId(null);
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
          </div>

          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            {detail.video_filename && !isRunning && (
              <button type="button" className="btn btn-danger-ghost btn-sm" onClick={handleDeleteVideo}>
                Delete Video (Free Disk)
              </button>
            )}
            <button type="button" className="btn btn-secondary" onClick={handleRerun} disabled={isRunning}>
              <RefreshCw size={15} /> Re-Run Scout
            </button>
            {report && (
              <>
                <a
                  href={`/api/opponent-scouts/${detail.id}/export-csv`}
                  className="btn btn-secondary"
                  download
                >
                  <Download size={15} /> Export CSV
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
            {/* Two-Team General Stats Comparison */}
            <section className="panel">
              <div className="panel-header">
                <div>
                  <h2 className="panel-title">Team Stats Comparison</h2>
                  <p className="panel-subtitle">
                    Calculated deterministically from {report.total_events_logged} charted film events across both teams.
                  </p>
                </div>
                <span className="tag mono">
                  {teamA.three_pt_shooters.length + teamB.three_pt_shooters.length} 3PT Shooters Identified
                </span>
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

            {/* 3-Point Shooters (1+ Made 3PT) for EACH Team */}
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))',
                gap: 18,
                marginTop: 18,
              }}
            >
              <ShooterPanel stats={teamA} />
              <ShooterPanel stats={teamB} />
            </div>

            {/* AI Scouting Brief */}
            {brief && (
              <section className="panel" style={{ marginTop: 18 }}>
                <div className="panel-header">
                  <div>
                    <h2 className="panel-title">Scouting Brief &amp; Perimeter Threats</h2>
                    <p className="panel-subtitle">Actionable game-plan notes grounded strictly in the computed box stats.</p>
                  </div>
                </div>

                {brief.executive_summary && (
                  <div className="coach-notes-box" style={{ marginBottom: 16 }}>
                    <div style={{ fontWeight: 700, fontSize: 12.5, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--accent-text)', marginBottom: 4 }}>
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
            <section className="panel" style={{ marginTop: 18 }}>
              <div className="panel-header">
                <div>
                  <h2 className="panel-title">Charted Play-by-Play Log ({filteredEvents.length})</h2>
                  <p className="panel-subtitle">
                    Verify any shot, jersey #, or stat — edit rows to fix a jersey number and immediately recalculate percentages.
                  </p>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {!editMode ? (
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

              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', marginBottom: 14 }}>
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
                  <option value="reb">Rebounds Only</option>
                  <option value="tov_stl">Turnovers &amp; Steals</option>
                  <option value="ast">Assists Only</option>
                </select>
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
                            <span
                              className={`tag ${
                                ev.event_type === 'three_pt_make'
                                  ? 'tag-accent'
                                  : ''
                              }`}
                            >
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
            Watch any Hudl stream to chart both teams&apos; 2PT%, 3PT%, Rebounds (Total &amp; Offensive), Turnovers,
            Steals, Assists, and every player who hits a 3-pointer.
          </p>
        </div>
        <span className="tag tag-accent">
          <Crosshair size={13} /> Two-Team Hudl Stream Charting
        </span>
      </div>

      {formError && (
        <div className="callout callout-danger" style={{ marginBottom: 16 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{formError}</span>
        </div>
      )}

      <form onSubmit={handleCreateAndLaunch}>
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">1. Hudl Stream Link</h2>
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

            <div className="dropzone" style={{ marginBottom: 16 }}>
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

            <div className="cost-bar">
              <div>
                <div style={{ fontWeight: 700, fontSize: 14 }}>
                  Two-Team Stats + Per-Player 3PT Shooter ID
                </div>
                <div style={{ fontSize: 12.5, opacity: 0.8 }}>
                  Charts 2PT%, 3PT%, Total &amp; Offensive Rebounds, Turnovers, Steals, Assists, and every player (#) with 1+ made 3PT.
                </div>
              </div>
              <button
                id="btn-launch-opponent-scout"
                type="submit"
                className="btn btn-primary"
                disabled={submitting}
              >
                <Crosshair size={15} /> {submitting ? 'Launching Scout…' : 'Launch Opponent Scout'}
              </button>
            </div>
          </div>
        </section>
      </form>

      {/* Saved Opponent Scouts */}
      <section className="panel" style={{ marginTop: 18 }}>
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Recent Opponent Scouts ({scouts.length})</h2>
            <p className="panel-subtitle">Click any scouting report to review team stats, 3PT shooters, and play-by-play film log.</p>
          </div>
        </div>

        {scouts.length === 0 ? (
          <div style={{ textAlign: 'center', padding: '28px 16px', color: 'var(--text-muted)' }}>
            No opponent scouts yet. Paste a Hudl stream link above and click <strong>Launch Opponent Scout</strong>.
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
                    {s.total_three_pt_shooters > 0 && (
                      <span className="tag mono">{s.total_three_pt_shooters} 3PT shooters</span>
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
