import type { FocusTargetTeam, ScoutEventType, TeamSide } from '../../types';

export const RUNNING_STATUSES = ['queued', 'fetching_stream', 'watching', 'aggregating', 'synthesizing'];
export const CORE_3_FOCUSES = ['three_pt_shooters', 'top_scorers', 'defenses_run'];

export const ALWAYS_ON_STATS = [
  'Points (PTS)',
  '2PT %',
  '3PT %',
  'FT %',
  'Total Rebounds',
  'Offensive Rebounds',
  'Defensive Rebounds',
  'Assists',
  'Steals',
  'Turnovers',
];

export const EVENT_LABELS: Record<ScoutEventType, string> = {
  two_pt_make: '2PT Make',
  two_pt_miss: '2PT Miss',
  three_pt_make: '3PT Make',
  three_pt_miss: '3PT Miss',
  ft_make: 'FT Make',
  ft_miss: 'FT Miss',
  offensive_rebound: 'Off. Rebound',
  defensive_rebound: 'Def. Rebound',
  turnover: 'Turnover',
  steal: 'Steal',
  assist: 'Assist',
};

export function fmtDuration(sec: number): string {
  if (!sec || sec <= 0) return '';
  const total = Math.round(sec);
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (hrs > 0) return `${hrs}h ${mins}m`;
  return `${mins}m ${s}s`;
}

export function fmtPct(pct: number | null | undefined): string {
  if (pct === null || pct === undefined || Number.isNaN(pct)) return '—';
  return `${pct.toFixed(1)}%`;
}

export function shooterPctBadgeClass(pct: number): string {
  if (pct >= 40) return 'grade-a';
  if (pct >= 30) return 'grade-b';
  if (pct >= 20) return 'grade-c';
  return 'grade-df';
}

export function teamInScope(teamKey: TeamSide, scope: FocusTargetTeam | undefined): boolean {
  if (!scope || scope === 'both') return true;
  return scope === teamKey;
}

export const SHOT_ZONE_LABELS: Record<string, string> = {
  rim_paint: 'Rim / Paint',
  mid_range: 'Mid-Range',
  three_pt: '3PT Arc',
};

export const PLAY_CONTEXT_LABELS: Record<string, string> = {
  transition: 'Transition',
  half_court: 'Half-Court',
  second_chance: '2nd Chance',
  blob_slob: 'BLOB/SLOB',
  press_break: 'Press Break',
};

export function parseTsToSec(ts: string): number {
  const cleaned = (ts || '').trim().replace(/^\[|\]$/g, '');
  if (!cleaned) return 0;
  const parts = cleaned.split(':').map((p) => Number(p));
  if (parts.some((n) => Number.isNaN(n))) return 0;
  if (parts.length === 1) return Math.max(0, parts[0]);
  if (parts.length === 2) return Math.max(0, parts[0] * 60 + parts[1]);
  if (parts.length === 3) return Math.max(0, parts[0] * 3600 + parts[1] * 60 + parts[2]);
  return 0;
}

export function formatPlayerLabel(jersey: string, playerName?: string): string {
  const j = jersey ? `#${jersey}` : '#?';
  const name = (playerName || '').trim();
  return name ? `${j} ${name}` : j;
}

export function estimateScoutCostUsd(durationSec: number): {
  activeMinutes: number;
  windows: number;
  estUsd: number;
} {
  const rawMin = durationSec > 0 ? durationSec / 60 : 48;
  const effectiveMin = Math.max(2, rawMin * 0.68);
  const seconds = effectiveMin * 60;
  const windows = Math.max(1, Math.ceil(seconds / 127));
  // Official Gemini HIGH @ 2 FPS = 585 tok/s; gemini-3.8-flash is $1.50 / $7.50 per 1M as of Jan 2027.
  const inputTokens = seconds * 585 + windows * 1500;
  const outputTokens = windows * 1300;
  // Pass 0 + Stage 1 Watchers + ~2 Stage 1.5 3.0 FPS re-watches + Stage 3 Brief
  const usd = (inputTokens / 1_000_000) * 1.5 + (outputTokens / 1_000_000) * 7.5 + 0.18;
  return {
    activeMinutes: Math.round(effectiveMin),
    windows,
    estUsd: Math.round(usd * 100) / 100,
  };
}

