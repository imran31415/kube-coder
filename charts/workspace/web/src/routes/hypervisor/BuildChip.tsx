import { Icon } from '../../components/Icon';
import { navigate, routeHref } from '../../store/router';
import { linkedBuildFor, linkedBuilds } from './linkedBuilds';
import { needsYou, rowPath, statusLabel } from './linkedWork';
import './linkedWork.css';

/**
 * A Build a chat turn started, in place of the generic `create task` chip
 * (#1159): its short title and a live status dot, one click to open it.
 *
 * Title and status come from the open chat's Linked work data
 * (`linkedBuilds`, fed by the `/linked` poll `LinkedWork` already runs), so a
 * chip makes no request of its own. A Build the list does not have shows its
 * id with a neutral dot and still opens.
 */
export function BuildChip({ taskId }: { taskId?: string }) {
  if (!taskId) {
    return (
      <span class="hv-bchip hv-bchip--starting" role="status">
        <span class="hv-lw-dot hv-bchip-dot--starting" aria-hidden="true" />
        <Icon name="tasks" size={12} />
        <span class="hv-bchip-kind">Build</span>
        <span class="hv-bchip-name">starting…</span>
      </span>
    );
  }
  // Reading the signal subscribes this chip; it changes only when the Linked
  // work answer did.
  const it = linkedBuildFor(linkedBuilds.value, taskId);
  const path = it ? rowPath(it)! : `/tasks/${encodeURIComponent(taskId)}`;
  const tone = it ? (it.failed ? 'failed' : it.phase) : 'unknown';
  const needs = !!it && needsYou(it);
  const title = it?.title || taskId;
  const status = it ? statusLabel(it) : '';
  return (
    <a
      class={`hv-bchip${needs ? ' hv-bchip--needs' : ''}${it ? '' : ' hv-bchip--unlinked'}`}
      href={routeHref(path)}
      title={`Open Build: ${title}`}
      aria-label={`Build: ${title}${status ? `, ${status}` : ''}`}
      data-task-id={taskId}
      onClick={(e) => {
        // A middle-click or ⌘/Ctrl-click keeps the browser's new tab.
        if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
        e.preventDefault();
        navigate(path);
      }}
    >
      <span class={`hv-lw-dot hv-lw-dot--${tone}`} aria-hidden="true" />
      <Icon name="tasks" size={12} />
      <span class="hv-bchip-kind">Build</span>
      <span class="hv-bchip-name">{title}</span>
      {status && <span class={`hv-bchip-status hv-lw-status--${tone}`}>{status}</span>}
      <Icon name="chevron-right" size={12} class="hv-bchip-go" />
    </a>
  );
}
