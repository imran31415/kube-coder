import { fieldText, findingWhere, severityOf, type Finding } from '../../api/scans';
import { SeverityTag } from './SeverityTag';

/**
 * Every finding of a scan as one short row: how bad, what, where, and the
 * ID of its evidence. Picking a row shows that finding beside the list.
 *
 * Dismissed findings stay in the list, in a group of their own at the end.
 * Hiding them would let a real problem be waved away and forgotten.
 */
export function FindingList({
  open,
  dismissed,
  evidenceIds,
  selectedId,
  onSelect,
}: {
  open: Finding[];
  dismissed: Finding[];
  evidenceIds: Record<string, string>;
  selectedId: string;
  onSelect: (id: string) => void;
}) {
  const row = (finding: Finding) => (
    <li key={finding.id}>
      <button
        type="button"
        class="finding-row"
        aria-pressed={finding.id === selectedId}
        onClick={() => onSelect(finding.id)}
      >
        <SeverityTag severity={severityOf(finding)} />
        <strong>{fieldText(finding.title) || finding.id}</strong>
        <small>
          <span>{findingWhere(finding)}</span>
          <span class="mono">{evidenceIds[finding.id]}</span>
        </small>
      </button>
    </li>
  );

  return (
    <nav class="finding-list" aria-label="Findings">
      <ul>{open.map(row)}</ul>
      {dismissed.length ? (
        <>
          <h4 class="finding-list-group">Dismissed</h4>
          <ul class="is-dismissed">{dismissed.map(row)}</ul>
        </>
      ) : null}
    </nav>
  );
}
