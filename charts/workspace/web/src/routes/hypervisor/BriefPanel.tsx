import { Icon } from '../../components/Icon';
import { navigate } from '../../store/router';
import { brief, briefLoading, selectedProjectId } from '../../store/projects';
import { serverMode } from '../../store/server-mode';
import { DevcontainerPanel } from './DevcontainerPanel';
import { memoryHref } from '../../api/memory';
import type { BriefMemory } from '../../api/projects';
import './brief.css';

/**
 * The deterministic project-brief panel (#466). Renders the /brief JSON —
 * north star, goals, decision log, recent tasks, memories, git — with zero LLM
 * calls, so the page is useful even when the chat is idle. Tasks deep-link to
 * /tasks/<id>; decisions/goals/memories deep-link to the Memory tab.
 */

function Section({
  title,
  count,
  children,
}: {
  title: string;
  count?: number;
  children: preact.ComponentChildren;
}) {
  return (
    <section class="cto-brief-section">
      <h3 class="cto-brief-h">
        {title}
        {count != null && count > 0 && <span class="cto-brief-count">{count}</span>}
      </h3>
      {children}
    </section>
  );
}

/** A known failure is listed by its `Symptom:` line when it follows the
 *  Symptom/Cause/Fix convention (#956), else by its first line. */
export function failureHeadline(value: string): string {
  const lines = value.split('\n').map((l) => l.trim()).filter(Boolean);
  const symptom = lines.find((l) => l.toLowerCase().startsWith('symptom:'));
  return symptom ? symptom.slice('symptom:'.length).trim() || symptom : lines[0] ?? '';
}

/** Short absolute date (e.g. "Jul 26") for the decision-log timeline (#467). */
function shortDate(epochSeconds: number | null): string {
  if (!epochSeconds) return '';
  try {
    return new Date(epochSeconds * 1000).toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
    });
  } catch {
    return '';
  }
}

function MemoryRow({ m, withDate = false, text }: {
  m: BriefMemory;
  withDate?: boolean;
  /** What to show instead of the whole value. */
  text?: string;
}) {
  const date = withDate ? shortDate(m.updated_at) : '';
  // Opens this exact memory on the Memory tab (#955's deep link).
  const href = memoryHref(m.namespace, m.key);
  return (
    <li class="cto-brief-item">
      {date && <span class="cto-brief-date">{date}</span>}
      <a
        href={href}
        class="cto-brief-link"
        onClick={(e) => {
          e.preventDefault();
          navigate(href);
        }}
        title={`${m.namespace}/${m.key}`}
      >
        {text ?? m.value}
      </a>
    </li>
  );
}

/** The collapsed brief (#530): a thin vertical edge tab that reads "Brief" and
 *  carries a dot when the delta signal says the brief moved since the last
 *  visit — so a fresh brief is never silently hidden. */
export function BriefTab({ onExpand, delta = false }: { onExpand: () => void; delta?: boolean }) {
  const label = delta ? 'Show project brief — updated' : 'Show project brief';
  return (
    <div class="cto-brief-tab">
      <button
        type="button"
        class="cto-brief-tab-btn"
        onClick={onExpand}
        aria-expanded={false}
        aria-controls="cto-brief"
        aria-label={label}
        title={label}
      >
        <Icon name="mission" size={14} />
        <span class="cto-brief-tab-label">Brief</span>
        {delta && <span class="cto-brief-tab-dot" aria-hidden="true" />}
      </button>
    </div>
  );
}

/** Collapse control rendered inside the expanded panel — desktop only; the
 *  mobile bottom sheet has its own dismiss. */
function BriefCollapse({ onCollapse }: { onCollapse: () => void }) {
  return (
    <div class="cto-brief-bar">
      <button
        type="button"
        class="cto-brief-collapse"
        onClick={onCollapse}
        aria-expanded
        aria-controls="cto-brief"
        aria-label="Collapse project brief"
        title="Collapse brief"
      >
        <Icon name="chevron-right" size={14} />
      </button>
    </div>
  );
}

export function BriefPanel({ onCollapse }: { onCollapse?: () => void } = {}) {
  const b = brief.value;
  const loading = briefLoading.value && !b;
  const bar = onCollapse ? <BriefCollapse onCollapse={onCollapse} /> : null;

  if (selectedProjectId.value === null) {
    return (
      <aside id="cto-brief" class="cto-brief" aria-label="Project brief">
        {bar}
        <div class="cto-brief-empty">
          <p class="cto-brief-empty-lead">Workspace scope</p>
          <p class="cto-brief-empty-sub">
            The CTO can see everything under <code>/home/dev</code>. Pick a
            project on the left for its brief, or just start talking — describe
            what you want to build and your CTO will set it up.
          </p>
        </div>
      </aside>
    );
  }

  if (loading) {
    return (
      <aside id="cto-brief" class="cto-brief" aria-label="Project brief" aria-busy="true">
        {bar}
        <div class="cto-brief-skel cto-skel" aria-hidden="true" />
        <div class="cto-brief-skel cto-skel" aria-hidden="true" />
        <div class="cto-brief-skel cto-skel" aria-hidden="true" />
      </aside>
    );
  }

  if (!b) {
    return (
      <aside id="cto-brief" class="cto-brief" aria-label="Project brief">
        {bar}
        <div class="cto-brief-empty">
          <p class="cto-brief-empty-sub">No brief available.</p>
        </div>
      </aside>
    );
  }

  const p = b.project;
  // A freshly-discovered project with nothing captured yet — invite instead of
  // showing a wall of zeros (design review #6).
  const isFresh =
    !p.north_star &&
    b.goals.length === 0 &&
    b.decisions.length === 0 &&
    b.memories.length === 0 &&
    b.tasks.total === 0;
  return (
    <aside id="cto-brief" class="cto-brief" aria-label="Project brief">
      {bar}
      <header class="cto-brief-top">
        <span class="cto-eyebrow">Brief</span>
        <h2 class="cto-brief-title">{p.name}</h2>
        {p.repo && <span class="cto-brief-repo">{p.repo}</span>}
      </header>

      {isFresh && (
        <p class="cto-brief-fresh">
          Nothing captured yet. Talk to your CTO to set a north star, capture
          decisions, and break goals into tasks — they'll show up here.
        </p>
      )}

      {p.north_star && (
        <Section title="North star">
          <p class="cto-brief-northstar">{p.north_star}</p>
        </Section>
      )}

      {!isFresh && (
      <Section title="Now">
        {b.tasks.total === 0 ? (
          // A row of zeros reads as broken (it was, for a while — #533). Say
          // plainly that nothing is attributed to this project yet.
          <p class="cto-brief-fresh">
            No tasks yet — dispatch one from the chat and it'll show up here.
          </p>
        ) : (
          <div class="cto-brief-stats">
            <span class="cto-stat">
              <strong>{b.tasks.running}</strong> running
            </span>
            <span class="cto-stat cto-stat-waiting">
              <strong>{b.tasks.waiting}</strong> waiting
            </span>
            <span class="cto-stat">
              <strong>{b.tasks.total}</strong> tasks
            </span>
          </div>
        )}
      </Section>
      )}

      {b.goals.length > 0 && (
        <Section title="Goals" count={b.counts.goals}>
          <ul class="cto-brief-list">
            {b.goals.map((g) => (
              <MemoryRow key={`${g.namespace}/${g.key}`} m={g} />
            ))}
          </ul>
        </Section>
      )}

      {b.decisions.length > 0 && (
        <Section title="Decision log" count={b.counts.decisions}>
          <ul class="cto-brief-list cto-brief-decisions">
            {b.decisions.map((d) => (
              <MemoryRow key={`${d.namespace}/${d.key}`} m={d} withDate />
            ))}
          </ul>
        </Section>
      )}

      {(b.failures?.length ?? 0) > 0 && (
        <Section title="Known failures" count={b.counts.failures}>
          <ul class="cto-brief-list">
            {b.failures!.map((f) => (
              <MemoryRow key={`${f.namespace}/${f.key}`} m={f} text={failureHeadline(f.value)} />
            ))}
          </ul>
        </Section>
      )}

      {b.tasks.recent.length > 0 && (
        <Section title="Recent tasks">
          <ul class="cto-brief-list">
            {b.tasks.recent.map((t) => (
              <li key={t.task_id} class="cto-brief-item">
                <a
                  href={`/tasks/${encodeURIComponent(t.task_id)}`}
                  class="cto-brief-link cto-brief-task"
                  onClick={(e) => {
                    e.preventDefault();
                    navigate(`/tasks/${encodeURIComponent(t.task_id)}`);
                  }}
                  title={t.prompt}
                >
                  <span class={`cto-dot cto-dot-${t.status}`} aria-hidden="true" />
                  <span class="cto-brief-task-text">{t.prompt || '(task)'}</span>
                </a>
              </li>
            ))}
          </ul>
        </Section>
      )}

      {b.memories.length > 0 && (
        <Section title="Memories" count={b.counts.memories}>
          <ul class="cto-brief-list">
            {b.memories.map((m) => (
              <MemoryRow key={`${m.namespace}/${m.key}`} m={m} />
            ))}
          </ul>
        </Section>
      )}

      {b.git.length > 0 && (
        <Section title="Git">
          <ul class="cto-brief-list cto-brief-git">
            {b.git.map((g) => (
              <li key={g.workdir} class="cto-brief-item cto-brief-gitrow">
                <Icon name="github" size={12} />
                <span class="cto-brief-branch">{g.branch || (g.exists ? '—' : 'missing')}</span>
                <span class="cto-brief-workdir">{g.workdir}</span>
              </li>
            ))}
          </ul>
        </Section>
      )}

      {/* Dev container (#594), last and only for workdirs that actually have
          one. The brief tells us WHICH workdirs carry a devcontainer.json (a
          read-through summary computed server-side); the panel then fetches
          the full record for each. Gated on the server flag so a deployment
          with devcontainer.enabled=false renders nothing rather than a card
          that 404s on load. */}
      {serverMode.value.devcontainerEnabled !== false &&
        (b.devcontainer ?? []).map((d) => (
          <DevcontainerPanel key={d.workdir} workdir={d.workdir} />
        ))}
    </aside>
  );
}
