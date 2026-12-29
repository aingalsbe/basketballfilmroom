import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  BarChart3,
  BookOpen,
  ChevronRight,
  Crosshair,
  ExternalLink,
  Film,
  Plus,
  Radio,
  Search,
  Settings,
  Trash2,
} from 'lucide-react';
import { api } from './api/client';
import { CoachingLibraryView } from './components/CoachingLibraryView';
import type { LibrarySubTab } from './components/CoachingLibraryView';
import { LiveGameView } from './components/LiveGameView';
import { NewSessionView } from './components/NewSessionView';
import { OpponentScoutView } from './components/OpponentScoutView';
import { SessionDetailView } from './components/SessionDetailView';
import { SettingsView } from './components/SettingsView';
import type { SettingsSubTab } from './components/SettingsView';
import { ConfirmDialog } from './components/ui/ConfirmDialog';
import { useToast } from './components/ui/toastContext';
import { gradeClass } from './types';
import type {
  AppSettings,
  DrillTemplate,
  LiveGameListItem,
  OpponentScoutListItem,
  PlaybookEntry,
  Player,
  SessionListItem,
} from './types';

const GAME_STATS_DASHBOARD_URL = 'https://datastudio.google.com/reporting/d510aa77-d7c1-4699-b6fb-f1d536934da4';
const CURRENT_YEAR = new Date().getFullYear();

type Route = 'sessions' | 'new' | 'scout' | 'live' | 'library' | 'settings';

interface ParsedLocation {
  route: Route;
  sessionId: string | null;
  scoutId: string | null;
  liveGameId: string | null;
  libraryTab: LibrarySubTab;
  settingsTab: SettingsSubTab;
}

function parseHashRoute(hash: string): ParsedLocation {
  const cleaned = hash.replace(/^#\/?/, '').trim();
  const parts = cleaned ? cleaned.split('/').filter(Boolean) : [];
  const head = parts[0] || '';

  if (head === 'sessions') {
    return {
      route: 'sessions',
      sessionId: parts[1] ? decodeURIComponent(parts[1]) : null,
      scoutId: null,
      liveGameId: null,
      libraryTab: 'drills',
      settingsTab: 'general',
    };
  }
  if (head === 'scouts' || head === 'scout') {
    return {
      route: 'scout',
      sessionId: null,
      scoutId: parts[1] ? decodeURIComponent(parts[1]) : null,
      liveGameId: null,
      libraryTab: 'drills',
      settingsTab: 'general',
    };
  }
  if (head === 'live' || head === 'live-games') {
    return {
      route: 'live',
      sessionId: null,
      scoutId: null,
      liveGameId: parts[1] ? decodeURIComponent(parts[1]) : null,
      libraryTab: 'drills',
      settingsTab: 'general',
    };
  }
  if (head === 'library' || head === 'drills' || head === 'playbook') {
    const sub: LibrarySubTab = head === 'playbook' || parts[1] === 'playbook' ? 'playbook' : 'drills';
    return {
      route: 'library',
      sessionId: null,
      scoutId: null,
      liveGameId: null,
      libraryTab: sub,
      settingsTab: 'general',
    };
  }
  if (head === 'settings' || head === 'roster') {
    const sub: SettingsSubTab = head === 'roster' || parts[1] === 'roster' ? 'roster' : 'general';
    return {
      route: 'settings',
      sessionId: null,
      scoutId: null,
      liveGameId: null,
      libraryTab: 'drills',
      settingsTab: sub,
    };
  }
  return {
    route: 'new',
    sessionId: null,
    scoutId: null,
    liveGameId: null,
    libraryTab: 'drills',
    settingsTab: 'general',
  };
}

function buildHash(loc: ParsedLocation): string {
  if (loc.route === 'sessions') {
    return loc.sessionId ? `#/sessions/${encodeURIComponent(loc.sessionId)}` : '#/sessions';
  }
  if (loc.route === 'scout') {
    return loc.scoutId ? `#/scouts/${encodeURIComponent(loc.scoutId)}` : '#/scouts';
  }
  if (loc.route === 'live') {
    return loc.liveGameId ? `#/live/${encodeURIComponent(loc.liveGameId)}` : '#/live';
  }
  if (loc.route === 'library') {
    return `#/library/${loc.libraryTab}`;
  }
  if (loc.route === 'settings') {
    return `#/settings/${loc.settingsTab}`;
  }
  return '#/new';
}

export function App() {
  const { pushToast } = useToast();
  const [loc, setLoc] = useState<ParsedLocation>(() => parseHashRoute(window.location.hash));

  const [sessions, setSessions] = useState<SessionListItem[]>([]);
  const [opponentScouts, setOpponentScouts] = useState<OpponentScoutListItem[]>([]);
  const [liveGames, setLiveGames] = useState<LiveGameListItem[]>([]);
  const [drills, setDrills] = useState<DrillTemplate[]>([]);
  const [playbookEntries, setPlaybookEntries] = useState<PlaybookEntry[]>([]);
  const [players, setPlayers] = useState<Player[]>([]);
  const [settings, setSettings] = useState<AppSettings | null>(null);

  // Film Sessions search & filter + delete confirm
  const [sessionSearch, setSessionSearch] = useState('');
  const [sessionTypeFilter, setSessionTypeFilter] = useState<'all' | 'game' | 'practice'>('all');
  const [pendingDeleteSession, setPendingDeleteSession] = useState<SessionListItem | null>(null);
  const [deletingSession, setDeletingSession] = useState(false);

  const navigate = useCallback((next: Partial<ParsedLocation>) => {
    setLoc((prev) => {
      const merged: ParsedLocation = { ...prev, ...next };
      const targetHash = buildHash(merged);
      if (window.location.hash !== targetHash) {
        window.location.hash = targetHash;
      }
      return merged;
    });
  }, []);

  useEffect(() => {
    function onHashChange() {
      setLoc(parseHashRoute(window.location.hash));
    }
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const refreshAll = useCallback(async () => {
    try {
      const [sess, scouts, live, dr, pb, pl, cfg] = await Promise.all([
        api.listSessions(),
        api.listOpponentScouts(),
        api.listLiveGames(),
        api.listDrills(),
        api.listPlaybook(),
        api.listRoster(),
        api.getSettings(),
      ]);
      setSessions(sess);
      setOpponentScouts(scouts);
      setLiveGames(live);
      setDrills(dr);
      setPlaybookEntries(pb);
      setPlayers(pl);
      setSettings(cfg);
    } catch {
      // Backend might still be starting up
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      api.listSessions(),
      api.listOpponentScouts(),
      api.listLiveGames(),
      api.listDrills(),
      api.listPlaybook(),
      api.listRoster(),
      api.getSettings(),
    ])
      .then(([sess, scouts, live, dr, pb, pl, cfg]) => {
        if (cancelled) return;
        setSessions(sess);
        setOpponentScouts(scouts);
        setLiveGames(live);
        setDrills(dr);
        setPlaybookEntries(pb);
        setPlayers(pl);
        setSettings(cfg);
      })
      .catch(() => {
        // Backend might still be starting up
      });
    return () => {
      cancelled = true;
    };
  }, []);

  function openSession(id: string) {
    navigate({ route: 'sessions', sessionId: id, scoutId: null });
    void refreshAll();
  }

  async function handleConfirmDeleteSession() {
    if (!pendingDeleteSession) return;
    setDeletingSession(true);
    try {
      await api.deleteSession(pendingDeleteSession.id);
      pushToast(`Deleted "${pendingDeleteSession.title}".`, 'info');
      setPendingDeleteSession(null);
      await refreshAll();
    } catch (e) {
      pushToast(e instanceof Error ? e.message : 'Failed to delete session.', 'error');
    } finally {
      setDeletingSession(false);
    }
  }

  const filteredSessions = useMemo(() => {
    const q = sessionSearch.trim().toLowerCase();
    return sessions.filter((s) => {
      if (sessionTypeFilter !== 'all' && s.session_type !== sessionTypeFilter) return false;
      if (q) {
        const hay = `${s.title} ${s.session_date} ${s.status}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [sessions, sessionSearch, sessionTypeFilter]);

  return (
    <div className="app-shell">
      <ConfirmDialog
        open={Boolean(pendingDeleteSession)}
        title="Delete Film Session?"
        message={`Permanently delete "${pendingDeleteSession?.title || ''}", its player report cards, and any stored film?`}
        confirmLabel="Delete Session"
        busy={deletingSession}
        onConfirm={handleConfirmDeleteSession}
        onCancel={() => setPendingDeleteSession(null)}
      />

      <header className="topbar">
        <div className="topbar-inner">
          <button
            type="button"
            className="brand"
            onClick={() => navigate({ route: 'sessions', sessionId: null, scoutId: null })}
          >
            <img src="/brand/HipFogIcon.svg" alt="HipFog" className="brand-mark-img" />
            <span>
              <span className="brand-title-row">
                <span className="brand-title">CourtIQ</span>
                <span className="brand-byline">by HipFog</span>
              </span>
              <span className="brand-sub">{settings?.team_name || 'Basketball Film Room'}</span>
            </span>
          </button>

          <nav className="nav-tabs" aria-label="Primary Navigation">
            <button
              id="nav-new-session"
              type="button"
              className={`nav-tab ${loc.route === 'new' ? 'active' : ''}`}
              onClick={() => navigate({ route: 'new', sessionId: null, scoutId: null })}
            >
              <Plus size={15} /> New Analysis
            </button>
            <button
              id="nav-sessions"
              type="button"
              className={`nav-tab ${loc.route === 'sessions' ? 'active' : ''}`}
              onClick={() => {
                navigate({ route: 'sessions', sessionId: null, scoutId: null });
                void refreshAll();
              }}
            >
              <Film size={15} /> Film Sessions ({sessions.length})
            </button>
            <button
              id="nav-opponent-scout"
              type="button"
              className={`nav-tab ${loc.route === 'scout' ? 'active' : ''}`}
              onClick={() => {
                navigate({ route: 'scout', sessionId: null, scoutId: null, liveGameId: null });
                void refreshAll();
              }}
            >
              <Crosshair size={15} /> Opponent Scout ({opponentScouts.length})
            </button>
            <button
              id="nav-live-game"
              type="button"
              className={`nav-tab ${loc.route === 'live' ? 'active' : ''}`}
              onClick={() => {
                navigate({ route: 'live', sessionId: null, scoutId: null, liveGameId: null });
                void refreshAll();
              }}
            >
              <Radio size={15} /> Live Game ({liveGames.length})
            </button>
            <button
              id="nav-coaching-library"
              type="button"
              className={`nav-tab ${loc.route === 'library' ? 'active' : ''}`}
              onClick={() => navigate({ route: 'library', sessionId: null, scoutId: null })}
            >
              <BookOpen size={15} /> Coaching Library
            </button>
            <a
              id="nav-game-stats"
              href={GAME_STATS_DASHBOARD_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="nav-tab"
            >
              <BarChart3 size={15} /> Game Stats <ExternalLink size={12} style={{ opacity: 0.65 }} />
            </a>
            <button
              id="nav-settings"
              type="button"
              className={`nav-tab ${loc.route === 'settings' ? 'active' : ''}`}
              onClick={() => navigate({ route: 'settings', sessionId: null, scoutId: null })}
            >
              <Settings size={15} /> Settings
            </button>
          </nav>
        </div>
      </header>

      <main className="main-container">
        {loc.route === 'new' && (
          <NewSessionView
            drills={drills}
            settings={settings}
            activePlayerCount={players.filter((p) => p.active).length || 12}
            onSessionLaunched={openSession}
            onDrillsUpdated={refreshAll}
          />
        )}

        {loc.route === 'sessions' && loc.sessionId && (
          <SessionDetailView
            sessionId={loc.sessionId}
            settings={settings}
            onBack={() => {
              navigate({ route: 'sessions', sessionId: null });
              void refreshAll();
            }}
          />
        )}

        {loc.route === 'sessions' && !loc.sessionId && (
          <div>
            <div className="page-header">
              <div>
                <h1>Film Sessions &amp; Report Cards</h1>
                <p>Review Head Coach Summaries, add personal Coach&apos;s Notes, and publish Google Docs to Drive.</p>
              </div>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => navigate({ route: 'new', sessionId: null })}
              >
                <Plus size={15} /> New Film Analysis
              </button>
            </div>

            {sessions.length === 0 ? (
              <section className="panel empty-state">
                <h2>No Film Sessions Yet</h2>
                <p>
                  Start with a Practice film (enter drill time slots like 01:30–15:30) or upload Game film alongside{' '}
                  <span className="mono">GameStats.csv</span>.
                </p>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => navigate({ route: 'new', sessionId: null })}
                >
                  <Plus size={15} /> Start First Analysis
                </button>
              </section>
            ) : (
              <section className="panel">
                <div className="filter-bar">
                  <div className="search-input-wrap">
                    <Search size={14} />
                    <input
                      className="input"
                      value={sessionSearch}
                      onChange={(e) => setSessionSearch(e.target.value)}
                      placeholder="Search sessions by title or date…"
                      aria-label="Search film sessions"
                    />
                  </div>
                  <div className="segmented" role="tablist" aria-label="Filter sessions by type">
                    <button
                      type="button"
                      className={sessionTypeFilter === 'all' ? 'active' : ''}
                      onClick={() => setSessionTypeFilter('all')}
                    >
                      All ({sessions.length})
                    </button>
                    <button
                      type="button"
                      className={sessionTypeFilter === 'game' ? 'active' : ''}
                      onClick={() => setSessionTypeFilter('game')}
                    >
                      Games
                    </button>
                    <button
                      type="button"
                      className={sessionTypeFilter === 'practice' ? 'active' : ''}
                      onClick={() => setSessionTypeFilter('practice')}
                    >
                      Practices
                    </button>
                  </div>
                </div>

                {filteredSessions.length === 0 ? (
                  <div className="empty-state" style={{ padding: '24px 12px' }}>
                    <p style={{ margin: 0 }}>No film sessions match the current search or filter.</p>
                  </div>
                ) : (
                  <div className="session-list">
                    {filteredSessions.map((s) => (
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
                          <div className="meta-row" style={{ marginBottom: 4 }}>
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
                            onClick={(e) => {
                              e.stopPropagation();
                              setPendingDeleteSession(s);
                            }}
                          >
                            <Trash2 size={14} />
                          </button>
                          <ChevronRight size={18} color="var(--text-muted)" />
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            )}
          </div>
        )}

        {loc.route === 'scout' && (
          <OpponentScoutView
            scouts={opponentScouts}
            settings={settings}
            activeScoutId={loc.scoutId}
            onSelectScout={(id) => navigate({ route: 'scout', scoutId: id })}
            onRefresh={refreshAll}
          />
        )}

        {loc.route === 'live' && (
          <LiveGameView
            games={liveGames}
            selectedGameId={loc.liveGameId}
            players={players}
            settings={settings}
            onSelectGame={(id) => navigate({ route: 'live', liveGameId: id })}
            onGamesUpdated={refreshAll}
          />
        )}

        {loc.route === 'library' && (
          <CoachingLibraryView
            activeTab={loc.libraryTab}
            onChangeTab={(tab) => navigate({ route: 'library', libraryTab: tab })}
            drills={drills}
            playbookEntries={playbookEntries}
            onRefresh={refreshAll}
          />
        )}

        {loc.route === 'settings' && (
          <SettingsView
            settings={settings}
            players={players}
            activeTab={loc.settingsTab}
            onChangeTab={(tab) => navigate({ route: 'settings', settingsTab: tab })}
            onRefresh={refreshAll}
          />
        )}
      </main>

      <footer className="site-footer">
        <div className="site-footer-inner">
          <div className="site-footer-brand">
            <img src="/brand/HipFogWhiteLogo.svg" alt="HipFog" className="footer-brand-logo" />
            <span className="site-footer-divider" aria-hidden="true" />
            <span className="site-footer-meta">CourtIQ Basketball Film Room</span>
          </div>
          <div className="site-footer-right">
            <span className={`mode-indicator ${settings?.gemini_configured ? 'live' : ''}`}>
              {settings?.gemini_configured ? 'Gemini Live' : 'Demo Mode'}
            </span>
            <span className="site-footer-meta mono">© {CURRENT_YEAR} HipFog LLC · @hipfog</span>
          </div>
        </div>
      </footer>
    </div>
  );
}

export default App;
