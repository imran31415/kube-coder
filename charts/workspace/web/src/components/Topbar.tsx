import { theme, skin, paletteOpen } from '../store/ui';
import { Button } from './primitives/Button';
import { Icon } from './Icon';
import { HealthDot } from './HealthDot';
import { MetricsBar } from './MetricsBar';
import { ReadOnlyPill } from './MutatorOnly';
import { SystemAppsMenu } from './SystemAppsMenu';
import { WaitingBadge } from './WaitingBadge';
import { StreamStatus } from './StreamStatus';
import { SignInExpiryBadge } from './SignInExpiryBadge';
import { navigate, HOME_PATH } from '../store/router';
import { drawerOpen, sheetOpen } from '../store/ui';
import './Topbar.css';

export function Topbar() {
  const isDark = theme.value !== 'light';
  // The Retro skin has one palette (#1119), so there is no light/dark to flip.
  const showThemeToggle = skin.value !== 'retro';
  return (
    <header class="topbar" role="banner">
      <button
        type="button"
        class="brand brand-button"
        onClick={() => {
          // Close any open overlays first, then return to the home route so
          // the brand mark consistently behaves as a "back to home" anchor.
          drawerOpen.value = null;
          sheetOpen.value = null;
          paletteOpen.value = false;
          navigate(HOME_PATH);
        }}
        aria-label="Go to home (Chat)"
        title="Home — Chat"
      >
        <span class="brand-mark" aria-hidden>kc</span>
        <span class="brand-name">kube-coder</span>
        <span class="brand-tag" aria-label="next-generation dashboard">next</span>
        <HealthDot />
      </button>
      <button
        type="button"
        class="topbar-search"
        onClick={() => (paletteOpen.value = true)}
        aria-label="Open command palette"
      >
        <Icon name="search" size={14} />
        <span>Search or jump to…</span>
        <kbd class="topbar-kbd">⌘K</kbd>
      </button>
      <div class="topbar-actions">
        <StreamStatus />
        <WaitingBadge />
        <SignInExpiryBadge />
        <ReadOnlyPill />
        <MetricsBar />
        <SystemAppsMenu />
        {showThemeToggle && (
          <Button
            variant="ghost"
            size="sm"
            iconOnly
            aria-label={isDark ? 'Switch to light theme' : 'Switch to dark theme'}
            onClick={() => (theme.value = isDark ? 'light' : 'dark')}
            title={isDark ? 'Switch to light theme' : 'Switch to dark theme'}
          >
            <Icon name={isDark ? 'sun' : 'moon'} size={16} />
          </Button>
        )}
      </div>
    </header>
  );
}
