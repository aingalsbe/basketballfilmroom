import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowLeft,
  CheckCircle2,
  CloudUpload,
  Download,
  ExternalLink,
  Flag,
  PauseCircle,
  Play,
  Plus,
  Radio,
  RefreshCw,
  Search,
  Square,
  Trash2,
} from 'lucide-react';
import { api } from '../api/client';
import { ConfirmDialog } from './ui/ConfirmDialog';
import { useToast } from './ui/toastContext';
import type {
  AppSettings,
  LiveGameDetail,
  LiveGameListItem,
  LivePbPEventName,
  LiveStreamInspectResponse,
  LiveTeamSide,
  Player,
} from '../types';

interface Props {
  games: LiveGameListItem[];
  selectedGameId: string | null;
  players: Player[];
  settings: AppSettings | null;
  onSelectGame: (id: string | null) => void;
  onGamesUpdated: () => Promise<void>;
}

const ALL_PBP_EVENTS: LivePbPEventName[] = [
  'Score 2',
  'Attempt 2',
  'Score 3',
  'Attempt 3',
  'Score FT',
  'Free throw',
  'Offensive Rebound',
  'Defensive Rebound',
  'Assist',
  'Steal',
  'Block',
  'Turnover',
  'Foul',
  'Timeout',
  'Coming in',
  'Going out',
];

const PHASE_META: Record<string, { label: string; tone: string }> = {
  SCHEDULED: { label: 'Scheduled (Sleeping)', tone: '#1E3A8A' },
  WAITING_FOR_STREAM: { label: 'Waiting for Stream', tone: '#64748B' },
  DOWNLOADING_VOD: { label: 'Downloading Video', tone: '#0284C7' },
  PRE_GAME_WARMUP: { label: 'Pre-Game Warmups (Ignored)', tone: '#D97706' },
  LIVE_Q1: { label: 'Q1 Live', tone: '#0D9488' },
  BREAK_Q1_Q2: { label: 'End of Q1 Break', tone: '#64748B' },
  LIVE_Q2: { label: 'Q2 Live', tone: '#0D9488' },
  HALFTIME: { label: 'Halftime (Warmups Ignored)', tone: '#D97706' },
  LIVE_Q3: { label: 'Q3 Live', tone: '#0D9488' },
  BREAK_Q3_Q4: { label: 'End of Q3 Break', tone: '#64748B' },
  LIVE_Q4: { label: 'Q4 Live', tone: '#0D9488' },
  BREAK_OT: { label: 'Overtime Break', tone: '#D97706' },
  LIVE_OT: { label: 'Overtime Live', tone: '#DC2626' },
  FINALIZING: { label: 'Finalizing & Exporting XLSX', tone: '#1E3A8A' },
  COMPLETED: { label: 'Final — Exported', tone: '#059669' },
  STOPPED: { label: 'Stopped', tone: '#64748B' },
  INTERRUPTED: { label: 'Interrupted', tone: '#B45309' },
};

function sanitizePrefixPreview(raw: string, ourTeam: string, opponent: string): string {
  const base = (raw || '').trim() || (ourTeam && opponent ? `${ourTeam} vs ${opponent}` : 'BasketballGame');
  const norm = base
    .replace(/\s+(?:vs\.?|v\.?|@|at)\s+/gi, ' vs ')
    .replace(/\b\d{4}-\d{2}-\d{2}\b/g, '')
    .replace(/\b\d{1,2}\/\d{1,2}\/\d{2,4}\b/g, '');
  const tokens = norm.match(/[A-Za-z0-9]+/g) || [];
  const out = tokens
    .map((t) => (t.toLowerCase() === 'vs' ? 'vs' : t[0].toUpperCase() + t.slice(1)))
    .join('')
    .slice(0, 64);
  return out || 'BasketballGame';
}

function todayLocalIso(): string {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function isoToCentralDateAndTime(isoStr: string): { date: string; time: string } | null {
  if (!isoStr) return null;
  const parsed = new Date(isoStr);
  if (Number.isNaN(parsed.getTime())) return null;
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/Chicago',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(parsed);
  const get = (t: string) => parts.find((p) => p.type === t)?.value || '';
  const hh = get('hour') === '24' ? '00' : get('hour');
  return { date: `${get('year')}-${get('month')}-${get('day')}`, time: `${hh}:${get('minute')}` };
}

export function LiveGameView({
  games,
  selectedGameId,
  players,
  settings,
  onSelectGame,
  onGamesUpdated,
}: Props) {
  const { pushToast } = useToast();
  const activeRoster = useMemo(
    () =>
      players
        .filter((p) => p.active)
        .sort((a, b) => Number(a.game_jersey || 999) - Number(b.game_jersey || 999)),
    [players],
  );

  // ---- Create / Start Form State ----
  const [streamUrl, setStreamUrl] = useState('');
  const [inspecting, setInspecting] = useState(false);
  const [inspectResult, setInspectResult] = useState<LiveStreamInspectResponse | null>(null);
  const [filePrefix, setFilePrefix] = useState('');
  const [gameDate, setGameDate] = useState(() => todayLocalIso());
  const [scheduledTime, setScheduledTime] = useState(''); // Optional HH:MM in Central; blank = start immediately
  const [ourTeamInput, setOurTeamInput] = useState<string | null>(null);
  const ourTeamName = ourTeamInput ?? (settings?.team_name || 'Maranatha Christian Academy');
  const [ourJerseyColor, setOurJerseyColor] = useState('White');
  const [opponentName, setOpponentName] = useState('');
  const [opponentJerseyColor, setOpponentJerseyColor] = useState('');
  const [quarterLengthMin, setQuarterLengthMin] = useState(8);
  const [startingFive, setStartingFive] = useState<string[]>([]);
  const [autoUploadDrive, setAutoUploadDrive] = useState(true);
  const [launching, setLaunching] = useState(false);

  // ---- Detail / Live Control Room State ----
  const [detailState, setDetailState] = useState<LiveGameDetail | null>(null);
  const [overriding, setOverriding] = useState(false);
  const [uploadingDrive, setUploadingDrive] = useState(false);
  const [pendingDeleteGame, setPendingDeleteGame] = useState<LiveGameListItem | null>(null);
  const [confirmRetry, setConfirmRetry] = useState(false);
  const [deleting, setDeleting] = useState(false);

  // Quick Add PbP Event State
  const [showAddEvent, setShowAddEvent] = useState(false);
  const [newEvType, setNewEvType] = useState<LivePbPEventName>('Score 2');
  const [newEvSide, setNewEvSide] = useState<LiveTeamSide>('our_team');
  const [newEvJersey, setNewEvJersey] = useState('');
  const [newEvPeriod, setNewEvPeriod] = useState(1);
  const [newEvGameTime, setNewEvGameTime] = useState('0:00');
  const [savingEvent, setSavingEvent] = useState(false);

  // Inline Jersey Number Editor State (shared for setup & active live game)
  const [editingJerseys, setEditingJerseys] = useState(false);
  const [jerseyDrafts, setJerseyDrafts] = useState<Record<string, string>>({});
  const [savingJerseys, setSavingJerseys] = useState(false);

  const detail = selectedGameId && detailState?.id === selectedGameId ? detailState : null;
  const loadingDetail = Boolean(selectedGameId && !detail);

  const loadDetail = useCallback(async (id: string) => {
    try {
      const data = await api.getLiveGame(id);
      setDetailState(data);
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Failed to load live game.', 'error');
    }
  }, [pushToast]);

  useEffect(() => {
    if (!selectedGameId) return;
    let cancelled = false;
    api
      .getLiveGame(selectedGameId)
      .then((data) => {
        if (!cancelled) setDetailState(data);
      })
      .catch((e) => {
        if (!cancelled) {
          pushToast(e instanceof Error ? e.message : 'Failed to load live game.', 'error');
        }
      });
    return () => {
      cancelled = true;
    };
  }, [selectedGameId, pushToast]);

  // Auto-poll every 5 seconds while actively watching/finalizing, or every 15s while scheduled
  const pollMs = detail
    ? ['queued', 'watching', 'finalizing'].includes(detail.status)
      ? 5000
      : detail.status === 'scheduled'
        ? 15000
        : 0
    : 0;
  useEffect(() => {
    if (!selectedGameId || pollMs <= 0) return;
    const timer = window.setInterval(() => {
      void loadDetail(selectedGameId);
      void onGamesUpdated();
    }, pollMs);
    return () => window.clearInterval(timer);
  }, [selectedGameId, pollMs, loadDetail, onGamesUpdated]);

  async function handleInspectStream() {
    if (!streamUrl.trim()) {
      pushToast('Paste a Hudl Fan Live, Hudl Schedule, YouTube Live, or YouTube video URL first.', 'error');
      return;
    }
    setInspecting(true);
    try {
      const res = await api.inspectLiveStream(streamUrl.trim());
      setInspectResult(res);
      if (res.suggested_file_prefix) setFilePrefix(res.suggested_file_prefix);
      if (res.game_date) setGameDate(res.game_date);
      if (res.scheduled_start_at) {
        const central = isoToCentralDateAndTime(res.scheduled_start_at);
        if (central) {
          setGameDate(central.date);
          setScheduledTime(central.time);
        }
      }
      if (res.suggested_opponent && !opponentName.trim()) {
        setOpponentName(res.suggested_opponent);
      }
      pushToast(`Stream inspected: ${res.status || res.source_kind}`, 'success');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Stream inspection failed.', 'error');
    } finally {
      setInspecting(false);
    }
  }

  function toggleStarter(jersey: string) {
    setStartingFive((prev) => {
      if (prev.includes(jersey)) return prev.filter((j) => j !== jersey);
      if (prev.length >= 5) {
        pushToast('Starting lineup is limited to 5 players.', 'info');
        return prev;
      }
      return [...prev, jersey];
    });
  }

  function openJerseyEditor() {
    const drafts: Record<string, string> = {};
    for (const p of activeRoster) {
      drafts[p.id] = p.game_jersey;
    }
    setJerseyDrafts(drafts);
    setEditingJerseys(true);
  }

  function getChangedJerseys(): Array<{ player: Player; nextJersey: string }> {
    const changes: Array<{ player: Player; nextJersey: string }> = [];
    for (const p of activeRoster) {
      const next = (jerseyDrafts[p.id] ?? p.game_jersey).replace(/^#/, '').trim();
      if (next && next !== p.game_jersey.trim()) {
        changes.push({ player: p, nextJersey: next });
      }
    }
    return changes;
  }

  async function handleSaveSetupJerseys() {
    const changes = getChangedJerseys();
    if (changes.length === 0) {
      setEditingJerseys(false);
      return;
    }
    setSavingJerseys(true);
    try {
      const remap: Record<string, string> = {};
      for (const { player, nextJersey } of changes) {
        await api.updatePlayer(player.id, { game_jersey: nextJersey });
        remap[player.game_jersey] = nextJersey;
      }
      setStartingFive((prev) => prev.map((j) => remap[j] ?? j));
      await onGamesUpdated();
      setEditingJerseys(false);
      pushToast(`Updated ${changes.length} jersey number${changes.length > 1 ? 's' : ''}.`, 'success');
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Failed to update jersey numbers.', 'error');
    } finally {
      setSavingJerseys(false);
    }
  }

  async function handleSaveLiveJerseys() {
    if (!detail) return;
    const changes = getChangedJerseys();
    if (changes.length === 0) {
      setEditingJerseys(false);
      return;
    }
    setSavingJerseys(true);
    try {
      const updated = await api.updateLiveGameJerseys(
        detail.id,
        changes.map(({ player, nextJersey }) => ({ player_id: player.id, game_jersey: nextJersey })),
      );
      setDetailState(updated);
      await onGamesUpdated();
      setEditingJerseys(false);
      pushToast(`Updated ${changes.length} jersey number${changes.length > 1 ? 's' : ''} & refreshed box score.`, 'success');
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Failed to update live game jerseys.', 'error');
    } finally {
      setSavingJerseys(false);
    }
  }

  async function handleLaunchLiveWatch(e: React.FormEvent) {
    e.preventDefault();
    if (!streamUrl.trim()) {
      pushToast('Enter a Hudl Fan or YouTube stream URL.', 'error');
      return;
    }
    if (!ourTeamName.trim() || !opponentName.trim()) {
      pushToast('Enter both Our Team Name and Opponent Name.', 'error');
      return;
    }
    if (!ourJerseyColor.trim() || !opponentJerseyColor.trim()) {
      pushToast('Specify both jersey colors so the AI distinguishes the teams accurately.', 'error');
      return;
    }
    setLaunching(true);
    try {
      const effDate = gameDate.trim() || todayLocalIso();
      const scheduledIso = scheduledTime.trim() ? `${effDate}T${scheduledTime.trim()}` : '';
      const created = await api.createLiveGame({
        stream_url: streamUrl.trim(),
        title: inspectResult?.title || `${ourTeamName.trim()} vs ${opponentName.trim()}`,
        file_prefix: filePrefix.trim() || sanitizePrefixPreview('', ourTeamName.trim(), opponentName.trim()),
        game_date: effDate,
        scheduled_start_at: scheduledIso,
        our_team_name: ourTeamName.trim(),
        our_jersey_color: ourJerseyColor.trim(),
        opponent_name: opponentName.trim(),
        opponent_jersey_color: opponentJerseyColor.trim(),
        quarter_length_min: quarterLengthMin,
        timezone_name: 'America/Chicago',
        starting_five: startingFive,
        auto_upload_drive: autoUploadDrive,
      });
      pushToast(
        created.status === 'scheduled'
          ? 'Game scheduled — will auto-wake 10 minutes before tip-off!'
          : 'Live Game Watcher started!',
        'success',
      );
      await onGamesUpdated();
      onSelectGame(created.id);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Failed to start Live Game Watcher.', 'error');
    } finally {
      setLaunching(false);
    }
  }

  async function handlePhaseOverride(
    action: 'start_now' | 'mark_tipoff' | 'mark_halftime' | 'resume_play' | 'end_and_export' | 'stop',
  ) {
    if (!detail) return;
    setOverriding(true);
    try {
      const updated =
        action === 'start_now'
          ? await api.startLiveGameNow(detail.id)
          : await api.overrideLiveGamePhase(detail.id, action);
      setDetailState(updated);
      await onGamesUpdated();
      pushToast(
        action === 'start_now' ? 'Watcher started early!' : `Applied override: ${action.replace(/_/g, ' ')}`,
        'info',
      );
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Override failed.', 'error');
    } finally {
      setOverriding(false);
    }
  }

  function retryConfirmMessage(): string {
    if (!detail) return '';
    const savedPlays = (detail.events_json || []).length;
    if (detail.is_live_stream) {
      return savedPlays
        ? `Retry keeps the ${savedPlays} saved ${savedPlays === 1 ? 'play' : 'plays'} and continues from the current broadcast moment. Plays during the outage may be missing. New chunks will be billed. Continue?`
        : 'Retry reconnects to the live broadcast and bills for new chunks. Continue?';
    }
    if ((detail.chunks_processed || 0) > 0 || savedPlays) {
      return `Retry resumes this recording from saved progress (${detail.chunks_processed} chunk(s) already processed) and bills only for the remaining video. Continue?`;
    }
    return 'Retry will reprocess this recording from the start and bill again. Continue?';
  }

  async function handleRetryLiveGame() {
    if (!detail) return;
    setOverriding(true);
    try {
      const updated = await api.retryLiveGame(detail.id);
      setDetailState(updated);
      setConfirmRetry(false);
      await onGamesUpdated();
      pushToast('Retrying Live Game Watcher…', 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Retry failed.', 'error');
    } finally {
      setOverriding(false);
    }
  }

  async function handlePublishDrive() {
    if (!detail) return;
    setUploadingDrive(true);
    try {
      const res = await api.publishLiveGameDrive(detail.id);
      await loadDetail(detail.id);
      await onGamesUpdated();
      pushToast(res.message, res.published_to_drive ? 'success' : 'info');
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Google Drive upload failed.', 'error');
    } finally {
      setUploadingDrive(false);
    }
  }

  async function handleAddEvent(e: React.FormEvent) {
    e.preventDefault();
    if (!detail) return;
    setSavingEvent(true);
    try {
      const updated = await api.addLiveGameEvent(detail.id, {
        event: newEvType,
        team_side: newEvSide,
        player_jersey: newEvSide === 'our_team' ? newEvJersey : '',
        period: newEvPeriod,
        game_time: newEvGameTime.trim() || '0:00',
      });
      setDetailState(updated);
      setShowAddEvent(false);
      pushToast('Play added and BoxScore/XLSX updated.', 'success');
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Failed to add event.', 'error');
    } finally {
      setSavingEvent(false);
    }
  }

  async function handleDeleteEvent(idx: number) {
    if (!detail) return;
    try {
      const updated = await api.deleteLiveGameEvent(detail.id, idx);
      setDetailState(updated);
      pushToast('Play removed and BoxScore recalculated.', 'info');
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Failed to delete play.', 'error');
    }
  }

  async function handleConfirmDeleteGame() {
    if (!pendingDeleteGame) return;
    setDeleting(true);
    try {
      await api.deleteLiveGame(pendingDeleteGame.id);
      pushToast(`Deleted "${pendingDeleteGame.title}".`, 'info');
      setPendingDeleteGame(null);
      if (selectedGameId === pendingDeleteGame.id) onSelectGame(null);
      await onGamesUpdated();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Failed to delete live game.', 'error');
    } finally {
      setDeleting(false);
    }
  }

  const previewPrefix = sanitizePrefixPreview(filePrefix, ourTeamName, opponentName);
  const previewDate = gameDate || todayLocalIso();

  // =========================================================================
  // DETAIL VIEW: LIVE CONTROL ROOM
  // =========================================================================
  if (selectedGameId) {
    if (loadingDetail && !detail) {
      return (
        <div className="panel" style={{ padding: 32, textAlign: 'center' }}>
          <p className="muted">Loading Live Game Control Room…</p>
        </div>
      );
    }
    if (!detail) {
      return (
        <div className="panel" style={{ padding: 28 }}>
          <button type="button" className="btn btn-secondary" onClick={() => onSelectGame(null)}>
            <ArrowLeft size={15} /> Back to Live Games
          </button>
          <p className="muted" style={{ marginTop: 16 }}>Live game session not found.</p>
        </div>
      );
    }

    const phaseInfo = detail.status === 'interrupted'
      ? { label: 'Interrupted', tone: '#B45309' }
      : (PHASE_META[detail.phase] || { label: detail.phase, tone: '#64748B' });
    const events = detail.events_json || [];
    const box = detail.box_score_json;
    const isRunning = ['queued', 'watching', 'finalizing'].includes(detail.status);
    const isInterrupted = detail.status === 'interrupted';

    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
        <ConfirmDialog
          open={confirmRetry}
          title="Retry Live Game Watcher?"
          message={retryConfirmMessage()}
          confirmLabel="Retry"
          danger={false}
          busy={overriding}
          onConfirm={() => void handleRetryLiveGame()}
          onCancel={() => setConfirmRetry(false)}
        />
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 }}>
          <button type="button" className="btn btn-secondary" onClick={() => onSelectGame(null)}>
            <ArrowLeft size={15} /> All Live Games
          </button>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => void loadDetail(detail.id)}
            >
              <RefreshCw size={14} /> Refresh
            </button>
            <a
              className="btn btn-secondary"
              href={`/api/live-games/${detail.id}/download/box`}
              download={detail.box_xlsx_filename || undefined}
            >
              <Download size={14} /> {detail.box_xlsx_filename || 'BoxScore.xlsx'}
            </a>
            <a
              className="btn btn-secondary"
              href={`/api/live-games/${detail.id}/download/pbp`}
              download={detail.pbp_xlsx_filename || undefined}
            >
              <Download size={14} /> {detail.pbp_xlsx_filename || 'PlayByPlay.xlsx'}
            </a>
            <button
              type="button"
              className="btn btn-primary"
              disabled={uploadingDrive}
              onClick={() => void handlePublishDrive()}
            >
              <CloudUpload size={14} /> {uploadingDrive ? 'Uploading…' : 'Upload XLSX to Drive'}
            </button>
          </div>
        </div>

        {/* Live Scoreboard + Phase Control Banner */}
        <section className="panel" style={{ padding: 20 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 16 }}>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <span
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                    padding: '4px 10px',
                    borderRadius: 999,
                    fontSize: 12,
                    fontWeight: 700,
                    color: '#fff',
                    backgroundColor: phaseInfo.tone,
                  }}
                >
                  <Radio size={13} /> {phaseInfo.label}
                </span>
                <span className="pill">{detail.game_date}</span>
                <span className="pill">{detail.quarter_length_min}-min Qtrs · Central</span>
                {detail.execution_mode === 'demo' && <span className="pill">Demo Mode</span>}
              </div>
              <h2 style={{ margin: '10px 0 4px', fontSize: 22 }}>{detail.title}</h2>
              <p className="muted" style={{ margin: 0, fontSize: 13 }}>
                {isInterrupted
                  ? `${detail.status_message || 'Watcher interrupted by a server restart.'} Click Retry to start watching again.`
                  : (detail.status_message || 'Watching stream…')}
              </p>
              {detail.error_message && !isInterrupted && (
                <p style={{ margin: '8px 0 0', color: '#DC2626', fontSize: 13, fontWeight: 600 }}>
                  Error: {detail.error_message}
                </p>
              )}
            </div>

            {/* Live Scoreboard Tile */}
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 20,
                background: '#0F172A',
                color: '#F8FAFC',
                padding: '14px 22px',
                borderRadius: 12,
              }}
            >
              <div style={{ textAlign: 'center' }}>
                <div style={{ fontSize: 11, textTransform: 'uppercase', opacity: 0.75 }}>
                  {detail.our_team_name} ({detail.our_jersey_color})
                </div>
                <div style={{ fontSize: 32, fontWeight: 800, fontFamily: 'var(--font-mono)' }}>
                  {detail.our_score}
                </div>
              </div>
              <div style={{ textAlign: 'center', opacity: 0.65 }}>
                <div style={{ fontSize: 11 }}>PERIOD</div>
                <div style={{ fontSize: 18, fontWeight: 700 }}>
                  {detail.current_period <= 4 ? `Q${detail.current_period}` : 'OT'}
                </div>
              </div>
              <div style={{ textAlign: 'center' }}>
                <div style={{ fontSize: 11, textTransform: 'uppercase', opacity: 0.75 }}>
                  {detail.opponent_name} ({detail.opponent_jersey_color})
                </div>
                <div style={{ fontSize: 32, fontWeight: 800, fontFamily: 'var(--font-mono)' }}>
                  {detail.opponent_score}
                </div>
              </div>
            </div>
          </div>

          {/* Telemetry & Coach Overrides */}
          <div
            style={{
              marginTop: 16,
              paddingTop: 14,
              borderTop: '1px solid var(--border)',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: 12,
            }}
          >
            <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 13 }} className="muted">
              <span>Chunks watched: <strong>{detail.chunks_processed}</strong></span>
              <span>Live play chunks: <strong>{detail.live_chunks_charted}</strong></span>
              <span>Warmup/Halftime ignored: <strong>{detail.ignored_warmup_chunks}</strong></span>
              <span>Events logged: <strong>{events.length}</strong></span>
              <span>Est. AI cost: <strong>${detail.estimated_cost_usd.toFixed(2)}</strong>{detail.cost_incomplete ? ' (incomplete)' : ''}</span>
            </div>

            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {detail.status === 'scheduled' && (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={overriding}
                  onClick={() => void handlePhaseOverride('start_now')}
                >
                  <Play size={14} /> Start Watching Now
                </button>
              )}
              {(isInterrupted || detail.status === 'failed') && (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={overriding}
                  onClick={() => setConfirmRetry(true)}
                >
                  <RefreshCw size={14} /> Retry
                </button>
              )}
              {isRunning && ['WAITING_FOR_STREAM', 'PRE_GAME_WARMUP'].includes(detail.phase) && (
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={overriding}
                  onClick={() => void handlePhaseOverride('mark_tipoff')}
                >
                  <Play size={14} /> Mark Tip-Off
                </button>
              )}
              {isRunning && detail.phase.startsWith('LIVE_') && (
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={overriding}
                  onClick={() => void handlePhaseOverride('mark_halftime')}
                >
                  <PauseCircle size={14} /> Pause (Halftime)
                </button>
              )}
              {isRunning && ['HALFTIME', 'BREAK_Q1_Q2', 'BREAK_Q3_Q4', 'BREAK_OT'].includes(detail.phase) && (
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={overriding}
                  onClick={() => void handlePhaseOverride('resume_play')}
                >
                  <Play size={14} /> Resume Play
                </button>
              )}
              {detail.status !== 'completed' && detail.status !== 'scheduled' && !isInterrupted && (
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={overriding}
                  onClick={() => void handlePhaseOverride('end_and_export')}
                >
                  <Flag size={14} /> End Game &amp; Export XLSX
                </button>
              )}
              {isRunning && (
                <button
                  type="button"
                  className="btn btn-danger"
                  disabled={overriding}
                  onClick={() => void handlePhaseOverride('stop')}
                >
                  <Square size={14} /> Stop
                </button>
              )}
            </div>
          </div>

          {/* Google Drive Output Links */}
          {(detail.drive_box_file_url || detail.drive_pbp_file_url || detail.drive_upload_error) && (
            <div
              style={{
                marginTop: 14,
                padding: '12px 14px',
                borderRadius: 10,
                background: detail.drive_box_file_url ? '#F0FDFA' : '#FEF2F2',
                border: `1px solid ${detail.drive_box_file_url ? '#99F6E4' : '#FECACA'}`,
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 10,
                fontSize: 13,
              }}
            >
              {detail.drive_box_file_url ? (
                <>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, color: '#0F766E', fontWeight: 600 }}>
                    <CheckCircle2 size={16} />
                    Saved in My Drive → Basketball → Game Statistics
                  </span>
                  <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                    <a href={detail.drive_box_file_url} target="_blank" rel="noopener noreferrer" className="btn btn-secondary">
                      {detail.box_xlsx_filename} <ExternalLink size={12} />
                    </a>
                    <a href={detail.drive_pbp_file_url} target="_blank" rel="noopener noreferrer" className="btn btn-secondary">
                      {detail.pbp_xlsx_filename} <ExternalLink size={12} />
                    </a>
                    {detail.drive_folder_url && (
                      <a href={detail.drive_folder_url} target="_blank" rel="noopener noreferrer" className="btn btn-secondary">
                        Open Folder <ExternalLink size={12} />
                      </a>
                    )}
                  </div>
                </>
              ) : (
                <span style={{ color: '#B91C1C' }}>{detail.drive_upload_error}</span>
              )}
            </div>
          )}
        </section>

        {/* Live Box Score Preview (Matches BoxScore.xlsx) */}
        <section className="panel" style={{ padding: 20 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', gap: 10 }}>
            <div>
              <h3 style={{ margin: 0 }}>Box Score ({detail.box_xlsx_filename})</h3>
              <p className="muted" style={{ margin: '2px 0 0', fontSize: 12 }}>
                Exact 42-column XLSX schema · Tip: {box?.start_time || '—'} · End: {box?.end_time || '—'}
              </p>
            </div>
            {activeRoster.length > 0 && (
              <button
                id="btn-live-adjust-jerseys"
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => (editingJerseys ? setEditingJerseys(false) : openJerseyEditor())}
              >
                {editingJerseys ? 'Close Jersey Editor' : 'Adjust Jerseys'}
              </button>
            )}
          </div>

          {editingJerseys && activeRoster.length > 0 && (
            <div
              style={{
                marginBottom: 14,
                padding: 12,
                borderRadius: 10,
                background: '#F8FAFC',
                border: '1px solid var(--border)',
              }}
            >
              <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 8 }}>
                Adjust Our Jersey Numbers (updates roster, live watcher &amp; existing events)
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(190px, 1fr))', gap: 8 }}>
                {activeRoster.map((p) => (
                  <label
                    key={p.id}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 8,
                      padding: '6px 10px',
                      borderRadius: 8,
                      background: '#fff',
                      border: '1px solid var(--border)',
                      fontSize: 12.5,
                    }}
                  >
                    <span style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {p.full_name}
                    </span>
                    <input
                      type="text"
                      className="input mono"
                      value={jerseyDrafts[p.id] ?? p.game_jersey}
                      onChange={(e) => setJerseyDrafts((prev) => ({ ...prev, [p.id]: e.target.value }))}
                      style={{ width: 58, padding: '4px 6px', textAlign: 'center', fontWeight: 700 }}
                    />
                  </label>
                ))}
              </div>
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 10 }}>
                <button type="button" className="btn btn-sm" onClick={() => setEditingJerseys(false)} disabled={savingJerseys}>
                  Cancel
                </button>
                <button
                  id="btn-save-live-jerseys"
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={savingJerseys}
                  onClick={() => void handleSaveLiveJerseys()}
                >
                  {savingJerseys ? 'Saving…' : 'Save & Refresh Box Score'}
                </button>
              </div>
            </div>
          )}

          {box && box.rows.length > 0 ? (
            <div style={{ overflowX: 'auto' }}>
              <table className="data-table" style={{ width: '100%', fontSize: 12.5 }}>
                <thead>
                  <tr>
                    <th>Player / Team</th>
                    <th>ACT</th>
                    <th>TIM</th>
                    <th>PTS</th>
                    <th>FG</th>
                    <th>3PT</th>
                    <th>2PT</th>
                    <th>FT</th>
                    <th>REB</th>
                    <th>ORB</th>
                    <th>DRB</th>
                    <th>AST</th>
                    <th>STL</th>
                    <th>BLK</th>
                    <th>TO</th>
                    <th>PF</th>
                    <th>EFF</th>
                    <th>+/-</th>
                    <th>TS%</th>
                    <th>PPPP</th>
                  </tr>
                </thead>
                <tbody>
                  {box.rows.map((r, idx) => {
                    const isTotal = r[0] === detail.our_team_name || r[0] === detail.opponent_name;
                    return (
                      <tr
                        key={`${r[0]}-${idx}`}
                        style={isTotal ? { fontWeight: 700, background: 'rgba(30, 58, 138, 0.06)' } : undefined}
                      >
                        <td>{r[0]}</td>
                        <td style={{ textAlign: 'center' }}>{r[1]}</td>
                        <td>{r[2]}</td>
                        <td style={{ fontWeight: 700 }}>{r[3]}</td>
                        <td>{r[12]}/{r[13]} ({r[14]})</td>
                        <td>{r[15]}/{r[16]} ({r[17]})</td>
                        <td>{r[18]}/{r[19]} ({r[20]})</td>
                        <td>{r[21]}/{r[22]} ({r[23]})</td>
                        <td>{r[4]}</td>
                        <td>{r[25]}</td>
                        <td>{r[26]}</td>
                        <td>{r[5]}</td>
                        <td>{r[6]}</td>
                        <td>{r[10]}</td>
                        <td>{r[7]}</td>
                        <td>{r[28]}</td>
                        <td>{r[34]}</td>
                        <td>{r[36]}</td>
                        <td>{r[24]}</td>
                        <td>{r[41]}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="muted">Waiting for first live plays to populate Box Score…</p>
          )}
        </section>

        {/* Live Play-by-Play Log (Matches PlayByPlay.xlsx) */}
        <section className="panel" style={{ padding: 20 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12, flexWrap: 'wrap', gap: 10 }}>
            <div>
              <h3 style={{ margin: 0 }}>Play-by-Play ({detail.pbp_xlsx_filename})</h3>
              <p className="muted" style={{ margin: '2px 0 0', fontSize: 12 }}>
                {events.length} logged events · Edits recalculate BoxScore &amp; refresh both .xlsx files immediately
              </p>
            </div>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setShowAddEvent((v) => !v)}
            >
              <Plus size={14} /> Add Play
            </button>
          </div>

          {showAddEvent && (
            <form
              onSubmit={handleAddEvent}
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))',
                gap: 10,
                padding: 14,
                marginBottom: 14,
                borderRadius: 10,
                background: 'var(--bg-subtle)',
                border: '1px solid var(--border)',
              }}
            >
              <label className="field">
                <span>Event</span>
                <select value={newEvType} onChange={(e) => setNewEvType(e.target.value as LivePbPEventName)}>
                  {ALL_PBP_EVENTS.map((ev) => (
                    <option key={ev} value={ev}>{ev}</option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>Team</span>
                <select value={newEvSide} onChange={(e) => setNewEvSide(e.target.value as LiveTeamSide)}>
                  <option value="our_team">{detail.our_team_name}</option>
                  <option value="opponent">{detail.opponent_name} (Team)</option>
                </select>
              </label>
              {newEvSide === 'our_team' && (
                <label className="field">
                  <span>Player</span>
                  <select value={newEvJersey} onChange={(e) => setNewEvJersey(e.target.value)}>
                    <option value="">[Team {detail.our_team_name}]</option>
                    {activeRoster.map((p) => (
                      <option key={p.id} value={p.game_jersey}>
                        #{p.game_jersey} {p.full_name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label className="field">
                <span>Period</span>
                <input
                  type="number"
                  min={1}
                  max={6}
                  value={newEvPeriod}
                  onChange={(e) => setNewEvPeriod(Number(e.target.value) || 1)}
                />
              </label>
              <label className="field">
                <span>Game Time (M:SS)</span>
                <input
                  type="text"
                  value={newEvGameTime}
                  onChange={(e) => setNewEvGameTime(e.target.value)}
                  placeholder="3:42"
                />
              </label>
              <div style={{ display: 'flex', alignItems: 'flex-end', gap: 6 }}>
                <button type="submit" className="btn btn-primary" disabled={savingEvent}>
                  {savingEvent ? 'Saving…' : 'Save Play'}
                </button>
              </div>
            </form>
          )}

          {events.length > 0 ? (
            <div style={{ overflowX: 'auto', maxHeight: 460 }}>
              <table className="data-table" style={{ width: '100%', fontSize: 13 }}>
                <thead>
                  <tr>
                    <th>Event</th>
                    <th>Player</th>
                    <th>Team</th>
                    <th>Period</th>
                    <th>Game Time</th>
                    <th>Date and Time</th>
                    <th style={{ width: 48 }} />
                  </tr>
                </thead>
                <tbody>
                  {events.map((ev, idx) => (
                    <tr key={`${ev.date_time}-${ev.event}-${idx}`}>
                      <td style={{ fontWeight: 600 }}>{ev.event}</td>
                      <td>{ev.player}</td>
                      <td>{ev.team}</td>
                      <td>{ev.period}</td>
                      <td style={{ fontFamily: 'var(--font-mono)' }}>{ev.game_time}</td>
                      <td style={{ fontFamily: 'var(--font-mono)', fontSize: 12 }}>{ev.date_time}</td>
                      <td>
                        <button
                          type="button"
                          className="icon-btn"
                          title="Delete play"
                          onClick={() => void handleDeleteEvent(idx)}
                        >
                          <Trash2 size={14} />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="muted">No Play-by-Play events logged yet.</p>
          )}
        </section>
      </div>
    );
  }

  // =========================================================================
  // HUB VIEW: LAUNCH LIVE WATCH + RECENT LIVE GAMES
  // =========================================================================
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 22 }}>
      <ConfirmDialog
        open={Boolean(pendingDeleteGame)}
        title="Delete Live Game?"
        message={`Permanently delete "${pendingDeleteGame?.title || ''}" and its local XLSX exports? (Files already uploaded to Google Drive will remain in Drive.)`}
        confirmLabel="Delete"
        busy={deleting}
        onConfirm={handleConfirmDeleteGame}
        onCancel={() => setPendingDeleteGame(null)}
      />

      <section className="panel" style={{ padding: 24 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 6 }}>
          <Radio size={20} color="#0D9488" />
          <h2 style={{ margin: 0 }}>Live Game Watcher &amp; Automated XLSX Stat Exporter</h2>
        </div>
        <p className="muted" style={{ margin: '0 0 18px', fontSize: 13.5 }}>
          Paste a <strong>Hudl Fan Live</strong> (watch or schedule link) or <strong>YouTube Live / YouTube Video</strong> URL.
          CourtIQ automatically waits for <strong>Tip-Off</strong>, ignores <strong>Pre-Game &amp; Halftime warmups</strong>, stops at
          <strong> End of Game</strong>, and uploads exact <code>BoxScore</code> &amp; <code>PlayByPlay</code> <code>.xlsx</code> files
          directly into <strong>My Drive → Basketball → Game Statistics</strong>.
        </p>

        <form onSubmit={handleLaunchLiveWatch} style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {/* Stream URL + Inspect */}
          <div style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <label className="field" style={{ flex: '1 1 380px' }}>
              <span>Live Stream or YouTube Video URL *</span>
              <input
                type="url"
                required
                value={streamUrl}
                onChange={(e) => setStreamUrl(e.target.value)}
                placeholder="https://fan.hudl.com/.../schedule?s=... or https://www.youtube.com/watch?v=..."
              />
            </label>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={inspecting || !streamUrl.trim()}
              onClick={() => void handleInspectStream()}
            >
              <Search size={14} /> {inspecting ? 'Inspecting…' : 'Inspect Stream'}
            </button>
          </div>

          {inspectResult && (
            <div
              style={{
                padding: '10px 14px',
                borderRadius: 10,
                background: inspectResult.warning ? '#FFFBEB' : '#F0FDFA',
                border: `1px solid ${inspectResult.warning ? '#FDE68A' : '#99F6E4'}`,
                fontSize: 13,
              }}
            >
              <strong>{inspectResult.title || inspectResult.source_kind}</strong> — Status:{' '}
              <strong>{inspectResult.status}</strong> ({inspectResult.is_live ? 'Live Stream' : 'Recorded Video'})
              {inspectResult.warning && (
                <div style={{ marginTop: 4, color: '#92400E' }}>{inspectResult.warning}</div>
              )}
            </div>
          )}

          {/* Teams & Jersey Colors */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
            <label className="field">
              <span>Our Team Name (Individual Roster) *</span>
              <input
                type="text"
                required
                value={ourTeamName}
                onChange={(e) => setOurTeamInput(e.target.value)}
                placeholder="Maranatha Christian Academy"
              />
            </label>
            <label className="field">
              <span>Our Jersey Color *</span>
              <input
                type="text"
                required
                value={ourJerseyColor}
                onChange={(e) => setOurJerseyColor(e.target.value)}
                placeholder="White / Navy"
              />
            </label>
            <label className="field">
              <span>Opponent Name (Team-Level Stats) *</span>
              <input
                type="text"
                required
                value={opponentName}
                onChange={(e) => setOpponentName(e.target.value)}
                placeholder="Bishop Ward"
              />
            </label>
            <label className="field">
              <span>Opponent Jersey Color *</span>
              <input
                type="text"
                required
                value={opponentJerseyColor}
                onChange={(e) => setOpponentJerseyColor(e.target.value)}
                placeholder="Red / Black"
              />
            </label>
          </div>

          {/* File Prefix, Date, Quarter Length */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 12 }}>
            <label className="field">
              <span>Stream Title / File Prefix</span>
              <input
                type="text"
                value={filePrefix}
                onChange={(e) => setFilePrefix(e.target.value)}
                placeholder="BishopWardvsHeritage"
              />
            </label>
            <label className="field">
              <span>Game Date *</span>
              <input
                type="date"
                required
                value={gameDate}
                onChange={(e) => setGameDate(e.target.value)}
              />
            </label>
            <label className="field">
              <span>Scheduled Tip-Off Time (Central, Optional)</span>
              <input
                type="time"
                value={scheduledTime}
                onChange={(e) => setScheduledTime(e.target.value)}
              />
            </label>
            <label className="field">
              <span>Quarter Length (min)</span>
              <input
                type="number"
                min={4}
                max={20}
                value={quarterLengthMin}
                onChange={(e) => setQuarterLengthMin(Number(e.target.value) || 8)}
              />
            </label>
            <div className="field" style={{ justifyContent: 'flex-end' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={autoUploadDrive}
                  onChange={(e) => setAutoUploadDrive(e.target.checked)}
                />
                Auto-upload XLSX to <strong>Basketball → Game Statistics</strong>
              </label>
            </div>
          </div>

          {scheduledTime && (
            <div
              style={{
                padding: '10px 14px',
                borderRadius: 10,
                background: '#EFF6FF',
                border: '1px solid #BFDBFE',
                fontSize: 12.5,
                color: '#1E3A8A',
              }}
            >
              <strong>Scheduled Mode:</strong> CourtIQ will sleep at <strong>$0 cost</strong> (surviving server restarts)
              and automatically wake <strong>10 minutes before {gameDate} at {scheduledTime} Central</strong>. You can also
              click <em>Start Watching Now</em> anytime if JV finishes early.
            </div>
          )}

          {/* Exact Drive Filename Preview */}
          <div
            style={{
              padding: '10px 14px',
              borderRadius: 10,
              background: '#F8FAFC',
              border: '1px solid var(--border)',
              fontSize: 12.5,
              color: '#334155',
            }}
          >
            <strong>Output Files (My Drive → Basketball → Game Statistics):</strong>{' '}
            <code>{previewPrefix}-Box-{previewDate}.xlsx</code> &amp;{' '}
            <code>{previewPrefix}-PbP-{previewDate}.xlsx</code>
          </div>

          {/* Optional Starting 5 Picker from Roster */}
          {activeRoster.length > 0 && (
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6, flexWrap: 'wrap', gap: 8 }}>
                <div style={{ fontSize: 12.5, fontWeight: 600 }}>
                  Starting 5 (Optional — improves Minutes &amp; +/- from opening tip, {startingFive.length}/5 selected)
                </div>
                <button
                  id="btn-setup-adjust-jerseys"
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => (editingJerseys ? setEditingJerseys(false) : openJerseyEditor())}
                >
                  {editingJerseys ? 'Close Jersey Editor' : 'Adjust Jerseys'}
                </button>
              </div>
              {editingJerseys && (
                <div
                  style={{
                    marginBottom: 10,
                    padding: 12,
                    borderRadius: 10,
                    background: '#F8FAFC',
                    border: '1px solid var(--border)',
                  }}
                >
                  <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 8 }}>
                    Adjust Our Jersey Numbers for This Game
                  </div>
                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(190px, 1fr))', gap: 8 }}>
                    {activeRoster.map((p) => (
                      <label
                        key={p.id}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 8,
                          padding: '6px 10px',
                          borderRadius: 8,
                          background: '#fff',
                          border: '1px solid var(--border)',
                          fontSize: 12.5,
                        }}
                      >
                        <span style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {p.full_name}
                        </span>
                        <input
                          type="text"
                          className="input mono"
                          value={jerseyDrafts[p.id] ?? p.game_jersey}
                          onChange={(e) => setJerseyDrafts((prev) => ({ ...prev, [p.id]: e.target.value }))}
                          style={{ width: 58, padding: '4px 6px', textAlign: 'center', fontWeight: 700 }}
                        />
                      </label>
                    ))}
                  </div>
                  <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 10 }}>
                    <button type="button" className="btn btn-sm" onClick={() => setEditingJerseys(false)} disabled={savingJerseys}>
                      Cancel
                    </button>
                    <button
                      id="btn-save-setup-jerseys"
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={savingJerseys}
                      onClick={() => void handleSaveSetupJerseys()}
                    >
                      {savingJerseys ? 'Saving…' : 'Save Jerseys'}
                    </button>
                  </div>
                </div>
              )}
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {activeRoster.map((p) => {
                  const selected = startingFive.includes(p.game_jersey);
                  return (
                    <button
                      key={p.id}
                      type="button"
                      onClick={() => toggleStarter(p.game_jersey)}
                      style={{
                        padding: '5px 10px',
                        borderRadius: 999,
                        fontSize: 12,
                        fontWeight: 600,
                        cursor: 'pointer',
                        border: `1px solid ${selected ? '#0D9488' : '#CBD5E1'}`,
                        background: selected ? '#0D9488' : '#fff',
                        color: selected ? '#fff' : '#0F172A',
                      }}
                    >
                      #{p.game_jersey} {p.full_name}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
            <button type="submit" className="btn btn-primary" disabled={launching}>
              <Radio size={15} />{' '}
              {launching
                ? scheduledTime
                  ? 'Scheduling…'
                  : 'Starting Watcher…'
                : scheduledTime
                  ? 'Schedule Live Game Watcher'
                  : 'Start Live Game Watcher'}
            </button>
          </div>
        </form>
      </section>

      {/* Active & Past Live Games */}
      <section className="panel" style={{ padding: 20 }}>
        <h3 style={{ margin: '0 0 14px' }}>Live &amp; Recent Games ({games.length})</h3>
        {games.length === 0 ? (
          <p className="muted">No live game sessions yet. Paste a Hudl Fan or YouTube URL above to start.</p>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {games.map((g) => {
              const meta = g.status === 'interrupted'
                ? { label: 'Interrupted', tone: '#B45309' }
                : (PHASE_META[g.phase] || { label: g.phase, tone: '#64748B' });
              return (
                <div
                  key={g.id}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 12,
                    padding: '12px 16px',
                    borderRadius: 10,
                    border: '1px solid var(--border)',
                    background: '#fff',
                    flexWrap: 'wrap',
                  }}
                >
                  <button
                    type="button"
                    onClick={() => onSelectGame(g.id)}
                    style={{
                      flex: 1,
                      textAlign: 'left',
                      background: 'transparent',
                      border: 'none',
                      cursor: 'pointer',
                      padding: 0,
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span style={{ fontWeight: 700, fontSize: 15, color: '#0F172A' }}>{g.title}</span>
                      <span
                        style={{
                          fontSize: 11,
                          fontWeight: 700,
                          color: '#fff',
                          background: meta.tone,
                          padding: '2px 8px',
                          borderRadius: 999,
                        }}
                      >
                        {meta.label}
                      </span>
                      <span className="pill">{g.game_date}</span>
                    </div>
                    <div className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>
                      {g.our_team_name} ({g.our_jersey_color}) <strong>{g.our_score}</strong> –{' '}
                      <strong>{g.opponent_score}</strong> {g.opponent_name} ({g.opponent_jersey_color}) ·{' '}
                      {g.box_xlsx_filename}
                    </div>
                  </button>

                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    {g.drive_box_file_url && (
                      <a
                        href={g.drive_box_file_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="btn btn-secondary"
                        style={{ fontSize: 12, padding: '5px 10px' }}
                      >
                        Drive XLSX <ExternalLink size={12} />
                      </a>
                    )}
                    <button
                      type="button"
                      className="btn btn-secondary"
                      style={{ fontSize: 12, padding: '5px 10px' }}
                      onClick={() => onSelectGame(g.id)}
                    >
                      Open
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      title="Delete live game"
                      onClick={() => setPendingDeleteGame(g)}
                    >
                      <Trash2 size={15} />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
