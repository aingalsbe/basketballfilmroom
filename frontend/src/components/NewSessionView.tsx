import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  Clock,
  Cloud,
  FileSpreadsheet,
  Film,
  Link2,
  Plus,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  AppSettings,
  CostEstimate,
  CourtZone,
  DrillTemplate,
  ParsedStatsLedger,
  SegmentType,
  SessionType,
} from '../types';

interface DraftSegment {
  localId: string;
  start_ts: string;
  end_ts: string;
  segment_type: SegmentType;
  drill_template_id: string;
  drill_name: string;
  prompt: string;
  court_zone: CourtZone;
  save_to_library: boolean;
  drill_category: string;
  scrimmage_dark: string;
  scrimmage_light: string;
}

interface Props {
  drills: DrillTemplate[];
  settings: AppSettings | null;
  activePlayerCount: number;
  onSessionLaunched: (sessionId: string) => void;
  onDrillsUpdated: () => void;
}

function parseMinutes(startTs: string, endTs: string): number {
  const toSec = (ts: string) => {
    const parts = ts.trim().split(':').map(Number);
    if (parts.some(Number.isNaN)) return 0;
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    return parts[0] || 0;
  };
  const diff = toSec(endTs) - toSec(startTs);
  return diff > 0 ? diff / 60 : 0;
}

const TODAY_ISO = new Date().toISOString().slice(0, 10);

export function NewSessionView({
  drills,
  settings,
  activePlayerCount,
  onSessionLaunched,
  onDrillsUpdated,
}: Props) {
  const [sessionType, setSessionType] = useState<SessionType>('practice');
  const [title, setTitle] = useState('Varsity Practice');
  const [sessionDate, setSessionDate] = useState(TODAY_ISO);
  const [opponent, setOpponent] = useState('');
  const [coachEmailOverride, setCoachEmailOverride] = useState<string | null>(null);
  const coachEmail = coachEmailOverride ?? settings?.coach_email ?? '';
  const [ourJerseyColor, setOurJerseyColor] = useState('');
  const [opponentJerseyColor, setOpponentJerseyColor] = useState('');
  const [firstHalfBasket, setFirstHalfBasket] = useState('');
  const [showAdvancedOptions, setShowAdvancedOptions] = useState(false);

  const [videoSourceMode, setVideoSourceMode] = useState<'hudl_url' | 'local_file'>('hudl_url');
  const [hudlVideoUrl, setHudlVideoUrl] = useState('');
  const [videoFile, setVideoFile] = useState<File | null>(null);
  const [segments, setSegments] = useState<DraftSegment[]>(() => [
    {
      localId: crypto.randomUUID(),
      start_ts: '01:30',
      end_ts: '15:30',
      segment_type: 'drill',
      drill_template_id: '',
      drill_name: '4-on-4 Shell Drill',
      prompt:
        'Grade defensive positioning on ball, gap/deny one pass away, weak-side help, high-hand closeouts, vocal talk, and physical box-outs.',
      court_zone: 'left_half',
      save_to_library: false,
      drill_category: 'Defense',
      scrimmage_dark: '',
      scrimmage_light: '',
    },
  ]);

  // Game official stats state
  const [statsLedger, setStatsLedger] = useState<ParsedStatsLedger | null>(null);
  const [selectedGameKey, setSelectedGameKey] = useState('');
  const [sheetUrl, setSheetUrl] = useState('');
  const [parsingStats, setParsingStats] = useState(false);

  const [costEst, setCostEst] = useState<CostEstimate | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [launchStatus, setLaunchStatus] = useState('');
  const [uploadPct, setUploadPct] = useState<number | null>(null);
  const [error, setError] = useState('');

  const activeMinutes = useMemo(() => {
    if (sessionType === 'game') return 48;
    const sum = segments.reduce((acc, s) => acc + parseMinutes(s.start_ts, s.end_ts), 0);
    return sum > 0 ? sum : 20;
  }, [sessionType, segments]);

  useEffect(() => {
    let cancelled = false;
    api
      .estimateCost(sessionType, activeMinutes, Math.max(1, activePlayerCount))
      .then((res) => {
        if (!cancelled) setCostEst(res);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [sessionType, activeMinutes, activePlayerCount]);

  const selectedGame = useMemo(
    () => statsLedger?.games.find((g) => g.game_key === selectedGameKey) || null,
    [statsLedger, selectedGameKey],
  );

  function switchType(next: SessionType) {
    setSessionType(next);
    if (next === 'practice' && title.startsWith('Game vs')) {
      setTitle('Varsity Practice');
    } else if (next === 'game' && title === 'Varsity Practice') {
      setTitle(selectedGame ? `Game vs ${selectedGame.opponent}` : 'Varsity Game Film');
    }
  }

  function addSegment(asScrimmage = false) {
    const scrimmageTpl = drills.find((d) => d.segment_type === 'scrimmage');
    const lastEnd = segments[segments.length - 1]?.end_ts || '00:00';
    setSegments((prev) => [
      ...prev,
      {
        localId: crypto.randomUUID(),
        start_ts: lastEnd,
        end_ts: asScrimmage ? '35:00' : '25:00',
        segment_type: asScrimmage ? 'scrimmage' : 'drill',
        drill_template_id: asScrimmage && scrimmageTpl ? scrimmageTpl.id : '',
        drill_name: asScrimmage ? scrimmageTpl?.name || 'Scrimmage (Game Simulation)' : '',
        prompt: asScrimmage ? scrimmageTpl?.default_prompt || '' : '',
        court_zone: asScrimmage ? 'full' : 'left_half',
        save_to_library: !asScrimmage,
        drill_category: asScrimmage ? 'Scrimmage' : 'Defense',
        scrimmage_dark: '',
        scrimmage_light: '',
      },
    ]);
  }

  function updateSegment(localId: string, patch: Partial<DraftSegment>) {
    setSegments((prev) => prev.map((s) => (s.localId === localId ? { ...s, ...patch } : s)));
  }

  function pickLibraryDrill(localId: string, drillId: string) {
    const tpl = drills.find((d) => d.id === drillId);
    if (!tpl) {
      updateSegment(localId, { drill_template_id: '' });
      return;
    }
    updateSegment(localId, {
      drill_template_id: tpl.id,
      drill_name: tpl.name,
      segment_type: tpl.segment_type,
      prompt: tpl.default_prompt,
      court_zone: tpl.default_court_zone,
      drill_category: tpl.category,
      save_to_library: false,
    });
  }

  async function handleCsvUpload(file: File) {
    setError('');
    setParsingStats(true);
    try {
      const ledger = await api.parseStatsCsv(file);
      setStatsLedger(ledger);
      if (ledger.games.length > 0) {
        const first = ledger.games[0];
        setSelectedGameKey(first.game_key);
        setSessionDate(first.date || TODAY_ISO);
        setOpponent(first.opponent);
        setTitle(`Game vs ${first.opponent}`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to parse CSV');
    } finally {
      setParsingStats(false);
    }
  }

  async function handleSheetImport() {
    if (!sheetUrl.trim()) return;
    setError('');
    setParsingStats(true);
    try {
      const ledger = await api.parseStatsSheet(sheetUrl.trim());
      setStatsLedger(ledger);
      if (ledger.games.length > 0) {
        const first = ledger.games[0];
        setSelectedGameKey(first.game_key);
        setSessionDate(first.date || TODAY_ISO);
        setOpponent(first.opponent);
        setTitle(`Game vs ${first.opponent}`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to import Google Sheet');
    } finally {
      setParsingStats(false);
    }
  }

  async function handleLaunch() {
    setError('');
    if (!title.trim()) {
      setError('Please enter a session title.');
      return;
    }
    if (sessionType === 'practice' && segments.some((s) => !s.drill_name.trim())) {
      setError('Every practice time slot needs a drill name (or Scrimmage).');
      return;
    }

    setSubmitting(true);
    setUploadPct(null);
    setLaunchStatus('Creating session…');
    try {
      const officialPayload =
        sessionType === 'game' && selectedGame
          ? {
              ...selectedGame,
              season_averages: statsLedger?.season_averages || [],
            }
          : null;

      const created = await api.createSession({
        session_type: sessionType,
        title: title.trim(),
        session_date: sessionDate,
        opponent: sessionType === 'game' ? opponent.trim() : '',
        coach_email: coachEmail.trim(),
        our_jersey_color: ourJerseyColor.trim(),
        opponent_jersey_color: sessionType === 'game' ? opponentJerseyColor.trim() : '',
        first_half_basket: sessionType === 'game' ? firstHalfBasket : '',
        segments:
          sessionType === 'practice'
            ? segments.map((s) => ({
                start_ts: s.start_ts,
                end_ts: s.end_ts,
                segment_type: s.segment_type,
                drill_template_id: s.drill_template_id || null,
                drill_name: s.drill_name,
                prompt: s.prompt,
                court_zone: s.court_zone,
                save_to_library: s.save_to_library,
                drill_category: s.drill_category,
                scrimmage_teams:
                  s.segment_type === 'scrimmage' && (s.scrimmage_dark.trim() || s.scrimmage_light.trim())
                    ? { dark: s.scrimmage_dark.trim(), light: s.scrimmage_light.trim() }
                    : null,
              }))
            : [],
        official_stats: officialPayload,
      });

      if (videoSourceMode === 'hudl_url' && hudlVideoUrl.trim()) {
        setUploadPct(2);
        setLaunchStatus(
          settings?.gcs_enabled
            ? 'Streaming Hudl export directly to Google Cloud Storage…'
            : 'Streaming Hudl export directly to CourtIQ server…',
        );
        await api.importSessionVideoUrl(created.id, hudlVideoUrl.trim(), (job) => {
          setUploadPct(job.progress_pct);
          setLaunchStatus(job.message || `Streaming Hudl video… ${job.progress_pct}%`);
        });
      } else if (videoSourceMode === 'local_file' && videoFile) {
        const totalMb = (videoFile.size / (1024 * 1024)).toFixed(0);
        const useGcs = Boolean(settings?.gcs_enabled);
        setUploadPct(0);
        setLaunchStatus(`Uploading ${videoFile.name} (0 / ${totalMb} MB)…`);
        await api.uploadSessionVideo(
          created.id,
          videoFile,
          (pct, loaded, total) => {
            setUploadPct(pct);
            const loadedMb = (loaded / (1024 * 1024)).toFixed(0);
            const totMb = (total / (1024 * 1024)).toFixed(0);
            setLaunchStatus(
              `Uploading Hudl MP4${useGcs ? ' → GCS' : ''}… ${pct}% (${loadedMb} / ${totMb} MB)`,
            );
          },
          useGcs,
        );
      }

      setUploadPct(null);
      setLaunchStatus('Starting Film Room Swarm…');
      await api.runSessionSwarm(created.id);
      onDrillsUpdated();
      onSessionLaunched(created.id);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not launch analysis');
    } finally {
      setSubmitting(false);
      setLaunchStatus('');
      setUploadPct(null);
    }
  }

  const targetFolder =
    sessionType === 'game'
      ? `${settings?.drive_root_folder || 'Basketball'} / ${settings?.drive_game_folder || 'Game Film Reports'}`
      : `${settings?.drive_root_folder || 'Basketball'} / ${settings?.drive_practice_folder || 'Practice Film Reports'}`;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>New Film Analysis</h1>
          <p>
            Ingest a Hudl MP4 for calibrated A–F grading. Reports route automatically to{' '}
            <strong className="mono">{targetFolder}</strong>.
          </p>
        </div>
        <div className="segmented" role="tablist" aria-label="Session Type">
          <button
            id="btn-mode-practice"
            type="button"
            className={sessionType === 'practice' ? 'active' : ''}
            onClick={() => switchType('practice')}
          >
            <Clock size={15} /> Practice &amp; Drills
          </button>
          <button
            id="btn-mode-game"
            type="button"
            className={sessionType === 'game' ? 'active' : ''}
            onClick={() => switchType('game')}
          >
            <Film size={15} /> Game Film
          </button>
        </div>
      </div>

      {error && (
        <div className="callout callout-danger" style={{ marginBottom: 16 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{error}</span>
        </div>
      )}

      {/* Session Metadata & Video Upload */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">1. Session Details &amp; Hudl Film</h2>
            <p className="panel-subtitle">
              Active jersey mapping automatically uses{' '}
              <strong>{sessionType === 'practice' ? 'Practice #' : 'Game #'}</strong> from your roster.
            </p>
          </div>
          <span className="tag tag-accent">
            {activePlayerCount} active roster {activePlayerCount === 1 ? 'player' : 'players'}
          </span>
        </div>

        <div className="form-grid" style={{ marginBottom: 16 }}>
          <div className="field">
            <label htmlFor="session-title">Session Title</label>
            <input
              id="session-title"
              className="input"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={sessionType === 'practice' ? 'Tuesday Varsity Practice' : 'Game vs Northview Academy'}
            />
          </div>
          <div className="field">
            <label htmlFor="session-date">Date</label>
            <input
              id="session-date"
              type="date"
              className="input"
              value={sessionDate}
              onChange={(e) => setSessionDate(e.target.value)}
            />
          </div>
          {sessionType === 'game' && (
            <div className="field">
              <label htmlFor="session-opponent">Opponent</label>
              <input
                id="session-opponent"
                className="input"
                value={opponent}
                onChange={(e) => setOpponent(e.target.value)}
                placeholder="Northview Academy"
              />
            </div>
          )}
        </div>

        <div style={{ marginBottom: 14 }}>
          <button
            type="button"
            className="disclosure-btn"
            aria-expanded={showAdvancedOptions}
            onClick={() => setShowAdvancedOptions((prev) => !prev)}
          >
            {showAdvancedOptions ? '▾ Hide' : '▸ Show'} Optional Film Grounding &amp; Email Override
            {(ourJerseyColor || opponentJerseyColor || firstHalfBasket) && (
              <span className="tag tag-accent">Configured</span>
            )}
          </button>
        </div>

        {showAdvancedOptions && (
          <div className="form-grid" style={{ marginBottom: 16 }}>
            <div className="field">
              <label htmlFor="our-jersey-color">
                {sessionType === 'game' ? 'Our Jersey Color (Player ID Filter)' : 'Practice Jersey / Penny Color (Optional)'}
              </label>
              <input
                id="our-jersey-color"
                className="input"
                value={ourJerseyColor}
                onChange={(e) => setOurJerseyColor(e.target.value)}
                placeholder={sessionType === 'game' ? 'e.g., Navy Blue (Home White)' : 'e.g., Dark / White Reversible'}
              />
            </div>
            {sessionType === 'game' && (
              <>
                <div className="field">
                  <label htmlFor="opponent-jersey-color">Opponent Jersey Color (Ignored)</label>
                  <input
                    id="opponent-jersey-color"
                    className="input"
                    value={opponentJerseyColor}
                    onChange={(e) => setOpponentJerseyColor(e.target.value)}
                    placeholder="e.g., White or Red"
                  />
                </div>
                <div className="field">
                  <label htmlFor="first-half-basket">1st Half Attack Basket</label>
                  <select
                    id="first-half-basket"
                    className="select"
                    value={firstHalfBasket}
                    onChange={(e) => setFirstHalfBasket(e.target.value)}
                  >
                    <option value="">Auto / Not Specified</option>
                    <option value="left">Left Basket (switches 2nd Half)</option>
                    <option value="right">Right Basket (switches 2nd Half)</option>
                  </select>
                </div>
              </>
            )}
            <div className="field">
              <label htmlFor="coach-email">Coach Delivery Email</label>
              <input
                id="coach-email"
                type="email"
                className="input"
                value={coachEmail}
                onChange={(e) => setCoachEmailOverride(e.target.value)}
                placeholder="coach@school.edu"
              />
            </div>
          </div>
        )}

        <div style={{ marginTop: 4 }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
              flexWrap: 'wrap',
              marginBottom: 10,
            }}
          >
            <div className="segmented" role="tablist" aria-label="Hudl Video Source">
              <button
                id="btn-video-source-url"
                type="button"
                className={videoSourceMode === 'hudl_url' ? 'active' : ''}
                onClick={() => setVideoSourceMode('hudl_url')}
              >
                <Link2 size={14} /> Paste Hudl Export Link
              </button>
              <button
                id="btn-video-source-file"
                type="button"
                className={videoSourceMode === 'local_file' ? 'active' : ''}
                onClick={() => setVideoSourceMode('local_file')}
              >
                <Upload size={14} /> Upload Local MP4
              </button>
            </div>

            {settings?.gcs_enabled ? (
              <span className="tag tag-accent" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                <Cloud size={13} /> Cloud Stream → GCS + Vertex AI (No 2 GB Cap)
              </span>
            ) : (
              <span className="tag" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                <Cloud size={13} /> Direct Server Stream (No Local Download)
              </span>
            )}
          </div>

          {videoSourceMode === 'hudl_url' ? (
            <div className="dropzone" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 8 }}>
              <div className="field" style={{ margin: 0 }}>
                <label htmlFor="input-hudl-url">Hudl Export Download Link (from your Hudl Email)</label>
                <input
                  id="input-hudl-url"
                  type="url"
                  className="input mono"
                  value={hudlVideoUrl}
                  onChange={(e) => setHudlVideoUrl(e.target.value)}
                  placeholder="https://www.hudl.com/notifications-tracking/... or https://vtemp.hudl.com/...mp4"
                />
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--text-muted)', lineHeight: 1.5 }}>
                Right-click the download button in your Hudl <strong>&ldquo;Download Ready&rdquo;</strong> email →{' '}
                <strong>Copy Link Address</strong> and paste here. Works for both{' '}
                <strong>Game Film</strong> and <strong>Practice Segments</strong> (full-court + half-court crops) —
                zero downloading to your computer.
              </div>
            </div>
          ) : (
            <div className="dropzone">
              <div>
                <div style={{ fontWeight: 700, fontSize: 14 }}>
                  {videoFile ? videoFile.name : 'Exported Hudl MP4 Video'}
                </div>
                <div style={{ fontSize: 12.5, color: 'var(--text-muted)', marginTop: 2 }}>
                  {videoFile
                    ? `${(videoFile.size / (1024 * 1024)).toFixed(1)} MB ready (${
                        settings?.gcs_enabled ? 'Direct Browser → GCS upload' : 'Chunked server upload'
                      })`
                    : settings?.gemini_configured
                      ? 'Attach the exported Hudl MP4 file (audio preserved for whistles & defensive talk).'
                      : 'Optional in Demo Mode — attach an MP4 when ready to run live Gemini video+audio grading.'}
                </div>
              </div>
              <label className="btn btn-secondary" style={{ cursor: 'pointer' }}>
                <Upload size={15} /> {videoFile ? 'Change MP4' : 'Choose Hudl MP4'}
                <input
                  id="input-video-file"
                  type="file"
                  accept="video/mp4,video/*"
                  style={{ display: 'none' }}
                  onChange={(e) => setVideoFile(e.target.files?.[0] || null)}
                />
              </label>
            </div>
          )}
        </div>
      </section>

      {/* Practice Time Slots & Drill Prompts */}
      {sessionType === 'practice' && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">2. Practice Time Slots &amp; Grading Prompts</h2>
              <p className="panel-subtitle">
                Enter timestamp blocks (e.g., <span className="mono">01:30</span> to{' '}
                <span className="mono">15:30</span>), pick a saved drill or <strong>Scrimmage</strong>, and refine what
                to grade.
              </p>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button id="btn-add-drill-slot" type="button" className="btn btn-secondary btn-sm" onClick={() => addSegment(false)}>
                <Plus size={14} /> Add Drill Slot
              </button>
              <button
                id="btn-add-scrimmage-slot"
                type="button"
                className="btn btn-dark btn-sm"
                onClick={() => addSegment(true)}
              >
                <Sparkles size={14} /> Add Scrimmage (Game Sim)
              </button>
            </div>
          </div>

          {segments.map((seg, idx) => (
            <div className="segment-row" key={seg.localId}>
              <div className="segment-row-top">
                <div className="field">
                  <label>Start (MM:SS)</label>
                  <input
                    className="input mono"
                    value={seg.start_ts}
                    onChange={(e) => updateSegment(seg.localId, { start_ts: e.target.value })}
                    placeholder="01:30"
                  />
                </div>
                <div className="field">
                  <label>End (MM:SS)</label>
                  <input
                    className="input mono"
                    value={seg.end_ts}
                    onChange={(e) => updateSegment(seg.localId, { end_ts: e.target.value })}
                    placeholder="15:30"
                  />
                </div>
                <div className="field">
                  <label>Mode</label>
                  <select
                    className="select"
                    value={seg.segment_type}
                    onChange={(e) =>
                      updateSegment(seg.localId, {
                        segment_type: e.target.value as SegmentType,
                        drill_category: e.target.value === 'scrimmage' ? 'Scrimmage' : seg.drill_category,
                      })
                    }
                  >
                    <option value="drill">Drill</option>
                    <option value="scrimmage">Scrimmage</option>
                  </select>
                </div>
                <div className="field">
                  <label>Load from Drill Library</label>
                  <select
                    className="select"
                    value={seg.drill_template_id}
                    onChange={(e) => pickLibraryDrill(seg.localId, e.target.value)}
                  >
                    <option value="">Custom / New Drill Prompt…</option>
                    {drills.map((d) => (
                      <option key={d.id} value={d.id}>
                        [{d.category}] {d.name} (v{d.version})
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label>Camera Crop</label>
                  <select
                    className="select"
                    value={seg.court_zone}
                    onChange={(e) => updateSegment(seg.localId, { court_zone: e.target.value as CourtZone })}
                  >
                    <option value="full">Full Court</option>
                    <option value="left_half">Left Half (2x Zoom)</option>
                    <option value="right_half">Right Half (2x Zoom)</option>
                  </select>
                </div>
                <button
                  type="button"
                  className="btn btn-danger-ghost btn-sm"
                  aria-label={`Remove segment ${idx + 1}`}
                  disabled={segments.length === 1}
                  onClick={() => setSegments((prev) => prev.filter((x) => x.localId !== seg.localId))}
                >
                  <Trash2 size={15} />
                </button>
              </div>

              <div className="form-grid" style={{ gridTemplateColumns: '1fr 2fr' }}>
                <div className="field">
                  <label>Drill / Segment Name</label>
                  <input
                    className="input"
                    value={seg.drill_name}
                    onChange={(e) => updateSegment(seg.localId, { drill_name: e.target.value })}
                    placeholder="e.g., 4-on-4 Shell Drill or Scrimmage"
                  />
                </div>
                <div className="field">
                  <label>What to Look For &amp; Grade</label>
                  <textarea
                    className="textarea"
                    value={seg.prompt}
                    onChange={(e) => updateSegment(seg.localId, { prompt: e.target.value })}
                    placeholder="Describe coaching keys: help-side positioning, closeouts, ball security, effort, communication..."
                  />
                </div>
              </div>

              {seg.segment_type === 'scrimmage' && (
                <div className="form-grid" style={{ marginTop: 4 }}>
                  <div className="field">
                    <label>Scrimmage Dark Pennies #s (Optional)</label>
                    <input
                      className="input mono"
                      value={seg.scrimmage_dark}
                      onChange={(e) => updateSegment(seg.localId, { scrimmage_dark: e.target.value })}
                      placeholder="e.g., #4, #12, #24, #33, #45"
                    />
                  </div>
                  <div className="field">
                    <label>Scrimmage Light / White Pennies #s (Optional)</label>
                    <input
                      className="input mono"
                      value={seg.scrimmage_light}
                      onChange={(e) => updateSegment(seg.localId, { scrimmage_light: e.target.value })}
                      placeholder="e.g., #2, #5, #10, #15, #22"
                    />
                  </div>
                </div>
              )}

              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 10 }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 13, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={seg.save_to_library}
                    onChange={(e) => updateSegment(seg.localId, { save_to_library: e.target.checked })}
                  />
                  <BookOpen size={14} />
                  <span>
                    {seg.drill_template_id
                      ? 'Save prompt refinements back to Drill Library (bumps version)'
                      : 'Save this prompt to Drill Library for future practices'}
                  </span>
                </label>
                <span className="mono" style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                  Segment duration: {parseMinutes(seg.start_ts, seg.end_ts).toFixed(1)} min
                </span>
              </div>
            </div>
          ))}
        </section>
      )}

      {/* Game Official Box-Score Grounding */}
      {sessionType === 'game' && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">2. Official Game Stats Grounding (.csv or Google Sheet)</h2>
              <p className="panel-subtitle">
                Upload your multi-game <span className="mono">GameStats.csv</span> ledger to select the exact game,
                compute season deltas, and give the swarm film investigation leads.
              </p>
            </div>
          </div>

          <div className="dropzone" style={{ marginBottom: 14 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <FileSpreadsheet size={20} color="var(--accent)" />
              <div>
                <div style={{ fontWeight: 700, fontSize: 14 }}>
                  {statsLedger ? `Loaded ${statsLedger.games.length} games (${statsLedger.total_rows} player rows)` : 'Upload GameStats.csv'}
                </div>
                <div style={{ fontSize: 12.5, color: 'var(--text-muted)' }}>
                  Auto-checks scorebook math, column shifts, and zero-minute entries.
                </div>
              </div>
            </div>
            <label className="btn btn-secondary" style={{ cursor: 'pointer' }}>
              <Upload size={15} /> {parsingStats ? 'Parsing…' : 'Upload CSV'}
              <input
                id="input-gamestats-csv"
                type="file"
                accept=".csv,text/csv"
                style={{ display: 'none' }}
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) handleCsvUpload(f);
                }}
              />
            </label>
          </div>

          <div style={{ display: 'flex', gap: 8, marginBottom: 16 }}>
            <input
              className="input"
              value={sheetUrl}
              onChange={(e) => setSheetUrl(e.target.value)}
              placeholder="Or paste a Google Sheets URL / ID (requires Google Workspace connection in Settings)"
            />
            <button type="button" className="btn btn-secondary" onClick={handleSheetImport} disabled={parsingStats || !sheetUrl.trim()}>
              Import Sheet
            </button>
          </div>

          {statsLedger && statsLedger.games.length > 0 && (
            <div>
              <div className="field" style={{ marginBottom: 14, maxWidth: 460 }}>
                <label htmlFor="select-game-entry">Select Game from Ledger</label>
                <select
                  id="select-game-entry"
                  className="select"
                  value={selectedGameKey}
                  onChange={(e) => {
                    const key = e.target.value;
                    setSelectedGameKey(key);
                    const g = statsLedger.games.find((x) => x.game_key === key);
                    if (g) {
                      setSessionDate(g.date);
                      setOpponent(g.opponent);
                      setTitle(`Game vs ${g.opponent}`);
                    }
                  }}
                >
                  {statsLedger.games.map((g) => (
                    <option key={g.game_key} value={g.game_key}>
                      {g.date} — vs {g.opponent} ({g.team_points} pts, {g.player_count} players)
                    </option>
                  ))}
                </select>
              </div>

              {selectedGame && (
                <>
                  {selectedGame.issues.length > 0 && (
                    <div className="callout callout-warn" style={{ marginBottom: 14 }}>
                      <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
                      <div>
                        <strong>{selectedGame.issues.length} Scorebook Hygiene Warning(s) Detected</strong>
                        <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
                          {selectedGame.issues.map((iss, i) => (
                            <li key={i}>
                              Row {iss.row_number} ({iss.player_name}): {iss.message}
                            </li>
                          ))}
                        </ul>
                      </div>
                    </div>
                  )}

                  <div className="stat-strip" style={{ marginBottom: 14 }}>
                    <div className="stat-cell">
                      <div className="stat-cell-label">Team Points</div>
                      <div className="stat-cell-value">{selectedGame.team_points}</div>
                    </div>
                    <div className="stat-cell">
                      <div className="stat-cell-label">Field Goals</div>
                      <div className="stat-cell-value">{selectedGame.team_fg}</div>
                    </div>
                    <div className="stat-cell">
                      <div className="stat-cell-label">3-Pointers</div>
                      <div className="stat-cell-value">{selectedGame.team_threes}</div>
                    </div>
                    <div className="stat-cell">
                      <div className="stat-cell-label">Rebounds</div>
                      <div className="stat-cell-value">
                        {selectedGame.team_rebounds} ({selectedGame.team_off_rebounds} O)
                      </div>
                    </div>
                    <div className="stat-cell">
                      <div className="stat-cell-label">Turnovers</div>
                      <div className="stat-cell-value">{selectedGame.team_turnovers}</div>
                    </div>
                    <div className="stat-cell">
                      <div className="stat-cell-label">Fouls</div>
                      <div className="stat-cell-value">{selectedGame.team_fouls}</div>
                    </div>
                  </div>

                  {selectedGame.investigation_leads.length > 0 && (
                    <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
                      <strong>Auto-Generated Film Investigation Leads ({selectedGame.investigation_leads.length}):</strong>{' '}
                      {selectedGame.investigation_leads
                        .slice(0, 4)
                        .map((l) => `#${l.player_num} ${l.player_name} (${l.focus_area})`)
                        .join(' • ')}
                    </div>
                  )}
                </>
              )}
            </div>
          )}
        </section>
      )}

      {/* Pre-Flight Cost Bar & Launch */}
      <div className="cost-bar" style={{ marginTop: 20 }}>
        <div>
          <div style={{ fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.06em', opacity: 0.72, fontWeight: 700 }}>
            Pre-Flight Tier 1 Estimate (
            {settings?.gcs_enabled
              ? 'Live Vertex AI + GCS'
              : settings?.gemini_configured
                ? 'Live Gemini API'
                : 'Demo Simulation Mode'}
            )
          </div>
          <div style={{ fontSize: 15, fontWeight: 700, marginTop: 2 }}>
            {costEst ? (
              <>
                <span className="mono">~${costEst.estimated_total_usd.toFixed(2)}</span>{' '}
                <span style={{ fontWeight: 400, opacity: 0.82, fontSize: 13.5 }}>
                  ({costEst.active_minutes} active min • {costEst.window_count} overlapping windows • $0 GPU)
                </span>
              </>
            ) : (
              'Calculating estimate…'
            )}
          </div>
        </div>
        <button
          id="btn-launch-swarm"
          type="button"
          className="btn btn-primary"
          disabled={submitting}
          onClick={handleLaunch}
        >
          <Sparkles size={16} /> {submitting ? launchStatus || 'Launching Swarm…' : 'Launch Film Room Swarm'}
        </button>
      </div>

      {uploadPct !== null && (
        <div style={{ marginTop: 10 }}>
          <div className="progress-track">
            <div className="progress-fill" style={{ width: `${uploadPct}%` }} />
          </div>
        </div>
      )}
    </div>
  );
}
