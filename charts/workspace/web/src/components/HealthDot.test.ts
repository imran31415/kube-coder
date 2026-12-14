import { describe, expect, it } from 'vitest';
import { healthChecks } from './HealthDot';

describe('healthChecks', () => {
  it('reads the nested services map /health actually returns', () => {
    expect(
      healthChecks({
        status: 'healthy',
        services: {
          vscode: { status: 'up' },
          terminal: { status: 'up' },
          browser: { status: 'down' },
        },
      }),
    ).toEqual([true, true, false]);
  });

  it('leaves disabled services out instead of counting them down (#1038 core image)', () => {
    expect(
      healthChecks({
        status: 'healthy',
        services: {
          vscode: { status: 'disabled' },
          terminal: { status: 'up' },
          browser: { status: 'disabled' },
        },
      }),
    ).toEqual([true]);
  });

  it('still accepts the older flat boolean shape', () => {
    expect(healthChecks({ vscode: true, terminal: true, browser: false })).toEqual([
      true,
      true,
      false,
    ]);
  });
});
