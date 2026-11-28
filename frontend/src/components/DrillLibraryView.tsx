import { useState } from 'react';
import { Edit3, Plus, Search, Trash2 } from 'lucide-react';
import { api } from '../api/client';
import type { CourtZone, DrillTemplate } from '../types';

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

  const [name, setName] = useState('');
  const [cat, setCat] = useState('Defense');
  const [segType, setSegType] = useState<'drill' | 'scrimmage'>('drill');
  const [courtZone, setCourtZone] = useState<CourtZone>('full');
  const [prompt, setPrompt] = useState('');
  const [saving, setSaving] = useState(false);

  const filtered = drills.filter((d) => {
    if (category !== 'All' && d.category !== category) return false;
    if (search.trim()) {
      const q = search.toLowerCase();
      return d.name.toLowerCase().includes(q) || d.default_prompt.toLowerCase().includes(q);
    }
    return true;
  });

  function startCreate() {
    setEditing(null);
    setCreating(true);
    setName('');
    setCat('Defense');
    setSegType('drill');
    setCourtZone('full');
    setPrompt('');
  }

  function startEdit(d: DrillTemplate) {
    setCreating(false);
    setEditing(d);
    setName(d.name);
    setCat(d.category);
    setSegType(d.segment_type);
    setCourtZone(d.default_court_zone);
    setPrompt(d.default_prompt);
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
          <p>Reusable practice &amp; scrimmage grading prompts. Refining a prompt automatically versions it.</p>
        </div>
        <button id="btn-new-drill" type="button" className="btn btn-primary" onClick={startCreate}>
          <Plus size={15} /> Add Drill Prompt
        </button>
      </div>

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
            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
              Used in {d.usage_count} {d.usage_count === 1 ? 'session' : 'sessions'}
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}
