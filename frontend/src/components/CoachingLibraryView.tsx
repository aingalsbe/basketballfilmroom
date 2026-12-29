import { BookMarked, BookOpen } from 'lucide-react';
import { DrillLibraryView } from './DrillLibraryView';
import { PlaybookView } from './PlaybookView';
import type { DrillTemplate, PlaybookEntry } from '../types';

export type LibrarySubTab = 'drills' | 'playbook';

interface Props {
  activeTab: LibrarySubTab;
  onChangeTab: (tab: LibrarySubTab) => void;
  drills: DrillTemplate[];
  playbookEntries: PlaybookEntry[];
  onRefresh: () => void;
}

export function CoachingLibraryView({
  activeTab,
  onChangeTab,
  drills,
  playbookEntries,
  onRefresh,
}: Props) {
  return (
    <div>
      <div style={{ marginBottom: 18 }}>
        <div className="segmented" role="tablist" aria-label="Coaching Library Categories">
          <button
            id="library-tab-drills"
            type="button"
            role="tab"
            aria-selected={activeTab === 'drills'}
            className={activeTab === 'drills' ? 'active' : ''}
            onClick={() => onChangeTab('drills')}
          >
            <BookOpen size={15} /> Drill Library ({drills.length})
          </button>
          <button
            id="library-tab-playbook"
            type="button"
            role="tab"
            aria-selected={activeTab === 'playbook'}
            className={activeTab === 'playbook' ? 'active' : ''}
            onClick={() => onChangeTab('playbook')}
          >
            <BookMarked size={15} /> Playbook ({playbookEntries.length})
          </button>
        </div>
      </div>

      {activeTab === 'drills' ? (
        <DrillLibraryView drills={drills} onRefresh={onRefresh} />
      ) : (
        <PlaybookView entries={playbookEntries} onRefresh={onRefresh} />
      )}
    </div>
  );
}
