import { useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Edit3,
  ExternalLink,
  PlayCircle,
  Plus,
  Search,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { api } from '../api/client';
import type { CourtZone, DrillEnhancementResult, DrillTemplate } from '../types';

const CATEGORIES = ['All', 'Defense', 'Offense', 'Transition', 'Shooting', 'Scrimmage', 'Special'];

interface Props {
  drills: DrillTemplate[];
  onRefresh: () => void;
}

export function DrillLibraryView({ drills, onRefresh }: Props) {
  const [category, setCategory] = useState('All');
  const [search, setSearch] = useState('');
  const [editing, setEditing] = useState<DrillTemplate | null>(null);
  const [creating, setCreating] = useState(false);

  // Manual create/edit state
  const [name, setName] = useState('');
  const [cat, setCat] = useState('Defense');
  const [segType, setSegType] = useState<'drill' | 'scrimmage'>('drill');
  const [courtZone, setCourtZone] = useState<CourtZone>('full');
  const [prompt, setPrompt] = useState('');
  const [saving, setSaving] = useState(false);

  // YouTube Learning Studio state
  const [ytTarget, setYtTarget] = useState<DrillTemplate | 'new' | null>(null);
  const [ytUrl, setYtUrl] = useState('');
  const [ytStartTs, setYtStartTs] = useState('');
  const [ytEndTs, setYtEndTs] = useState('');
  const [ytFocus, setYtFocus] = useState('');
  const [ytCategory, setYtCategory] = useState('Defense');
  const [ytZone, setYtZone] = useState<CourtZone>('left_half');
  const [ytLoading, setYtLoading] = useState(false);
  const [ytError, setYtError] = useState('');
  const [ytResult, setYtResult] = useState<DrillEnhancementResult | null>(null);
  const [ytProposedName, setYtProposedName] = useState('');
  const [ytProposedPrompt, setYtProposedPrompt] = useState('');
  const [notice, setNotice] = useState('');

  const filtered = drills.filter((d) => {
    if (category !== 'All' && d.category !== category) return false;
    if (search.trim()) {
      const q = search.toLowerCase();
      return d.name.toLowerCase().includes(q) || d.default_prompt.toLowerCase().includes(q);
    }
    return true;
  });

  function startCreate() {
    setYtTarget(null);
    setEditing(null);
    setCreating(true);
    setName('');
    setCat('Defense');
    setSegType('drill');
    setCourtZone('full');
    setPrompt('');
  }

  function startEdit(d: DrillTemplate) {
    setYtTarget(null);
    setCreating(false);
    setEditing(d);
    setName(d.name);
    setCat(d.category);
    setSegType(d.segment_type);
    setCourtZone(d.default_court_zone);
    setPrompt(d.default_prompt);
  }

  function startYouTubeLearn(target: DrillTemplate | 'new') {
    setCreating(false);
    setEditing(null);
    setYtTarget(target);
    setYtUrl('');
    setYtStartTs('');
    setYtEndTs('');
    setYtFocus('');
    setYtError('');
    setYtResult(null);
    setYtCategory(target === 'new' ? 'Defense' : target.category);
    setYtZone(target === 'new' ? 'left_half' : target.default_court_zone);
    setYtProposedName(target === 'new' ? '' : target.name);
    setYtProposedPrompt(target === 'new' ? '' : target.default_prompt);
  }

  async function runYouTubeExtract() {
    if (!ytUrl.trim()) return;
    setYtError('');
    setYtLoading(true);
    try {
      const targetDrill = ytTarget && ytTarget !== 'new' ? ytTarget : null;
      const res = await api.learnDrillFromYoutube({
        youtube_url: ytUrl.trim(),
        drill_id: targetDrill?.id || null,
        drill_name: targetDrill?.name || '',
        existing_prompt: targetDrill?.default_prompt || '',
        start_ts: ytStartTs.trim(),
        end_ts: ytEndTs.trim(),
        focus_notes: ytFocus.trim(),
      });
      setYtResult(res);
      setYtProposedName(targetDrill ? targetDrill.name : res.suggested_drill_name);
      setYtProposedPrompt(res.enhanced_prompt);
    } catch (err) {
      setYtError(err instanceof Error ? err.message : 'Could not analyze YouTube video.');
    } finally {
      setYtLoading(false);
    }
  }

  async function applyYouTubeEnhancement() {
    if (!ytProposedName.trim() || !ytProposedPrompt.trim()) return;
    setSaving(true);
    setYtError('');
    try {
      const ref = {
        source_type: 'youtube',
        url: ytUrl.trim(),
        title: ytResult?.suggested_drill_name || ytProposedName.trim(),
        notes: ytFocus.trim() || ytResult?.video_summary || '',
      };
      if (ytTarget && ytTarget !== 'new') {
        await api.updateDrill(ytTarget.id, {
          default_prompt: ytProposedPrompt.trim(),
          append_reference: ref,
        });
        setNotice(`Enhanced "${ytTarget.name}" to v${ytTarget.version + 1} with YouTube coaching cues.`);
      } else {
        await api.createDrill({
          name: ytProposedName.trim(),
          category: ytCategory,
          segment_type: ytCategory === 'Scrimmage' ? 'scrimmage' : 'drill',
          default_court_zone: ytZone,
          default_prompt: ytProposedPrompt.trim(),
          source_references: [ref],
        });
        setNotice(`Created "${ytProposedName.trim()}" in Drill Library from YouTube video.`);
      }
      setYtTarget(null);
      setYtResult(null);
      onRefresh();
    } catch (err) {
      setYtError(err instanceof Error ? err.message : 'Failed saving enhanced drill.');
    } finally {
      setSaving(false);
    }
  }

  async function save() {
    if (!name.trim() || !prompt.trim()) return;
    setSaving(true);
    try {
      if (editing) {
        await api.updateDrill(editing.id, {
          name,
          category: cat,
          segment_type: segType,
          default_court_zone: courtZone,
          default_prompt: prompt,
        });
      } else {
        await api.createDrill({
          name,
          category: cat,
          segment_type: segType,
          default_court_zone: courtZone,
          default_prompt: prompt,
        });
      }
      setEditing(null);
      setCreating(false);
      onRefresh();
    } finally {
      setSaving(false);
    }
  }

  async function remove(id: string) {
    await api.deleteDrill(id);
    onRefresh();
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1>Drill Prompt Library</h1>
          <p>
            Reusable practice &amp; scrimmage grading prompts. Teach any drill directly from a public{' '}
            <strong>YouTube coaching video</strong> or refine prompts manually.
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button id="btn-new-drill-youtube" type="button" className="btn btn-dark" onClick={() => startYouTubeLearn('new')}>
            <PlayCircle size={15} /> New Drill from YouTube
          </button>
          <button id="btn-new-drill" type="button" className="btn btn-primary" onClick={startCreate}>
            <Plus size={15} /> Add Drill Prompt
          </button>
        </div>
      </div>

      {notice && (
        <div className="callout callout-success" style={{ marginBottom: 16 }}>
          <CheckCircle2 size={17} style={{ flexShrink: 0, marginTop: 2 }} />
          <span>{notice}</span>
        </div>
      )}

      {/* YouTube Learning Studio */}
      {ytTarget && (
        <section className="panel" style={{ marginBottom: 20 }}>
          <div className="panel-header">
            <div>
              <h2 className="panel-title">
                <PlayCircle size={17} style={{ verticalAlign: 'middle', marginRight: 7, color: 'var(--accent)' }} />
                {ytTarget === 'new'
                  ? 'Learn New Drill from YouTube Video'
                  : `Enhance "${ytTarget.name}" (v${ytTarget.version}) from YouTube`}
              </h2>
              <p className="panel-subtitle">
                Gemini watches &amp; listens directly to the public YouTube clinic and proposes observable coaching cues + an enhanced prompt for your review.
              </p>
            </div>
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setYtTarget(null)}>
              Close
            </button>
          </div>

          {ytError && (
            <div className="callout callout-danger" style={{ marginBottom: 14 }}>
              <AlertTriangle size={17} style={{ flexShrink: 0, marginTop: 2 }} />
              <span>{ytError}</span>
            </div>
          )}

          <div className="form-grid" style={{ marginBottom: 12 }}>
            <div className="field" style={{ gridColumn: 'span 2' }}>
              <label>Public YouTube URL</label>
              <input
                id="input-drill-yt-url"
                className="input"
                value={ytUrl}
                onChange={(e) => setYtUrl(e.target.value)}
                placeholder="https://www.youtube.com/watch?v=..."
              />
            </div>
            <div className="field">
              <label>Optional Start (MM:SS)</label>
              <input className="input mono" value={ytStartTs} onChange={(e) => setYtStartTs(e.target.value)} placeholder="00:00" />
            </div>
            <div className="field">
              <label>Optional End (MM:SS)</label>
              <input className="input mono" value={ytEndTs} onChange={(e) => setYtEndTs(e.target.value)} placeholder="08:30" />
            </div>
          </div>

          <div className="field" style={{ marginBottom: 14 }}>
            <label>What should the agent focus on from this video? (Optional)</label>
            <input
              className="input"
              value={ytFocus}
              onChange={(e) => setYtFocus(e.target.value)}
              placeholder="e.g., Extract the closeout footwork, weak-side stunt rules, and verbal cues he teaches."
            />
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: ytResult ? 18 : 0 }}>
            <button
              id="btn-extract-yt-drill"
              type="button"
              className="btn btn-primary"
              disabled={ytLoading || !ytUrl.trim()}
              onClick={runYouTubeExtract}
            >
              <Sparkles size={15} /> {ytLoading ? 'Watching & Listening to YouTube…' : 'Watch Video & Extract Cues'}
            </button>
          </div>

          {ytResult && (
            <div style={{ borderTop: '1px solid var(--border-subtle)', paddingTop: 18 }}>
              <p style={{ margin: '0 0 14px', fontSize: 14, color: 'var(--text-secondary)' }}>
                <strong>Video Summary:</strong> {ytResult.video_summary}
              </p>

              {ytResult.teaching_cues.length > 0 && (
                <div style={{ marginBottom: 14 }}>
                  <div style={{ fontSize: 12, fontWeight: 700, textTransform: 'uppercase', color: 'var(--text-muted)', marginBottom: 6 }}>
                    Extracted Teaching Cues
                  </div>
                  <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13.5 }}>
                    {ytResult.teaching_cues.map((c, i) => (
                      <li key={i} style={{ marginBottom: 5 }}>
                        <span className="ts-chip">{c.timestamp}</span>
                        <strong>{c.cue}</strong> — <span style={{ color: 'var(--text-secondary)' }}>{c.why_it_matters}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              <div className="form-grid" style={{ marginBottom: 14 }}>
                <div className="stat-cell" style={{ padding: 12 }}>
                  <div className="stat-cell-label" style={{ color: 'var(--grade-a-text)' }}>A-Grade Indicators</div>
                  <ul style={{ margin: '6px 0 0', paddingLeft: 16, fontSize: 13 }}>
                    {ytResult.a_grade_indicators.map((x, i) => <li key={i}>{x}</li>)}
                  </ul>
                </div>
                <div className="stat-cell" style={{ padding: 12 }}>
                  <div className="stat-cell-label" style={{ color: 'var(--danger-text)' }}>Red-Flag Breakdowns</div>
                  <ul style={{ margin: '6px 0 0', paddingLeft: 16, fontSize: 13 }}>
                    {ytResult.red_flag_breakdowns.map((x, i) => <li key={i}>{x}</li>)}
                  </ul>
                </div>
              </div>

              {ytTarget === 'new' && (
                <div className="form-grid" style={{ marginBottom: 12 }}>
                  <div className="field">
                    <label>Drill Name</label>
                    <input className="input" value={ytProposedName} onChange={(e) => setYtProposedName(e.target.value)} />
                  </div>
                  <div className="field">
                    <label>Category</label>
                    <select className="select" value={ytCategory} onChange={(e) => setYtCategory(e.target.value)}>
                      {CATEGORIES.filter((c) => c !== 'All').map((c) => <option key={c} value={c}>{c}</option>)}
                    </select>
                  </div>
                  <div className="field">
                    <label>Camera Crop</label>
                    <select className="select" value={ytZone} onChange={(e) => setYtZone(e.target.value as CourtZone)}>
                      <option value="full">Full Court</option>
                      <option value="left_half">Left Half (2x Zoom)</option>
                      <option value="right_half">Right Half (2x Zoom)</option>
                    </select>
                  </div>
                </div>
              )}

              <div className="field" style={{ marginBottom: 14 }}>
                <label>Proposed Enhanced Prompt (review &amp; edit before saving)</label>
                <textarea
                  className="textarea"
                  style={{ minHeight: 120 }}
                  value={ytProposedPrompt}
                  onChange={(e) => setYtProposedPrompt(e.target.value)}
                />
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <button type="button" className="btn btn-secondary" onClick={() => setYtTarget(null)}>
                  Discard
                </button>
                <button
                  id="btn-apply-yt-drill"
                  type="button"
                  className="btn btn-dark"
                  disabled={saving || !ytProposedPrompt.trim()}
                  onClick={applyYouTubeEnhancement}
                >
                  <CheckCircle2 size={15} />{' '}
                  {saving
                    ? 'Saving…'
                    : ytTarget === 'new'
                      ? 'Save New Drill to Library'
                      : `Apply & Save as v${ytTarget.version + 1}`}
                </button>
              </div>
            </div>
          )}
        </section>
      )}

      {(creating || editing) && (
        <section className="panel" style={{ marginBottom: 20 }}>
          <div className="panel-header">
            <h2 className="panel-title">{editing ? `Refine "${editing.name}" (v${editing.version})` : 'New Library Drill'}</h2>
          </div>
          <div className="form-grid" style={{ marginBottom: 14 }}>
            <div className="field">
              <label>Drill Name</label>
              <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g., 5-Out Motion Breakdown" />
            </div>
            <div className="field">
              <label>Category</label>
              <select className="select" value={cat} onChange={(e) => setCat(e.target.value)}>
                {CATEGORIES.filter((c) => c !== 'All').map((c) => (
                  <option key={c} value={c}>{c}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label>Mode</label>
              <select className="select" value={segType} onChange={(e) => setSegType(e.target.value as 'drill' | 'scrimmage')}>
                <option value="drill">Drill</option>
                <option value="scrimmage">Scrimmage (Game Simulation)</option>
              </select>
            </div>
            <div className="field">
              <label>Default Camera Crop</label>
              <select className="select" value={courtZone} onChange={(e) => setCourtZone(e.target.value as CourtZone)}>
                <option value="full">Full Court</option>
                <option value="left_half">Left Half (2x Zoom)</option>
                <option value="right_half">Right Half (2x Zoom)</option>
              </select>
            </div>
          </div>
          <div className="field" style={{ marginBottom: 14 }}>
            <label>Grading Prompt (What the Agent Swarm Looks For)</label>
            <textarea
              className="textarea"
              style={{ minHeight: 110 }}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="Specify exact technical cues, defensive habits, effort expectations, and failure triggers..."
            />
          </div>
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
            <button type="button" className="btn btn-secondary" onClick={() => { setCreating(false); setEditing(null); }}>
              Cancel
            </button>
            <button type="button" className="btn btn-primary" disabled={saving || !name.trim() || !prompt.trim()} onClick={save}>
              {saving ? 'Saving…' : editing ? 'Save Refinement' : 'Create Drill'}
            </button>
          </div>
        </section>
      )}

      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, marginBottom: 16, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          {CATEGORIES.map((c) => (
            <button
              key={c}
              type="button"
              className={`btn btn-sm ${category === c ? 'btn-dark' : 'btn-secondary'}`}
              onClick={() => setCategory(c)}
            >
              {c}
            </button>
          ))}
        </div>
        <div style={{ position: 'relative', minWidth: 240 }}>
          <Search size={15} style={{ position: 'absolute', left: 10, top: 11, color: 'var(--text-muted)' }} />
          <input
            className="input"
            style={{ paddingLeft: 32 }}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search prompts…"
          />
        </div>
      </div>

      <div className="drill-grid">
        {filtered.map((d) => (
          <article className="drill-card" key={d.id}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
              <div>
                <div style={{ display: 'flex', gap: 6, marginBottom: 6, flexWrap: 'wrap' }}>
                  <span className="tag tag-accent">{d.category}</span>
                  <span className="tag mono">v{d.version}</span>
                  <span className="tag">{d.default_court_zone.replace('_', ' ')}</span>
                </div>
                <h2 style={{ margin: 0, fontSize: 16, fontWeight: 700 }}>{d.name}</h2>
              </div>
              <div style={{ display: 'flex', gap: 4 }}>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => startYouTubeLearn(d)}
                  title="Enhance this drill prompt from a YouTube coaching video"
                  aria-label={`Learn from YouTube for ${d.name}`}
                >
                  <PlayCircle size={15} />
                </button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => startEdit(d)} aria-label={`Edit ${d.name}`}>
                  <Edit3 size={14} />
                </button>
                <button type="button" className="btn btn-danger-ghost btn-sm" onClick={() => remove(d.id)} aria-label={`Delete ${d.name}`}>
                  <Trash2 size={14} />
                </button>
              </div>
            </div>
            <p style={{ margin: 0, fontSize: 13.5, color: 'var(--text-secondary)', flex: 1 }}>
              {d.default_prompt}
            </p>

            {d.source_references_json && d.source_references_json.length > 0 && (
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {d.source_references_json.map((ref, idx) => (
                  <a
                    key={idx}
                    href={ref.url}
                    target="_blank"
                    rel="noreferrer"
                    className="tag"
                    style={{ textDecoration: 'none' }}
                  >
                    <PlayCircle size={12} /> Source {idx + 1} <ExternalLink size={11} />
                  </a>
                ))}
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, color: 'var(--text-muted)' }}>
              <span>Used in {d.usage_count} {d.usage_count === 1 ? 'session' : 'sessions'}</span>
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => startYouTubeLearn(d)}>
                <PlayCircle size={13} /> Learn from YouTube
              </button>
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}
