import { useState } from 'react';
import {
  AlertTriangle,
  BookMarked,
  CheckCircle2,
  ExternalLink,
  FileText,
  PlayCircle,
  Save,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react';
import { api } from '../api/client';
import type { PlaybookEntry } from '../types';

const PLAYBOOK_CATEGORIES = [
  'Defense',
  'Offense',
  'Press Break',
  'Transition',
  'Special Situations',
  'Philosophy',
];

interface Props {
  entries: PlaybookEntry[];
  onRefresh: () => void;
}

export function PlaybookView({ entries, onRefresh }: Props) {
  const [intakeTab, setIntakeTab] = useState<'doc' | 'youtube' | 'manual'>('doc');

  // Shared fields
  const [title, setTitle] = useState('');
  const [category, setCategory] = useState('Offense');
  const [focusNotes, setFocusNotes] = useState('');

  // PDF / Word doc upload
  const [docFile, setDocFile] = useState<File | null>(null);

  // YouTube
  const [ytUrl, setYtUrl] = useState('');
  const [ytStart, setYtStart] = useState('');
  const [ytEnd, setYtEnd] = useState('');

  // Manual
  const [manualSummary, setManualSummary] = useState('');
  const [manualRules, setManualRules] = useState('');

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // Inline grading rules edit per entry
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editRules, setEditRules] = useState('');

  async function handleDocUpload() {
    if (!docFile) return;
    setError('');
    setNotice('');
    setSubmitting(true);
    try {
      const created = await api.uploadPlaybookDoc(docFile, title.trim(), category, focusNotes.trim());
      setNotice(
        `Learned "${created.title}" from ${docFile.name}` +
          (created.diagram_count > 0 ? ` (${created.diagram_count} court diagram(s) analyzed).` : '.'),
      );
      setDocFile(null);
      setTitle('');
      setFocusNotes('');
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed extracting playbook document.');
    } finally {
      setSubmitting(false);
    }
  }

  async function handleYouTubeLearn() {
    if (!ytUrl.trim()) return;
    setError('');
    setNotice('');
    setSubmitting(true);
    try {
      const created = await api.learnPlaybookFromYoutube({
        youtube_url: ytUrl.trim(),
        title: title.trim(),
        category,
        start_ts: ytStart.trim(),
        end_ts: ytEnd.trim(),
        focus_notes: focusNotes.trim(),
      });
      setNotice(`Learned "${created.title}" from YouTube and activated it for all Swarm grading runs.`);
      setYtUrl('');
      setYtStart('');
      setYtEnd('');
      setTitle('');
      setFocusNotes('');
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed learning from YouTube video.');
    } finally {
      setSubmitting(false);
    }
  }

  async function handleManualSave() {
    if (!title.trim() || !manualRules.trim()) return;
    setError('');
    setNotice('');
    setSubmitting(true);
    try {
      const created = await api.createManualPlaybook({
        title: title.trim(),
        category,
        summary: manualSummary.trim(),
        grading_rules: manualRules.trim(),
      });
      setNotice(`Added "${created.title}" to Team Playbook.`);
      setTitle('');
      setManualSummary('');
      setManualRules('');
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed saving manual playbook entry.');
    } finally {
      setSubmitting(false);
    }
  }

  async function toggleActive(entry: PlaybookEntry) {
    await api.updatePlaybookEntry(entry.id, { active: !entry.active });
    onRefresh();
  }

  async function saveEditedRules(entryId: string) {
    await api.updatePlaybookEntry(entryId, { grading_rules: editRules });
    setEditingId(null);
    onRefresh();
  }

  const activeCount = entries.filter((e) => e.active).length;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Team Playbook Knowledge Base</h1>
          <p>
            Teach the Swarm <strong>your exact system</strong> from PDF or Word (<code>.docx</code>) playbooks with court
            diagrams, YouTube clinics, or coach rules. Active entries automatically guide every Game, Scrimmage, and Practice run.
          </p>
        </div>
        <span className="tag tag-accent">
          {activeCount} active {activeCount === 1 ? 'module' : 'modules'} teaching Swarm
        </span>
      </div>

      {error && (
        <div className="callout callout-danger" style={{ marginBottom: 16 }}>
          <AlertTriangle size={17} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{error}</span>
        </div>
      )}

      {notice && (
        <div className="callout callout-success" style={{ marginBottom: 16 }}>
          <CheckCircle2 size={17} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{notice}</span>
        </div>
      )}

      {/* Intake Panel */}
      <section className="panel" style={{ marginBottom: 22 }}>
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Add Playbook Knowledge</h2>
            <p className="panel-subtitle">Gemini extracts plays, spacing spots, court diagrams, terminology, and grading rules.</p>
          </div>
          <div className="segmented" role="tablist">
            <button
              id="tab-playbook-doc"
              type="button"
              className={intakeTab === 'doc' ? 'active' : ''}
              onClick={() => setIntakeTab('doc')}
            >
              <FileText size={14} /> PDF / Word (.docx)
            </button>
            <button
              id="tab-playbook-youtube"
              type="button"
              className={intakeTab === 'youtube' ? 'active' : ''}
              onClick={() => setIntakeTab('youtube')}
            >
              <PlayCircle size={14} /> YouTube Video
            </button>
            <button
              id="tab-playbook-manual"
              type="button"
              className={intakeTab === 'manual' ? 'active' : ''}
              onClick={() => setIntakeTab('manual')}
            >
              <BookMarked size={14} /> Manual Rules
            </button>
          </div>
        </div>

        <div className="form-grid" style={{ marginBottom: 14 }}>
          <div className="field">
            <label>Module Title {intakeTab !== 'manual' ? '(Optional — auto-named if blank)' : ''}</label>
            <input
              id="input-playbook-title"
              className="input"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g., Pack Line Defense Rules or 5-Out Motion Playbook"
            />
          </div>
          <div className="field">
            <label>Category</label>
            <select className="select" value={category} onChange={(e) => setCategory(e.target.value)}>
              {PLAYBOOK_CATEGORIES.map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
          </div>
        </div>

        {intakeTab === 'doc' && (
          <div>
            <div className="dropzone" style={{ marginBottom: 14 }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 14 }}>
                  {docFile ? docFile.name : 'Upload Playbook PDF or Word Document (.pdf / .docx)'}
                </div>
                <div style={{ fontSize: 12.5, color: 'var(--text-muted)', marginTop: 2 }}>
                  {docFile
                    ? `${(docFile.size / 1024).toFixed(1)} KB ready — Gemini inspects both wording AND embedded court diagrams.`
                    : 'Supports FastDraw / Hudl PDFs and Word (.docx) playbooks with embedded X/O diagrams and tables.'}
                </div>
              </div>
              <label className="btn btn-secondary" style={{ cursor: 'pointer' }}>
                <Upload size={15} /> {docFile ? 'Change File' : 'Choose PDF or .docx'}
                <input
                  id="input-playbook-file"
                  type="file"
                  accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                  style={{ display: 'none' }}
                  onChange={(e) => setDocFile(e.target.files?.[0] || null)}
                />
              </label>
            </div>
            <div className="field" style={{ marginBottom: 14 }}>
              <label>Coach Focus Notes (Optional)</label>
              <input
                className="input"
                value={focusNotes}
                onChange={(e) => setFocusNotes(e.target.value)}
                placeholder="e.g., Pay special attention to Horns sets, BLOB alignment, and screening angles."
              />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
              <button
                id="btn-upload-playbook-doc"
                type="button"
                className="btn btn-primary"
                disabled={submitting || !docFile}
                onClick={handleDocUpload}
              >
                <Sparkles size={15} /> {submitting ? 'Reading Diagrams & Wording…' : 'Analyze Playbook & Save'}
              </button>
            </div>
          </div>
        )}

        {intakeTab === 'youtube' && (
          <div>
            <div className="form-grid" style={{ marginBottom: 12 }}>
              <div className="field" style={{ gridColumn: 'span 2' }}>
                <label>Public YouTube URL</label>
                <input
                  id="input-playbook-yt-url"
                  className="input"
                  value={ytUrl}
                  onChange={(e) => setYtUrl(e.target.value)}
                  placeholder="https://www.youtube.com/watch?v=..."
                />
              </div>
              <div className="field">
                <label>Optional Start (MM:SS)</label>
                <input className="input mono" value={ytStart} onChange={(e) => setYtStart(e.target.value)} placeholder="00:00" />
              </div>
              <div className="field">
                <label>Optional End (MM:SS)</label>
                <input className="input mono" value={ytEnd} onChange={(e) => setYtEnd(e.target.value)} placeholder="15:00" />
              </div>
            </div>
            <div className="field" style={{ marginBottom: 14 }}>
              <label>What principles should the Swarm adopt from this video? (Optional)</label>
              <input
                className="input"
                value={focusNotes}
                onChange={(e) => setFocusNotes(e.target.value)}
                placeholder="e.g., Adopt his weak-side gap rules and 'jump to the ball' terminology."
              />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
              <button
                id="btn-learn-playbook-yt"
                type="button"
                className="btn btn-primary"
                disabled={submitting || !ytUrl.trim()}
                onClick={handleYouTubeLearn}
              >
                <Sparkles size={15} /> {submitting ? 'Watching & Learning…' : 'Learn from YouTube & Save'}
              </button>
            </div>
          </div>
        )}

        {intakeTab === 'manual' && (
          <div>
            <div className="field" style={{ marginBottom: 12 }}>
              <label>Short Overview (Optional)</label>
              <input
                className="input"
                value={manualSummary}
                onChange={(e) => setManualSummary(e.target.value)}
                placeholder="e.g., Core rules for our varsity half-court man-to-man defense."
              />
            </div>
            <div className="field" style={{ marginBottom: 14 }}>
              <label>System Grading Rules (injected into every film analysis)</label>
              <textarea
                className="textarea"
                style={{ minHeight: 110 }}
                value={manualRules}
                onChange={(e) => setManualRules(e.target.value)}
                placeholder="Write the exact rules, terminology, spacing expectations, and non-negotiables the Swarm should grade players on..."
              />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
              <button
                id="btn-save-manual-playbook"
                type="button"
                className="btn btn-primary"
                disabled={submitting || !title.trim() || !manualRules.trim()}
                onClick={handleManualSave}
              >
                <Save size={15} /> Save Playbook Rules
              </button>
            </div>
          </div>
        )}
      </section>

      {/* Saved Playbook Modules */}
      {entries.length === 0 ? (
        <section className="panel" style={{ textAlign: 'center', padding: '40px 20px' }}>
          <h2 className="panel-title" style={{ marginBottom: 6 }}>No Team Playbook Modules Yet</h2>
          <p style={{ color: 'var(--text-secondary)', margin: '0 auto', maxWidth: 480 }}>
            Upload your PDF or Word playbook (with court diagrams) or paste a YouTube clinic above so every Game and
            Practice grading pass knows your exact plays and coaching rules.
          </p>
        </section>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          {entries.map((entry) => (
            <article className="panel" key={entry.id} style={{ opacity: entry.active ? 1 : 0.65 }}>
              <div className="panel-header">
                <div>
                  <div style={{ display: 'flex', gap: 6, marginBottom: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                    <span className="tag tag-accent">{entry.category}</span>
                    <span className="tag mono">{entry.source_type.toUpperCase()}</span>
                    {entry.diagram_count > 0 && (
                      <span className="tag">
                        {entry.source_type === 'docx'
                          ? `${entry.diagram_count} diagram image(s) read`
                          : 'PDF visual diagrams read'}
                      </span>
                    )}
                    {entry.source_type === 'youtube' && entry.source_label && (
                      <a
                        href={entry.source_label}
                        target="_blank"
                        rel="noreferrer"
                        className="tag"
                        style={{ textDecoration: 'none' }}
                      >
                        <PlayCircle size={12} /> Watch Source <ExternalLink size={11} />
                      </a>
                    )}
                    {entry.source_type !== 'youtube' && entry.source_label && (
                      <span className="tag">{entry.source_label}</span>
                    )}
                  </div>
                  <h2 style={{ margin: 0, fontSize: 18, fontWeight: 700 }}>{entry.title}</h2>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13, fontWeight: 600, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={entry.active}
                      onChange={() => toggleActive(entry)}
                    />
                    {entry.active ? 'Active in Swarm' : 'Paused'}
                  </label>
                  <button
                    type="button"
                    className="btn btn-danger-ghost btn-sm"
                    aria-label={`Delete ${entry.title}`}
                    onClick={() => api.deletePlaybookEntry(entry.id).then(onRefresh)}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>

              {entry.summary && (
                <p style={{ margin: '0 0 14px', fontSize: 14, color: 'var(--text-secondary)' }}>{entry.summary}</p>
              )}

              {/* Swarm Grading Rules (editable inline) */}
              <div className="coach-notes-box" style={{ marginBottom: 14 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <strong style={{ fontSize: 13 }}>Active Swarm Grading Rules</strong>
                  {editingId !== entry.id ? (
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        setEditingId(entry.id);
                        setEditRules(entry.grading_rules);
                      }}
                    >
                      Edit Rules
                    </button>
                  ) : (
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={() => setEditingId(null)}>Cancel</button>
                      <button type="button" className="btn btn-dark btn-sm" onClick={() => saveEditedRules(entry.id)}>
                        <Save size={13} /> Save
                      </button>
                    </div>
                  )}
                </div>
                {editingId === entry.id ? (
                  <textarea
                    className="textarea"
                    style={{ minHeight: 96 }}
                    value={editRules}
                    onChange={(e) => setEditRules(e.target.value)}
                  />
                ) : (
                  <p style={{ margin: 0, fontSize: 13.5 }}>{entry.grading_rules}</p>
                )}
              </div>

              {entry.key_principles_json.length > 0 && (
                <div style={{ marginBottom: 12 }}>
                  <div style={{ fontSize: 11.5, fontWeight: 700, textTransform: 'uppercase', color: 'var(--text-muted)', marginBottom: 4 }}>
                    Key Principles &amp; Terminology
                  </div>
                  <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5 }}>
                    {entry.key_principles_json.map((p, i) => <li key={i} style={{ marginBottom: 3 }}>{p}</li>)}
                  </ul>
                </div>
              )}

              {(entry.a_grade_indicators_json.length > 0 || entry.red_flag_breakdowns_json.length > 0) && (
                <div className="form-grid">
                  {entry.a_grade_indicators_json.length > 0 && (
                    <div className="stat-cell" style={{ padding: 12 }}>
                      <div className="stat-cell-label" style={{ color: 'var(--grade-a-text)' }}>A-Grade Indicators</div>
                      <ul style={{ margin: '6px 0 0', paddingLeft: 16, fontSize: 13 }}>
                        {entry.a_grade_indicators_json.map((x, i) => <li key={i}>{x}</li>)}
                      </ul>
                    </div>
                  )}
                  {entry.red_flag_breakdowns_json.length > 0 && (
                    <div className="stat-cell" style={{ padding: 12 }}>
                      <div className="stat-cell-label" style={{ color: 'var(--danger-text)' }}>Penalize These Breakdowns</div>
                      <ul style={{ margin: '6px 0 0', paddingLeft: 16, fontSize: 13 }}>
                        {entry.red_flag_breakdowns_json.map((x, i) => <li key={i}>{x}</li>)}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </article>
          ))}
        </div>
      )}
    </div>
  );
}
