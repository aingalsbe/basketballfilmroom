import type {
  AppSettings,
  CostEstimate,
  CourtZone,
  DrillEnhancementResult,
  DrillReference,
  DrillTemplate,
  FocusTargetTeam,
  HudlStreamInspectResponse,
  LiveGameDetail,
  LiveGameListItem,
  LivePbPEventName,
  LiveStreamInspectResponse,
  LiveTeamSide,
  OpponentScoutDetail,
  OpponentScoutEvent,
  OpponentScoutListItem,
  ParsedStatsLedger,
  PlaybookEntry,
  Player,
  ReportCard,
  ScoutFocusTemplate,
  SegmentType,
  SessionDetail,
  SessionListItem,
  SessionType,
  VideoImportJobStatus,
  ShareLink,
  ShareLinkCreated,
  SharedView,
} from '../types';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const method = init?.method || 'GET';
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch (err) {
    const raw = err instanceof Error ? err.message : String(err);
    throw new Error(
      `Network error on ${method} ${path} (${raw}). Make sure the backend API server is running and reachable (check "docker compose ps" / "docker compose logs backend").`,
    );
  }
  if (!res.ok) {
    let detail = `${method} ${path} failed (HTTP ${res.status})`;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch {
      try {
        const text = await res.text();
        if (text && text.length < 300) detail = `${detail}: ${text}`;
      } catch {
        // ignore unreadable error body
      }
    }
    throw new Error(detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

interface KnowledgeJobResponse<T> {
  job_id: string;
  status: 'running' | 'ready' | 'failed';
  message: string;
  result: T | null;
  error: string | null;
}

async function pollKnowledgeJob<T>(pollUrl: string, timeoutMs = 600_000): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const job = await request<KnowledgeJobResponse<T>>(pollUrl);
    if (job.status === 'ready' && job.result !== null) {
      return job.result;
    }
    if (job.status === 'failed') {
      throw new Error(job.error || job.message || 'Analysis job failed.');
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  throw new Error('Analysis timed out after 10 minutes. Try specifying a shorter Start–End timestamp range.');
}

async function uploadLargeVideo<T>(
  basePath: string,
  file: File,
  defaultFilename: string,
  onProgress?: (pct: number, loadedBytes: number, totalBytes: number) => void,
  useGcsDirect = false,
): Promise<T> {
  // Fast-path: Direct Browser -> GCS V4 Signed PUT (zero droplet bandwidth/disk) when GCS + Vertex AI is active.
  // Automatically falls back to 8 MB server-chunked upload if bucket CORS isn't configured yet.
  if (useGcsDirect) {
    try {
      const contentType = file.type || 'video/mp4';
      const signed = await request<{
        upload_url: string;
        gcs_uri: string;
        blob_name: string;
        filename: string;
      }>(`${basePath}/gcs-upload-url`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: file.name || defaultFilename, content_type: contentType }),
      });

      await new Promise<void>((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('PUT', signed.upload_url, true);
        xhr.setRequestHeader('Content-Type', contentType);
        xhr.upload.onprogress = (evt) => {
          if (evt.lengthComputable && onProgress) {
            const pct = Math.min(99, Math.round((evt.loaded / Math.max(1, evt.total)) * 100));
            onProgress(pct, evt.loaded, evt.total);
          }
        };
        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve();
          } else {
            reject(new Error(`GCS upload returned HTTP ${xhr.status}`));
          }
        };
        xhr.onerror = () => reject(new Error('GCS direct upload blocked (CORS or network)'));
        xhr.send(file);
      });

      const finalized = await request<T>(`${basePath}/gcs-upload-complete`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ gcs_uri: signed.gcs_uri, filename: signed.filename }),
      });
      if (onProgress) onProgress(100, file.size, file.size);
      return finalized;
    } catch {
      // Gracefully fall back to reliable 8 MB chunked upload (server mirrors to GCS automatically)
    }
  }

  const CHUNK_SIZE = 8 * 1024 * 1024; // 8 MB raw binary chunks — zero /tmp spooling, immune to proxy 413 limits
  const totalSize = file.size;
  const totalChunks = Math.max(1, Math.ceil(totalSize / CHUNK_SIZE));
  const encodedName = encodeURIComponent(file.name || defaultFilename);

  for (let chunkIndex = 0; chunkIndex < totalChunks; chunkIndex++) {
    const start = chunkIndex * CHUNK_SIZE;
    const end = Math.min(totalSize, start + CHUNK_SIZE);
    const blob = file.slice(start, end);
    const url = `${basePath}/upload-chunk?filename=${encodedName}&chunk_index=${chunkIndex}&offset=${start}`;

    let lastErr: Error | null = null;
    for (let attempt = 1; attempt <= 3; attempt++) {
      try {
        const res = await fetch(url, {
          method: 'POST',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: blob,
        });
        if (!res.ok) {
          let msg = `Chunk ${chunkIndex + 1}/${totalChunks} failed (HTTP ${res.status})`;
          try {
            const j = await res.json();
            if (j.detail) msg = j.detail;
          } catch {
            // keep status message
          }
          throw new Error(msg);
        }
        lastErr = null;
        break;
      } catch (err) {
        lastErr = err instanceof Error ? err : new Error(String(err));
        if (attempt < 3) {
          await new Promise((r) => setTimeout(r, 800 * attempt));
        }
      }
    }
    if (lastErr) {
      throw new Error(
        `Upload interrupted at chunk ${chunkIndex + 1}/${totalChunks} for "${file.name}": ${lastErr.message}`,
      );
    }

    if (onProgress) {
      const pct = Math.min(99, Math.round((end / Math.max(1, totalSize)) * 100));
      onProgress(pct, end, totalSize);
    }
  }

  const finalized = await request<T>(`${basePath}/upload-complete?filename=${encodedName}`, {
    method: 'POST',
  });
  if (onProgress) onProgress(100, totalSize, totalSize);
  return finalized;
}

export const api = {
  // Settings
  getSettings: () => request<AppSettings>('/api/settings'),
  updateSettings: (body: Partial<AppSettings>) =>
    request<AppSettings>('/api/settings', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  estimateCost: (session_type: SessionType, total_active_minutes: number, active_player_count: number) =>
    request<CostEstimate>('/api/settings/estimate-cost', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_type, total_active_minutes, active_player_count }),
    }),
  getGoogleAuthUrl: () => request<{ auth_url: string }>('/api/settings/google/auth-url'),
  saveYouTubeCookies: (cookies_txt: string) =>
    request<{ youtube_cookies_configured: boolean; youtube_cookies_count: number }>('/api/settings/youtube-cookies', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cookies_txt }),
    }),
  clearYouTubeCookies: () =>
    request<{ youtube_cookies_configured: boolean; youtube_cookies_count: number }>('/api/settings/youtube-cookies', {
      method: 'DELETE',
    }),

  // Roster
  listRoster: () => request<Player[]>('/api/roster'),
  createPlayer: (body: Omit<Player, 'id'>) =>
    request<Player>('/api/roster', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updatePlayer: (id: string, body: Partial<Player>) =>
    request<Player>(`/api/roster/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  deletePlayer: (id: string) => request<void>(`/api/roster/${id}`, { method: 'DELETE' }),
  uploadPlayerPhoto: (id: string, file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return request<Player>(`/api/roster/${id}/photo`, { method: 'POST', body: fd });
  },
  deletePlayerPhoto: (id: string) => request<Player>(`/api/roster/${id}/photo`, { method: 'DELETE' }),
  importRosterCsv: (file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return request<{ imported: number; updated: number; total_candidates: number }>('/api/roster/import-csv', {
      method: 'POST',
      body: fd,
    });
  },

  // Drill Library
  listDrills: (category?: string, q?: string) => {
    const params = new URLSearchParams();
    if (category && category !== 'All') params.set('category', category);
    if (q) params.set('q', q);
    const qs = params.toString();
    return request<DrillTemplate[]>(`/api/drills${qs ? `?${qs}` : ''}`);
  },
  createDrill: (body: {
    name: string;
    category: string;
    segment_type: 'drill' | 'scrimmage';
    default_prompt: string;
    default_court_zone: CourtZone;
    source_references?: DrillReference[];
  }) =>
    request<DrillTemplate>('/api/drills', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateDrill: (id: string, body: Partial<DrillTemplate> & { append_reference?: DrillReference }) =>
    request<DrillTemplate>(`/api/drills/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  deleteDrill: (id: string) => request<void>(`/api/drills/${id}`, { method: 'DELETE' }),
  learnDrillFromYoutube: async (body: {
    youtube_url: string;
    drill_id?: string | null;
    drill_name?: string;
    existing_prompt?: string;
    start_ts?: string;
    end_ts?: string;
    focus_notes?: string;
  }): Promise<DrillEnhancementResult> => {
    const started = await request<{ job_id: string }>('/api/drills/learn-youtube/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return pollKnowledgeJob<DrillEnhancementResult>(`/api/drills/learn-youtube/jobs/${started.job_id}`);
  },

  // Team Playbook Knowledge Base
  listPlaybook: () => request<PlaybookEntry[]>('/api/playbook'),
  createManualPlaybook: (body: {
    title: string;
    category: string;
    summary: string;
    grading_rules: string;
    key_principles?: string[];
  }) =>
    request<PlaybookEntry>('/api/playbook/manual', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  learnPlaybookFromYoutube: async (body: {
    youtube_url: string;
    title?: string;
    category: string;
    start_ts?: string;
    end_ts?: string;
    focus_notes?: string;
  }): Promise<PlaybookEntry> => {
    const started = await request<{ job_id: string }>('/api/playbook/learn-youtube/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return pollKnowledgeJob<PlaybookEntry>(`/api/playbook/jobs/${started.job_id}`);
  },
  uploadPlaybookDoc: async (
    file: File,
    title: string,
    category: string,
    focusNotes: string,
  ): Promise<PlaybookEntry> => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('title', title);
    fd.append('category', category);
    fd.append('focus_notes', focusNotes);
    const started = await request<{ job_id: string }>('/api/playbook/upload-doc/jobs', {
      method: 'POST',
      body: fd,
    });
    return pollKnowledgeJob<PlaybookEntry>(`/api/playbook/jobs/${started.job_id}`);
  },
  updatePlaybookEntry: (id: string, body: Partial<PlaybookEntry>) =>
    request<PlaybookEntry>(`/api/playbook/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  deletePlaybookEntry: (id: string) => request<void>(`/api/playbook/${id}`, { method: 'DELETE' }),

  // Official GameStats Parser
  parseStatsCsv: (file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return request<ParsedStatsLedger>('/api/stats/parse-csv', { method: 'POST', body: fd });
  },
  parseStatsSheet: (sheet_url_or_id: string) =>
    request<ParsedStatsLedger>('/api/stats/parse-sheet', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sheet_url_or_id }),
    }),

  // Sessions & Swarm
  listSessions: () => request<SessionListItem[]>('/api/sessions'),
  getSession: (id: string) => request<SessionDetail>(`/api/sessions/${id}`),
  createSession: (body: {
    session_type: SessionType;
    title: string;
    session_date: string;
    opponent: string;
    coach_email: string;
    our_jersey_color?: string;
    opponent_jersey_color?: string;
    first_half_basket?: string;
    segments: {
      start_ts: string;
      end_ts: string;
      segment_type: SegmentType;
      drill_template_id?: string | null;
      drill_name: string;
      prompt: string;
      court_zone: CourtZone;
      save_to_library: boolean;
      drill_category: string;
      scrimmage_teams?: { dark?: string; light?: string } | null;
    }[];
    official_stats: Record<string, unknown> | null;
  }) =>
    request<SessionDetail>('/api/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  importSessionVideoUrl: async (
    sessionId: string,
    videoUrl: string,
    onProgress?: (job: VideoImportJobStatus) => void,
  ): Promise<VideoImportJobStatus> => {
    const started = await request<VideoImportJobStatus>(`/api/sessions/${sessionId}/import-video-url`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ video_url: videoUrl }),
    });
    if (onProgress) onProgress(started);

    const deadline = Date.now() + 20 * 60 * 1000; // up to 20 min for huge multi-GB exports
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 1000));
      const job = await request<VideoImportJobStatus>(
        `/api/sessions/${sessionId}/import-video-url/${started.job_id}`,
      );
      if (onProgress) onProgress(job);
      if (job.status === 'ready') return job;
      if (job.status === 'failed') {
        throw new Error(job.error || job.message || 'Hudl video import failed.');
      }
    }
    throw new Error('Hudl video import timed out after 20 minutes.');
  },
  uploadSessionVideo: (
    sessionId: string,
    file: File,
    onProgress?: (pct: number, loadedBytes: number, totalBytes: number) => void,
    useGcsDirect = false,
  ): Promise<SessionDetail> =>
    uploadLargeVideo<SessionDetail>(`/api/sessions/${sessionId}`, file, 'hudl_film.mp4', onProgress, useGcsDirect),
  deleteSessionVideo: (sessionId: string) =>
    request<SessionDetail>(`/api/sessions/${sessionId}/video`, { method: 'DELETE' }),
  runSessionSwarm: (sessionId: string) =>
    request<SessionDetail>(`/api/sessions/${sessionId}/run`, { method: 'POST' }),
  updateCoachNotes: (sessionId: string, reportId: string, coach_notes: string, overall_grade?: string) =>
    request<ReportCard>(`/api/sessions/${sessionId}/reports/${reportId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ coach_notes, overall_grade }),
    }),
  publishToDrive: (sessionId: string, sendEmail = true) =>
    request<{
      drive: {
        published_to_drive: boolean;
        target_path: string;
        folder_url: string;
        team_summary_doc_url: string;
        message: string;
      };
      email: {
        sent: boolean;
        provider: string;
        to: string;
        subject: string;
        message?: string;
        html_preview?: string;
      } | null;
    }>(`/api/sessions/${sessionId}/publish-drive?send_email=${sendEmail}`, {
      method: 'POST',
    }),
  deleteSession: (sessionId: string) => request<void>(`/api/sessions/${sessionId}`, { method: 'DELETE' }),

  // Opponent Scout & Reusable Focus Library
  listScoutFocusTemplates: () => request<ScoutFocusTemplate[]>('/api/opponent-scouts/focus-templates'),
  createScoutFocusTemplate: (body: {
    name: string;
    description?: string;
    prompt_instructions?: string;
    default_enabled?: boolean;
  }) =>
    request<ScoutFocusTemplate>('/api/opponent-scouts/focus-templates', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  deleteScoutFocusTemplate: (templateId: string) =>
    request<void>(`/api/opponent-scouts/focus-templates/${templateId}`, { method: 'DELETE' }),
  inspectHudlStream: (hudl_url: string) =>
    request<HudlStreamInspectResponse>('/api/opponent-scouts/inspect-stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ hudl_url }),
    }),
  listOpponentProfiles: () => request<import('../types').OpponentProfileListItem[]>('/api/opponent-scouts/profiles'),
  getOpponentProfile: (teamName: string) =>
    request<import('../types').OpponentProfileDetail>(
      `/api/opponent-scouts/profiles/${encodeURIComponent(teamName)}`,
    ),
  listOpponentScouts: () => request<OpponentScoutListItem[]>('/api/opponent-scouts'),
  getOpponentScout: (scoutId: string) => request<OpponentScoutDetail>(`/api/opponent-scouts/${scoutId}`),
  createOpponentScout: (body: {
    title: string;
    game_date: string;
    hudl_url: string;
    team_a_name: string;
    team_a_color: string;
    team_a_roster_text?: string;
    team_b_name: string;
    team_b_color: string;
    team_b_roster_text?: string;
    start_ts: string;
    end_ts: string;
    focus_target_team: FocusTargetTeam;
    selected_focuses: string[];
    custom_focus_notes: string;
    official_score_team_a?: number | null;
    official_score_team_b?: number | null;
  }) =>
    request<OpponentScoutDetail>('/api/opponent-scouts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateOpponentScoutOfficialScore: (
    scoutId: string,
    body: {
      official_score_team_a: number | null;
      official_score_team_b: number | null;
    },
  ) =>
    request<OpponentScoutDetail>(`/api/opponent-scouts/${scoutId}/official-score`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateOpponentScoutFocuses: (
    scoutId: string,
    body: {
      focus_target_team: FocusTargetTeam;
      selected_focuses: string[];
      custom_focus_notes: string;
      team_a_roster_text?: string;
      team_b_roster_text?: string;
    },
  ) =>
    request<OpponentScoutDetail>(`/api/opponent-scouts/${scoutId}/focuses`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  uploadOpponentScoutVideo: (
    scoutId: string,
    file: File,
    onProgress?: (pct: number, loadedBytes: number, totalBytes: number) => void,
    useGcsDirect = false,
  ): Promise<OpponentScoutDetail> =>
    uploadLargeVideo<OpponentScoutDetail>(
      `/api/opponent-scouts/${scoutId}`,
      file,
      'opponent_film.mp4',
      onProgress,
      useGcsDirect,
    ),
  runOpponentScout: (scoutId: string) =>
    request<OpponentScoutDetail>(`/api/opponent-scouts/${scoutId}/run`, { method: 'POST' }),
  cancelOpponentScout: (scoutId: string) =>
    request<OpponentScoutDetail>(`/api/opponent-scouts/${scoutId}/cancel`, { method: 'POST' }),
  resynthesizeOpponentScout: (scoutId: string) =>
    request<OpponentScoutDetail>(`/api/opponent-scouts/${scoutId}/resynthesize`, { method: 'POST' }),
  updateOpponentScoutEvents: (scoutId: string, events: OpponentScoutEvent[]) =>
    request<OpponentScoutDetail>(`/api/opponent-scouts/${scoutId}/events`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ events }),
    }),
  publishOpponentScoutDrive: (scoutId: string) =>
    request<{
      published_to_drive: boolean;
      target_path: string;
      folder_url: string;
      doc_url: string;
      message: string;
    }>(`/api/opponent-scouts/${scoutId}/publish-drive`, { method: 'POST' }),
  deleteOpponentScoutVideo: (scoutId: string) =>
    request<OpponentScoutDetail>(`/api/opponent-scouts/${scoutId}/video`, { method: 'DELETE' }),
  deleteOpponentScout: (scoutId: string) =>
    request<void>(`/api/opponent-scouts/${scoutId}`, { method: 'DELETE' }),

  // Live Game Watcher & Automated XLSX Exporter
  inspectLiveStream: (stream_url: string) =>
    request<LiveStreamInspectResponse>('/api/live-games/inspect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ stream_url }),
    }),
  listLiveGames: () => request<LiveGameListItem[]>('/api/live-games'),
  getLiveGame: (gameId: string) => request<LiveGameDetail>(`/api/live-games/${gameId}`),
  createLiveGame: (body: {
    stream_url: string;
    title?: string;
    file_prefix?: string;
    game_date?: string;
    scheduled_start_at?: string;
    our_team_name: string;
    our_jersey_color: string;
    opponent_name: string;
    opponent_jersey_color: string;
    quarter_length_min?: number;
    timezone_name?: string;
    starting_five?: string[];
    auto_upload_drive?: boolean;
  }) =>
    request<LiveGameDetail>('/api/live-games', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  startLiveGameNow: (gameId: string) =>
    request<LiveGameDetail>(`/api/live-games/${gameId}/start-now`, { method: 'POST' }),
  overrideLiveGamePhase: (
    gameId: string,
    action: 'start_now' | 'mark_tipoff' | 'mark_halftime' | 'resume_play' | 'end_and_export' | 'stop',
    period?: number,
  ) =>
    request<LiveGameDetail>(`/api/live-games/${gameId}/phase`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, period }),
    }),
  updateLiveGameJerseys: (gameId: string, updates: Array<{ player_id: string; game_jersey: string }>) =>
    request<LiveGameDetail>(`/api/live-games/${gameId}/jerseys`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ updates }),
    }),
  addLiveGameEvent: (
    gameId: string,
    body: {
      event: LivePbPEventName;
      team_side: LiveTeamSide;
      player_jersey?: string;
      player?: string;
      period: number;
      game_time: string;
      notes?: string;
    },
  ) =>
    request<LiveGameDetail>(`/api/live-games/${gameId}/events`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  deleteLiveGameEvent: (gameId: string, eventIdx: number) =>
    request<LiveGameDetail>(`/api/live-games/${gameId}/events/${eventIdx}`, { method: 'DELETE' }),
  publishLiveGameDrive: (gameId: string) =>
    request<{
      published_to_drive: boolean;
      target_path: string;
      folder_url: string;
      box_file_url: string;
      pbp_file_url: string;
      message: string;
    }>(`/api/live-games/${gameId}/publish-drive`, { method: 'POST' }),
  deleteLiveGame: (gameId: string) =>
    request<void>(`/api/live-games/${gameId}`, { method: 'DELETE' }),

  createShareLink: (body: { kind: 'scout' | 'game'; target_id: string; expires_in_days?: number }) =>
    request<ShareLinkCreated>('/api/share-links', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  listShareLinks: (kind?: 'scout' | 'game', targetId?: string) => {
    const params = new URLSearchParams();
    if (kind) params.set('kind', kind);
    if (targetId) params.set('target_id', targetId);
    const qs = params.toString();
    return request<ShareLink[]>(`/api/share-links${qs ? `?${qs}` : ''}`);
  },
  revokeShareLink: (id: string) => request<void>(`/api/share-links/${id}`, { method: 'DELETE' }),
  getSharedView: (token: string) => request<SharedView>(`/api/share/${encodeURIComponent(token)}`),
};
