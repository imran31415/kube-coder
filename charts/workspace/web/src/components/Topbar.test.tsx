import { render, screen } from '@testing-library/preact';
import { describe, expect, it, beforeEach, vi } from 'vitest';

// The topbar's metrics / health / waiting widgets poll the API and are not
// what these tests are about; stub them so nothing makes a request.
vi.mock('./MetricsBar', () => ({ MetricsBar: () => null }));
vi.mock('./HealthDot', () => ({ HealthDot: () => null }));
vi.mock('./WaitingBadge', () => ({ WaitingBadge: () => null }));
vi.mock('./SystemAppsMenu', () => ({ SystemAppsMenu: () => null }));

import { Topbar } from './Topbar';
import { skin, theme } from '../store/ui';

beforeEach(() => {
  skin.value = 'default';
  theme.value = 'system';
});

describe('Topbar theme toggle (#1119)', () => {
  it('shows the light/dark toggle in the Slate skin', () => {
    render(<Topbar />);
    expect(screen.getByRole('button', { name: /Switch to (light|dark) theme/ })).toBeInTheDocument();
  });

  it('hides it under the Retro skin, which has a single palette', () => {
    skin.value = 'retro';
    render(<Topbar />);
    expect(screen.queryByRole('button', { name: /Switch to (light|dark) theme/ })).toBeNull();
  });
});
