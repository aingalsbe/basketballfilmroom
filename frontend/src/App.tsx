import { useCallback, useEffect, useState } from 'react';
import {
  BookMarked,
  BookOpen,
  ChevronRight,
  Clapperboard,
  Crosshair,
  Film,
  Plus,
  Settings,
  Trash2,
  Users,
} from 'lucide-react';
import { api } from './api/client';
import { DrillLibraryView } from './components/DrillLibraryView';
import { NewSessionView } from './components/NewSessionView';
import { OpponentScoutView } from './components/OpponentScoutView';
import { PlaybookView } from './components/PlaybookView';
import { RosterView } from './components/RosterView';
import { SessionDetailView } from './components/SessionDetailView';
import { SettingsView } from './components/SettingsView';
import { gradeClass } from './types';
import type {
  AppSettings,
  DrillTemplate,
  OpponentScoutListItem,
  PlaybookEntry,
  Player,
  SessionListItem,
} from './types';

type Route = 'sessions' | 'new' | 'scout' | 'drills' | 'playbook' | 'roster' | 'settings';

export function App() {
  const [route, setRoute] = useState<Route>('new');
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);

  const [sessions, setSessions] = useState<SessionListItem[]>([]);
  const [opponentScouts, setOpponentScouts] = useState<OpponentScoutListItem[]>([]);
  const [drills, setDrills] = useState<DrillTemplate[]>([]);
  const [playbookEntries, setPlaybookEntries] = useState<PlaybookEntry[]>([]);
  const [players, setPlayers] = useState<Player[]>([]);
  const [settings, setSettings] = useState<AppSettings | null>(null);

  const refreshAll = useCallback(async () => {
    try {
      const [sess, scouts, dr, pb, pl, cfg] = await Promise.all([
        api.listSessions(),
        api.listOpponentScouts(),
        api.listDrills(),
        api.listPlaybook(),
        api.listRoster(),
        api.getSettings(),
      ]);
      setSessions(sess);
      setOpponentScouts(scouts);
      setDrills(dr);
      setPlaybookEntries(pb);
      setPlayers(pl);
      setSettings(cfg);
    } catch {
      // Backend might still be starting up
    }
  }, []);

  useEffect(() => {
    refreshAll();
  }, [refreshAll]);

  function openSession(id: string) {
    setActiveSessionId(id);
    setRoute('sessions');
    refreshAll();
  }

  async function handleDeleteSession(e: React.MouseEvent, id: string) {
    e.stopPropagation();
    await api.deleteSession(id);
    refreshAll();
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-inner">
          <button
            type="button"
            className="brand"
            onClick={() => {
              setActiveSessionId(null);
              setRoute('sessions');
            }}
          >
            <span className="brand-mark" aria-hidden="true">
              <Clapperboard size={18} />
            </span>
            <span>
              <span className="brand-title">CourtIQ</span>
              <span className="brand-sub">{settings?.team_name || 'Basketball Film Room'}</span>
            </span>
          </button>

          <nav className="nav-tabs" aria-label="Primary Navigation">
            <button
              id="nav-new-session"
              type="button"
              className={`nav-tab ${route === 'new' ? 'active' : ''}`}
              onClick={() => {
                setActiveSessionId(null);
                setRoute('new');
              }}
            >
              <Plus size={15} /> New Analysis
            </button>
            <button
              id="nav-sessions"
              type="button"
              className={`nav-tab ${route === 'sessions' ? 'active' : ''}`}
              onClick={() => {
                setActiveSessionId(null);
                setRoute('sessions');
                refreshAll();
              }}
            >
              <Film size={15} /> Film Sessions ({sessions.length})
            </button>
            <button
              id="nav-opponent-scout"
              type="button"
              className={`nav-tab ${route === 'scout' ? 'active' : ''}`}
              onClick={() => {
                setActiveSessionId(null);
                setRoute('scout');
                refreshAll();
              }}
            >
              <Crosshair size={15} /> Opponent Scout ({opponentScouts.length})
            </button>
            <button
              id="nav-drills"
              type="button"
              className={`nav-tab ${route === 'drills' ? 'active' : ''}`}
              onClick={() => {
                setActiveSessionId(null);
                setRoute('drills');
              }}
            >
              <BookOpen size={15} /> Drill Library ({drills.length})
            </button>
            <button
              id="nav-playbook"
              type="button"
              className={`nav-tab ${route === 'playbook' ? 'active' : ''}`}
              onClick={() => {
                setActiveSessionId(null);
                setRoute('playbook');
              }}
            >
              <BookMarked size={15} /> Playbook ({playbookEntries.length})
            </button>
            <button
              id="nav-roster"
              type="button"
              className={`nav-tab ${route === 'roster' ? 'active' : ''}`}
              onClick={() => {
                setActiveSessionId(null);
                setRoute('roster');
              }}
            >
              <Users size={15} /> Roster ({players.length})
            </button>
            <button
              id="nav-settings"
              type="button"
              className={`nav-tab ${route === 'settings' ? 'active' : ''}`}
              onClick={() => {
                setActiveSessionId(null);
                setRoute('settings');
              }}
            >
              <Settings size={15} /> Settings
            </button>
          </nav>

          <span className={`mode-indicator ${settings?.gemini_configured ? 'live' : ''}`}>
            {settings?.gemini_configured ? 'Gemini Live' : 'Demo Mode'}
          </span>
        </div>
      </header>

      <main className="main-container">
        {route === 'new' && (
          <NewSessionView
            drills={drills}
            settings={settings}
            activePlayerCount={players.filter((p) => p.active).length || 12}
            onSessionLaunched={openSession}
            onDrillsUpdated={refreshAll}
          />
        )}

        {route === 'sessions' && activeSessionId && (
          <SessionDetailView
            sessionId={activeSessionId}
            settings={settings}
            onBack={() => {
              setActiveSessionId(null);
              refreshAll();
            }}
          />
        )}

        {route === 'sessions' && !activeSessionId && (
          <div>
            <div className="page-header">
              <div>
                <h1>Film Sessions &amp; Report Cards</h1>
                <p>Review Head Coach Summaries, add personal Coach's Notes, and publish Google Docs to Drive.</p>
              </div>
              <button type="button" className="btn btn-primary" onClick={() => setRoute('new')}>
                <Plus size={15} /> New Film Analysis
              </button>
            </div>

            {sessions.length === 0 ? (
              <section className="panel" style={{ textAlign: 'center', padding: '44px 24px' }}>
                <h2 className="panel-title" style={{ marginBottom: 6 }}>No Film Sessions Yet</h2>
                <p style={{ color: 'var(--text-secondary)', margin: '0 auto 18px', maxWidth: 460 }}>
                  Start with a Practice film (enter drill time slots like 01:30–15:30) or upload Game film alongside{' '}
                  <span className="mono">GameStats.csv</span>.
                </p>
                <button type="button" className="btn btn-primary" onClick={() => setRoute('new')}>
                  <Plus size={15} /> Start First Analysis
                </button>
              </section>
            ) : (
              <div className="session-list">
                {sessions.map((s) => (
                  <div
                    key={s.id}
                    className="session-item"
                    role="button"
                    tabIndex={0}
                    onClick={() => openSession(s.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') openSession(s.id);
                    }}
                  >
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4, flexWrap: 'wrap' }}>
                        <span className="tag tag-accent">{s.session_type.toUpperCase()}</span>
                        <span className="tag mono">{s.session_date}</span>
                        <span className="tag">{s.status}</span>
                        {s.drive_folder_url && <span className="tag">Published to Drive</span>}
                      </div>
                      <div style={{ fontSize: 16, fontWeight: 700 }}>{s.title}</div>
                    </div>

                    <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                      {s.overall_team_grade && (
                        <span className={`grade-badge ${gradeClass(s.overall_team_grade)}`}>
                          {s.overall_team_grade}
                        </span>
                      )}
                      <button
                        type="button"
                        className="btn btn-danger-ghost btn-sm"
                        aria-label={`Delete ${s.title}`}
                        onClick={(e) => handleDeleteSession(e, s.id)}
                      >
                        <Trash2 size={14} />
                      </button>
                      <ChevronRight size={18} color="var(--text-muted)" />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {route === 'scout' && (
          <OpponentScoutView scouts={opponentScouts} settings={settings} onRefresh={refreshAll} />
        )}
        {route === 'drills' && <DrillLibraryView drills={drills} onRefresh={refreshAll} />}
        {route === 'playbook' && <PlaybookView entries={playbookEntries} onRefresh={refreshAll} />}
        {route === 'roster' && <RosterView players={players} onRefresh={refreshAll} />}
        {route === 'settings' && <SettingsView settings={settings} onRefresh={refreshAll} />}
      </main>
    </div>
  );
}

export default App;
