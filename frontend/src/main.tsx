import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './styles/design-system.css';
import App from './App.tsx';
import { PublicShareView } from './components/PublicShareView.tsx';
import { ToastProvider } from './components/ui/ToastProvider.tsx';

function shareTokenFromPath(pathname: string): string | null {
  const match = pathname.match(/^\/share\/([^/]+)\/?$/);
  return match ? decodeURIComponent(match[1]) : null;
}

const shareToken = shareTokenFromPath(window.location.pathname);

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ToastProvider>
      {shareToken ? <PublicShareView token={shareToken} /> : <App />}
    </ToastProvider>
  </StrictMode>,
);
