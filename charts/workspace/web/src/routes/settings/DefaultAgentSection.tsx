import { useEffect, useState } from 'preact/hooks';
import { getDefaultAssistant, setDefaultAssistant, type DefaultAssistantView } from '../../api/defaultAssistant';
import { listAssistants, type AssistantOption } from '../../api/tasks';
import { assistantMarker, isAssistantReady } from '../../util/assistantReady';
import { Pill } from '../../components/primitives/Pill';
import { pushToast } from '../../store/ui';
import { applyDefaultAssistant } from '../../store/hypervisor';
import '../../components/AssistantPicker.css';

/**
 * Settings → Providers → Default agent (#958). Picks the agent new chats and
 * Builds start on, stored server-side so it survives reloads and applies on
 * every device. Only ready agents can be chosen: a default that cannot run
 * would make every new chat fail.
 */
export function DefaultAgentSection() {
  const [view, setView] = useState<DefaultAssistantView | null>(null);
  const [assistants, setAssistants] = useState<AssistantOption[]>([]);
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      const [v, list] = await Promise.all([getDefaultAssistant(), listAssistants()]);
      setView(v);
      setAssistants(list);
    } catch {
      // server unavailable (or an older one without this endpoint) — hide
    }
  }
  useEffect(() => { void load(); }, []);

  if (!view) return null;

  const labelOf = (id: string) => assistants.find((a) => a.id === id)?.label || id;

  async function onChange(next: string) {
    if (!view || next === view.default_assistant) return;
    setBusy(true);
    try {
      const r = await setDefaultAssistant(next);
      setView({
        default_assistant: r.default_assistant,
        effective: r.effective,
        workspace_default: r.workspace_default,
      });
      applyDefaultAssistant(r.effective);
      pushToast(`New chats now start on ${labelOf(r.effective)}`, { kind: 'success' });
      // Readiness / default flags may have changed with it.
      void listAssistants().then(setAssistants).catch(() => {});
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Could not change the default agent', { kind: 'danger' });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section class="settings-section">
      <h2 class="settings-section-title">Default agent</h2>
      <div class="settings-row">
        <div class="settings-row-label">
          New chats and Builds
          {' '}
          <Pill tone="success" mono>{labelOf(view.effective)}</Pill>
          <div class="settings-radio-hint muted">
            The agent a new chat or Build starts on. You can still switch per chat.
            Agents that are not signed in yet can't be picked.
          </div>
        </div>
        <div class="settings-row-control">
          <select
            class="ap-select"
            aria-label="Default agent"
            value={view.default_assistant}
            disabled={busy}
            onChange={(e) => void onChange((e.target as HTMLSelectElement).value)}
          >
            <option value="">Workspace default ({labelOf(view.workspace_default)})</option>
            {assistants.map((a) => (
              <option
                key={a.id}
                value={a.id}
                disabled={!isAssistantReady(a) && a.id !== view.default_assistant}
              >
                {`${a.label}${assistantMarker(a)}`}
              </option>
            ))}
          </select>
        </div>
      </div>
    </section>
  );
}
