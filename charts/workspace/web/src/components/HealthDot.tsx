import { useEffect, useState } from 'preact/hooks';
import { getHealth, type Health } from '../api/system';
import './HealthDot.css';

type State = 'unknown' | 'healthy' | 'degraded' | 'down';

/**
 * One boolean per service the workspace runs. /health reports
 * `services.<name>.status` ('up' | 'down' | 'disabled'); a 'disabled' service
 * (turned off in Helm, or absent from the lean `core` image, #1038) is left
 * out rather than counted as down. The flat `vscode: true` shape is the older
 * one, still read as a fallback.
 */
export function healthChecks(h: Health): boolean[] {
  const services = h.services as Record<string, { status?: string }> | undefined;
  if (services && typeof services === 'object') {
    return ['vscode', 'terminal', 'browser']
      .map((k) => services[k]?.status)
      .filter((st) => st !== undefined && st !== 'disabled')
      .map((st) => st === 'up');
  }
  return [h.vscode, h.terminal, h.browser].map(Boolean);
}

export function HealthDot() {
  const [state, setState] = useState<State>('unknown');
  const [tip, setTip] = useState<string>('Checking…');

  async function tick() {
    try {
      const checks = healthChecks(await getHealth());
      const ok = checks.filter(Boolean).length;
      if (ok === checks.length) {
        setState('healthy');
        setTip('All workspace services healthy');
      } else if (ok > 0) {
        setState('degraded');
        setTip(`${ok}/${checks.length} services up`);
      } else {
        setState('down');
        setTip('All services down');
      }
    } catch {
      setState('down');
      setTip('Health endpoint unreachable');
    }
  }

  useEffect(() => {
    void tick();
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      void tick();
    }, 30_000);
    return () => clearInterval(id);
  }, []);

  return (
    <span class={`health-dot health-dot-${state}`} title={tip} aria-label={tip} role="status">
      <span class="health-dot-core" />
    </span>
  );
}
