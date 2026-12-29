import { useMemo, useState } from 'react';
import { Lock, Plus, Save, Trash2 } from 'lucide-react';
import type { FocusTargetTeam, ScoutFocusTemplate } from '../../types';
import { ALWAYS_ON_STATS, CORE_3_FOCUSES } from './scoutHelpers';

export interface FocusPickerProps {
  templates: ScoutFocusTemplate[];
  selectedSlugs: string[];
  onChangeSelected: (slugs: string[]) => void;
  targetTeam: FocusTargetTeam;
  onChangeTargetTeam: (target: FocusTargetTeam) => void;
  teamAName: string;
  teamBName: string;
  customNotes: string;
  onChangeCustomNotes: (notes: string) => void;
  onCreateTemplate: (name: string, promptInstructions: string) => Promise<void>;
  onDeleteTemplate: (templateId: string, slug: string) => Promise<void>;
}

export function FocusPicker({
  templates,
  selectedSlugs,
  onChangeSelected,
  targetTeam,
  onChangeTargetTeam,
  teamAName,
  teamBName,
  customNotes,
  onChangeCustomNotes,
  onCreateTemplate,
  onDeleteTemplate,
}: FocusPickerProps) {
  const [showNewForm, setShowNewForm] = useState(false);
  const [newName, setNewName] = useState('');
  const [newPrompt, setNewPrompt] = useState('');
  const [savingNew, setSavingNew] = useState(false);

  const selectedSet = useMemo(() => new Set(selectedSlugs), [selectedSlugs]);

  function toggleSlug(slug: string) {
    if (selectedSet.has(slug)) {
      onChangeSelected(selectedSlugs.filter((s) => s !== slug));
    } else {
      onChangeSelected([...selectedSlugs, slug]);
    }
  }

  async function handleSaveCustomTemplate() {
    if (!newName.trim()) return;
    setSavingNew(true);
    try {
      await onCreateTemplate(newName.trim(), newPrompt.trim());
      setNewName('');
      setNewPrompt('');
      setShowNewForm(false);
    } finally {
      setSavingNew(false);
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* Always-On General Stats Banner */}
      <div
        style={{
          border: '1px solid var(--border-subtle)',
          borderLeft: '4px solid var(--hipfog-secondary)',
          borderRadius: 'var(--radius-md)',
          padding: '12px 15px',
          background: 'var(--bg-warm-tint)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
          <strong style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13.5 }}>
            <Lock size={14} color="var(--hipfog-secondary)" /> General Team Stats — Always Included (Both Teams)
          </strong>
          <span className="tag tag-accent">Default On</span>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
          {ALWAYS_ON_STATS.map((stat) => (
            <span key={stat} className="tag" style={{ background: 'var(--bg-surface)', border: '1px solid var(--border-subtle)' }}>
              {stat}
            </span>
          ))}
        </div>
      </div>

      {/* Target Team Scope + Quick Presets */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <span style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--text-secondary)' }}>Extra Focuses Target:</span>
          <div className="segmented" role="tablist" aria-label="Focus Target Team">
            <button
              type="button"
              className={targetTeam === 'both' ? 'active' : ''}
              onClick={() => onChangeTargetTeam('both')}
            >
              Both Teams
            </button>
            <button
              type="button"
              className={targetTeam === 'team_a' ? 'active' : ''}
              onClick={() => onChangeTargetTeam('team_a')}
            >
              {teamAName.trim() || 'Team A'}
            </button>
            <button
              type="button"
              className={targetTeam === 'team_b' ? 'active' : ''}
              onClick={() => onChangeTargetTeam('team_b')}
            >
              {teamBName.trim() || 'Team B'}
            </button>
          </div>
        </div>

        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => onChangeSelected(CORE_3_FOCUSES.filter((s) => templates.some((t) => t.slug === s)))}
          >
            Core 3
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => onChangeSelected(templates.map((t) => t.slug))}
          >
            Select All
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => onChangeSelected([])}
          >
            General Stats Only
          </button>
        </div>
      </div>

      {/* Selectable Focus Checkboxes Grid */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))',
          gap: 10,
        }}
      >
        {templates.map((tpl) => {
          const checked = selectedSet.has(tpl.slug);
          return (
            <label
              key={tpl.id}
              style={{
                display: 'flex',
                alignItems: 'flex-start',
                gap: 10,
                padding: '12px 13px',
                borderRadius: 'var(--radius-md)',
                border: checked ? '1.5px solid var(--hipfog-primary)' : '1px solid var(--border-subtle)',
                background: checked ? 'var(--accent-soft)' : 'var(--bg-canvas)',
                cursor: 'pointer',
                transition: 'border-color 140ms ease, background 140ms ease',
              }}
            >
              <input
                type="checkbox"
                checked={checked}
                onChange={() => toggleSlug(tpl.slug)}
                style={{ marginTop: 3, accentColor: 'var(--hipfog-primary)' }}
              />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                  <span style={{ fontWeight: 700, fontSize: 13.5, color: 'var(--text-primary)' }}>{tpl.name}</span>
                  {!tpl.is_builtin && (
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-sm"
                      style={{ padding: '2px 5px' }}
                      title="Delete saved custom focus"
                      onClick={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        void onDeleteTemplate(tpl.id, tpl.slug);
                      }}
                    >
                      <Trash2 size={13} />
                    </button>
                  )}
                </div>
                {tpl.description && (
                  <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 3, lineHeight: 1.4 }}>
                    {tpl.description}
                  </div>
                )}
                {!tpl.is_builtin && (
                  <span className="tag" style={{ marginTop: 5, fontSize: 10.5 }}>
                    Saved Custom Focus
                  </span>
                )}
              </div>
            </label>
          );
        })}
      </div>

      {/* Inline "+ New Saved Focus" Reusable Builder */}
      <div>
        {!showNewForm ? (
          <button
            id="btn-new-saved-focus"
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setShowNewForm(true)}
          >
            <Plus size={14} /> New Saved Focus (Reusable for Future Scouts)
          </button>
        ) : (
          <div
            style={{
              border: '1px solid var(--border-strong)',
              borderRadius: 'var(--radius-md)',
              padding: 14,
              background: 'var(--bg-canvas)',
              display: 'flex',
              flexDirection: 'column',
              gap: 10,
            }}
          >
            <div style={{ fontWeight: 700, fontSize: 13.5 }}>Save a Reusable Custom Scout Focus</div>
            <div className="form-grid">
              <div className="field">
                <label htmlFor="new-focus-name">Focus Name</label>
                <input
                  id="new-focus-name"
                  className="input"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="e.g., BLOB & SLOB Plays"
                />
              </div>
              <div className="field">
                <label htmlFor="new-focus-prompt">What Should the AI Watch For?</label>
                <input
                  id="new-focus-prompt"
                  className="input"
                  value={newPrompt}
                  onChange={(e) => setNewPrompt(e.target.value)}
                  placeholder="e.g., Chart baseline/sideline inbound formations, primary cutters, and who inbounds."
                />
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8 }}>
              <button
                id="btn-save-custom-focus"
                type="button"
                className="btn btn-dark btn-sm"
                disabled={savingNew || !newName.trim()}
                onClick={handleSaveCustomTemplate}
              >
                <Save size={14} /> {savingNew ? 'Saving…' : 'Save & Select Focus'}
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setShowNewForm(false)}>
                Cancel
              </button>
            </div>
          </div>
        )}
      </div>

      {/* General Free-Text Focus Notes Box */}
      <div className="field">
        <label htmlFor="scout-custom-focus-notes">Other Focuses / Specific Questions for This Game (Optional)</label>
        <textarea
          id="scout-custom-focus-notes"
          className="textarea"
          value={customNotes}
          onChange={(e) => onChangeCustomNotes(e.target.value)}
          placeholder="e.g., Watch how they guard high ball screens, whether #14 can finish with their left hand, and who handles the ball against full-court pressure..."
        />
      </div>
    </div>
  );
}
