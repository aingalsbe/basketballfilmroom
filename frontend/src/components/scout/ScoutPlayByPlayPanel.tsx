import { useMemo, useState } from 'react';
import { Download, Edit3, Play, Plus, Save, Search, Trash2, X } from 'lucide-react';
import type {
  OpponentScoutEvent,
  ScoutEventPeriod,
  ScoutEventType,
  ScoutPlayContext,
  ScoutShotZone,
  TeamSide,
} from '../../types';
import { EVENT_LABELS, PLAY_CONTEXT_LABELS, SHOT_ZONE_LABELS } from './scoutHelpers';

interface Props {
  scoutId: string;
  teamAName: string;
  teamBName: string;
  events: OpponentScoutEvent[];
  timeWindowFilter: { startSec: number; endSec: number; label: string } | null;
  onClearTimeWindow: () => void;
  onSaveEvents: (events: OpponentScoutEvent[]) => Promise<void>;
  onSeekTimestamp?: (ts: string) => void;
}

export function ScoutPlayByPlayPanel({
  scoutId,
  teamAName,
  teamBName,
  events,
  timeWindowFilter,
  onClearTimeWindow,
  onSaveEvents,
  onSeekTimestamp,
}: Props) {
  const [eventTeamFilter, setEventTeamFilter] = useState<'all' | TeamSide>('all');
  const [eventCatFilter, setEventCatFilter] = useState<'all' | '3pt' | '2pt' | 'ft' | 'reb' | 'tov_stl' | 'ast'>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [editMode, setEditMode] = useState(false);
  const [draftEvents, setDraftEvents] = useState<OpponentScoutEvent[]>(events);
  const [saving, setSaving] = useState(false);

  const filteredEvents = useMemo(() => {
    const src = editMode ? draftEvents : events;
    const q = searchQuery.trim().toLowerCase();
    return src
      .map((ev, origIdx) => ({ ev, origIdx }))
      .filter(({ ev }) => {
        if (timeWindowFilter && (ev.timestamp_sec < timeWindowFilter.startSec || ev.timestamp_sec > timeWindowFilter.endSec)) {
          return false;
        }
        if (eventTeamFilter !== 'all' && ev.team !== eventTeamFilter) return false;
        if (eventCatFilter === '3pt' && ev.event_type !== 'three_pt_make' && ev.event_type !== 'three_pt_miss') return false;
        if (eventCatFilter === '2pt' && ev.event_type !== 'two_pt_make' && ev.event_type !== 'two_pt_miss') return false;
        if (eventCatFilter === 'ft' && ev.event_type !== 'ft_make' && ev.event_type !== 'ft_miss') return false;
        if (eventCatFilter === 'reb' && ev.event_type !== 'offensive_rebound' && ev.event_type !== 'defensive_rebound') return false;
        if (eventCatFilter === 'tov_stl' && ev.event_type !== 'turnover' && ev.event_type !== 'steal') return false;
        if (eventCatFilter === 'ast' && ev.event_type !== 'assist') return false;
        if (q) {
          const hay = `${ev.timestamp} ${ev.period || ''} #${ev.player_jersey} ${ev.description} ${EVENT_LABELS[ev.event_type] || ''} ${ev.shot_zone || ''} ${ev.play_context || ''}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
  }, [editMode, draftEvents, events, eventTeamFilter, eventCatFilter, timeWindowFilter, searchQuery]);

  function enterEditMode() {
    setDraftEvents(events);
    setEditMode(true);
  }

  function addManualEvent() {
    setDraftEvents((prev) => [
      ...prev,
      {
        timestamp: timeWindowFilter ? timeWindowFilter.label.split('–')[0] || '00:00' : '00:00',
        timestamp_sec: timeWindowFilter ? timeWindowFilter.startSec : 0,
        team: 'team_a',
        event_type: 'two_pt_make',
        player_jersey: '',
        jersey_color_seen: '',
        period: '',
        shot_zone: '',
        play_context: '',
        confidence: 'high',
        description: 'Manual coach entry',
      },
    ]);
  }

  async function handleSave() {
    setSaving(true);
    try {
      await onSaveEvents(draftEvents);
      setEditMode(false);
    } finally {
      setSaving(false);
    }
  }

  return (
    <section id="scout-play-by-play" className="panel">
      <div className="panel-header">
        <div>
          <h2 className="panel-title">Charted Play-by-Play Log ({filteredEvents.length})</h2>
          <p className="panel-subtitle">
            Verify any shot, jersey #, or tactical tag — saving recalculates General Stats, Four Factors, Player Box Score, and Quarter Splits immediately.
          </p>
        </div>
        <div className="page-actions no-print">
          {!editMode ? (
            <>
              <a
                href={`/api/opponent-scouts/${scoutId}/export-play-by-play-csv`}
                className="btn btn-secondary btn-sm"
                download
              >
                <Download size={14} /> Export Play-by-Play CSV
              </a>
              <button type="button" className="btn btn-secondary btn-sm" onClick={enterEditMode}>
                <Edit3 size={14} /> Edit / Verify Stats
              </button>
            </>
          ) : (
            <>
              <button type="button" className="btn btn-secondary btn-sm" onClick={addManualEvent}>
                <Plus size={14} /> Add Play
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                onClick={() => {
                  setDraftEvents(events);
                  setEditMode(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={handleSave}
                disabled={saving}
              >
                <Save size={14} /> {saving ? 'Recalculating…' : 'Save & Recalculate'}
              </button>
            </>
          )}
        </div>
      </div>

      {/* Filter & Search Bar */}
      <div className="filter-bar no-print">
        <div className="search-input-wrap">
          <Search size={14} />
          <input
            className="input"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Filter by #jersey, quarter, time, or play…"
            aria-label="Filter play-by-play events"
          />
        </div>

        <div className="page-actions">
          <select
            className="select"
            style={{ width: 'auto', minWidth: 145 }}
            value={eventTeamFilter}
            onChange={(e) => setEventTeamFilter(e.target.value as 'all' | TeamSide)}
            aria-label="Filter by team"
          >
            <option value="all">Both Teams</option>
            <option value="team_a">{teamAName}</option>
            <option value="team_b">{teamBName}</option>
          </select>

          <select
            className="select"
            style={{ width: 'auto', minWidth: 145 }}
            value={eventCatFilter}
            onChange={(e) => setEventCatFilter(e.target.value as typeof eventCatFilter)}
            aria-label="Filter by stat category"
          >
            <option value="all">All Stat Events</option>
            <option value="3pt">3PT Attempts</option>
            <option value="2pt">2PT Attempts</option>
            <option value="ft">Free Throws</option>
            <option value="reb">Rebounds</option>
            <option value="tov_stl">Turnovers &amp; Steals</option>
            <option value="ast">Assists</option>
          </select>

          {timeWindowFilter && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={onClearTimeWindow}
              title="Clear time window filter"
            >
              Window: {timeWindowFilter.label} <X size={13} />
            </button>
          )}
        </div>
      </div>

      {filteredEvents.length === 0 ? (
        <div className="empty-state" style={{ padding: '24px 12px' }}>
          <p style={{ margin: 0 }}>No play-by-play events match the active filters.</p>
        </div>
      ) : (
        <div className="table-wrap">
          <table className="data-table sticky-col">
            <thead>
              <tr>
                <th>Time</th>
                <th>Qtr</th>
                <th>Team</th>
                <th>Event</th>
                <th>Jersey #</th>
                <th>Tags &amp; Description</th>
                {editMode && <th style={{ width: 48 }} />}
              </tr>
            </thead>
            <tbody>
              {filteredEvents.map(({ ev, origIdx }) => (
                <tr key={`${ev.timestamp}-${origIdx}`}>
                  <td>
                    {editMode ? (
                      <input
                        className="input mono"
                        style={{ width: 78, padding: '5px 8px' }}
                        value={ev.timestamp}
                        onChange={(e) =>
                          setDraftEvents((prev) =>
                            prev.map((item, idx) => (idx === origIdx ? { ...item, timestamp: e.target.value } : item)),
                          )
                        }
                      />
                    ) : onSeekTimestamp ? (
                      <button
                        type="button"
                        className="ts-chip"
                        style={{ cursor: 'pointer', border: 'none', display: 'inline-flex', alignItems: 'center', gap: 4 }}
                        title="Jump to this moment on film"
                        onClick={() => onSeekTimestamp(ev.timestamp)}
                      >
                        <Play size={10} /> {ev.timestamp}
                      </button>
                    ) : (
                      <span className="ts-chip">{ev.timestamp}</span>
                    )}
                  </td>
                  <td className="mono">
                    {editMode ? (
                      <select
                        className="select"
                        style={{ padding: '5px 6px', width: 68 }}
                        value={ev.period || ''}
                        onChange={(e) =>
                          setDraftEvents((prev) =>
                            prev.map((item, idx) =>
                              idx === origIdx ? { ...item, period: e.target.value as ScoutEventPeriod } : item,
                            ),
                          )
                        }
                      >
                        <option value="">—</option>
                        <option value="Q1">Q1</option>
                        <option value="Q2">Q2</option>
                        <option value="Q3">Q3</option>
                        <option value="Q4">Q4</option>
                        <option value="OT">OT</option>
                      </select>
                    ) : ev.period ? (
                      <span className="tag mono">{ev.period}</span>
                    ) : (
                      <span style={{ color: 'var(--text-muted)' }}>—</span>
                    )}
                  </td>
                  <td>
                    {editMode ? (
                      <select
                        className="select"
                        style={{ padding: '5px 8px', minWidth: 130 }}
                        value={ev.team}
                        onChange={(e) =>
                          setDraftEvents((prev) =>
                            prev.map((item, idx) => (idx === origIdx ? { ...item, team: e.target.value as TeamSide } : item)),
                          )
                        }
                      >
                        <option value="team_a">{teamAName}</option>
                        <option value="team_b">{teamBName}</option>
                      </select>
                    ) : (
                      <strong>{ev.team === 'team_a' ? teamAName : teamBName}</strong>
                    )}
                  </td>
                  <td>
                    {editMode ? (
                      <select
                        className="select"
                        style={{ padding: '5px 8px', minWidth: 130 }}
                        value={ev.event_type}
                        onChange={(e) =>
                          setDraftEvents((prev) =>
                            prev.map((item, idx) =>
                              idx === origIdx ? { ...item, event_type: e.target.value as ScoutEventType } : item,
                            ),
                          )
                        }
                      >
                        {Object.entries(EVENT_LABELS).map(([k, lbl]) => (
                          <option key={k} value={k}>
                            {lbl}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span className={`tag ${ev.event_type === 'three_pt_make' ? 'tag-accent' : ''}`}>
                        {EVENT_LABELS[ev.event_type] || ev.event_type}
                      </span>
                    )}
                  </td>
                  <td className="mono">
                    {editMode ? (
                      <input
                        className="input mono"
                        style={{ width: 68, padding: '5px 8px' }}
                        value={ev.player_jersey}
                        placeholder="#"
                        onChange={(e) =>
                          setDraftEvents((prev) =>
                            prev.map((item, idx) => (idx === origIdx ? { ...item, player_jersey: e.target.value } : item)),
                          )
                        }
                      />
                    ) : ev.player_jersey ? (
                      <strong>#{ev.player_jersey}</strong>
                    ) : (
                      <span style={{ color: 'var(--text-muted)' }}>—</span>
                    )}
                  </td>
                  <td style={{ color: 'var(--text-secondary)' }}>
                    {editMode ? (
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                        <select
                          className="select"
                          style={{ padding: '5px 6px', width: 112 }}
                          value={ev.shot_zone || ''}
                          onChange={(e) =>
                            setDraftEvents((prev) =>
                              prev.map((item, idx) =>
                                idx === origIdx ? { ...item, shot_zone: e.target.value as ScoutShotZone } : item,
                              ),
                            )
                          }
                        >
                          <option value="">Zone…</option>
                          <option value="rim_paint">Rim/Paint</option>
                          <option value="mid_range">Mid-Range</option>
                          <option value="three_pt">3PT Arc</option>
                        </select>
                        <select
                          className="select"
                          style={{ padding: '5px 6px', width: 118 }}
                          value={ev.play_context || ''}
                          onChange={(e) =>
                            setDraftEvents((prev) =>
                              prev.map((item, idx) =>
                                idx === origIdx ? { ...item, play_context: e.target.value as ScoutPlayContext } : item,
                              ),
                            )
                          }
                        >
                          <option value="">Context…</option>
                          <option value="transition">Transition</option>
                          <option value="half_court">Half-Court</option>
                          <option value="second_chance">2nd Chance</option>
                          <option value="blob_slob">BLOB/SLOB</option>
                          <option value="press_break">Press Break</option>
                        </select>
                        <input
                          className="input"
                          style={{ padding: '5px 8px', flex: '1 1 180px' }}
                          value={ev.description}
                          onChange={(e) =>
                            setDraftEvents((prev) =>
                              prev.map((item, idx) => (idx === origIdx ? { ...item, description: e.target.value } : item)),
                            )
                          }
                        />
                      </div>
                    ) : (
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        {ev.shot_zone && SHOT_ZONE_LABELS[ev.shot_zone] && (
                          <span className="tag" style={{ fontSize: 11 }}>
                            {SHOT_ZONE_LABELS[ev.shot_zone]}
                          </span>
                        )}
                        {ev.play_context && PLAY_CONTEXT_LABELS[ev.play_context] && (
                          <span className="tag" style={{ fontSize: 11 }}>
                            {PLAY_CONTEXT_LABELS[ev.play_context]}
                          </span>
                        )}
                        <span>{ev.description || '—'}</span>
                      </div>
                    )}
                  </td>
                  {editMode && (
                    <td>
                      <button
                        type="button"
                        className="btn btn-ghost btn-icon"
                        onClick={() => setDraftEvents((prev) => prev.filter((_, idx) => idx !== origIdx))}
                        aria-label="Remove play"
                      >
                        <Trash2 size={14} color="var(--danger-text)" />
                      </button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
