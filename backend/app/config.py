"""Application configuration for CourtIQ Basketball Film Room Agent Swarm."""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Gemini API
    gemini_api_key: str = ""
    gemini_flash_model: str = "gemini-3.8-flash"
    gemini_pro_model: str = "gemini-3.8-flash"
    gemini_lite_model: str = "gemini-3.5-flash-lite"  # Pass 0 coarse dead-time scanner (2.5x cheaper)
    gemini_fallback_model: str = "gemini-3.6-flash"
    gemini_fallback_models: str = "gemini-3.6-flash,gemini-3.5-flash-lite,gemini-4-hydrogen"  # Multi-tier 503 fallback chain
    gemini_video_fps: float = 2.0            # Override 1 FPS default for fast basketball action
    gemini_video_resolution: str = "HIGH"    # Full-court resolution (HIGH sharpens distant Hudl jerseys)
    gemini_half_court_resolution: str = "MEDIUM"  # Half-court crops already zoom 1.72x -> ~45% fewer tokens
    gemini_watcher_thinking: str = "MEDIUM"  # LOW | MEDIUM | HIGH
    gemini_stage3_thinking: str = "MEDIUM"   # Stage 3 Segment Graders & Player Scouts (fast & crisp)
    gemini_grader_thinking: str = "HIGH"     # Stage 4 Head Coach Synthesizer & Playbook synthesis
    gemini_direct_upload_max_mb: int = 1800  # Full-court MP4s <= 1.8 GB upload once & slice via video_metadata offsets
    enable_dead_time_filter: bool = True     # Pass 0 skips halftime, timeouts, water breaks on long unsegmented film

    # Google Cloud Storage & Vertex AI (optional cloud-native upgrade — removes 2 GB Files API cap & local slicing)
    use_vertex_ai: bool = False
    gcp_project_id: str = ""
    gcp_location: str = "global"
    gcs_bucket_name: str = ""
    gcs_prefix: str = "courtiq"
    google_application_credentials: str = ""

    # Database & Storage
    database_url: str = "sqlite:///./data/courtiq.db"
    storage_dir: str = "./data/storage"

    # Google Drive Folder Structure (under Basketball/)
    google_drive_root_folder: str = "Basketball"
    google_drive_game_reports_folder: str = "Game Film Reports"
    google_drive_practice_reports_folder: str = "Practice Film Reports"
    google_drive_opponent_scout_folder: str = "Opponent Scout Reports"
    google_drive_game_stats_folder: str = "Game Statistics"

    # Live Game Watcher defaults (8-min HS quarters, US Central timezone)
    live_chunk_seconds: int = 30
    live_max_runtime_minutes: int = 210
    live_wake_lead_minutes: int = 10
    local_timezone: str = "America/Chicago"
    youtube_cookies_file: str = "./data/youtube_cookies.txt"

    # Google Workspace OAuth 2.0
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/settings/google/callback"
    google_token_file: str = "./data/google_token.json"

    # Coach Email Delivery
    email_provider: str = "console"  # gmail | smtp | resend | console
    coach_default_email: str = "coach@example.com"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "courtiq@example.com"
    resend_api_key: str = ""

    # Frontend / CORS (supports local dev, Docker port 8080, and DigitalOcean custom domain)
    frontend_url: str = "http://localhost:8080"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080,http://127.0.0.1:8080"

    # Cloudflare Access (app-side JWT validation). Fail closed unless AUTH_MODE=dev.
    auth_mode: str = ""
    cf_access_team_domain: str = ""
    cf_access_aud: str = ""
    courtiq_allowed_emails: str = ""
    oauth_state_ttl_seconds: int = 600
    youtube_cookies_max_bytes: int = 262144
    share_rate_limit_per_minute: int = 30
    enable_api_docs: bool = False

    # Swarm / Media Tuning
    practice_window_seconds: int = 150  # 2.5 min chunks for practice drills
    game_window_seconds: int = 135      # 2.25 min chunks for full-court games (smaller payload avoids 503 spikes)
    window_overlap_seconds: int = 8     # 8s overlap so reps crossing boundaries aren't missed
    max_parallel_watchers: int = 2      # Keep to 2 concurrent high-res video streams to avoid Gemini 503 bursts
    watcher_launch_stagger_sec: float = 2.0  # Gentle stagger between parallel video watcher launches
    max_parallel_scouts: int = 6
    player_scout_batch_size: int = 4    # Grade up to 4 active players per Stage 3 call for speed & side-by-side calibration

    @property
    def fallback_model_chain(self) -> list[str]:
        ordered: list[str] = []
        for raw in [self.gemini_fallback_model, *self.gemini_fallback_models.split(",")]:
            cleaned = raw.strip()
            if cleaned and cleaned not in ordered:
                ordered.append(cleaned)
        return ordered

    @property
    def auth_dev_bypass(self) -> bool:
        return self.auth_mode.strip().lower() == "dev"

    @property
    def api_docs_enabled(self) -> bool:
        return self.auth_dev_bypass or bool(self.enable_api_docs)

    @property
    def allowed_email_set(self) -> set[str]:
        return {part.strip().lower() for part in self.courtiq_allowed_emails.split(",") if part.strip()}

    @property
    def cf_access_certs_url(self) -> str:
        domain = self.cf_access_team_domain.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        return f"https://{domain}/cdn-cgi/access/certs" if domain else ""

    @property
    def cf_access_issuer(self) -> str:
        domain = self.cf_access_team_domain.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        return f"https://{domain}" if domain else ""

    @property
    def cors_origin_list(self) -> list[str]:
        origins = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        if self.frontend_url.strip() and self.frontend_url.strip() not in origins:
            origins.append(self.frontend_url.strip())
        return origins

    @property
    def storage_path(self) -> Path:
        path = Path(self.storage_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def has_vertex_ai(self) -> bool:
        return bool(self.use_vertex_ai and self.gcp_project_id.strip())

    @property
    def has_gcs_storage(self) -> bool:
        return bool(self.gcs_bucket_name.strip())

    @property
    def use_cloud_video_pipeline(self) -> bool:
        """True when both Vertex AI and a GCS bucket are configured for native gs:// video ingestion."""
        return self.has_vertex_ai and self.has_gcs_storage

    @property
    def has_gemini_key(self) -> bool:
        return bool((self.gemini_api_key and self.gemini_api_key.strip()) or self.has_vertex_ai)

    def target_drive_folder_path(self, session_type: str) -> list[str]:
        """Return the Google Drive folder hierarchy for a session type."""
        if session_type == "opponent_scout":
            sub = self.google_drive_opponent_scout_folder
        elif session_type == "game":
            sub = self.google_drive_game_reports_folder
        else:
            sub = self.google_drive_practice_reports_folder
        return [self.google_drive_root_folder, sub]


settings = Settings()
