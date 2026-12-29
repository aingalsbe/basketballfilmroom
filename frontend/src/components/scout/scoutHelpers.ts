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
