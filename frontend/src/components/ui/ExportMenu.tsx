import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ChevronDown } from 'lucide-react';

export interface ActionMenuItem {
  id: string;
  label: string;
  icon?: ReactNode;
  href?: string;
  download?: boolean;
  danger?: boolean;
  dividerBefore?: boolean;
  onClick?: () => void;
}

interface Props {
  label: string;
  icon?: ReactNode;
  items: ActionMenuItem[];
  disabled?: boolean;
}

export function ExportMenu({ label, icon, items, disabled = false }: Props) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    function onDocClick(e: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') setOpen(false);
    }
    document.addEventListener('mousedown', onDocClick);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  return (
    <div className="action-menu" ref={rootRef}>
      <button
        type="button"
        className="btn btn-secondary"
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((prev) => !prev)}
      >
        {icon}
        <span>{label}</span>
        <ChevronDown size={14} />
      </button>

      {open && (
        <div className="action-menu-popover" role="menu">
          {items.map((item) => (
            <div key={item.id}>
              {item.dividerBefore && <div className="action-menu-divider" />}
              {item.href ? (
                <a
                  href={item.href}
                  download={item.download}
                  className={`action-menu-item ${item.danger ? 'danger' : ''}`}
                  role="menuitem"
                  onClick={() => setOpen(false)}
                >
                  {item.icon}
                  <span>{item.label}</span>
                </a>
              ) : (
                <button
                  type="button"
                  className={`action-menu-item ${item.danger ? 'danger' : ''}`}
                  role="menuitem"
                  onClick={() => {
                    setOpen(false);
                    item.onClick?.();
                  }}
                >
                  {item.icon}
                  <span>{item.label}</span>
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
