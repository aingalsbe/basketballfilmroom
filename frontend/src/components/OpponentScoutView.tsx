import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ChevronRight,
  Crosshair,
  Download,
  ExternalLink,
  FileSpreadsheet,
  FolderUp,
  List,
  Plus,
  Printer,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Users,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  AppSettings,
  FocusTargetTeam,
  OpponentScoutDetail,
  OpponentScoutEvent,
  OpponentScoutListItem,
  ScoreboardWindowAudit,
  ScoutFocusTemplate,
} from '../types';
import { CreateScoutForm } from './scout/CreateScoutForm';
import { FocusPicker } from './scout/FocusPicker';
import { OpponentProfilesPanel } from './scout/OpponentProfilesPanel';
import { ScoutClipModal } from './scout/ScoutClipModal';
import { ScoutPlayByPlayPanel } from './scout/ScoutPlayByPlayPanel';
import {
  DefensesRunPanel,
  FocusFindingsPanel,
  FourFactorsPanel,
  PlayerBoxScorePanel,
  QuarterScoringPanel,
  ScoreboardVerificationBanner,
  ScoutProgressStepper,
  ShooterPanel,
  TopReboundersPanel,
  TopScorersPanel,
} from './scout/ScoutReportPanels';
import {
  CORE_3_FOCUSES,
  RUNNING_STATUSES,
  fmtDuration,
  fmtPct,
  parseTsToSec,
  teamInScope,
} from './scout/scoutHelpers';
import { ConfirmDialog } from './ui/ConfirmDialog';
import { ExportMenu } from './ui/ExportMenu';
import type { ActionMenuItem } from './ui/ExportMenu';
import { LoadingSkeleton } from './ui/Skeleton';
import { useToast } from './ui/toastContext';

interface Props {
  scouts: OpponentScoutListItem[];
  settings: AppSettings | null;
  activeScoutId: string | null;
  onSelectScout: (id: string | null) => void;
  onRefresh: () => void;
}

type DetailTab = 'overview' | 'focuses' | 'play_by_play';
type HubMode = 'list' | 'profiles' | 'new';

export function OpponentScoutView({
  scouts,
  settings,
  activeScoutId,
  onSelectScout,
  onRefresh,
}: Props) {
  const { pushToast } = useToast();
  const [hubMode, setHubMode] = useState<HubMode>(() => (scouts.length > 0 ? 'list' : 'new'));
  const [scoutSearch, setScoutSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState<'all' | 'ready' | 'running'>('all');

  const [detail, setDetail] = useState<OpponentScoutDetail | null>(null);
  const [detailTab, setDetailTab] = useState<DetailTab>('overview');
  const [detailError, setDetailError] = useState('');
  const [publishing, setPublishing] = useState(false);
  const [resynthesizing, setResynthesizing] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [publishMsg, setPublishMsg] = useState<{ text: string; url?: string } | null>(null);
  const [timeWindowFilter, setTimeWindowFilter] = useState<{ startSec: number; endSec: number; label: string } | null>(
    null,
  );
  const [activeClip, setActiveClip] = useState<{ ts: string; sec: number } | null>(null);

  // Confirm dialogs
  const [pendingDeleteScout, setPendingDeleteScout] = useState<OpponentScoutListItem | null>(null);
  const [deletingScout, setDeletingScout] = useState(false);
  const [confirmDeleteVideo, setConfirmDeleteVideo] = useState(false);
  const [confirmRetry, setConfirmRetry] = useState(false);
  const [deletingVideo, setDeletingVideo] = useState(false);

  // Reusable Scout Focus Library
  const [focusTemplates, setFocusTemplates] = useState<ScoutFocusTemplate[]>([]);
  const [selectedFocuses, setSelectedFocuses] = useState<string[]>(CORE_3_FOCUSES);
  const [focusTargetTeam, setFocusTargetTeam] = useState<FocusTargetTeam>('both');
  const [customFocusNotes, setCustomFocusNotes] = useState('');

  // Edit Focuses & Re-Run drawer state in Detail view
  const [editingFocuses, setEditingFocuses] = useState(false);
  const [editFocusSlugs, setEditFocusSlugs] = useState<string[]>([]);
  const [editFocusTarget, setEditFocusTarget] = useState<FocusTargetTeam>('both');
  const [editFocusNotes, setEditFocusNotes] = useState('');
  const [editTeamARoster, setEditTeamARoster] = useState('');
  const [editTeamBRoster, setEditTeamBRoster] = useState('');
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

  const refreshDetail = useCallback(async (id: string) => {
    try {
      const data = await api.getOpponentScout(id);
      setDetail(data);
    } catch (e) {
      setDetailError(e instanceof Error ? e.message : 'Failed to load opponent scout');
    }
  }, []);

  useEffect(() => {
    if (!activeScoutId) return;
    let cancelled = false;
    api
      .getOpponentScout(activeScoutId)
      .then((data) => {
        if (!cancelled) {
          setDetail(data);
          setDetailError('');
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
        void refreshDetail(activeScoutId);
      }, 1500);
      return () => clearInterval(timer);
    }
  }, [activeScoutId, detailStatus, refreshDetail]);

  function openScoutDetail(id: string) {
    setDetail(null);
    setDetailError('');
    setPublishMsg(null);
    setEditingFocuses(false);
    setTimeWindowFilter(null);
    setActiveClip(null);
    setDetailTab('overview');
    onSelectScout(id);
  }

  function closeScoutDetail() {
    setDetail(null);
    setDetailError('');
    setPublishMsg(null);
    setEditingFocuses(false);
    setTimeWindowFilter(null);
    setActiveClip(null);
    onSelectScout(null);
    setHubMode('list');
  }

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
    pushToast(`Saved focus "${created.name}" to your Focus Library.`, 'success');
  }

  async function handleDeleteFocusTemplate(templateId: string, slug: string) {
    await api.deleteScoutFocusTemplate(templateId);
    setFocusTemplates((prev) => prev.filter((t) => t.id !== templateId));
    setSelectedFocuses((prev) => prev.filter((s) => s !== slug));
    setEditFocusSlugs((prev) => prev.filter((s) => s !== slug));
    pushToast('Removed custom focus template.', 'info');
  }

  async function handleConfirmDeleteScout() {
    if (!pendingDeleteScout) return;
    setDeletingScout(true);
    try {
      await api.deleteOpponentScout(pendingDeleteScout.id);
      if (activeScoutId === pendingDeleteScout.id) {
        closeScoutDetail();
      }
      pushToast(`Deleted "${pendingDeleteScout.title}".`, 'info');
      setPendingDeleteScout(null);
      onRefresh();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Could not delete scout.', 'error');
    } finally {
      setDeletingScout(false);
    }
  }

  async function handleConfirmDeleteVideo() {
    if (!detail) return;
    setDeletingVideo(true);
    try {
      const updated = await api.deleteOpponentScoutVideo(detail.id);
      setDetail(updated);
      setConfirmDeleteVideo(false);
      pushToast('Deleted stored source video to free disk space.', 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Failed to delete video.', 'error');
    } finally {
      setDeletingVideo(false);
    }
  }

  function rerunConfirmMessage(): string {
    if (!detail) return '';
    const canResume = Boolean(detail.events_json && detail.events_json.length && !detail.report_json);
    if (canResume) {
      return 'Retry keeps the saved scout events and continues from that checkpoint. Remaining windows will be billed. Continue?';
    }
    return 'Retry will reprocess this opponent film from the start and bill again. The previous report stays until the new run finishes. Continue?';
  }

  async function handleRerun() {
    if (!detail) return;
    setDetailError('');
    try {
      await api.runOpponentScout(detail.id);
      setConfirmRetry(false);
      pushToast(detail.status === 'interrupted' ? 'Retrying Opponent Scout…' : 'Re-running Opponent Scout…', 'info');
      await refreshDetail(detail.id);
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Could not start Opponent Scout.';
      setDetailError(msg);
      pushToast(msg, 'error');
    }
  }

  async function handleCancelScout() {
    if (!detail) return;
    setCancelling(true);
    setDetailError('');
    try {
      const updated = await api.cancelOpponentScout(detail.id);
      setDetail(updated);
      pushToast('Cancelled Opponent Scout.', 'info');
      onRefresh();
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Could not cancel scout';
      setDetailError(msg);
      pushToast(msg, 'error');
    } finally {
      setCancelling(false);
    }
  }

  async function handleResynthesizeBrief() {
    if (!detail) return;
    setResynthesizing(true);
    setDetailError('');
    try {
      const updated = await api.resynthesizeOpponentScout(detail.id);
      setDetail(updated);
      pushToast('Refreshed Scouting Brief from current play-by-play stats.', 'success');
      onRefresh();
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Failed to refresh Scouting Brief';
      setDetailError(msg);
      pushToast(msg, 'error');
    } finally {
      setResynthesizing(false);
    }
  }

  function openEditFocuses() {
    if (!detail) return;
    setEditFocusSlugs(detail.selected_focuses_json || CORE_3_FOCUSES);
    setEditFocusTarget(detail.focus_target_team || 'both');
    setEditFocusNotes(detail.custom_focus_notes || '');
    setEditTeamARoster(detail.team_a_roster_text || '');
    setEditTeamBRoster(detail.team_b_roster_text || '');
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
        team_a_roster_text: editTeamARoster.trim(),
        team_b_roster_text: editTeamBRoster.trim(),
      });
      await api.runOpponentScout(detail.id);
      setEditingFocuses(false);
      pushToast('Updated focuses & rosters and started re-run.', 'success');
      await refreshDetail(detail.id);
      onRefresh();
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Failed to update focuses';
      setDetailError(msg);
      pushToast(msg, 'error');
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
      pushToast(res.published_to_drive ? 'Published Opponent Scout Google Doc to Drive.' : res.message, 'success');
      await refreshDetail(detail.id);
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Publish failed';
      setDetailError(msg);
      pushToast(msg, 'error');
    } finally {
      setPublishing(false);
    }
  }

  async function handleSaveEditedEvents(events: OpponentScoutEvent[]) {
    if (!detail) return;
    setDetailError('');
    try {
      const updated = await api.updateOpponentScoutEvents(detail.id, events);
      setDetail(updated);
      pushToast('Saved Play-by-Play edits and recalculated all stats.', 'success');
      onRefresh();
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Failed to recalculate stats';
      setDetailError(msg);
      pushToast(msg, 'error');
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
      pushToast(a === null && b === null ? 'Reset to automatic scoreboard check.' : `Official score saved (${a}–${b}).`, 'success');
    } catch (e) {
      const msg = e instanceof Error ? e.message : 'Failed to save official score';
      setDetailError(msg);
      pushToast(msg, 'error');
    }
  }

  function handleInspectWindow(win: ScoreboardWindowAudit) {
    setTimeWindowFilter({
      startSec: Math.max(0, win.start_sec - 4),
      endSec: win.end_sec + 4,
      label: `${win.start_ts}–${win.end_ts}`,
    });
    setDetailTab('play_by_play');
  }

  const templateNameBySlug = useMemo(() => {
    const map: Record<string, string> = {};
    for (const t of focusTemplates) map[t.slug] = t.name;
    return map;
  }, [focusTemplates]);

  const filteredScouts = useMemo(() => {
    const q = scoutSearch.trim().toLowerCase();
    return scouts.filter((s) => {
      if (statusFilter === 'ready' && s.status !== 'ready') return false;
      if (statusFilter === 'running' && !RUNNING_STATUSES.includes(s.status)) return false;
      if (q) {
        const hay = `${s.title} ${s.team_a_name} ${s.team_b_name} ${s.game_date}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [scouts, scoutSearch, statusFilter]);

  // -------------------------------------------------------------------------
  // Detail View
  // -------------------------------------------------------------------------
  if (activeScoutId) {
    if (!detail) {
      return (
        <div>
          <div style={{ marginBottom: 14 }}>
            <button type="button" className="btn btn-ghost btn-sm" onClick={closeScoutDetail}>
              <ArrowLeft size={14} /> Back to Opponent Scouts
            </button>
          </div>
          {detailError ? <div className="callout callout-danger">{detailError}</div> : <LoadingSkeleton lines={6} />}
        </div>
      );
    }

    const isRunning = RUNNING_STATUSES.includes(detail.status);
    const isInterrupted = detail.status === 'interrupted';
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

    const statRows =
      teamA && teamB
        ? [
            { label: 'Total Points (PTS)', a: `${ptsA}`, b: `${ptsB}`, highlight: true },
            {
              label: '2PT Shooting',
              a: `${teamA.two_pt_made}/${teamA.two_pt_attempted} (${fmtPct(teamA.two_pt_pct)})`,
              b: `${teamB.two_pt_made}/${teamB.two_pt_attempted} (${fmtPct(teamB.two_pt_pct)})`,
              highlight: true,
            },
            {
              label: '3PT Shooting',
              a: `${teamA.three_pt_made}/${teamA.three_pt_attempted} (${fmtPct(teamA.three_pt_pct)})`,
              b: `${teamB.three_pt_made}/${teamB.three_pt_attempted} (${fmtPct(teamB.three_pt_pct)})`,
              highlight: true,
            },
            {
              label: 'Free Throws (FT)',
              a: `${teamA.ft_made ?? 0}/${teamA.ft_attempted ?? 0} (${fmtPct(teamA.ft_pct)})`,
              b: `${teamB.ft_made ?? 0}/${teamB.ft_attempted ?? 0} (${fmtPct(teamB.ft_pct)})`,
              highlight: false,
            },
            { label: 'Total Rebounds', a: `${teamA.total_rebounds}`, b: `${teamB.total_rebounds}`, highlight: false },
            { label: 'Offensive Rebounds', a: `${teamA.offensive_rebounds}`, b: `${teamB.offensive_rebounds}`, highlight: false },
            { label: 'Defensive Rebounds', a: `${teamA.defensive_rebounds}`, b: `${teamB.defensive_rebounds}`, highlight: false },
            { label: 'Assists', a: `${teamA.assists}`, b: `${teamB.assists}`, highlight: false },
            { label: 'Steals', a: `${teamA.steals}`, b: `${teamB.steals}`, highlight: false },
            { label: 'Turnovers', a: `${teamA.turnovers}`, b: `${teamB.turnovers}`, highlight: false },
          ]
        : [];

    const hasFocusPanels =
      activeKeys.has('three_pt_shooters') ||
      activeKeys.has('top_scorers') ||
      activeKeys.has('defenses_run') ||
      activeKeys.has('top_rebounders') ||
      Boolean(brief?.focus_findings && brief.focus_findings.length > 0);

    const exportMenuItems: ActionMenuItem[] = [
      ...(report
        ? [
            {
              id: 'box-csv',
              label: 'Download Box Score CSV',
              icon: <FileSpreadsheet size={15} />,
              href: `/api/opponent-scouts/${detail.id}/export-csv`,
              download: true,
            },
            {
              id: 'pbp-csv',
              label: 'Download Play-by-Play CSV',
              icon: <Download size={15} />,
              href: `/api/opponent-scouts/${detail.id}/export-play-by-play-csv`,
              download: true,
            },
            {
              id: 'print',
              label: 'Print 1-Page Clipboard',
              icon: <Printer size={15} />,
              onClick: () => window.print(),
            },
          ]
        : []),
      ...(detail.video_filename && !isRunning
        ? [
            {
              id: 'delete-video',
              label: 'Delete Stored Video',
              icon: <Trash2 size={15} />,
              danger: true,
              dividerBefore: Boolean(report),
              onClick: () => setConfirmDeleteVideo(true),
            },
          ]
        : []),
    ];

    return (
      <div>
        <ConfirmDialog
          open={confirmRetry}
          title={detail?.status === 'interrupted' ? 'Retry Opponent Scout?' : 'Re-Run Opponent Scout?'}
          message={rerunConfirmMessage()}
          confirmLabel={detail?.status === 'interrupted' ? 'Retry' : 'Re-Run'}
          danger={false}
          onConfirm={() => void handleRerun()}
          onCancel={() => setConfirmRetry(false)}
        />
        <ConfirmDialog
          open={confirmDeleteVideo}
          title="Delete Stored Video?"
          message="This removes the uploaded MP4 from server/GCS storage to save space. Your scouting report, stats, and Play-by-Play log stay intact."
          confirmLabel="Delete Video"
          busy={deletingVideo}
          onConfirm={handleConfirmDeleteVideo}
          onCancel={() => setConfirmDeleteVideo(false)}
        />

        {activeClip && detail.has_playable_video && (
          <ScoutClipModal
            scoutId={detail.id}
            title={detail.title}
            targetTimestamp={activeClip.ts}
            targetSec={activeClip.sec}
            onClose={() => setActiveClip(null)}
          />
        )}

        {/* Sticky Compact Matchup Header */}
        <div className="sticky-subbar">
          <div className="no-print" style={{ marginBottom: 8 }}>
            <button type="button" className="btn btn-ghost btn-sm" onClick={closeScoutDetail}>
              <ArrowLeft size={14} /> All Opponent Scouts
            </button>
          </div>

          <div className="page-header" style={{ marginBottom: 0 }}>
            <div>
              <div className="meta-row" style={{ marginBottom: 4 }}>
                <span className="tag tag-accent">OPPONENT SCOUT</span>
                <span className="tag">AI cost ${(detail.estimated_cost_usd || 0).toFixed(2)}{detail.cost_incomplete ? ' incomplete' : ''}</span>
                {detail.game_date && <span className="tag mono">{detail.game_date}</span>}
                {detail.duration_sec > 0 && <span className="tag mono">{fmtDuration(detail.duration_sec)}</span>}
                {teamA && teamB && (
                  <span className="tag mono" style={{ fontWeight: 700, color: 'var(--hipfog-primary)', background: 'var(--accent-soft)' }}>
                    {teamA.team_name} {ptsA} – {ptsB} {teamB.team_name}
                  </span>
                )}
              </div>
              <h1 style={{ fontSize: 22 }}>{detail.title}</h1>
              {focusLabels.length > 0 && (
                <div className="meta-row" style={{ marginTop: 4 }}>
                  <span className="tag">General Stats</span>
                  {focusLabels.map((lbl) => (
                    <span key={lbl} className="tag tag-accent">
                      {lbl}
                    </span>
                  ))}
                  {detail.google_doc_url && (
                    <a
                      href={detail.google_doc_url}
                      target="_blank"
                      rel="noreferrer"
                      className="tag"
                      style={{ textDecoration: 'none', color: 'var(--hipfog-primary)' }}
                    >
                      Google Doc <ExternalLink size={11} />
                    </a>
                  )}
                </div>
              )}
            </div>

            <div className="page-actions no-print">
              <button type="button" className="btn btn-secondary" onClick={openEditFocuses} disabled={isRunning}>
                <SlidersHorizontal size={15} /> Edit Focuses
              </button>
              <button type="button" className="btn btn-secondary" onClick={() => setConfirmRetry(true)} disabled={isRunning}>
                <RefreshCw size={15} /> {isInterrupted ? 'Retry' : 'Re-Run'}
              </button>
              {exportMenuItems.length > 0 && (
                <ExportMenu label="Export" icon={<Download size={15} />} items={exportMenuItems} disabled={isRunning} />
              )}
              {report && (
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={handlePublishDrive}
                  disabled={publishing || isRunning}
                >
                  <FolderUp size={15} /> {publishing ? 'Publishing…' : 'Publish Google Doc'}
                </button>
              )}
            </div>
          </div>
        </div>

        {/* Inline Edit Focuses & Re-Run Drawer */}
        {editingFocuses && (
          <section className="panel no-print" style={{ marginBottom: 18, borderColor: 'var(--hipfog-primary)' }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Edit Scout Focuses, Rosters &amp; Re-Run</h2>
                <p className="panel-subtitle">
                  Change focuses or paste team rosters—reuses your already-staged video cache when available.
                </p>
              </div>
              <div className="page-actions">
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditingFocuses(false)}>
                  Cancel
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={handleSaveFocusesAndRerun}
                  disabled={savingFocuses}
                >
                  <RefreshCw size={14} /> {savingFocuses ? 'Starting Re-Run…' : 'Save & Re-Run'}
                </button>
              </div>
            </div>
            <div className="form-grid" style={{ marginBottom: 14 }}>
              <div className="field">
                <label htmlFor="edit-team-a-roster">{detail.team_a_name} Roster (Optional)</label>
                <textarea
                  id="edit-team-a-roster"
                  className="textarea"
                  rows={2}
                  value={editTeamARoster}
                  onChange={(e) => setEditTeamARoster(e.target.value)}
                  placeholder="#4 Smith (G), #12 Jones (F) or 4, 10, 12, 14"
                />
              </div>
              <div className="field">
                <label htmlFor="edit-team-b-roster">{detail.team_b_name} Roster (Optional)</label>
                <textarea
                  id="edit-team-b-roster"
                  className="textarea"
                  rows={2}
                  value={editTeamBRoster}
                  onChange={(e) => setEditTeamBRoster(e.target.value)}
                  placeholder="#2 Miller (PG), #23 Brooks (G)"
                />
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

        {isInterrupted && (
          <div className="callout callout-warn" style={{ marginBottom: 16 }}>
            <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
            <div>
              <strong>Opponent Scout Interrupted</strong>
              <div style={{ marginTop: 2, fontSize: 13 }}>
                {detail.status_message || 'This scout stopped because the server restarted.'} Click <strong>Retry</strong> to run it again.
              </div>
            </div>
          </div>
        )}

        {detail.status === 'cancelled' && (
          <div className="callout callout-warn" style={{ marginBottom: 16 }}>
            <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
            <div>
              <strong>Opponent Scout Cancelled</strong>
              <div style={{ marginTop: 2, fontSize: 13 }}>
                {detail.status_message || 'Cancelled by coach.'} Click <strong>Re-Run</strong> above to start again anytime.
              </div>
            </div>
          </div>
        )}

        {(detailError || detail.status === 'failed' || (!isInterrupted && detail.error_message)) && (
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
          <div className="callout callout-success no-print" style={{ marginBottom: 16 }}>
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
          <ScoutProgressStepper
            status={detail.status}
            progressPct={detail.progress_pct}
            statusMessage={detail.status_message}
            onCancel={handleCancelScout}
            cancelling={cancelling}
          />
        )}

        {report && teamA && teamB && (() => {
          const onSeekTimestamp = detail.has_playable_video
            ? (ts: string) => setActiveClip({ ts, sec: parseTsToSec(ts) })
            : undefined;
          return (
            <>
              {/* Detail Section Tabs */}
              <div className="no-print" style={{ marginBottom: 18 }}>
                <div className="segmented" role="tablist" aria-label="Opponent Scout Sections">
                  <button
                    id="scout-tab-overview"
                    type="button"
                    role="tab"
                    aria-selected={detailTab === 'overview'}
                    className={detailTab === 'overview' ? 'active' : ''}
                    onClick={() => setDetailTab('overview')}
                  >
                    Overview &amp; Box Score
                  </button>
                  {hasFocusPanels && (
                    <button
                      id="scout-tab-focuses"
                      type="button"
                      role="tab"
                      aria-selected={detailTab === 'focuses'}
                      className={detailTab === 'focuses' ? 'active' : ''}
                      onClick={() => setDetailTab('focuses')}
                    >
                      Focus Breakdown ({focusLabels.length})
                    </button>
                  )}
                  <button
                    id="scout-tab-play-by-play"
                    type="button"
                    role="tab"
                    aria-selected={detailTab === 'play_by_play'}
                    className={detailTab === 'play_by_play' ? 'active' : ''}
                    onClick={() => setDetailTab('play_by_play')}
                  >
                    <List size={14} /> Play-by-Play ({(detail.events_json || []).length})
                  </button>
                </div>
              </div>

              {/* TAB 1: Overview & Box Score */}
              {detailTab === 'overview' && (
                <>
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

                  {report.quarter_scores && report.quarter_scores.length > 0 && (
                    <QuarterScoringPanel
                      quarterScores={report.quarter_scores}
                      teamAName={teamA.team_name}
                      teamBName={teamB.team_name}
                      ptsA={ptsA}
                      ptsB={ptsB}
                    />
                  )}

                  <section className="panel" style={{ marginBottom: 18 }}>
                    <div className="panel-header">
                      <div>
                        <h2 className="panel-title">General Team Stats Comparison</h2>
                        <p className="panel-subtitle">
                          Always charted for both teams from {report.total_events_logged} verified film events.
                        </p>
                      </div>
                      <span className="tag mono">General Stats (Both Teams)</span>
                    </div>

                    <div className="table-wrap">
                      <table className="data-table sticky-col">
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
                              <td
                                className="mono"
                                style={{ fontWeight: row.highlight ? 700 : 600, fontSize: row.highlight ? 14.5 : 13.5 }}
                              >
                                {row.a}
                              </td>
                              <td
                                className="mono"
                                style={{ fontWeight: row.highlight ? 700 : 600, fontSize: row.highlight ? 14.5 : 13.5 }}
                              >
                                {row.b}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>

                  <FourFactorsPanel teamA={teamA} teamB={teamB} />

                  {((teamA.player_box_score && teamA.player_box_score.length > 0) ||
                    (teamB.player_box_score && teamB.player_box_score.length > 0)) && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 18, marginBottom: 18 }}>
                      <PlayerBoxScorePanel stats={teamA} onSeekTimestamp={onSeekTimestamp} />
                      <PlayerBoxScorePanel stats={teamB} onSeekTimestamp={onSeekTimestamp} />
                    </div>
                  )}

                  {brief && (
                    <section className="panel">
                      <div className="panel-header">
                        <div>
                          <h2 className="panel-title">Scouting Brief &amp; Game Plan</h2>
                          <p className="panel-subtitle">
                            Actionable summary grounded in computed stats ({settings?.report_style === 'detailed' ? 'Detailed' : 'Clipboard'} style).
                          </p>
                        </div>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm no-print"
                          onClick={handleResynthesizeBrief}
                          disabled={resynthesizing || isRunning}
                          title="Re-generate only the written Scouting Brief from your current/edited Play-by-Play stats (~5s, ~$0.01)"
                        >
                          <Sparkles size={14} /> {resynthesizing ? 'Refreshing Brief…' : 'Refresh Brief (~$0.01)'}
                        </button>
                      </div>

                      {brief.executive_summary && (
                        <div className="coach-notes-box" style={{ marginBottom: 16 }}>
                          <div
                            style={{
                              fontWeight: 700,
                              fontSize: 12,
                              textTransform: 'uppercase',
                              letterSpacing: '0.04em',
                              color: 'var(--secondary-text)',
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
                            <h4 style={{ margin: '0 0 8px', fontSize: 13, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-muted)' }}>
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
                            <h4 style={{ margin: '0 0 8px', fontSize: 13, textTransform: 'uppercase', letterSpacing: '0.04em', color: 'var(--text-muted)' }}>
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
                </>
              )}

              {/* TAB 2: Focus Breakdown */}
              {detailTab === 'focuses' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
                  {activeKeys.has('three_pt_shooters') && (
                    <div className="two-col-grid">
                      {teamInScope('team_a', activeTarget) && <ShooterPanel stats={teamA} onSeekTimestamp={onSeekTimestamp} />}
                      {teamInScope('team_b', activeTarget) && <ShooterPanel stats={teamB} onSeekTimestamp={onSeekTimestamp} />}
                    </div>
                  )}

                  {activeKeys.has('top_scorers') && (
                    <div className="two-col-grid">
                      {teamInScope('team_a', activeTarget) && <TopScorersPanel stats={teamA} onSeekTimestamp={onSeekTimestamp} />}
                      {teamInScope('team_b', activeTarget) && <TopScorersPanel stats={teamB} onSeekTimestamp={onSeekTimestamp} />}
                    </div>
                  )}

                  {activeKeys.has('defenses_run') && (
                    <div className="two-col-grid">
                      {teamInScope('team_a', activeTarget) && <DefensesRunPanel stats={teamA} onSeekTimestamp={onSeekTimestamp} />}
                      {teamInScope('team_b', activeTarget) && <DefensesRunPanel stats={teamB} onSeekTimestamp={onSeekTimestamp} />}
                    </div>
                  )}

                  {activeKeys.has('top_rebounders') && (
                    <div className="two-col-grid">
                      {teamInScope('team_a', activeTarget) && <TopReboundersPanel stats={teamA} onSeekTimestamp={onSeekTimestamp} />}
                      {teamInScope('team_b', activeTarget) && <TopReboundersPanel stats={teamB} onSeekTimestamp={onSeekTimestamp} />}
                    </div>
                  )}

                  {brief?.focus_findings && brief.focus_findings.length > 0 && (
                    <FocusFindingsPanel
                      findings={brief.focus_findings}
                      teamAName={teamA.team_name}
                      teamBName={teamB.team_name}
                      onSeekTimestamp={onSeekTimestamp}
                    />
                  )}
                </div>
              )}

              {/* TAB 3: Play-by-Play Verification & Coach Editing */}
              {detailTab === 'play_by_play' && (
                <ScoutPlayByPlayPanel
                  scoutId={detail.id}
                  teamAName={teamA.team_name}
                  teamBName={teamB.team_name}
                  events={detail.events_json || []}
                  timeWindowFilter={timeWindowFilter}
                  onClearTimeWindow={() => setTimeWindowFilter(null)}
                  onSaveEvents={handleSaveEditedEvents}
                  onSeekTimestamp={onSeekTimestamp}
                />
              )}
            </>
          );
        })()}
      </div>
    );
  }

  // -------------------------------------------------------------------------
  // Hub View (Saved Scouts | Opponent Profiles | New Scout)
  // -------------------------------------------------------------------------
  return (
    <div>
      <ConfirmDialog
        open={Boolean(pendingDeleteScout)}
        title="Delete Opponent Scout?"
        message={`Permanently delete "${pendingDeleteScout?.title || ''}" and its stored film/charts? This cannot be undone.`}
        confirmLabel="Delete Scout"
        busy={deletingScout}
        onConfirm={handleConfirmDeleteScout}
        onCancel={() => setPendingDeleteScout(null)}
      />

      <div className="page-header">
        <div>
          <h1>Opponent Scout</h1>
          <p>
            Chart General Stats, Four Factors, and individual box scores plus customizable focuses &amp; multi-game Opponent Profiles.
          </p>
        </div>

        <div className="segmented" role="tablist" aria-label="Opponent Scout Mode">
          <button
            id="scout-mode-list"
            type="button"
            role="tab"
            aria-selected={hubMode === 'list'}
            className={hubMode === 'list' ? 'active' : ''}
            onClick={() => setHubMode('list')}
          >
            <Crosshair size={14} /> Saved Scouts ({scouts.length})
          </button>
          <button
            id="scout-mode-profiles"
            type="button"
            role="tab"
            aria-selected={hubMode === 'profiles'}
            className={hubMode === 'profiles' ? 'active' : ''}
            onClick={() => setHubMode('profiles')}
          >
            <Users size={14} /> Opponent Profiles
          </button>
          <button
            id="scout-mode-new"
            type="button"
            role="tab"
            aria-selected={hubMode === 'new'}
            className={hubMode === 'new' ? 'active' : ''}
            onClick={() => setHubMode('new')}
          >
            <Plus size={14} /> New Scout
          </button>
        </div>
      </div>

      {hubMode === 'new' ? (
        <CreateScoutForm
          settings={settings}
          focusTemplates={focusTemplates}
          selectedFocuses={selectedFocuses}
          onChangeSelectedFocuses={setSelectedFocuses}
          focusTargetTeam={focusTargetTeam}
          onChangeFocusTargetTeam={setFocusTargetTeam}
          customFocusNotes={customFocusNotes}
          onChangeCustomFocusNotes={setCustomFocusNotes}
          onCreateFocusTemplate={(name, prompt) => handleCreateFocusTemplate(name, prompt, false)}
          onDeleteFocusTemplate={handleDeleteFocusTemplate}
          onScoutLaunched={(id) => {
            onRefresh();
            pushToast('Opponent Scout launched!', 'success');
            openScoutDetail(id);
          }}
        />
      ) : hubMode === 'profiles' ? (
        <OpponentProfilesPanel onOpenScout={openScoutDetail} />
      ) : (
        <section className="panel">
          <div className="filter-bar">
            <div className="search-input-wrap">
              <Search size={14} />
              <input
                className="input"
                value={scoutSearch}
                onChange={(e) => setScoutSearch(e.target.value)}
                placeholder="Search opponents, matchups, or dates…"
                aria-label="Search opponent scouts"
              />
            </div>

            <div className="page-actions">
              <div className="segmented" role="tablist" aria-label="Filter scouts by status">
                <button
                  type="button"
                  className={statusFilter === 'all' ? 'active' : ''}
                  onClick={() => setStatusFilter('all')}
                >
                  All
                </button>
                <button
                  type="button"
                  className={statusFilter === 'ready' ? 'active' : ''}
                  onClick={() => setStatusFilter('ready')}
                >
                  Ready
                </button>
                <button
                  type="button"
                  className={statusFilter === 'running' ? 'active' : ''}
                  onClick={() => setStatusFilter('running')}
                >
                  Running
                </button>
              </div>
              <button type="button" className="btn btn-primary" onClick={() => setHubMode('new')}>
                <Plus size={15} /> New Opponent Scout
              </button>
            </div>
          </div>

          {filteredScouts.length === 0 ? (
            <div className="empty-state">
              <h3>{scouts.length === 0 ? 'No Opponent Scouts Yet' : 'No Matching Scouts'}</h3>
              <p>
                {scouts.length === 0
                  ? 'Paste a Hudl stream or upload a game MP4, pick your focuses, and launch your first scouting report.'
                  : 'Try clearing your search or status filter.'}
              </p>
              {scouts.length === 0 && (
                <button type="button" className="btn btn-primary" onClick={() => setHubMode('new')}>
                  <Plus size={15} /> Start First Opponent Scout
                </button>
              )}
            </div>
          ) : (
            <div className="session-list">
              {filteredScouts.map((s) => (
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
                    <div className="meta-row" style={{ marginBottom: 4 }}>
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
                      {s.team_a_three_pt_pct !== null
                        ? ` (2PT ${fmtPct(s.team_a_two_pt_pct)} • 3PT ${fmtPct(s.team_a_three_pt_pct)})`
                        : ''}{' '}
                      vs {s.team_b_name}
                      {s.team_b_three_pt_pct !== null
                        ? ` (2PT ${fmtPct(s.team_b_two_pt_pct)} • 3PT ${fmtPct(s.team_b_three_pt_pct)})`
                        : ''}
                    </div>
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-sm"
                      aria-label={`Delete ${s.title}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        setPendingDeleteScout(s);
                      }}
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
      )}
    </div>
  );
}
