import { navigate, visibleNavGroups, navLabel, WORKSPACE_TAIL } from '../../store/router';
import { sheetOpen, theme, skin } from '../../store/ui';
import { Icon, type IconName } from '../../components/Icon';
import { ROUTE_ICONS } from '../../components/routeIcons';
import { Button } from '../../components/primitives/Button';
import { visibleSystemApps } from '../../config/systemApps';
import { serverMode } from '../../store/server-mode';
import { FACTORY_PATH, factoryEntryPath } from '../../store/factoryView';
import './more.css';

interface MoreEntry {
  label: string;
  icon: IconName;
  onSelect: () => void;
  hint?: string;
}

interface MoreSection {
  title: string;
  entries: MoreEntry[];
}


const ROUTE_HINTS: Record<string, string> = {
  '/mission': 'Every agent — builds, chats, sub-agents — on one board',
  '/board': 'Turn external issues into verified PRs and staged updates',
  '/factory': 'Turn external issues into verified PRs and staged updates',
  '/pulls': 'Open pull requests and whether their checks passed',
  '/walkie': 'Chat with your workspace over the internal loopback preview',
  '/apps': 'Locally-listening services on this workspace',
  '/triggers': 'Webhooks + crons that fire builds',
  '/docs': 'Learn how every feature works',
  '/usage': "How much of each provider's limit is used",
};

function routeEntry(path: string, label?: string): MoreEntry {
  return {
    label: label ?? navLabel(path),
    icon: ROUTE_ICONS[path] ?? 'inbox',
    // "Factory" reopens the view that was open last (workspace or source).
    onSelect: () => {
      navigate(path === FACTORY_PATH ? factoryEntryPath() : path);
      sheetOpen.value = null;
    },
    hint: ROUTE_HINTS[path],
  };
}

export function MoreSheet() {
  const systemAppEntries: MoreEntry[] = visibleSystemApps(serverMode.value).map((app) => ({
    label: app.label,
    icon: app.icon,
    onSelect: () => {
      void app.launch();
      sheetOpen.value = null;
    },
    hint: app.hint,
  }));
  // While the Retro skin is on there is no light/dark to switch (#1119), so
  // the theme flip gives way to a switch to the Slate skin.
  const quickActions: MoreEntry[] = skin.value === 'retro'
    ? [
        {
          label: 'Switch to Slate skin',
          icon: 'settings',
          onSelect: () => {
            skin.value = 'default';
            sheetOpen.value = null;
          },
        },
      ]
    : [
        {
          label: theme.value === 'light' ? 'Switch to dark' : 'Switch to light',
          icon: theme.value === 'light' ? 'moon' : 'sun',
          onSelect: () => {
            theme.value = theme.value === 'light' ? 'dark' : 'light';
            sheetOpen.value = null;
          },
        },
      ];
  // The Workspace sheet: the narrow-screen twin of the rail's Workspace
  // disclosure, opened from the bottom bar's Workspace slot. Same sections
  // as the rail (NAV_GROUPS is the single source of truth), then the
  // Workspace tail (Settings) — everything except Chat, which is the bar's
  // other slot.
  const sections: MoreSection[] = [
    ...(systemAppEntries.length > 0 ? [{ title: 'System Apps', entries: systemAppEntries }] : []),
    { title: 'Quick actions', entries: quickActions },
    ...visibleNavGroups({
      ctoEnabled: serverMode.value.ctoEnabled,
      boardEnabled: serverMode.value.boardEnabled,
      scansEnabled: serverMode.value.scansEnabled,
    }).map((g) => ({
      title: g.title,
      entries: [
        ...(g.landing ? [routeEntry(g.landing, 'Overview')] : []),
        ...g.items.map((i) => routeEntry(i.path)),
      ],
    })),
  ];
  const tailEntries = WORKSPACE_TAIL.map((p) => routeEntry(p));
  return (
    <div class="more">
      {sections.map((sec) => (
        <section key={sec.title} class="more-section" aria-label={sec.title}>
          <h3 class="more-section-title muted">{sec.title}</h3>
          <ul class="more-list">
            {sec.entries.map((e) => (
              <li key={e.label}>
                <button class="more-item" type="button" onClick={e.onSelect}>
                  <span class="more-item-icon"><Icon name={e.icon} size={18} /></span>
                  <div class="more-item-text">
                    <span class="more-item-label">{e.label}</span>
                    {e.hint && <span class="more-item-hint muted">{e.hint}</span>}
                  </div>
                  <span class="more-item-chev"><Icon name="chevron-right" size={14} /></span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
      <ul class="more-list">
        {tailEntries.map((e) => (
          <li key={e.label}>
            <button class="more-item" type="button" onClick={e.onSelect}>
              <span class="more-item-icon"><Icon name={e.icon} size={18} /></span>
              <div class="more-item-text">
                <span class="more-item-label">{e.label}</span>
              </div>
              <span class="more-item-chev"><Icon name="chevron-right" size={14} /></span>
            </button>
          </li>
        ))}
      </ul>
      <div class="more-footer">
        <Button
          variant="secondary"
          onClick={() => (sheetOpen.value = null)}
          style={{ width: '100%' }}
          title="Dismiss this menu"
        >
          <Icon name="close" size={14} /> Done
        </Button>
      </div>
    </div>
  );
}
