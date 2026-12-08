/**
 * Plain-words helpers for memories that need a person's look (#956), shared
 * by the Memory screen and the project brief sheet. Mirrors the web Memory
 * tab: an agent's "wrong"/"stale" report first, then files the memory names
 * that no longer exist.
 */
import type { MemoryRecord } from '../api/types';

/** Why this memory needs a look, in one line, or null when it doesn't. */
export function reviewReason(m: MemoryRecord): string | null {
  const parts: string[] = [];
  if (m.review_verdict === 'wrong' || m.review_verdict === 'stale') {
    const label = m.review_verdict === 'wrong' ? 'Marked wrong' : 'Marked stale';
    parts.push(m.review_note ? `${label}: ${m.review_note}` : label);
  }
  if (m.stale_refs && m.stale_refs.length > 0) {
    parts.push(`Names files that no longer exist: ${m.stale_refs.join(', ')}`);
  }
  return parts.length > 0 ? parts.join('. ') : null;
}

/** A known failure is listed by its `Symptom:` line when it follows the
 *  Symptom/Cause/Fix convention, else by its first line. */
export function failureHeadline(value: string): string {
  const lines = value.split('\n').map((l) => l.trim()).filter(Boolean);
  const symptom = lines.find((l) => l.toLowerCase().startsWith('symptom:'));
  return symptom ? symptom.slice('symptom:'.length).trim() || symptom : lines[0] ?? '';
}
