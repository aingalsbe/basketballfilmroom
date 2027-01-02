export type SessionType = 'game' | 'practice';
export type SegmentType = 'drill' | 'scrimmage' | 'game_quarter';
export type CourtZone = 'full' | 'left_half' | 'right_half';

export interface Player {
  id: string;
  full_name: string;
  position: string;
  grad_year: string;
  game_jersey: string;
  practice_jersey: string;
  visual_notes: string;
  photo_path?: string;
  player_email: string;
  active: boolean;
}

export interface DrillReference {
  source_type: string;
  url: string;
  title: string;
  notes: string;
}

export interface DrillTemplate {
  id: string;
  name: string;
  category: string;
  segment_type: 'drill' | 'scrimmage';
  default_prompt: string;
  default_court_zone: CourtZone;
  source_references_json?: DrillReference[] | null;
  version: number;
  usage_count: number;
  updated_at: string;
}

export interface TeachingCue {
  timestamp: string;
  cue: string;
  why_it_matters: string;
}

export interface DrillEnhancementResult {
  suggested_drill_name: string;
  video_summary: string;
  teaching_cues: TeachingCue[];
  a_grade_indicators: string[];
  red_flag_breakdowns: string[];
  enhanced_prompt: string;
}

export interface PlaybookEntry {
  id: string;
  title: string;
  category: string;
  source_type: 'youtube' | 'pdf' | 'docx' | 'manual';
  source_label: string;
  summary: string;
  key_principles_json: string[];
  a_grade_indicators_json: string[];
  red_flag_breakdowns_json: string[];
  grading_rules: string;
  diagram_count: number;
  active: boolean;
  created_at: string;
  updated_at: string;
}

export interface StatValidationIssue {
  row_number: number;
  player_name: string;
  game_key: string;
  severity: 'warning' | 'error';
  code: string;
  message: string;
}

export interface PlayerGameStatRow {
  player_num: string;
  player_name: string;
  minutes: number;
  points: number;
  fouls: number;
  fg_made: number;
  fg_attempts: number;
  threes_made: number;
  three_attempts: number;
  ft_made: number;
  ft_attempts: number;
  turnovers: number;
  off_rebounds: number;
  def_rebounds: number;
  rebounds: number;
  assists: number;
  steals: number;
  blocks: number;
  plus_minus: number;
  date: string;
  opponent: string;
  raw_row_number: number;
  has_anomaly: boolean;
  anomaly_notes: string[];
}

export interface GameLedgerEntry {
  game_key: string;
  date: string;
  opponent: string;
  player_count: number;
  team_points: number;
  team_fg: string;
  team_threes: string;
  team_ft: string;
  team_rebounds: number;
  team_off_rebounds: number;
  team_turnovers: number;
  team_assists: number;
  team_steals: number;
  team_blocks: number;
  team_fouls: number;
  players: PlayerGameStatRow[];
  investigation_leads: {
    player_num: string;
    player_name: string;
    focus_area: string;
    reason: string;
  }[];
  issues: StatValidationIssue[];
}

export interface ParsedStatsLedger {
  total_rows: number;
  games: GameLedgerEntry[];
  season_averages: Record<string, unknown>[];
  roster_candidates: { game_jersey: string; full_name: string }[];
  issues: StatValidationIssue[];
}

export interface TimestampedNote {
  timestamp: string;
  note: string;
  segment?: string;
  sentiment?: 'positive' | 'growth' | 'neutral';
}

export interface SegmentGrade {
  segment_id: string;
  drill_name: string;
  segment_type: string;
  time_range: string;
  team_grade: string;
  estimated_reps: number;
  success_rate_pct: number | null;
  summary: string;
  strengths: TimestampedNote[];
  weak_points: TimestampedNote[];
  coaching_adjustments: string[];
}

export interface KeyValueMetric {
  label: string;
  value: string;
}

export type MetricCollection = KeyValueMetric[] | Record<string, string | number>;

export function toMetricPairs(raw: MetricCollection | undefined | null): KeyValueMetric[] {
  if (!raw) return [];
  if (Array.isArray(raw)) {
    return raw.filter((x) => x && typeof x.label === 'string');
  }
  return Object.entries(raw).map(([label, value]) => ({ label, value: String(value) }));
}

export interface TeamSummary {
  overall_team_grade: string;
  executive_summary: string;
  segment_grades: SegmentGrade[];
  team_stats_breakdown: MetricCollection;
  top_strengths: TimestampedNote[];
  top_weak_points: TimestampedNote[];
  roster_rollup: {
    player_id: string;
    player_name: string;
    jersey_number: string;
    overall_grade: string;
    headline: string;
  }[];
  next_practice_plan: string[];
  calibration_notes: string;
}

export interface ReportCard {
  id: string;
  player_id: string;
  player_name: string;
  jersey_number: string;
  overall_grade: string;
  report_json: {
    headline?: string;
    visibility_confidence?: string;
    category_grades?: { category: string; grade: string; rationale: string }[];
    strengths?: TimestampedNote[];
    growth_areas?: TimestampedNote[];
    stat_summary?: MetricCollection;
    next_step_focus?: string;
  };
  coach_notes: string;
  google_doc_id: string;
  google_doc_url: string;
}

export interface SessionListItem {
  id: string;
  session_type: SessionType;
  title: string;
  session_date: string;
  opponent: string;
  status: string;
  progress_pct: number;
  execution_mode: string;
  estimated_cost_usd: number;
  overall_team_grade: string;
  drive_folder_url: string;
  created_at: string;
}

export interface SessionDetail {
  id: string;
  session_type: SessionType;
  title: string;
  session_date: string;
  opponent: string;
  coach_email: string;
  our_jersey_color?: string;
  opponent_jersey_color?: string;
  first_half_basket?: string;
  video_filename: string;
  gcs_uri?: string;
  duration_sec: number;
  status: string;
  progress_pct: number;
  status_message: string;
  error_message: string;
  execution_mode: string;
  estimated_cost_usd: number;
  official_stats_json: Record<string, unknown> | null;
  team_summary_json: TeamSummary | null;
  drive_folder_id: string;
  drive_folder_url: string;
  team_summary_doc_url: string;
  email_sent_at: string | null;
  created_at: string;
  segments: {
    id: string;
    sort_order: number;
    start_ts: string;
    end_ts: string;
    segment_type: SegmentType;
    drill_template_id: string | null;
    drill_name: string;
    prompt: string;
    court_zone: CourtZone;
    scrimmage_teams_json?: { dark?: string; light?: string } | null;
    grade_json: SegmentGrade | null;
  }[];
  report_cards: ReportCard[];
}

export interface VideoImportJobStatus {
  job_id: string;
  session_id: string;
  status: 'running' | 'ready' | 'failed';
  progress_pct: number;
  bytes_transferred: number;
  total_bytes: number;
  message: string;
  error: string | null;
  gcs_uri: string;
  video_filename: string;
  duration_sec: number;
}

export interface AppSettings {
  team_name: string;
  coach_email: string;
  drive_root_folder: string;
  drive_game_folder: string;
  drive_practice_folder: string;
  email_provider: string;
  auto_delete_video: boolean;
  report_style: 'clipboard' | 'detailed';
  gemini_configured: boolean;
  gemini_flash_model: string;
  gemini_pro_model: string;
  vertex_ai_enabled?: boolean;
  gcp_project_id?: string;
  gcp_location?: string;
  gcs_enabled?: boolean;
  gcs_bucket_name?: string;
  google_oauth_configured: boolean;
  google_connected: boolean;
  youtube_cookies_configured?: boolean;
  youtube_cookies_count?: number;
}

export interface CostEstimate {
  active_minutes: number;
  estimated_flash_usd: number;
  estimated_pro_usd: number;
  estimated_total_usd: number;
  window_count: number;
  notes: string;
}

export function gradeClass(grade: string): string {
  const g = (grade || '').toUpperCase().trim();
  if (g.startsWith('A')) return 'grade-a';
  if (g.startsWith('B')) return 'grade-b';
  if (g.startsWith('C')) return 'grade-c';
  if (g.startsWith('D') || g === 'F') return 'grade-df';
  return 'grade-na';
}

// ---------------------------------------------------------------------------
// Opponent Scout Types
// ---------------------------------------------------------------------------

export type ScoutEventType =
  | 'two_pt_make'
  | 'two_pt_miss'
  | 'three_pt_make'
  | 'three_pt_miss'
  | 'ft_make'
  | 'ft_miss'
  | 'offensive_rebound'
  | 'defensive_rebound'
  | 'turnover'
  | 'steal'
  | 'assist';

export type TeamSide = 'team_a' | 'team_b';
export type FocusTargetTeam = 'both' | 'team_a' | 'team_b';

export interface ScoutFocusTemplate {
  id: string;
  slug: string;
  name: string;
  description: string;
  prompt_instructions: string;
  is_builtin: boolean;
  default_enabled: boolean;
  sort_order: number;
}

export interface HudlStreamVariant {
  width: number;
  height: number;
  bandwidth: number;
  url: string;
}

export interface HudlStreamInspectResponse {
  hudl_url: string;
  source_kind: 'hudl_fan' | 'vcloud' | 'hls' | 'direct_mp4';
  broadcast_id: string;
  title: string;
  site_name: string;
  game_date: string;
  status: string;
  duration_sec: number;
  width: number;
  height: number;
  resolved_stream_url: string;
  poster_url: string;
  suggested_team_a: string;
  suggested_team_b: string;
  requires_login: boolean;
  is_paywalled: boolean;
  geoblocked: boolean;
  warning: string;
  variants: HudlStreamVariant[];
}

export type ScoutEventPeriod = '' | 'Q1' | 'Q2' | 'Q3' | 'Q4' | 'OT';
export type ScoutShotZone = '' | 'rim_paint' | 'mid_range' | 'three_pt';
export type ScoutPlayContext = '' | 'transition' | 'half_court' | 'second_chance' | 'blob_slob' | 'press_break';

export interface OpponentScoutEvent {
  timestamp: string;
  timestamp_sec: number;
  team: TeamSide;
  event_type: ScoutEventType;
  player_jersey: string;
  jersey_color_seen: string;
  period?: ScoutEventPeriod;
  shot_zone?: ScoutShotZone;
  play_context?: ScoutPlayContext;
  confidence: 'high' | 'medium' | 'low';
  description: string;
}

export interface ThreePointShooterStat {
  jersey_number: string;
  player_name?: string;
  three_pt_made: number;
  three_pt_attempted: number;
  three_pt_pct: number;
  made_timestamps: string[];
  miss_timestamps: string[];
}

export interface TopScorerStat {
  jersey_number: string;
  player_name?: string;
  points: number;
  two_pt_made: number;
  two_pt_attempted: number;
  three_pt_made: number;
  three_pt_attempted: number;
  ft_made: number;
  ft_attempted: number;
  scoring_timestamps: string[];
}

export interface TopRebounderStat {
  jersey_number: string;
  player_name?: string;
  total_rebounds: number;
  offensive_rebounds: number;
  defensive_rebounds: number;
  rebound_timestamps: string[];
}

export interface PlayerBoxStat {
  jersey_number: string;
  player_name?: string;
  position?: string;
  points: number;
  two_pt_made: number;
  two_pt_attempted: number;
  three_pt_made: number;
  three_pt_attempted: number;
  fg_made: number;
  fg_attempted: number;
  fg_pct: number | null;
  three_pt_pct: number | null;
  ft_made: number;
  ft_attempted: number;
  ft_pct: number | null;
  total_rebounds: number;
  offensive_rebounds: number;
  defensive_rebounds: number;
  assists: number;
  steals: number;
  turnovers: number;
  efg_pct: number | null;
  key_timestamps: string[];
  roster_warning?: string;
}

export interface QuarterScoreRow {
  period: string;
  team_a_points: number;
  team_b_points: number;
}

export interface DefenseSchemeSummary {
  scheme_name: string;
  occurrences: number;
  estimated_share_pct: number;
  timestamps: string[];
  notes: string[];
}

export interface FocusFinding {
  focus_key: string;
  focus_title: string;
  summary: string;
  team_a_notes: string[];
  team_b_notes: string[];
  timestamps: string[];
}

export interface TeamBoxStats {
  team_key: TeamSide;
  team_name: string;
  jersey_color: string;
  points?: number;
  two_pt_made: number;
  two_pt_attempted: number;
  two_pt_pct: number | null;
  three_pt_made: number;
  three_pt_attempted: number;
  three_pt_pct: number | null;
  ft_made?: number;
  ft_attempted?: number;
  ft_pct?: number | null;
  total_rebounds: number;
  offensive_rebounds: number;
  defensive_rebounds: number;
  turnovers: number;
  steals: number;
  assists: number;
  efg_pct?: number | null;
  ts_pct?: number | null;
  three_pt_rate?: number | null;
  ft_rate?: number | null;
  oreb_pct?: number | null;
  tov_pct?: number | null;
  ast_pct?: number | null;
  est_possessions?: number;
  ppp?: number | null;
  rim_paint_made?: number;
  rim_paint_attempted?: number;
  rim_paint_pct?: number | null;
  mid_range_made?: number;
  mid_range_attempted?: number;
  mid_range_pct?: number | null;
  transition_points?: number;
  second_chance_points?: number;
  blob_slob_points?: number;
  unattributed_points?: number;
  player_box_score?: PlayerBoxStat[];
  three_pt_shooters: ThreePointShooterStat[];
  unattributed_three_pt_made: number;
  unattributed_three_pt_attempted: number;
  top_scorers?: TopScorerStat[];
  top_rebounders?: TopRebounderStat[];
  defenses_run?: DefenseSchemeSummary[];
}

export interface ScoreboardWindowAudit {
  window_index: number;
  start_ts: string;
  end_ts: string;
  start_sec: number;
  end_sec: number;
  scoreboard_start_a: number | null;
  scoreboard_end_a: number | null;
  scoreboard_start_b: number | null;
  scoreboard_end_b: number | null;
  expected_delta_a: number;
  expected_delta_b: number;
  charted_delta_a: number;
  charted_delta_b: number;
  diff_a: number;
  diff_b: number;
  rewatched: boolean;
  note: string;
}

export interface ScoreboardVerification {
  status: 'verified' | 'close' | 'mismatch' | 'no_scoreboard';
  source: 'video_scoreboard' | 'coach_override' | 'none';
  scoreboard_team_a: number | null;
  scoreboard_team_b: number | null;
  scoreboard_start_team_a: number | null;
  scoreboard_start_team_b: number | null;
  charted_team_a: number;
  charted_team_b: number;
  delta_team_a: number;
  delta_team_b: number;
  windows_checked: number;
  windows_rewatched: number;
  gaps_backfilled: number;
  failed_windows: number;
  summary: string;
  unresolved_windows: ScoreboardWindowAudit[];
}

export interface OpponentScoutingBrief {
  executive_summary: string;
  team_a_tendencies: string[];
  team_b_tendencies: string[];
  perimeter_threat_notes: string[];
  game_plan_keys: string[];
  focus_findings?: FocusFinding[];
}

export interface OpponentScoutReport {
  team_a: TeamBoxStats;
  team_b: TeamBoxStats;
  quarter_scores?: QuarterScoreRow[];
  scouting_brief: OpponentScoutingBrief;
  scoreboard_verification?: ScoreboardVerification | null;
  focus_target_team?: FocusTargetTeam;
  selected_focus_keys?: string[];
  selected_focus_labels?: string[];
  custom_focus_notes?: string;
  total_events_logged: number;
  windows_analyzed: number;
}

export interface OpponentScoutListItem {
  id: string;
  title: string;
  game_date: string;
  hudl_url: string;
  team_a_name: string;
  team_b_name: string;
  status: string;
  progress_pct: number;
  execution_mode: string;
  duration_sec: number;
  focus_target_team?: FocusTargetTeam;
  selected_focuses?: string[];
  team_a_two_pt_pct: number | null;
  team_a_three_pt_pct: number | null;
  team_b_two_pt_pct: number | null;
  team_b_three_pt_pct: number | null;
  total_three_pt_shooters: number;
  created_at: string;
}

export interface OpponentScoutDetail {
  id: string;
  title: string;
  game_date: string;
  hudl_url: string;
  resolved_stream_url: string;
  broadcast_id: string;
  team_a_name: string;
  team_a_color: string;
  team_a_roster_text?: string;
  team_b_name: string;
  team_b_color: string;
  team_b_roster_text?: string;
  start_ts: string;
  end_ts: string;
  focus_target_team?: FocusTargetTeam;
  selected_focuses_json?: string[] | null;
  custom_focus_notes?: string;
  official_score_team_a?: number | null;
  official_score_team_b?: number | null;
  video_filename: string;
  gcs_uri: string;
  has_playable_video?: boolean;
  duration_sec: number;
  status: string;
  progress_pct: number;
  status_message: string;
  error_message: string;
  execution_mode: string;
  events_json: OpponentScoutEvent[] | null;
  report_json: OpponentScoutReport | null;
  drive_folder_url: string;
  google_doc_url: string;
  created_at: string;
  updated_at: string;
}

export interface OpponentProfileListItem {
  team_name: string;
  normalized_name: string;
  games_scouted: number;
  latest_game_date: string;
  avg_points: number;
  two_pt_pct: number | null;
  three_pt_pct: number | null;
  ft_pct: number | null;
  efg_pct: number | null;
  ppp: number | null;
  top_defense: string;
}

export interface OpponentProfileGameRow {
  scout_id: string;
  title: string;
  game_date: string;
  opponent_name: string;
  team_points: number;
  opponent_points: number;
  two_pt_pct: number | null;
  three_pt_pct: number | null;
  efg_pct: number | null;
  ppp: number | null;
}

export interface OpponentProfilePlayerStat {
  jersey_number: string;
  player_name: string;
  games_played: number;
  total_points: number;
  ppg: number;
  two_pt_made: number;
  two_pt_attempted: number;
  three_pt_made: number;
  three_pt_attempted: number;
  three_pt_pct: number | null;
  ft_made: number;
  ft_attempted: number;
  total_rebounds: number;
  rpg: number;
  assists: number;
  steals: number;
  turnovers: number;
}

export interface OpponentProfileDetail {
  team_name: string;
  normalized_name: string;
  games_scouted: number;
  total_points: number;
  avg_points: number;
  two_pt_made: number;
  two_pt_attempted: number;
  two_pt_pct: number | null;
  three_pt_made: number;
  three_pt_attempted: number;
  three_pt_pct: number | null;
  ft_made: number;
  ft_attempted: number;
  ft_pct: number | null;
  total_rebounds: number;
  offensive_rebounds: number;
  defensive_rebounds: number;
  assists: number;
  steals: number;
  turnovers: number;
  efg_pct: number | null;
  ts_pct: number | null;
  three_pt_rate: number | null;
  ft_rate: number | null;
  oreb_pct: number | null;
  tov_pct: number | null;
  ast_pct: number | null;
  est_possessions: number;
  ppp: number | null;
  rim_paint_made: number;
  rim_paint_attempted: number;
  rim_paint_pct: number | null;
  mid_range_made: number;
  mid_range_attempted: number;
  mid_range_pct: number | null;
  transition_points: number;
  second_chance_points: number;
  blob_slob_points: number;
  defenses_run: DefenseSchemeSummary[];
  three_pt_shooters: OpponentProfilePlayerStat[];
  player_box_score: OpponentProfilePlayerStat[];
  games: OpponentProfileGameRow[];
}

// ---------------------------------------------------------------------------
// Live Game Watcher & Automated XLSX Exporter Types
// ---------------------------------------------------------------------------

export type LivePbPEventName =
  | 'Score 2'
  | 'Attempt 2'
  | 'Score 3'
  | 'Attempt 3'
  | 'Score FT'
  | 'Free throw'
  | 'Offensive Rebound'
  | 'Defensive Rebound'
  | 'Assist'
  | 'Steal'
  | 'Block'
  | 'Turnover'
  | 'Foul'
  | 'Timeout'
  | 'Coming in'
  | 'Going out';

export type LiveTeamSide = 'our_team' | 'opponent';

export interface LiveStreamInspectResponse {
  stream_url: string;
  source_kind: string;
  title: string;
  suggested_file_prefix: string;
  game_date: string;
  scheduled_start_at: string;
  status: string;
  is_live: boolean;
  is_upcoming: boolean;
  duration_sec: number;
  resolved_stream_url: string;
  suggested_our_team: string;
  suggested_opponent: string;
  warning: string;
}

export interface LivePbPEventRecord {
  event: LivePbPEventName;
  player: string;
  team: string;
  team_side: LiveTeamSide;
  player_jersey: string;
  period: number;
  game_time: string;
  date_time: string;
  stream_sec?: number;
  confidence?: 'high' | 'medium' | 'low';
  notes?: string;
}

export interface LiveGameBoxScore {
  game_date: string;
  start_time: string;
  end_time: string;
  our_team_name: string;
  opponent_name: string;
  our_score: number;
  opponent_score: number;
  headers: string[];
  rows: string[][];
  opponent_totals: Record<string, string>;
  our_totals: Record<string, string>;
  our_players: Record<string, string>[];
}

export interface LiveGameListItem {
  id: string;
  title: string;
  file_prefix: string;
  game_date: string;
  scheduled_start_at: string | null;
  source_kind: string;
  is_live_stream: boolean;
  our_team_name: string;
  our_jersey_color: string;
  opponent_name: string;
  opponent_jersey_color: string;
  status: string;
  phase: string;
  current_period: number;
  our_score: number;
  opponent_score: number;
  chunks_processed: number;
  live_chunks_charted: number;
  ignored_warmup_chunks: number;
  estimated_cost_usd: number;
  execution_mode: string;
  box_xlsx_filename: string;
  pbp_xlsx_filename: string;
  drive_box_file_url: string;
  drive_pbp_file_url: string;
  created_at: string;
}

export interface LiveGameDetail {
  id: string;
  title: string;
  file_prefix: string;
  game_date: string;
  scheduled_start_at: string | null;
  stream_url: string;
  source_kind: string;
  resolved_stream_url: string;
  is_live_stream: boolean;
  our_team_name: string;
  our_jersey_color: string;
  opponent_name: string;
  opponent_jersey_color: string;
  quarter_length_min: number;
  timezone_name: string;
  starting_five_json: string[] | null;
  auto_upload_drive: boolean;
  status: string;
  phase: string;
  current_period: number;
  our_score: number;
  opponent_score: number;
  scoreboard_left_team: string;
  chunks_processed: number;
  live_chunks_charted: number;
  ignored_warmup_chunks: number;
  estimated_cost_usd: number;
  execution_mode: string;
  tip_off_at: string | null;
  ended_at: string | null;
  status_message: string;
  error_message: string;
  events_json: LivePbPEventRecord[] | null;
  active_lineup_json: string[] | null;
  box_score_json: LiveGameBoxScore | null;
  box_xlsx_filename: string;
  pbp_xlsx_filename: string;
  drive_folder_url: string;
  drive_box_file_url: string;
  drive_pbp_file_url: string;
  drive_upload_error: string;
  created_at: string;
  updated_at: string;
}

export interface ShareLink {
  id: string;
  kind: 'scout' | 'game';
  target_id: string;
  created_by: string;
  created_at: string;
  expires_at: string | null;
  revoked_at: string | null;
  view_count: number;
}

export interface ShareLinkCreated extends ShareLink {
  url: string;
}

export interface SharedPlayerLine {
  jersey_number: string;
  player_name: string;
  points?: number;
  stats?: Record<string, number | null | undefined>;
  [key: string]: unknown;
}

export interface SharedView {
  kind: 'scout' | 'game';
  title?: string;
  game_date?: string;
  team_a_name?: string;
  team_b_name?: string;
  schema_version?: string;
  game?: {
    date?: string;
    quarter_length_min?: number;
    final_score?: { our_team?: number | null; opponent?: number | null };
  };
  teams?: {
    our_team?: { name?: string; players?: SharedPlayerLine[]; totals?: Record<string, unknown> };
    opponent?: { name?: string; players?: SharedPlayerLine[]; totals?: Record<string, unknown> };
  };
  team_a?: Record<string, unknown>;
  team_b?: Record<string, unknown>;
  quarter_scores?: Array<{ period?: string; team_a_points?: number; team_b_points?: number }>;
  report_sections?: {
    executive_summary?: string;
    tendencies?: { team_a?: string[]; team_b?: string[] };
    sets?: Array<{ focus_title?: string; summary?: string; team_a_notes?: string[]; team_b_notes?: string[] }>;
    who_to_key_on?: string[];
    perimeter_threats?: string[];
    top_scorers?: { team_a?: SharedPlayerLine[]; team_b?: SharedPlayerLine[] };
    shot_locations?: Record<string, unknown>;
    press_zone?: Record<string, unknown>;
  };
  summary?: { overall_team_grade?: string; headline?: string };
}



