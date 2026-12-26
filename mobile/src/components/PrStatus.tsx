/**
 * A pull request's live state in one line: a label, the check counts and a
 * link out. Tapping the line opens the checks.
 *
 * Built so nobody has to open GitHub to learn whether the checks passed. It
 * is never blank: a spinner while the first read is in flight, the last good
 * read (marked "Not updated.") when GitHub stops answering, and one short
 * line with Retry when there is nothing to show at all. On a workspace older
 * than this feature it is the plain link it replaced.
 *
 * The rules (what is settled, which checks fold, how an error reads) live in
 * util/pullStatus so they can be tested without rendering.
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';
import Ionicons from '@expo/vector-icons/Ionicons';
import { getPull } from '../api/client';
import type { CheckState, Pull, PullCheck, PullError } from '../api/pullTypes';
import { colors, font, radius, space } from '../theme';
import { openLink } from '../util/openLink';
import {
  isSettled,
  LABEL_TONE,
  pollDelayMs,
  pullErrorFrom,
  safeUrl,
  splitChecks,
  UNSUPPORTED,
  type PullTone,
} from '../util/pullStatus';
import { usePolling } from '../util/usePolling';

const POLL_MS = 15000;

const TONE_COLOR: Record<PullTone, string> = {
  success: colors.success,
  danger: colors.danger,
  warning: colors.warning,
  info: colors.info,
  muted: colors.textMuted,
};

const MARK: Record<CheckState, { glyph: string; color: string }> = {
  passed: { glyph: '✓', color: colors.success },
  failed: { glyph: '✕', color: colors.danger },
  running: { glyph: '●', color: colors.warning },
  skipped: { glyph: '○', color: colors.textFaint },
};

type Props = {
  /** `owner/name`. */
  repo: string;
  number: number;
  /** Known before the first read, so the link out works while loading. */
  url?: string;
  /** Called with every successful read, for a parent that gates on it. */
  onPull?: (pull: Pull) => void;
};

/** Keyed on the pull request, so a reused row starts clean instead of showing
 *  the previous one's checks until the next poll. */
export function PrStatus(props: Props) {
  return <Strip key={`${props.repo}#${props.number}`} {...props} />;
}

function Strip({ repo, number, url, onPull }: Props) {
  const [pull, setPull] = useState<Pull | null>(null);
  const [error, setError] = useState<PullError | null>(null);
  const [open, setOpen] = useState(false);
  const [showQuiet, setShowQuiet] = useState(false);
  const alive = useRef(true);
  const settled = useRef(false);
  // Failed or stale reads in a row, and when the next poll may ask again.
  const failures = useRef(0);
  const waitUntil = useRef(0);
  const onPullRef = useRef(onPull);
  onPullRef.current = onPull;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const load = useCallback(
    async (fresh = false) => {
      // A merged, closed or deleted pull request is read once and left alone.
      if (settled.current && !fresh) return;
      // After a failure, polls wait out a growing backoff; Retry does not
      // (the server throttles it).
      if (!fresh && Date.now() < waitUntil.current) return;
      const backOff = (failed: boolean) => {
        failures.current = failed ? failures.current + 1 : 0;
        waitUntil.current = Date.now() + pollDelayMs(failures.current);
      };
      try {
        const next = await getPull(repo, number, fresh);
        if (!alive.current) return;
        settled.current = isSettled(next, null);
        // An old answer means GitHub is refusing or down: ask less often.
        backOff(next.stale);
        setPull(next);
        setError(null);
        onPullRef.current?.(next);
      } catch (e) {
        if (!alive.current) return;
        const failure = pullErrorFrom(e);
        settled.current = isSettled(null, failure);
        backOff(true);
        setError(failure);
      }
    },
    [repo, number],
  );
  usePolling(load, POLL_MS);

  const retry = () => void load(true);
  const link = safeUrl(pull?.url) ?? safeUrl(url) ?? undefined;
  const out = link ? (
    <Pressable
      accessibilityRole="link"
      accessibilityLabel={`Open pull request ${number} on GitHub`}
      hitSlop={8}
      onPress={() => void openLink(link).catch(() => {})}
    >
      <Text style={styles.link}>Open PR ↗</Text>
    </Pressable>
  ) : null;

  if (!pull) {
    const waiting = !error;
    return (
      <View style={styles.box}>
        <View style={styles.row}>
          <View style={styles.head}>
            <Text style={styles.number}>PR #{number}</Text>
            {waiting && (
              <ActivityIndicator
                size="small"
                color={colors.textFaint}
                accessibilityLabel="Loading pull request"
              />
            )}
          </View>
          {out}
        </View>
        {!!error && error.code !== UNSUPPORTED && <ErrorLine error={error} link={link} onRetry={retry} />}
      </View>
    );
  }

  const items = pull.checks.items;
  const { loud, quiet } = splitChecks(items);
  // With nothing failing or running there is nothing to fold away.
  const quietShown = showQuiet || loud.length === 0;
  const tone = TONE_COLOR[LABEL_TONE[pull.label] ?? 'muted'];

  return (
    <View style={styles.box}>
      <View style={styles.row}>
        <Pressable
          style={styles.head}
          disabled={!items.length}
          accessibilityRole="button"
          accessibilityState={items.length ? { expanded: open } : undefined}
          accessibilityLabel={[pull.label_text, `PR ${pull.number}`, pull.summary].filter(Boolean).join(', ')}
          onPress={() => setOpen((v) => !v)}
        >
          <View style={[styles.pill, { borderColor: tone + '59' }]}>
            <Text style={[styles.pillText, { color: tone }]}>{pull.label_text}</Text>
          </View>
          <Text style={styles.number}>PR #{pull.number}</Text>
          {!!pull.summary && <Text style={styles.muted}>{pull.summary}</Text>}
          {items.length > 0 && (
            <Ionicons name={open ? 'chevron-down' : 'chevron-forward'} size={14} color={colors.textFaint} />
          )}
        </Pressable>
        {out}
      </View>

      {!!pull.note && <Text style={styles.muted}>{pull.note}</Text>}
      {pull.label === 'checks_unknown' && (
        <Text style={styles.muted}>Not every check could be read.</Text>
      )}

      {!!pull.error && (
        <ErrorLine
          error={pull.error}
          link={link}
          onRetry={retry}
          prefix={pull.stale ? 'Not updated.' : undefined}
        />
      )}

      {open && (
        <View style={styles.checks}>
          {loud.map((c) => (
            <CheckRow key={c.name + c.id} check={c} />
          ))}
          {quietShown && quiet.map((c) => <CheckRow key={c.name + c.id} check={c} />)}
          {!quietShown && quiet.length > 0 && (
            <Pressable accessibilityRole="button" style={styles.tap} onPress={() => setShowQuiet(true)}>
              <Text style={styles.action}>Show {quiet.length} more</Text>
            </Pressable>
          )}
          {pull.checks.truncated && (
            <Text style={styles.muted}>
              Showing the first {items.length} of {pull.checks.total} checks.
            </Text>
          )}
        </View>
      )}
    </View>
  );
}

function CheckRow({ check }: { check: PullCheck }) {
  const mark = MARK[check.state] ?? MARK.skipped;
  return (
    <View style={styles.check} accessible accessibilityLabel={`${check.name}, ${check.state}`}>
      <Text style={[styles.mark, { color: mark.color }]}>{mark.glyph}</Text>
      <Text style={styles.checkName} numberOfLines={1}>
        {check.name}
      </Text>
    </View>
  );
}

/** One short line and, at most, one thing to press. */
function ErrorLine({
  error,
  link,
  onRetry,
  prefix,
}: {
  error: PullError;
  link?: string;
  onRetry: () => void;
  prefix?: string;
}) {
  return (
    <View style={styles.errorRow} accessibilityLiveRegion="polite">
      <Text style={[styles.muted, styles.errorText]}>
        {prefix ? `${prefix} ` : ''}
        {error.message}
      </Text>
      {error.action === 'retry' && (
        <Pressable accessibilityRole="button" hitSlop={12} onPress={onRetry}>
          <Text style={styles.action}>Retry</Text>
        </Pressable>
      )}
      {error.action === 'open' && !!link && (
        <Pressable
          accessibilityRole="link"
          hitSlop={12}
          onPress={() => void openLink(link).catch(() => {})}
        >
          <Text style={styles.action}>Open on GitHub</Text>
        </Pressable>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  box: {
    gap: space.sm,
    paddingVertical: space.sm,
    paddingHorizontal: space.md,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
  },
  // The link keeps its place on the right; a long line wraps inside the head
  // instead of pushing the link onto a row of its own.
  row: { flexDirection: 'row', alignItems: 'center', gap: space.sm },
  // The whole line is the toggle, so the target is a full 44 pt without a
  // separate "show checks" control.
  head: { flex: 1, flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', alignContent: 'center', columnGap: space.sm, rowGap: 2, minHeight: 44 },
  pill: { borderWidth: 1, borderRadius: radius.pill, paddingVertical: 3, paddingHorizontal: 10 },
  pillText: { fontSize: font.size.xs, fontWeight: '600' },
  number: { color: colors.text, fontSize: font.size.md, fontWeight: '600' },
  muted: { color: colors.textMuted, fontSize: font.size.sm },
  link: { color: colors.accent, fontSize: font.size.sm },
  action: { color: colors.accent, fontSize: font.size.sm, fontWeight: '600' },
  errorRow: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: space.md },
  errorText: { flexShrink: 1 },
  checks: { gap: space.xs, paddingTop: space.sm, borderTopWidth: 1, borderTopColor: colors.border },
  check: { flexDirection: 'row', alignItems: 'center', gap: space.sm, minHeight: 28 },
  mark: { width: 16, textAlign: 'center', fontSize: font.size.sm, fontWeight: '700' },
  checkName: { flex: 1, color: colors.text, fontSize: font.size.sm },
  tap: { minHeight: 44, justifyContent: 'center' },
});
