export function LoadingSkeleton({ lines = 4 }: { lines?: number }) {
  return (
    <div className="panel" aria-busy="true" aria-label="Loading content">
      <div className="skeleton-line" style={{ width: '36%', height: 20, marginBottom: 16 }} />
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {Array.from({ length: lines }).map((_, idx) => (
          <div
            key={idx}
            className="skeleton-line"
            style={{ width: idx === lines - 1 ? '62%' : '100%' }}
          />
        ))}
      </div>
    </div>
  );
}
