import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, CheckCircle2, Crosshair, Link2, Search, Upload } from 'lucide-react';
import { api } from '../../api/client';
import type {
  AppSettings,
  FocusTargetTeam,
  HudlStreamInspectResponse,
  PricingTable,
  ScoutFocusTemplate,
} from '../../types';
import { FocusPicker } from './FocusPicker';
import { estimateScoutCostUsd, fmtDuration, parseTsToSec } from './scoutHelpers';

const TODAY_ISO = new Date().toISOString().slice(0, 10);

interface Props {
  settings: AppSettings | null;
  focusTemplates: ScoutFocusTemplate[];
  selectedFocuses: string[];
  onChangeSelectedFocuses: (slugs: string[]) => void;
  focusTargetTeam: FocusTargetTeam;
  onChangeFocusTargetTeam: (target: FocusTargetTeam) => void;
  customFocusNotes: string;
  onChangeCustomFocusNotes: (notes: string) => void;
  onCreateFocusTemplate: (name: string, promptInstructions: string) => Promise<void>;
  onDeleteFocusTemplate: (templateId: string, slug: string) => Promise<void>;
  onScoutLaunched: (scoutId: string) => void;
}

export function CreateScoutForm({
  settings,
  focusTemplates,
  selectedFocuses,
  onChangeSelectedFocuses,
  focusTargetTeam,
  onChangeFocusTargetTeam,
  customFocusNotes,
  onChangeCustomFocusNotes,
  onCreateFocusTemplate,
  onDeleteFocusTemplate,
  onScoutLaunched,
}: Props) {
  const [sourceMode, setSourceMode] = useState<'hudl_url' | 'local_file'>('hudl_url');
  const [hudlUrl, setHudlUrl] = useState('');
  const [inspecting, setInspecting] = useState(false);
  const [streamInfo, setStreamInfo] = useState<HudlStreamInspectResponse | null>(null);
  const [title, setTitle] = useState('');
  const [gameDate, setGameDate] = useState(TODAY_ISO);
  const [teamAName, setTeamAName] = useState('');
  const [teamAColor, setTeamAColor] = useState('');
  const [teamBName, setTeamBName] = useState('');
  const [teamBColor, setTeamBColor] = useState('');
  const [showRosters, setShowRosters] = useState(false);
  const [teamARosterText, setTeamARosterText] = useState('');
  const [teamBRosterText, setTeamBRosterText] = useState('');
  const [showClipRange, setShowClipRange] = useState(false);
  const [startTs, setStartTs] = useState('');
  const [endTs, setEndTs] = useState('');
  const [localFile, setLocalFile] = useState<File | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [uploadStatus, setUploadStatus] = useState('');
  const [uploadPct, setUploadPct] = useState<number | null>(null);
  const [formError, setFormError] = useState('');
  const [pricing, setPricing] = useState<PricingTable | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.getPricing()
      .then((table) => {
        if (!cancelled) setPricing(table);
      })
      .catch(() => {
        if (!cancelled) setPricing(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const costEstimate = useMemo(() => {
    const startSec = startTs.trim() ? parseTsToSec(startTs) : 0;
    const endSec = endTs.trim() ? parseTsToSec(endTs) : 0;
    let spanSec = streamInfo?.duration_sec || 0;
    if (endSec > startSec) {
      spanSec = endSec - startSec;
    } else if (startSec > 0 && spanSec > startSec) {
      spanSec = spanSec - startSec;
    }
    return estimateScoutCostUsd(spanSec, pricing);
  }, [streamInfo?.duration_sec, startTs, endTs, pricing]);

  async function handleInspectStream() {
    if (!hudlUrl.trim()) {
      setFormError('Paste a Hudl Fan watch URL (e.g., https://fan.hudl.com/.../watch?b=...) or Export link first.');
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
      if (info.duration_sec > 5400) {
        setShowClipRange(true);
      }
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
    const effectiveUrl = sourceMode === 'hudl_url' ? hudlUrl.trim() : '';
    const effectiveFile = sourceMode === 'local_file' ? localFile : null;

    if (!effectiveUrl && !effectiveFile && settings?.gemini_configured) {
      setFormError(
        sourceMode === 'hudl_url'
          ? 'Paste a Hudl stream / export URL (or switch to Upload Local MP4) to analyze live film.'
          : 'Attach a local MP4 video file to analyze live film.',
      );
      return;
    }

    setSubmitting(true);
    try {
      const created = await api.createOpponentScout({
        title: effectiveTitle,
        game_date: gameDate,
        hudl_url: effectiveUrl,
        team_a_name: effectiveTeamA,
        team_a_color: teamAColor.trim(),
        team_a_roster_text: teamARosterText.trim(),
        team_b_name: effectiveTeamB,
        team_b_color: teamBColor.trim(),
        team_b_roster_text: teamBRosterText.trim(),
        start_ts: startTs.trim(),
        end_ts: endTs.trim(),
        focus_target_team: focusTargetTeam,
        selected_focuses: selectedFocuses,
        custom_focus_notes: customFocusNotes.trim(),
      });

      if (effectiveFile) {
        const useGcs = Boolean(settings?.gcs_enabled);
        const totalMb = (effectiveFile.size / (1024 * 1024)).toFixed(0);
        setUploadPct(0);
        setUploadStatus(`Uploading ${effectiveFile.name} (0 / ${totalMb} MB)…`);
        await api.uploadOpponentScoutVideo(
          created.id,
          effectiveFile,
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
      onScoutLaunched(created.id);
    } catch (err) {
      setFormError(err instanceof Error ? err.message : 'Could not launch Opponent Scout.');
    } finally {
      setSubmitting(false);
      setUploadStatus('');
      setUploadPct(null);
    }
  }

  const hasRosters = Boolean(teamARosterText.trim() || teamBRosterText.trim());

  return (
    <form onSubmit={handleCreateAndLaunch}>
      {formError && (
        <div className="callout callout-danger" style={{ marginBottom: 16 }}>
          <AlertTriangle size={18} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{formError}</span>
        </div>
      )}

      {/* Step 1: Film Source & Matchup */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">1. Film Source &amp; Matchup</h2>
            <p className="panel-subtitle">
              Stream directly from a public <span className="mono">fan.hudl.com</span> broadcast / Hudl export link, or upload an MP4.
            </p>
          </div>
          <div className="segmented" role="tablist" aria-label="Film Source">
            <button
              type="button"
              role="tab"
              aria-selected={sourceMode === 'hudl_url'}
              className={sourceMode === 'hudl_url' ? 'active' : ''}
              onClick={() => setSourceMode('hudl_url')}
            >
              <Link2 size={14} /> Hudl Link
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={sourceMode === 'local_file'}
              className={sourceMode === 'local_file' ? 'active' : ''}
              onClick={() => setSourceMode('local_file')}
            >
              <Upload size={14} /> Upload MP4
            </button>
          </div>
        </div>

        {sourceMode === 'hudl_url' ? (
          <>
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
              <div className="field" style={{ flex: '1 1 380px' }}>
                <label htmlFor="scout-hudl-url">Hudl Stream or Export URL</label>
                <input
                  id="scout-hudl-url"
                  type="url"
                  className="input mono"
                  value={hudlUrl}
                  onChange={(e) => setHudlUrl(e.target.value)}
                  placeholder="https://fan.hudl.com/usa/ks/.../watch?b=QnJvYWRjYXN0... or Export Ready link"
                />
              </div>
              <button
                id="btn-inspect-hudl-stream"
                type="button"
                className="btn btn-dark"
                onClick={handleInspectStream}
                disabled={inspecting || !hudlUrl.trim()}
              >
                <Search size={15} /> {inspecting ? 'Inspecting…' : 'Inspect Stream'}
              </button>
            </div>

            {streamInfo && (
              <div
                className={`callout ${streamInfo.warning ? 'callout-warn' : 'callout-success'}`}
                style={{ marginTop: 14, flexDirection: 'column', gap: 6 }}
              >
                <div className="meta-row" style={{ fontWeight: 700 }}>
                  {streamInfo.resolved_stream_url ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
                  <span>{streamInfo.title}</span>
                  {streamInfo.site_name && <span className="tag">{streamInfo.site_name}</span>}
                  {streamInfo.duration_sec > 0 && <span className="tag mono">{fmtDuration(streamInfo.duration_sec)}</span>}
                  {streamInfo.height > 0 && (
                    <span className="tag mono">
                      {streamInfo.width}×{streamInfo.height}
                    </span>
                  )}
                  {streamInfo.status && <span className="tag">{streamInfo.status}</span>}
                </div>
                {streamInfo.warning && <div style={{ fontSize: 13 }}>{streamInfo.warning}</div>}
              </div>
            )}
          </>
        ) : (
          <div className="dropzone">
            <div>
              <div style={{ fontWeight: 700, fontSize: 14 }}>
                {localFile ? localFile.name : 'Choose Game Film MP4'}
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--text-muted)', marginTop: 2 }}>
                {localFile
                  ? `${(localFile.size / (1024 * 1024)).toFixed(1)} MB ready (${
                      settings?.gcs_enabled ? 'Direct GCS + chunked upload' : 'Chunked server upload'
                    })`
                  : 'Supports multi-GB game recordings with automatic chunking and background cloud staging.'}
              </div>
            </div>
            <label className="btn btn-secondary" style={{ cursor: 'pointer' }}>
              <Upload size={15} /> {localFile ? 'Change MP4' : 'Attach MP4'}
              <input
                type="file"
                accept="video/mp4,video/*"
                style={{ display: 'none' }}
                onChange={(e) => setLocalFile(e.target.files?.[0] || null)}
              />
            </label>
          </div>
        )}

        <div style={{ marginTop: 18, paddingTop: 18, borderTop: '1px solid var(--border-subtle)' }}>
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
              <label htmlFor="scout-team-a-color">Team A Uniform Color</label>
              <input
                id="scout-team-a-color"
                className="input"
                value={teamAColor}
                onChange={(e) => setTeamAColor(e.target.value)}
                placeholder="e.g., White"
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
              <label htmlFor="scout-team-b-color">Team B Uniform Color</label>
              <input
                id="scout-team-b-color"
                className="input"
                value={teamBColor}
                onChange={(e) => setTeamBColor(e.target.value)}
                placeholder="e.g., Blue"
              />
            </div>
          </div>

          <div className="form-grid" style={{ marginBottom: 14 }}>
            <div className="field">
              <label htmlFor="scout-title">Scout Title (Optional)</label>
              <input
                id="scout-title"
                className="input"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={`${teamAName.trim() || 'Team A'} vs ${teamBName.trim() || 'Team B'}`}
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
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div>
              <button
                type="button"
                className="disclosure-btn"
                aria-expanded={showRosters}
                onClick={() => setShowRosters((prev) => !prev)}
              >
                {showRosters ? '▾ Hide' : '▸ Optional:'} Opponent Roster Quick-Paste (Improves Jersey # Accuracy &amp; Adds Names)
                {hasRosters && <span className="tag tag-accent">Roster Added</span>}
              </button>
            </div>

            {showRosters && (
              <div className="form-grid" style={{ marginBottom: 6 }}>
                <div className="field">
                  <label htmlFor="scout-team-a-roster">{teamAName.trim() || 'Team A'} Roster</label>
                  <textarea
                    id="scout-team-a-roster"
                    className="textarea"
                    rows={3}
                    value={teamARosterText}
                    onChange={(e) => setTeamARosterText(e.target.value)}
                    placeholder="#4 Smith (G), #12 Jones (F), #22 Davis (C) — or just jersey #s: 4, 10, 12, 14, 22"
                  />
                </div>
                <div className="field">
                  <label htmlFor="scout-team-b-roster">{teamBName.trim() || 'Team B'} Roster</label>
                  <textarea
                    id="scout-team-b-roster"
                    className="textarea"
                    rows={3}
                    value={teamBRosterText}
                    onChange={(e) => setTeamBRosterText(e.target.value)}
                    placeholder="#2 Miller (PG), #23 Brooks (G), #33 Reed (C)"
                  />
                </div>
              </div>
            )}

            <div>
              <button
                type="button"
                className="disclosure-btn"
                aria-expanded={showClipRange}
                onClick={() => setShowClipRange((prev) => !prev)}
              >
                {showClipRange ? '▾ Hide' : '▸ Optional:'} Clip Start / End Timestamps (for multi-game gym streams &amp; MP4s)
                {(startTs || endTs) && <span className="tag tag-accent mono">{startTs || '00:00'}–{endTs || 'End'}</span>}
              </button>
            </div>

            {showClipRange && (
              <div className="form-grid">
                <div className="field">
                  <label htmlFor="scout-start-ts">Start Time</label>
                  <input
                    id="scout-start-ts"
                    className="input mono"
                    value={startTs}
                    onChange={(e) => setStartTs(e.target.value)}
                    placeholder="e.g. 02:15:00"
                  />
                </div>
                <div className="field">
                  <label htmlFor="scout-end-ts">End Time</label>
                  <input
                    id="scout-end-ts"
                    className="input mono"
                    value={endTs}
                    onChange={(e) => setEndTs(e.target.value)}
                    placeholder="e.g. 03:30:00"
                  />
                </div>
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Step 2: Configurable What to Scout */}
      <section className="panel" style={{ marginTop: 18 }}>
        <div className="panel-header">
          <div>
            <h2 className="panel-title">2. What to Scout</h2>
            <p className="panel-subtitle">
              General Stats &amp; Four Factors are always included. Pick any extra focuses, save custom focuses, or add one-off coaching notes.
            </p>
          </div>
          <span className="tag mono">
            General Stats + {selectedFocuses.length} focus{selectedFocuses.length === 1 ? '' : 'es'}
          </span>
        </div>

        <FocusPicker
          templates={focusTemplates}
          selectedSlugs={selectedFocuses}
          onChangeSelected={onChangeSelectedFocuses}
          targetTeam={focusTargetTeam}
          onChangeTargetTeam={onChangeFocusTargetTeam}
          teamAName={teamAName}
          teamBName={teamBName}
          customNotes={customFocusNotes}
          onChangeCustomNotes={onChangeCustomFocusNotes}
          onCreateTemplate={onCreateFocusTemplate}
          onDeleteTemplate={onDeleteFocusTemplate}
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
              General Stats + Four Factors + {selectedFocuses.length} Focus{selectedFocuses.length === 1 ? '' : 'es'}
              {customFocusNotes.trim() ? ' + Custom Note' : ''}
            </div>
            <div style={{ fontSize: 12.5, opacity: 0.85, display: 'flex', gap: 10, flexWrap: 'wrap', marginTop: 2 }}>
              <span>
                Target:{' '}
                {focusTargetTeam === 'both'
                  ? 'Both Teams'
                  : focusTargetTeam === 'team_a'
                    ? teamAName.trim() || 'Team A'
                    : teamBName.trim() || 'Team B'}
              </span>
              <span className="mono">
                • Est. AI Cost: {settings?.gemini_configured ? `~$${costEstimate.estUsd.toFixed(2)}` : '$0.00 (Demo)'} ({costEstimate.windows} windows, ~{costEstimate.activeMinutes}m active)
              </span>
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
  );
}

