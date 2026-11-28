import type {
  AppSettings,
  CostEstimate,
  CourtZone,
  DrillTemplate,
  ParsedStatsLedger,
  Player,
  ReportCard,
  SegmentType,
  SessionDetail,
  SessionListItem,
  SessionType,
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
  }) =>
    request<DrillTemplate>('/api/drills', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateDrill: (id: string, body: Partial<DrillTemplate>) =>
    request<DrillTemplate>(`/api/drills/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  deleteDrill: (id: string) => request<void>(`/api/drills/${id}`, { method: 'DELETE' }),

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
    }[];
    official_stats: Record<string, unknown> | null;
  }) =>
    request<SessionDetail>('/api/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  uploadSessionVideo: (
    sessionId: string,
    file: File,
    onProgress?: (pct: number, loadedBytes: number, totalBytes: number) => void,
  ) =>
    new Promise<SessionDetail>((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      const url = `/api/sessions/${sessionId}/upload-video`;
      xhr.open('POST', url);
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable && onProgress) {
          const pct = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
          onProgress(pct, ev.loaded, ev.total);
        }
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText));
          } catch {
            reject(new Error(`Invalid JSON response from POST ${url}`));
          }
        } else {
          let detail = `Video upload failed (HTTP ${xhr.status})`;
          try {
            const parsed = JSON.parse(xhr.responseText);
            if (parsed.detail) detail = parsed.detail;
          } catch {
            if (xhr.status === 413) {
              detail = 'Video file exceeded proxy upload size limit (HTTP 413).';
            }
          }
          reject(new Error(detail));
        }
      };
      xhr.onerror = () => {
        reject(
          new Error(
            `Network connection dropped while uploading "${file.name}" to POST ${url}. Check backend container logs ("docker compose logs backend") and available disk space.`,
          ),
        );
      };
      xhr.ontimeout = () => {
        reject(new Error(`Upload timed out for "${file.name}".`));
      };
      const fd = new FormData();
      fd.append('file', file);
      xhr.send(fd);
    }),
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
};
