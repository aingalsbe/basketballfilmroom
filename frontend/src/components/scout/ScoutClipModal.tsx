import { useEffect, useRef, useState } from 'react';
import { Film, RotateCcw, RotateCw, X } from 'lucide-react';

interface Props {
  scoutId: string;
  title: string;
  targetTimestamp: string;
  targetSec: number;
  onClose: () => void;
}

export function ScoutClipModal({ scoutId, title, targetTimestamp, targetSec, onClose }: Props) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [playbackRate, setPlaybackRate] = useState<number>(1);
  const [videoError, setVideoError] = useState('');
  const seekStart = Math.max(0, targetSec - 3);
  const streamUrl = `/api/opponent-scouts/${scoutId}/video-stream`;

  useEffect(() => {
    function handleKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose();
    }
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [onClose]);

  useEffect(() => {
    const vid = videoRef.current;
    if (!vid) return;
    if (vid.readyState >= 1) {
      vid.currentTime = seekStart;
      vid.playbackRate = playbackRate;
      void vid.play().catch(() => {});
    }
  }, [seekStart, playbackRate]);

  function handleLoadedMetadata() {
    const vid = videoRef.current;
    if (!vid) return;
    vid.currentTime = seekStart;
    vid.playbackRate = playbackRate;
    void vid.play().catch(() => {});
  }

  function nudge(deltaSec: number) {
    const vid = videoRef.current;
    if (!vid) return;
    vid.currentTime = Math.max(0, vid.currentTime + deltaSec);
  }

  function changeRate(rate: number) {
    setPlaybackRate(rate);
    if (videoRef.current) {
      videoRef.current.playbackRate = rate;
    }
  }

  return (
    <div
      className="modal-backdrop no-print"
      role="dialog"
      aria-modal="true"
      aria-label={`Verify film clip at ${targetTimestamp}`}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-card" style={{ maxWidth: 840, width: '94vw', padding: 18 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, marginBottom: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <Film size={17} color="var(--hipfog-secondary)" />
            <strong style={{ fontSize: 15 }}>{title}</strong>
            <span className="tag tag-accent mono">[{targetTimestamp}]</span>
            <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>(3s pre-roll)</span>
          </div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close video player">
            <X size={16} /> Close
          </button>
        </div>

        {videoError ? (
          <div className="callout callout-danger" style={{ marginBottom: 12 }}>
            {videoError}
          </div>
        ) : (
          <div style={{ background: '#0B1220', borderRadius: 'var(--radius-sm)', overflow: 'hidden', marginBottom: 12 }}>
            <video
              ref={videoRef}
              src={streamUrl}
              controls
              playsInline
              preload="metadata"
              onLoadedMetadata={handleLoadedMetadata}
              onError={() =>
                setVideoError(
                  'Unable to stream this film clip. The stored video may have been deleted or expired.',
                )
              }
              style={{ width: '100%', maxHeight: '62vh', display: 'block' }}
            />
          </div>
        )}

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => nudge(-5)}>
              <RotateCcw size={13} /> -5s
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => {
                if (videoRef.current) {
                  videoRef.current.currentTime = seekStart;
                  void videoRef.current.play().catch(() => {});
                }
              }}
            >
              Replay [{targetTimestamp}]
            </button>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => nudge(5)}>
              +5s <RotateCw size={13} />
            </button>
          </div>

          <div className="segmented" aria-label="Playback Speed">
            {[0.5, 1, 1.5].map((rate) => (
              <button
                key={rate}
                type="button"
                className={playbackRate === rate ? 'active' : ''}
                onClick={() => changeRate(rate)}
              >
                {rate}x
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
