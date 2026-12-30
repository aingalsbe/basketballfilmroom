import { useState } from 'react';
import { CheckCircle2, ExternalLink, Folder, Save, Settings as SettingsIcon, Users } from 'lucide-react';
import { api } from '../api/client';
import type { AppSettings, Player } from '../types';
import { RosterView } from './RosterView';
import { useToast } from './ui/toastContext';

export type SettingsSubTab = 'general' | 'roster';

interface Props {
  settings: AppSettings | null;
  players: Player[];
  activeTab?: SettingsSubTab;
  onChangeTab?: (tab: SettingsSubTab) => void;
  onRefresh: () => void;
}

function GeneralSettingsForm({
  settings,
  onRefresh,
}: {
  settings: AppSettings | null;
  onRefresh: () => void;
}) {
  const { pushToast } = useToast();
  const [teamName, setTeamName] = useState(settings?.team_name ?? '');
  const [coachEmail, setCoachEmail] = useState(settings?.coach_email ?? '');
  const [driveRoot, setDriveRoot] = useState(settings?.drive_root_folder ?? 'Basketball');
  const [driveGame, setDriveGame] = useState(settings?.drive_game_folder ?? 'Game Film Reports');
  const [drivePractice, setDrivePractice] = useState(settings?.drive_practice_folder ?? 'Practice Film Reports');
  const [emailProvider, setEmailProvider] = useState(settings?.email_provider ?? 'console');
  const [autoDeleteVideo, setAutoDeleteVideo] = useState(Boolean(settings?.auto_delete_video));
  const [reportStyle, setReportStyle] = useState<'clipboard' | 'detailed'>(
    settings?.report_style === 'detailed' ? 'detailed' : 'clipboard',
  );
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState('');
  const [oauthError, setOauthError] = useState('');
  const [cookiesText, setCookiesText] = useState('');
  const [savingCookies, setSavingCookies] = useState(false);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setNotice('');
    try {
      await api.updateSettings({
        team_name: teamName,
        coach_email: coachEmail,
        drive_root_folder: driveRoot,
        drive_game_folder: driveGame,
        drive_practice_folder: drivePractice,
        email_provider: emailProvider,
        auto_delete_video: autoDeleteVideo,
        report_style: reportStyle,
      });
      setNotice('Settings saved.');
      pushToast('Team & Google Drive settings saved.', 'success');
      onRefresh();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Could not save settings.', 'error');
    } finally {
      setSaving(false);
    }
  }

  async function connectGoogle() {
    setOauthError('');
    try {
      const { auth_url } = await api.getGoogleAuthUrl();
      window.location.href = auth_url;
    } catch (e) {
      setOauthError(e instanceof Error ? e.message : 'Unable to start Google OAuth flow.');
    }
  }

  async function handleSaveCookies() {
    if (!cookiesText.trim()) return;
    setSavingCookies(true);
    try {
      const res = await api.saveYouTubeCookies(cookiesText);
      setCookiesText('');
      pushToast(`Saved ${res.youtube_cookies_count} YouTube cookies for stream inspection.`, 'success');
      onRefresh();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Could not save YouTube cookies.', 'error');
    } finally {
      setSavingCookies(false);
    }
  }

  async function handleClearCookies() {
    setSavingCookies(true);
    try {
      await api.clearYouTubeCookies();
      setCookiesText('');
      pushToast('Cleared saved YouTube cookies.', 'success');
      onRefresh();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Could not clear YouTube cookies.', 'error');
    } finally {
      setSavingCookies(false);
    }
  }

  async function handleCookiesFileUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      setCookiesText(text);
    } catch {
      pushToast('Could not read selected cookies file.', 'error');
    }
  }

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Team &amp; Google Drive Settings</h1>
          <p>Configure Google Drive folder routing, disk cleanup, Gemini API status, and Coach email delivery.</p>
        </div>
      </div>

      {notice && (
        <div className="callout callout-success" style={{ marginBottom: 16 }}>
          <CheckCircle2 size={17} />
          <span>{notice}</span>
        </div>
      )}

      <form onSubmit={save}>
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Google Drive Folder Routing &amp; Storage</h2>
              <p className="panel-subtitle">Generated session folders &amp; Google Docs are automatically sorted by session type.</p>
            </div>
            <Folder size={18} color="var(--accent)" />
          </div>

          <div className="form-grid" style={{ marginBottom: 16 }}>
            <div className="field">
              <label htmlFor="settings-team-name">Team Name</label>
              <input
                id="settings-team-name"
                className="input"
                value={teamName}
                onChange={(e) => setTeamName(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="settings-coach-email">Head Coach Email</label>
              <input
                id="settings-coach-email"
                className="input"
                type="email"
                value={coachEmail}
                onChange={(e) => setCoachEmail(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="settings-email-provider">Email Dispatch Provider</label>
              <select
                id="settings-email-provider"
                className="select"
                value={emailProvider}
                onChange={(e) => setEmailProvider(e.target.value)}
              >
                <option value="console">Preview Only (Local)</option>
                <option value="gmail">Gmail API (Google OAuth)</option>
                <option value="resend">Resend API</option>
                <option value="smtp">Custom SMTP</option>
              </select>
            </div>
          </div>

          <div className="form-grid" style={{ marginBottom: 18 }}>
            <div className="field">
              <label htmlFor="settings-drive-root">Root Drive Folder</label>
              <input
                id="settings-drive-root"
                className="input mono"
                value={driveRoot}
                onChange={(e) => setDriveRoot(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="settings-drive-game">Game Reports Subfolder</label>
              <input
                id="settings-drive-game"
                className="input mono"
                value={driveGame}
                onChange={(e) => setDriveGame(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="settings-drive-practice">Practice Reports Subfolder</label>
              <input
                id="settings-drive-practice"
                className="input mono"
                value={drivePractice}
                onChange={(e) => setDrivePractice(e.target.value)}
              />
            </div>
          </div>

          <div className="callout" style={{ marginBottom: 16 }}>
            <div className="mono" style={{ fontSize: 12.5, lineHeight: 1.7 }}>
              <div>Games → <strong>{driveRoot}/{driveGame}/&lt;Date - Game vs Opponent&gt;/</strong></div>
              <div>Practices → <strong>{driveRoot}/{drivePractice}/&lt;Date - Practice Title&gt;/</strong></div>
            </div>
          </div>

          <div style={{ marginBottom: 18 }}>
            <label
              style={{
                display: 'block',
                fontSize: 12.5,
                fontWeight: 700,
                textTransform: 'uppercase',
                letterSpacing: '0.04em',
                color: 'var(--text-muted)',
                marginBottom: 6,
              }}
            >
              Report Style (Team Summary &amp; Player Cards)
            </label>
            <div className="segmented" style={{ marginBottom: 6 }}>
              <button
                id="btn-style-clipboard"
                type="button"
                className={reportStyle === 'clipboard' ? 'active' : ''}
                onClick={() => setReportStyle('clipboard')}
              >
                Clipboard — Concise 1-Page (Recommended)
              </button>
              <button
                id="btn-style-detailed"
                type="button"
                className={reportStyle === 'detailed' ? 'active' : ''}
                onClick={() => setReportStyle('detailed')}
              >
                Detailed — Full Breakdown
              </button>
            </div>
            <span style={{ display: 'block', fontSize: 12.5, color: 'var(--text-muted)' }}>
              {reportStyle === 'clipboard'
                ? 'Crisp, zero-fluff scouting cards (<= 180 words per player so every Google Doc prints on 1 page; faster & lower token cost).'
                : 'Longer narrative scouting notes and expanded breakdowns for deep postseason film review.'}
            </span>
          </div>

          <label style={{ display: 'flex', alignItems: 'flex-start', gap: 10, marginBottom: 18, cursor: 'pointer', fontSize: 13.5 }}>
            <input
              id="toggle-auto-delete-video"
              type="checkbox"
              checked={autoDeleteVideo}
              onChange={(e) => setAutoDeleteVideo(e.target.checked)}
              style={{ marginTop: 3 }}
            />
            <span>
              <strong>Auto-delete source Hudl MP4 after analysis succeeds</strong>
              <span style={{ display: 'block', fontSize: 12.5, color: 'var(--text-muted)' }}>
                Recommended for DigitalOcean droplets to keep disk usage tiny (temporary FFmpeg chunks and Gemini cloud uploads are always deleted automatically).
              </span>
            </span>
          </label>

          <button type="submit" className="btn btn-primary" disabled={saving}>
            <Save size={15} /> {saving ? 'Saving…' : 'Save Settings'}
          </button>
        </section>
      </form>

      <section className="panel" style={{ marginTop: 18 }}>
        <div className="panel-header">
          <div>
            <h2 className="panel-title">API &amp; Workspace Connections</h2>
            <p className="panel-subtitle">Gemini powers Tier-1 video+audio analysis; Google OAuth publishes native Google Docs to Drive.</p>
          </div>
        </div>

        <div className="form-grid">
          <div className="stat-cell" style={{ padding: 16 }}>
            <div className="stat-cell-label">Gemini AI Engine</div>
            <div style={{ marginTop: 6, fontWeight: 700, fontSize: 15 }}>
              {settings?.vertex_ai_enabled
                ? `Vertex AI Connected (${settings.gcp_project_id} / ${settings.gcp_location || 'global'})`
                : settings?.gemini_configured
                  ? 'Google AI Studio Connected (Live Video Mode)'
                  : 'Demo Mode (Set GEMINI_API_KEY or Vertex AI)'}
            </div>
            <div className="mono" style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
              Watchers: {settings?.gemini_flash_model} • Graders: {settings?.gemini_pro_model}
            </div>
          </div>

          <div className="stat-cell" style={{ padding: 16 }}>
            <div className="stat-cell-label">Cloud Video Storage (GCS + Direct Hudl Stream)</div>
            <div style={{ marginTop: 6, fontWeight: 700, fontSize: 15 }}>
              {settings?.gcs_enabled
                ? `Active — gs://${settings.gcs_bucket_name}`
                : 'Local Server Storage (2 GB AI Studio cap)'}
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--text-muted)', marginTop: 4 }}>
              {settings?.gcs_enabled
                ? 'Hudl export links stream straight to GCS; Vertex AI reads gs:// natively for full games & practice segments.'
                : 'Hudl export links still stream directly to your server. Enable USE_VERTEX_AI + GCS_BUCKET_NAME in .env to remove the 2 GB cap.'}
            </div>
          </div>

          <div className="stat-cell" style={{ padding: 16 }}>
            <div className="stat-cell-label">Google Workspace (Drive / Docs / Sheets / Gmail)</div>
            <div style={{ marginTop: 6, fontWeight: 700, fontSize: 15 }}>
              {settings?.google_connected ? 'Connected' : 'Not Connected (Local Text Mirrors Active)'}
            </div>
            <div style={{ marginTop: 10 }}>
              <button type="button" className="btn btn-dark btn-sm" onClick={connectGoogle}>
                <ExternalLink size={14} /> {settings?.google_connected ? 'Reconnect Google' : 'Connect Google Workspace'}
              </button>
            </div>
            {oauthError && <p style={{ color: 'var(--danger-text)', fontSize: 12.5, margin: '8px 0 0' }}>{oauthError}</p>}
          </div>

          <div className="stat-cell" style={{ padding: 16 }}>
            <div className="stat-cell-label">YouTube Stream Cookies (yt-dlp Bot Check)</div>
            <div style={{ marginTop: 6, fontWeight: 700, fontSize: 15 }}>
              {settings?.youtube_cookies_configured
                ? `Configured (${settings.youtube_cookies_count ?? 0} cookies loaded)`
                : 'Not Configured (Using Cookie-Free Fallback)'}
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--text-muted)', marginTop: 4 }}>
              Cloud server IPs often trigger YouTube&apos;s &ldquo;Sign in to confirm you&apos;re not a bot&rdquo; check. Export Netscape{' '}
              <code>cookies.txt</code> from a logged-in browser and paste or upload it here.
            </div>
            <div style={{ marginTop: 10, display: 'flex', flexDirection: 'column', gap: 8 }}>
              <input
                id="input-youtube-cookies-file"
                type="file"
                accept=".txt,text/plain"
                onChange={handleCookiesFileUpload}
                style={{ fontSize: 12 }}
              />
              <textarea
                id="textarea-youtube-cookies"
                className="input mono"
                rows={3}
                placeholder="# Netscape HTTP Cookie File&#10;.youtube.com&#9;TRUE&#9;/&#9;TRUE&#9;..."
                value={cookiesText}
                onChange={(e) => setCookiesText(e.target.value)}
                style={{ fontSize: 11.5, resize: 'vertical' }}
              />
              <div style={{ display: 'flex', gap: 8 }}>
                <button
                  id="btn-save-youtube-cookies"
                  type="button"
                  className="btn btn-dark btn-sm"
                  disabled={savingCookies || !cookiesText.trim()}
                  onClick={handleSaveCookies}
                >
                  {savingCookies ? 'Saving…' : 'Save Cookies'}
                </button>
                {settings?.youtube_cookies_configured && (
                  <button
                    id="btn-clear-youtube-cookies"
                    type="button"
                    className="btn btn-sm"
                    disabled={savingCookies}
                    onClick={handleClearCookies}
                  >
                    Clear
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      </section>
    </>
  );
}

export function SettingsView({ settings, players, activeTab, onChangeTab, onRefresh }: Props) {
  const [internalTab, setInternalTab] = useState<SettingsSubTab>('general');
  const subTab = activeTab ?? internalTab;

  function selectTab(next: SettingsSubTab) {
    setInternalTab(next);
    onChangeTab?.(next);
  }

  const settingsKey = settings
    ? `${settings.team_name}|${settings.coach_email}|${settings.drive_root_folder}|${settings.drive_game_folder}|${settings.drive_practice_folder}|${settings.email_provider}|${settings.auto_delete_video}|${settings.report_style}`
    : 'loading';

  return (
    <div>
      <div style={{ marginBottom: 18 }}>
        <div className="segmented" role="tablist" aria-label="Settings Categories">
          <button
            id="settings-tab-general"
            type="button"
            role="tab"
            aria-selected={subTab === 'general'}
            className={subTab === 'general' ? 'active' : ''}
            onClick={() => selectTab('general')}
          >
            <SettingsIcon size={15} /> Team &amp; Drive
          </button>
          <button
            id="settings-tab-roster"
            type="button"
            role="tab"
            aria-selected={subTab === 'roster'}
            className={subTab === 'roster' ? 'active' : ''}
            onClick={() => selectTab('roster')}
          >
            <Users size={15} /> Roster ({players.length})
          </button>
        </div>
      </div>

      {subTab === 'roster' ? (
        <RosterView players={players} onRefresh={onRefresh} />
      ) : (
        <GeneralSettingsForm key={settingsKey} settings={settings} onRefresh={onRefresh} />
      )}
    </div>
  );
}
