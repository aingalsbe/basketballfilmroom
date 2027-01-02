import { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ExternalLink,
  FolderUp,
  Mail,
  Printer,
  RefreshCw,
  Save,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { api } from '../api/client';
import { gradeClass, toMetricPairs } from '../types';
import type { AppSettings, ReportCard, SessionDetail } from '../types';
import { ConfirmDialog } from './ui/ConfirmDialog';
import { LoadingSkeleton } from './ui/Skeleton';
import { useToast } from './ui/toastContext';

const LETTER_GRADES = ['A+', 'A', 'A-', 'B+', 'B', 'B-', 'C+', 'C', 'C-', 'D+', 'D', 'D-', 'F', 'N/A'];

interface Props {
  sessionId: string;
  settings: AppSettings | null;
  onBack: () => void;
}

export function SessionDetailView({ sessionId, settings, onBack }: Props) {
  const { pushToast } = useToast();
  const [session, setSession] = useState<SessionDetail | null>(null);
  const [tab, setTab] = useState<'summary' | 'players'>('summary');
  const [selectedReportId, setSelectedReportId] = useState<string>('');
  const [coachNotesDraft, setCoachNotesDraft] = useState('');
  const [gradeDraft, setGradeDraft] = useState('');
  const [savingNotes, setSavingNotes] = useState(false);
  const [savedNotice, setSavedNotice] = useState('');
  const [confirmDeleteVideo, setConfirmDeleteVideo] = useState(false);
  const [confirmRetry, setConfirmRetry] = useState(false);
  const [deletingVideo, setDeletingVideo] = useState(false);

  const [publishing, setPublishing] = useState(false);
  const [publishBanner, setPublishBanner] = useState<{
    message: string;
    targetPath: string;
    folderUrl: string;
    emailPreview?: string;
  } | null>(null);
  const [showEmailPreview, setShowEmailPreview] = useState(false);
  const [error, setError] = useState('');

  const applySessionData = useCallback((data: SessionDetail) => {
    setSession(data);
    setSelectedReportId((prev) => {
      if (prev || data.report_cards.length === 0) return prev;
      const first = data.report_cards[0];
      setCoachNotesDraft(first.coach_notes || '');
      setGradeDraft(first.overall_grade);
      return first.id;
    });
  }, []);

  const refreshSession = useCallback(async () => {
    try {
      const data = await api.getSession(sessionId);
      applySessionData(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load session');
    }
  }, [sessionId, applySessionData]);

  useEffect(() => {
    let cancelled = false;
    api
      .getSession(sessionId)
      .then((data) => {
        if (!cancelled) applySessionData(data);
      })
      .catch((e) => {
        if (!cancelled) setError(e instanceof Error ? e.message : 'Failed to load session');
      });
    return () => {
      cancelled = true;
    };
  }, [sessionId, applySessionData]);

  const sessionStatus = session?.status;
  useEffect(() => {
    if (!sessionStatus) return;
    if (['queued', 'slicing', 'watching', 'verifying', 'grading', 'synthesizing'].includes(sessionStatus)) {
      const timer = setInterval(() => {
        void refreshSession();
      }, 1500);
      return () => clearInterval(timer);
    }
  }, [sessionStatus, refreshSession]);

  const activeCard: ReportCard | undefined = session?.report_cards.find((c) => c.id === selectedReportId);

  function selectPlayer(card: ReportCard) {
    setSelectedReportId(card.id);
    setCoachNotesDraft(card.coach_notes || '');
    setGradeDraft(card.overall_grade);
    setSavedNotice('');
  }

  async function saveCoachNotes() {
    if (!session || !activeCard) return;
    setSavingNotes(true);
    setSavedNotice('');
    try {
      const updated = await api.updateCoachNotes(session.id, activeCard.id, coachNotesDraft, gradeDraft);
      setSession((prev) =>
        prev
          ? {
              ...prev,
              report_cards: prev.report_cards.map((c) => (c.id === updated.id ? updated : c)),
            }
          : prev,
      );
      setSavedNotice('Saved to report card.');
      pushToast(`Saved Coach's Notes for ${activeCard.player_name}.`, 'success');
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Could not save notes';
      setError(msg);
      pushToast(msg, 'error');
    } finally {
      setSavingNotes(false);
    }
  }

  async function handlePublishDrive() {
    if (!session) return;
    setPublishing(true);
    setError('');
    try {
      const res = await api.publishToDrive(session.id, true);
      setPublishBanner({
        message: res.drive.message,
        targetPath: res.drive.target_path,
        folderUrl: res.drive.folder_url,
        emailPreview: res.email?.html_preview,
      });
      pushToast('Published Google Docs to Drive.', 'success');
      await refreshSession();
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Publish failed';
      setError(msg);
      pushToast(msg, 'error');
    } finally {
      setPublishing(false);
    }
  }

  function rerunConfirmMessage(): string {
    if (!session) return '';
    if (!session.team_summary_json) {
      return 'Retry keeps any saved Stage 2 checkpoint and bills for the remaining work. If no checkpoint was saved, the film is reprocessed from the start and billed again. Continue?';
    }
    return 'Re-run will reprocess this film from the start and bill again. Existing report cards stay until the new run finishes. Continue?';
  }

  async function handleRerun() {
    if (!session) return;
    try {
      await api.runSessionSwarm(session.id);
      setConfirmRetry(false);
      pushToast(session.status === 'interrupted' ? 'Retrying Film Swarm analysis…' : 'Re-running Film Swarm analysis…', 'info');
      await refreshSession();
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Could not start Swarm analysis.';
      setError(msg);
      pushToast(msg, 'error');
    }
  }

  async function handleConfirmDeleteVideo() {
    if (!session) return;
    setDeletingVideo(true);
    try {
      const updated = await api.deleteSessionVideo(session.id);
      setSession(updated);
      setConfirmDeleteVideo(false);
      pushToast('Deleted source MP4 to free storage.', 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Failed to delete video.', 'error');
    } finally {
      setDeletingVideo(false);
    }
  }

  if (!session) {
    return error ? <div className="callout callout-danger">{error}</div> : <LoadingSkeleton lines={5} />;
  }

  const isRunning = ['queued', 'slicing', 'watching', 'verifying', 'grading', 'synthesizing'].includes(session.status);
  const isInterrupted = session.status === 'interrupted';
  const summary = session.team_summary_json;
  const folderHint =
    session.session_type === 'game'
      ? `${settings?.drive_root_folder || 'Basketball'} / ${settings?.drive_game_folder || 'Game Film Reports'}`
      : `${settings?.drive_root_folder || 'Basketball'} / ${settings?.drive_practice_folder || 'Practice Film Reports'}`;

  return (
    <div>
      <ConfirmDialog
        open={confirmRetry}
        title={isInterrupted ? 'Retry Swarm Analysis?' : 'Re-Run Swarm Analysis?'}
        message={rerunConfirmMessage()}
        confirmLabel={isInterrupted ? 'Retry' : 'Re-Run'}
        danger={false}
        onConfirm={() => void handleRerun()}
        onCancel={() => setConfirmRetry(false)}
      />

      <ConfirmDialog
        open={confirmDeleteVideo}
        title="Delete Source Video?"
        message="This removes the stored MP4 from disk/GCS to free space. Your grades, Coach's Notes, and published Google Docs are preserved."
        confirmLabel="Delete Video"
        busy={deletingVideo}
        onConfirm={handleConfirmDeleteVideo}
        onCancel={() => setConfirmDeleteVideo(false)}
      />

      <div className="no-print" style={{ marginBottom: 14 }}>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onBack}>
          <ArrowLeft size={14} /> All Film Sessions
        </button>
      </div>

      <div className="page-header">
        <div>
          <div className="meta-row" style={{ marginBottom: 4 }}>
            <span className="tag tag-accent">{session.session_type.toUpperCase()}</span>
            <span className="tag mono">{session.session_date}</span>
            <span className="tag">{session.execution_mode === 'live' ? 'Live Gemini' : 'Demo Mode'}</span>
            <span className="tag">AI cost ${session.estimated_cost_usd.toFixed(2)}{session.cost_incomplete ? ' incomplete' : ''}</span>
            {session.video_filename && <span className="tag">{session.video_filename}</span>}
          </div>
          <h1>{session.title}</h1>
          <p>
            Destination Drive Folder: <strong className="mono">{folderHint}</strong>
          </p>
        </div>

        <div className="page-actions no-print">
          {summary && (
            <span className={`grade-badge lg ${gradeClass(summary.overall_team_grade)}`}>
              {summary.overall_team_grade}
            </span>
          )}
          {summary && (
            <button type="button" className="btn btn-secondary" onClick={() => window.print()}>
              <Printer size={15} /> Print
            </button>
          )}
          {session.video_filename && !isRunning && (
            <button
              type="button"
              className="btn btn-danger-ghost btn-sm"
              onClick={() => setConfirmDeleteVideo(true)}
            >
              <Trash2 size={14} /> Delete MP4
            </button>
          )}
          <button type="button" className="btn btn-secondary" onClick={() => setConfirmRetry(true)} disabled={isRunning}>
            <RefreshCw size={15} /> {isInterrupted ? 'Retry' : 'Re-Run Swarm'}
          </button>
          <button
            id="btn-publish-drive"
            type="button"
            className="btn btn-primary"
            disabled={isRunning || !summary || publishing}
            onClick={handlePublishDrive}
          >
            <FolderUp size={15} /> {publishing ? 'Publishing…' : 'Publish Google Docs & Email Coach'}
          </button>
        </div>
      </div>

      {isInterrupted && (
        <div className="callout callout-warn" style={{ marginBottom: 16 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>Swarm Analysis Interrupted</strong>
            <div style={{ marginTop: 4, fontSize: 13 }}>
              {session.status_message || 'This job stopped because the server restarted.'} Click <strong>Retry</strong> to run it again.
            </div>
          </div>
        </div>
      )}

      {(error || session.status === 'failed' || (!isInterrupted && session.error_message)) && (
        <div className="callout callout-danger" style={{ marginBottom: 16 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>{session.status === 'failed' ? 'Swarm Analysis Failed' : 'Error'}</strong>
            <div style={{ marginTop: 4, fontFamily: 'var(--font-mono)', fontSize: 12.5, wordBreak: 'break-word' }}>
              {error || session.error_message || session.status_message || 'Unknown pipeline error. Check backend container logs.'}
            </div>
          </div>
        </div>
      )}

      {isRunning && (
        <section className="panel" style={{ marginBottom: 18 }}>
          <div className="panel-header" style={{ marginBottom: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <Sparkles size={17} color="var(--accent)" />
              <strong>Swarm Pipeline Active — {session.status.toUpperCase()}</strong>
            </div>
            <span className="mono" style={{ fontWeight: 700 }}>{session.progress_pct}%</span>
          </div>
          <div className="progress-track">
            <div className="progress-fill" style={{ width: `${session.progress_pct}%` }} />
          </div>
          <p style={{ margin: '10px 0 0', fontSize: 13.5, color: 'var(--text-secondary)' }}>
            {session.status_message}
          </p>
        </section>
      )}

      {!isRunning && !summary && !isInterrupted && (
        <section className="panel" style={{ marginBottom: 18 }}>
          <div className="panel-header">
            <div>
              <h2 className="panel-title">
                Session Status: <span className="mono">{session.status.toUpperCase()}</span>
              </h2>
              <p className="panel-subtitle">
                {session.status_message || 'Click Re-Run Swarm above to generate the Team Summary and Player Report Cards.'}
              </p>
            </div>
            {session.duration_sec > 0 && (
              <span className="tag mono">{(session.duration_sec / 60).toFixed(1)} min MP4 ready</span>
            )}
          </div>
          {session.segments.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {session.segments.map((seg) => (
                <div key={seg.id} className="segment-row">
                  <div>
                    <strong>{seg.drill_name}</strong>{' '}
                    <span className="ts-chip">{seg.start_ts}–{seg.end_ts}</span>
                    <span className="tag">{seg.court_zone.replace('_', ' ')}</span>
                  </div>
                  {seg.prompt && <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>{seg.prompt}</div>}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {publishBanner && (
        <div className="callout callout-success" style={{ marginBottom: 18, justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', gap: 10, alignItems: 'flex-start' }}>
            <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 2 }} />
            <div>
              <strong>{publishBanner.message}</strong>
              <div className="mono" style={{ fontSize: 12, marginTop: 3 }}>
                Path: {publishBanner.targetPath}
              </div>
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            {publishBanner.folderUrl && (
              <a className="btn btn-dark btn-sm" href={publishBanner.folderUrl} target="_blank" rel="noreferrer">
                <ExternalLink size={14} /> Open Drive Folder
              </a>
            )}
            {publishBanner.emailPreview && (
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setShowEmailPreview((v) => !v)}>
                <Mail size={14} /> {showEmailPreview ? 'Hide Email Preview' : 'Preview Coach Email'}
              </button>
            )}
          </div>
        </div>
      )}

      {showEmailPreview && publishBanner?.emailPreview && (
        <section className="panel" style={{ marginBottom: 18 }}>
          <div className="panel-header">
            <h2 className="panel-title">Coach Notification Email Preview</h2>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setShowEmailPreview(false)}>
              Close
            </button>
          </div>
          <iframe
            title="Coach Email Preview"
            srcDoc={publishBanner.emailPreview}
            style={{ width: '100%', height: 420, border: '1px solid var(--border-subtle)', borderRadius: 8 }}
          />
        </section>
      )}

      {summary && (
        <>
          <div style={{ marginBottom: 18 }}>
            <div className="segmented">
              <button
                id="tab-team-summary"
                type="button"
                className={tab === 'summary' ? 'active' : ''}
                onClick={() => setTab('summary')}
              >
                Head Coach Team Summary
              </button>
              <button
                id="tab-player-cards"
                type="button"
                className={tab === 'players' ? 'active' : ''}
                onClick={() => setTab('players')}
              >
                Player Report Cards ({session.report_cards.length})
              </button>
            </div>
          </div>

          {tab === 'summary' && (
            <div>
              <section className="panel">
                <div className="panel-header">
                  <div>
                    <h2 className="panel-title">Executive Summary</h2>
                    {summary.calibration_notes && <p className="panel-subtitle">{summary.calibration_notes}</p>}
                  </div>
                  {session.team_summary_doc_url && (
                    <a
                      className="btn btn-secondary btn-sm"
                      href={session.team_summary_doc_url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <ExternalLink size={14} /> Open Google Doc
                    </a>
                  )}
                </div>
                <p style={{ margin: '0 0 18px', fontSize: 15 }}>{summary.executive_summary}</p>

                {toMetricPairs(summary.team_stats_breakdown).length > 0 && (
                  <div className="stat-strip" style={{ marginBottom: (summary.top_strengths.length > 0 || summary.top_weak_points.length > 0) ? 18 : 0 }}>
                    {toMetricPairs(summary.team_stats_breakdown).map((item) => (
                      <div className="stat-cell" key={item.label}>
                        <div className="stat-cell-label">{item.label}</div>
                        <div className="stat-cell-value">{item.value}</div>
                      </div>
                    ))}
                  </div>
                )}

                {(summary.top_strengths.length > 0 || summary.top_weak_points.length > 0) && (
                  <div className="form-grid" style={{ paddingTop: 14, borderTop: '1px solid var(--border-subtle)' }}>
                    <div>
                      <h3 style={{ fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--grade-a-text)', margin: '0 0 8px' }}>
                        Top Team Strengths
                      </h3>
                      <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5, lineHeight: 1.5 }}>
                        {summary.top_strengths.map((s, i) => (
                          <li key={i} style={{ marginBottom: 6 }}>
                            <span className="ts-chip">{s.timestamp}</span>
                            {s.note}
                          </li>
                        ))}
                      </ul>
                    </div>
                    <div>
                      <h3 style={{ fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--danger-text)', margin: '0 0 8px' }}>
                        Top Priority Fixes
                      </h3>
                      <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5, lineHeight: 1.5 }}>
                        {summary.top_weak_points.map((w, i) => (
                          <li key={i} style={{ marginBottom: 6 }}>
                            <span className="ts-chip">{w.timestamp}</span>
                            {w.note}
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>
                )}
              </section>

              {summary.segment_grades.length > 0 && (
                <section className="panel">
                  <div className="panel-header">
                    <h2 className="panel-title">Drill &amp; Segment Breakdown</h2>
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                    {summary.segment_grades.map((seg) => (
                      <div key={seg.segment_id} className="segment-row">
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                          <div>
                            <strong style={{ fontSize: 15 }}>{seg.drill_name}</strong>{' '}
                            <span className="ts-chip">{seg.time_range}</span>
                            {typeof seg.success_rate_pct === 'number' && seg.success_rate_pct >= 0 && (
                              <span className="tag">Est. Success: {seg.success_rate_pct}%</span>
                            )}
                          </div>
                          <span className={`grade-badge ${gradeClass(seg.team_grade)}`}>{seg.team_grade}</span>
                        </div>
                        <p style={{ margin: 0, fontSize: 14, color: 'var(--text-secondary)' }}>{seg.summary}</p>
                        {seg.weak_points.length > 0 && (
                          <div>
                            <div style={{ fontSize: 12, fontWeight: 700, textTransform: 'uppercase', color: 'var(--danger-text)', marginBottom: 4 }}>
                              Key Weak Points
                            </div>
                            <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5 }}>
                              {seg.weak_points.map((wp, i) => (
                                <li key={i} style={{ marginBottom: 4 }}>
                                  <span className="ts-chip">{wp.timestamp}</span>
                                  {wp.note}
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </section>
              )}

              <section className="panel">
                <div className="panel-header">
                  <h2 className="panel-title">Roster Grade Rollup</h2>
                  <p className="panel-subtitle">Click any player to open their individual report card and add Coach's Notes.</p>
                </div>
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>#</th>
                        <th>Player</th>
                        <th>Grade</th>
                        <th>Coaching Headline</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {summary.roster_rollup.map((r) => {
                        const card = session.report_cards.find((c) => c.player_id === r.player_id);
                        return (
                          <tr key={r.player_id}>
                            <td className="mono" style={{ fontWeight: 700 }}>#{r.jersey_number}</td>
                            <td style={{ fontWeight: 600 }}>{r.player_name}</td>
                            <td>
                              <span className={`grade-badge ${gradeClass(card?.overall_grade || r.overall_grade)}`}>
                                {card?.overall_grade || r.overall_grade}
                              </span>
                            </td>
                            <td style={{ color: 'var(--text-secondary)' }}>{r.headline}</td>
                            <td>
                              {card && (
                                <button
                                  type="button"
                                  className="btn btn-secondary btn-sm"
                                  onClick={() => {
                                    selectPlayer(card);
                                    setTab('players');
                                  }}
                                >
                                  Open Card
                                </button>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </section>

              {summary.next_practice_plan.length > 0 && (
                <section className="panel">
                  <div className="panel-header">
                    <h2 className="panel-title">Recommended Next-Practice Focus</h2>
                  </div>
                  <ol style={{ margin: 0, paddingLeft: 20, fontSize: 14.5 }}>
                    {summary.next_practice_plan.map((item, i) => (
                      <li key={i} style={{ marginBottom: 8 }}>
                        {item}
                      </li>
                    ))}
                  </ol>
                </section>
              )}
            </div>
          )}

          {tab === 'players' && (
            <div className="report-split">
              <aside className="player-rail" aria-label="Player List">
                {session.report_cards.map((card) => (
                  <button
                    key={card.id}
                    type="button"
                    className={`player-rail-btn ${card.id === selectedReportId ? 'active' : ''}`}
                    onClick={() => selectPlayer(card)}
                  >
                    <div>
                      <span className="mono rail-jersey" style={{ fontWeight: 700, marginRight: 6 }}>
                        #{card.jersey_number}
                      </span>
                      <span style={{ fontWeight: 600, fontSize: 13.5 }}>{card.player_name}</span>
                    </div>
                    <span className={`grade-badge ${gradeClass(card.overall_grade)}`}>{card.overall_grade}</span>
                  </button>
                ))}
              </aside>

              {activeCard && (
                <article className="panel">
                  <div className="panel-header">
                    <div>
                      <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--accent)', textTransform: 'uppercase', letterSpacing: '0.06em' }}>
                        Individual Player Report Card • #{activeCard.jersey_number}
                      </div>
                      <h2 style={{ margin: '2px 0 4px', fontSize: 22, fontWeight: 800 }}>
                        {activeCard.player_name}
                      </h2>
                      <p style={{ margin: 0, color: 'var(--text-secondary)', fontSize: 14 }}>
                        {activeCard.report_json.headline}
                      </p>
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                      {activeCard.google_doc_url && (
                        <a className="btn btn-secondary btn-sm" href={activeCard.google_doc_url} target="_blank" rel="noreferrer">
                          <ExternalLink size={14} /> Open Google Doc
                        </a>
                      )}
                      <span className={`grade-badge lg ${gradeClass(gradeDraft)}`}>{gradeDraft}</span>
                    </div>
                  </div>

                  {/* Coach's Notes Box */}
                  <div className="coach-notes-box" style={{ marginBottom: 20 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
                      <strong style={{ fontSize: 13.5 }}>Coach's Personal Notes (included in Google Doc)</strong>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <label htmlFor="override-grade" style={{ fontSize: 12, fontWeight: 600 }}>Grade:</label>
                        <select
                          id="override-grade"
                          className="select mono"
                          style={{ width: 82, padding: '4px 8px', fontSize: 13 }}
                          value={gradeDraft}
                          onChange={(e) => setGradeDraft(e.target.value)}
                        >
                          {LETTER_GRADES.map((g) => (
                            <option key={g} value={g}>{g}</option>
                          ))}
                        </select>
                      </div>
                    </div>
                    <textarea
                      id="input-coach-notes"
                      className="textarea"
                      value={coachNotesDraft}
                      onChange={(e) => setCoachNotesDraft(e.target.value)}
                      placeholder="Add personal encouragement, film takeaways, or next-practice goals before sharing this player's Google Doc..."
                    />
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 10 }}>
                      <span style={{ fontSize: 12.5, color: 'var(--success-text)', fontWeight: 600 }}>{savedNotice}</span>
                      <button type="button" className="btn btn-dark btn-sm" onClick={saveCoachNotes} disabled={savingNotes}>
                        <Save size={14} /> {savingNotes ? 'Saving…' : 'Save Coach Notes'}
                      </button>
                    </div>
                  </div>

                  {/* Stat Summary */}
                  {toMetricPairs(activeCard.report_json.stat_summary).length > 0 && (
                    <div style={{ marginBottom: 20 }}>
                      <h3 style={{ fontSize: 13, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--text-muted)', margin: '0 0 8px' }}>
                        {session.session_type === 'game' ? 'Official Game Box Score' : 'Practice Rep Summary'}
                      </h3>
                      <div className="stat-strip">
                        {toMetricPairs(activeCard.report_json.stat_summary).map((item) => (
                          <div className="stat-cell" key={item.label}>
                            <div className="stat-cell-label">{item.label}</div>
                            <div className="stat-cell-value" style={{ fontSize: 13.5 }}>{item.value}</div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Category Sub-Grades */}
                  {activeCard.report_json.category_grades && activeCard.report_json.category_grades.length > 0 && (
                    <div style={{ marginBottom: 20 }}>
                      <h3 style={{ fontSize: 13, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--text-muted)', margin: '0 0 8px' }}>
                        Category Breakdown
                      </h3>
                      <div className="table-wrap">
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>Category</th>
                              <th>Grade</th>
                              <th>Rationale</th>
                            </tr>
                          </thead>
                          <tbody>
                            {activeCard.report_json.category_grades.map((cg, idx) => (
                              <tr key={idx}>
                                <td style={{ fontWeight: 600 }}>{cg.category}</td>
                                <td>
                                  <span className={`grade-badge ${gradeClass(cg.grade)}`}>{cg.grade}</span>
                                </td>
                                <td style={{ color: 'var(--text-secondary)' }}>{cg.rationale}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}

                  {/* Strengths & Growth Areas */}
                  <div className="form-grid">
                    <div>
                      <h3 style={{ fontSize: 13, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--grade-a-text)', margin: '0 0 8px' }}>
                        Timestamped Strengths
                      </h3>
                      {(activeCard.report_json.strengths || []).length > 0 ? (
                        <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5 }}>
                          {(activeCard.report_json.strengths || []).map((n, i) => (
                            <li key={i} style={{ marginBottom: 8 }}>
                              <span className="ts-chip">{n.timestamp}</span>
                              {n.note}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p style={{ fontSize: 13.5, color: 'var(--text-muted)', margin: 0 }}>No verified positive clips logged.</p>
                      )}
                    </div>
                    <div>
                      <h3 style={{ fontSize: 13, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--accent-text)', margin: '0 0 8px' }}>
                        Priority Growth Areas
                      </h3>
                      {(activeCard.report_json.growth_areas || []).length > 0 ? (
                        <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5 }}>
                          {(activeCard.report_json.growth_areas || []).map((n, i) => (
                            <li key={i} style={{ marginBottom: 8 }}>
                              <span className="ts-chip">{n.timestamp}</span>
                              {n.note}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p style={{ fontSize: 13.5, color: 'var(--text-muted)', margin: 0 }}>No major breakdowns flagged.</p>
                      )}
                    </div>
                  </div>

                  {activeCard.report_json.next_step_focus && (
                    <div className="callout" style={{ marginTop: 18 }}>
                      <div style={{ fontSize: 13.5 }}>
                        <strong style={{ textTransform: 'uppercase', fontSize: 11.5, letterSpacing: '0.06em', marginRight: 8, color: 'var(--accent-text)' }}>
                          Next-Step Focus:
                        </strong>
                        {activeCard.report_json.next_step_focus}
                      </div>
                    </div>
                  )}
                </article>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
