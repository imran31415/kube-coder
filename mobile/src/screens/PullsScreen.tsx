/**
 * Pull requests: every open one and whether its checks passed, so nobody has
 * to open GitHub to find out. Native parity for the web /pulls page.
 *
 * The server labels and groups them (GET /api/pulls); this screen only shows
 * what it is given. Tapping a row opens its checks in place, with the same
 * strip the Build panel and the Factory card use.
 */
import React, { useCallback, useMemo, useRef, useState } from 'react';
import { FlatList, Pressable, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import Ionicons from '@expo/vector-icons/Ionicons';
import { getPulls } from '../api/client';
import type { ListedPull, PullError, PullList, PullScope } from '../api/pullTypes';
import { PrStatus, PullErrorLine } from '../components/PrStatus';
import { CardListSkeleton } from '../components/Skeleton';
import { Button, Card, EmptyState, ScreenHeader } from '../components/ui';
import { useOnAwake, useWorkspaceState } from '../store/useWorkspaceState';
import { chrome, colors, font, radius, space } from '../theme';
import {
  LABEL_TONE,
  listNotice,
  pullErrorFrom,
  rowMeta,
  UNSUPPORTED,
  type PullTone,
} from '../util/pullStatus';
import { usePolling } from '../util/usePolling';

const POLL_MS = 30000;

const SCOPES: { value: PullScope; label: string }[] = [
  { value: 'ours', label: 'Opened here' },
  { value: 'all', label: 'All open' },
];

const EMPTY_HINT: Record<PullScope, string> = {
  ours: 'A pull request opened from a Build or the Factory shows up here.',
  all: 'Nothing is open in the repositories this workspace works on.',
};

const TONE_COLOR: Record<PullTone, string> = {
  success: colors.success,
  danger: colors.danger,
  warning: colors.warning,
  info: colors.info,
  muted: colors.textMuted,
};

type Row =
  | { type: 'group'; key: string; title: string; count: number }
  | { type: 'pull'; key: string; pull: ListedPull };

export default function PullsScreen() {
  const [scope, setScope] = useState<PullScope>('ours');
  const [list, setList] = useState<PullList | null>(null);
  const [failed, setFailed] = useState<PullError | null>(null);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const away = useWorkspaceState().reach !== 'awake';
  // The scope being asked for right now: an answer for the other one, still
  // on its way when the user switched, is dropped instead of shown.
  const asking = useRef<PullScope>(scope);

  const load = useCallback(async (fresh = false) => {
    const asked = asking.current;
    try {
      const next = await getPulls(asked, fresh);
      if (asked !== asking.current) return;
      setList(next);
      setFailed(null);
    } catch (e) {
      if (asked !== asking.current) return;
      setFailed(pullErrorFrom(e, 'pull requests'));
    }
  }, []);
  usePolling(load, POLL_MS);
  useOnAwake(load);

  const retry = () => void load(true);

  const pick = (next: PullScope) => {
    if (next === scope) return;
    asking.current = next;
    setScope(next);
    setList(null);
    setFailed(null);
    setOpenKey(null);
    void load();
  };

  const onRefresh = async () => {
    setRefreshing(true);
    await load(true);
    setRefreshing(false);
  };

  const rows = useMemo<Row[]>(() => {
    const out: Row[] = [];
    for (const group of list?.groups ?? []) {
      out.push({ type: 'group', key: `g:${group.id}`, title: group.title, count: group.pulls.length });
      for (const pull of group.pulls) out.push({ type: 'pull', key: `${pull.repo}#${pull.number}`, pull });
    }
    return out;
  }, [list]);

  const notice = list ? listNotice(list, failed) : null;
  // One repository needs no repository name on every row.
  const showRepo = (list?.repos.length ?? 0) > 1;

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      <ScreenHeader title="Pull requests" subtitle="Open ones and their checks" />
      <View style={styles.scopes} accessibilityRole="tablist">
        {SCOPES.map((s) => (
          <Pressable
            key={s.value}
            accessibilityRole="tab"
            accessibilityState={{ selected: scope === s.value }}
            onPress={() => pick(s.value)}
            style={[styles.scope, scope === s.value && styles.scopeOn]}
          >
            <Text style={[styles.scopeText, scope === s.value && styles.scopeTextOn]}>{s.label}</Text>
          </Pressable>
        ))}
      </View>

      {!list ? (
        <Unloaded failed={failed} away={away} onRetry={retry} />
      ) : list.total === 0 ? (
        notice ? (
          <ErrorState error={notice.error} onRetry={retry} />
        ) : (
          <EmptyState
            icon="git-pull-request-outline"
            title="No open pull requests"
            subtitle={EMPTY_HINT[list.scope]}
          />
        )
      ) : (
        <FlatList
          data={rows}
          keyExtractor={(r) => r.key}
          extraData={openKey}
          contentContainerStyle={styles.list}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={colors.accent} />}
          // The workspace's own banner says why it is away, so a second
          // line about it here would only be noise.
          ListHeaderComponent={
            notice && !away ? (
              <PullErrorLine error={notice.error} onRetry={retry} prefix={notice.prefix} />
            ) : undefined
          }
          ListFooterComponent={
            list.more > 0 ? <Text style={styles.hint}>{list.more} more are open on GitHub.</Text> : undefined
          }
          renderItem={({ item: row }) =>
            row.type === 'group' ? (
              <Text style={styles.groupTitle} accessibilityRole="header">
                {row.title} <Text style={styles.groupCount}>{row.count}</Text>
              </Text>
            ) : (
              <PullRow
                pull={row.pull}
                meta={rowMeta(row.pull, showRepo, list.scope === 'all')}
                open={openKey === row.key}
                onToggle={() => setOpenKey((key) => (key === row.key ? null : row.key))}
              />
            )
          }
        />
      )}
    </SafeAreaView>
  );
}

/** Before the first answer: loading, or the one line that says why not. */
function Unloaded({ failed, away, onRetry }: { failed: PullError | null; away: boolean; onRetry: () => void }) {
  if (!failed) return <CardListSkeleton count={4} variant="compact" label="Loading pull requests" />;
  if (failed.code === UNSUPPORTED) {
    return (
      <EmptyState
        icon="git-pull-request-outline"
        title="Not on this workspace yet"
        subtitle="Update the workspace to see pull requests here."
      />
    );
  }
  if (away) {
    return (
      <EmptyState
        icon="moon-outline"
        title="Workspace not available"
        subtitle="Wake it from the bar below to load your pull requests."
      />
    );
  }
  return <ErrorState error={failed} onRetry={onRetry} />;
}

/** Nothing to list and a reason why: one line and, at most, one button. */
function ErrorState({ error, onRetry }: { error: PullError; onRetry: () => void }) {
  return (
    <EmptyState
      icon="cloud-offline-outline"
      title={error.message}
      action={
        error.action === 'retry' ? <Button title="Retry" variant="secondary" onPress={onRetry} /> : undefined
      }
    />
  );
}

function PullRow({
  pull,
  meta,
  open,
  onToggle,
}: {
  pull: ListedPull;
  meta: string;
  open: boolean;
  onToggle: () => void;
}) {
  const tone = TONE_COLOR[LABEL_TONE[pull.label] ?? 'muted'];
  return (
    <Card style={styles.row}>
      <Pressable
        style={styles.rowHead}
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
        accessibilityLabel={[pull.title, pull.label_text, meta].join(', ')}
        onPress={onToggle}
      >
        <View style={styles.rowText}>
          <Text style={styles.title} numberOfLines={2}>
            {pull.title}
          </Text>
          {/* Open, the strip below says all of this, live. */}
          {!open && <Text style={styles.meta}>{meta}</Text>}
        </View>
        {!open && (
          <View style={[styles.pill, { borderColor: tone + '59' }]}>
            <Text style={[styles.pillText, { color: tone }]}>{pull.label_text}</Text>
          </View>
        )}
        <Ionicons name={open ? 'chevron-down' : 'chevron-forward'} size={14} color={colors.textFaint} />
      </Pressable>
      {open && <PrStatus repo={pull.repo} number={pull.number} url={pull.url} defaultOpen />}
    </Card>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: colors.bg },
  scopes: { flexDirection: 'row', gap: space.sm, paddingHorizontal: space.lg, paddingBottom: space.sm },
  // A full 44 pt target, like every other control on the phone.
  scope: { minHeight: 44, justifyContent: 'center', paddingHorizontal: space.lg, borderRadius: radius.pill, borderWidth: 1, borderColor: colors.border, backgroundColor: colors.card, ...chrome.raised },
  scopeOn: { borderColor: colors.accent, backgroundColor: colors.accentSoft },
  scopeText: { color: colors.textMuted, fontSize: font.size.sm },
  scopeTextOn: { color: colors.text, fontWeight: '600' },
  list: { paddingHorizontal: space.lg, paddingBottom: space.xxl },
  groupTitle: { color: colors.textFaint, fontSize: font.size.xs, fontWeight: '600', letterSpacing: 1, textTransform: 'uppercase', marginTop: space.md, marginBottom: space.sm },
  groupCount: { fontWeight: '400' },
  row: { padding: space.md, gap: space.sm, marginBottom: space.sm },
  rowHead: { flexDirection: 'row', alignItems: 'center', gap: space.sm, minHeight: 44 },
  rowText: { flex: 1, gap: 2 },
  title: { color: colors.text, fontSize: font.size.md, fontWeight: '600' },
  meta: { color: colors.textMuted, fontSize: font.size.sm },
  pill: { borderWidth: 1, borderRadius: radius.pill, paddingVertical: 3, paddingHorizontal: 10 },
  pillText: { fontSize: font.size.xs, fontWeight: '600' },
  hint: { color: colors.textMuted, fontSize: font.size.sm, textAlign: 'center', marginTop: space.md },
});
