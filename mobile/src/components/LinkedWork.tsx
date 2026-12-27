import { useCallback, useEffect, useRef, useState } from 'react';
import { Modal, Pressable, ScrollView, StyleSheet, Text, View, useWindowDimensions } from 'react-native';
import Ionicons from '@expo/vector-icons/Ionicons';
import { useNavigation } from '@react-navigation/native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { getThreadLinked } from '../api/client';
import type { LinkedItem } from '../api/types';
import { requestBoardFocus, requestBoardOpen } from '../store/boardFocus';
import { chrome, colors, font, radius, round, space } from '../theme';
import { relativeTime } from '../util/format';
import {
  KIND_LABEL, POLL_IDLE_MS, createRequestGate, POLL_LIVE_MS, fingerprint, groupLinked, liveCount, needsYou,
  rowTarget, statusLabel, summaryLine,
} from '../util/linkedWork';
import { openLink } from '../util/openLink';
import { sheetMaxHeight } from '../util/sheetSizing';
import { usePolling } from '../util/usePolling';

type Nav = { navigate: (tab: string, opts?: object) => void };

const KIND_ICON: Record<LinkedItem['kind'], keyof typeof Ionicons.glyphMap> = {
  build: 'construct-outline',
  factory_run: 'clipboard-outline',
  watcher: 'eye-outline',
};

/**
 * The Linked work list for one chat (#1157): the Builds, Factory runs and
 * watchers it started. `threadId` null means no chat is open: nothing loads.
 *
 * Polls the thread's `/linked` endpoint through `usePolling` (focus- and
 * visibility-aware), and sets state only when the answer changed: an idle
 * poll with a no-op setState is what leaked in #833.
 */
export function useLinkedWork(threadId: string | null, running: boolean): LinkedItem[] {
  const [state, setState] = useState<{ threadId: string | null; items: LinkedItem[] }>({ threadId, items: [] });
  const seen = useRef('');
  const gate = useRef(createRequestGate());
  const alive = useRef(true);
  const current = useRef(threadId);
  current.current = threadId;
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const refresh = useCallback(async () => {
    if (!threadId) return;
    const mine = gate.current.begin();
    try {
      const res = await getThreadLinked(threadId);
      if (!gate.current.isCurrent(mine)) return;
      const next = Array.isArray(res?.items) ? res.items : [];
      const fp = `${threadId}|${fingerprint(next)}`;
      if (!alive.current || current.current !== threadId || fp === seen.current) return;
      seen.current = fp;
      setState({ threadId, items: next });
    } catch {
      // Keep what is on screen; the next poll tries again.
    }
  }, [threadId]);

  // Another chat's list never shows under this one, even for a poll's length.
  const items = state.threadId === threadId ? state.items : [];
  const live = liveCount(items);
  usePolling(refresh, live > 0 ? POLL_LIVE_MS : POLL_IDLE_MS, ['task.', 'boards.']);
  // usePolling keeps its timer when `refresh` changes, so opening another
  // chat loads its list here rather than a poll interval later. A turn
  // ending is when a newly dispatched Build is most likely to appear.
  useEffect(() => {
    void refresh();
  }, [refresh, running]);
  return items;
}

/** The chat header's button: absent until there is linked work; its badge is
 *  what is still in flight, amber when a Build is waiting on you. */
export function LinkedWorkButton({ items, style }: { items: LinkedItem[]; style?: object }) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) return null;
  const live = liveCount(items);
  const waiting = items.some(needsYou);
  return (
    <>
      <Pressable
        onPress={() => setOpen(true)}
        hitSlop={8}
        accessibilityRole="button"
        accessibilityLabel={`Linked work: ${summaryLine(items)}`}
        style={({ pressed }) => [style, pressed && { opacity: 0.6 }]}
      >
        <Ionicons name="git-network-outline" size={17} color={colors.text} />
        {live > 0 && (
          <View style={[styles.badge, waiting && styles.badgeWaiting]} pointerEvents="none">
            <Text style={styles.badgeText}>{live}</Text>
          </View>
        )}
      </Pressable>
      <LinkedWorkSheet visible={open} items={items} onClose={() => setOpen(false)} />
    </>
  );
}

export function LinkedWorkSheet({ visible, items, onClose }: {
  visible: boolean;
  items: LinkedItem[];
  onClose: () => void;
}) {
  const insets = useSafeAreaInsets();
  const { height } = useWindowDimensions();
  const nav = useNavigation<Nav>();
  const [showEarlier, setShowEarlier] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  const nowSec = Date.now() / 1000;
  const { recent, earlier } = groupLinked(items, nowSec);
  const shown = showEarlier ? [...recent, ...earlier] : recent;

  function openRow(it: LinkedItem) {
    const target = rowTarget(it);
    if (target.kind === 'expand') {
      setExpanded((e) => (e === it.id ? null : it.id));
      return;
    }
    onClose();
    if (target.kind === 'task') {
      nav.navigate('Tasks', { screen: 'TaskDetail', params: { id: target.id }, initial: false });
    } else {
      if (target.itemId) requestBoardFocus(target.boardId, target.itemId);
      else requestBoardOpen(target.boardId);
      nav.navigate('Board', {});
    }
  }

  return (
    <Modal visible={visible} animationType="slide" transparent onRequestClose={onClose}>
      <Pressable style={styles.scrim} onPress={onClose} accessibilityLabel="Close linked work" />
      <View style={[styles.sheet, { maxHeight: sheetMaxHeight(height), paddingBottom: Math.max(insets.bottom, space.md) }]}>
        <View style={styles.grip} />
        <View style={styles.head}>
          <View style={{ flex: 1 }}>
            <Text style={styles.title}>Linked work</Text>
            <Text style={styles.summary}>{summaryLine(items)}</Text>
          </View>
          <Pressable onPress={onClose} hitSlop={10} accessibilityRole="button" accessibilityLabel="Close">
            <Ionicons name="close" size={18} color={colors.textMuted} />
          </Pressable>
        </View>
        <ScrollView style={{ flexGrow: 0 }} contentContainerStyle={styles.list}>
          {shown.map((it) => (
            <LinkedRow key={it.id} it={it} nowSec={nowSec} open={expanded === it.id} onPress={() => openRow(it)} />
          ))}
          {earlier.length > 0 && (
            <Pressable
              onPress={() => setShowEarlier((v) => !v)}
              accessibilityRole="button"
              style={styles.earlier}
            >
              <Text style={styles.earlierText}>{showEarlier ? 'Hide earlier' : `Show ${earlier.length} earlier`}</Text>
            </Pressable>
          )}
        </ScrollView>
      </View>
    </Modal>
  );
}

function LinkedRow({ it, nowSec, open, onPress }: {
  it: LinkedItem;
  nowSec: number;
  open: boolean;
  onPress: () => void;
}) {
  const tone = it.failed ? colors.error : it.phase === 'waiting' ? colors.waiting
    : it.phase === 'running' ? colors.running : colors.textFaint;
  const when = it.ended_at != null ? relativeTime(it.ended_at) : relativeTime(it.created_at ?? undefined).replace(' ago', '');
  const pr = it.kind !== 'watcher' ? it.pr : null;
  const meta = [
    it.kind === 'factory_run' ? `${KIND_LABEL[it.kind]} · ${it.board_name}` : KIND_LABEL[it.kind],
    statusLabel(it),
    when,
  ].filter(Boolean).join(' · ');
  return (
    <View style={[styles.row, needsYou(it) && styles.rowNeeds]}>
      <Pressable
        onPress={onPress}
        accessibilityRole={it.kind === 'watcher' ? 'button' : 'link'}
        accessibilityLabel={`${KIND_LABEL[it.kind]}: ${it.title}, ${statusLabel(it)}`}
        accessibilityState={it.kind === 'watcher' ? { expanded: open } : undefined}
        style={({ pressed }) => [styles.rowMain, pressed && { opacity: 0.7 }]}
      >
        <View style={[styles.dot, { backgroundColor: tone }]} />
        <Ionicons name={KIND_ICON[it.kind]} size={15} color={colors.textMuted} />
        <View style={styles.rowText}>
          <Text style={styles.rowTitle} numberOfLines={1}>{it.title}</Text>
          <Text style={[styles.rowMeta, needsYou(it) && { color: colors.waiting }]} numberOfLines={1}>{meta}</Text>
        </View>
        {pr ? (
          <Pressable
            onPress={() => { if (pr.url) void openLink(pr.url).catch(() => {}); }}
            hitSlop={6}
            accessibilityRole="link"
            accessibilityLabel={`Pull request ${pr.number}`}
            style={styles.pr}
          >
            <Ionicons name="git-pull-request-outline" size={11} color={colors.accent} />
            <Text style={styles.prText}>{`#${pr.number}`}</Text>
          </Pressable>
        ) : it.kind !== 'watcher' ? (
          <Ionicons name="chevron-forward" size={14} color={colors.textFaint} />
        ) : (
          <Ionicons name={open ? 'chevron-up' : 'chevron-down'} size={14} color={colors.textFaint} />
        )}
      </Pressable>
      {it.kind === 'watcher' && open && (
        <View style={styles.detail}>
          <Text style={styles.detailText}><Text style={styles.detailKey}>Watches </Text>{it.watcher_kind} · {it.target}</Text>
          {it.outcome ? <Text style={styles.detailText}><Text style={styles.detailKey}>Result </Text>{it.outcome}</Text> : null}
          {it.delivered_turn ? <Text style={styles.detailText}>It posted its result into this chat.</Text> : null}
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  badge: {
    position: 'absolute',
    top: -6,
    right: -6,
    minWidth: 17,
    height: 17,
    paddingHorizontal: 4,
    borderRadius: round(9),
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.running,
    borderWidth: 1.5,
    borderColor: colors.bg,
  },
  badgeWaiting: { backgroundColor: colors.waiting },
  badgeText: { color: colors.accentText, fontSize: 10, fontWeight: '700', lineHeight: 12 },
  scrim: { flex: 1, backgroundColor: 'rgba(0,0,0,0.5)' },
  sheet: {
    backgroundColor: colors.bgElevated,
    borderTopLeftRadius: radius.xl,
    borderTopRightRadius: radius.xl,
    borderTopWidth: 1,
    borderColor: colors.border,
    paddingTop: space.sm,
    ...chrome.raised,
  },
  grip: {
    alignSelf: 'center',
    width: 36,
    height: 4,
    borderRadius: radius.pill,
    backgroundColor: colors.borderStrong,
    marginBottom: space.sm,
  },
  head: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: space.lg, paddingBottom: space.sm },
  title: { color: colors.text, fontSize: font.size.lg, fontWeight: '700' },
  summary: { color: colors.textMuted, fontSize: font.size.sm, marginTop: 2 },
  list: { paddingHorizontal: space.md, paddingBottom: space.sm, gap: space.xs },
  row: { borderRadius: radius.md },
  rowNeeds: { backgroundColor: 'rgba(245,158,11,0.10)', borderLeftWidth: 2, borderLeftColor: colors.waiting },
  rowMain: { flexDirection: 'row', alignItems: 'center', gap: space.sm, minHeight: 48, paddingHorizontal: space.sm },
  dot: { width: 8, height: 8, borderRadius: 4 },
  rowText: { flex: 1, minWidth: 0 },
  rowTitle: { color: colors.text, fontSize: font.size.sm + 1, fontWeight: '500' },
  rowMeta: { color: colors.textFaint, fontSize: font.size.xs, marginTop: 1 },
  pr: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 3,
    paddingHorizontal: space.sm,
    paddingVertical: 2,
    borderRadius: radius.pill,
    backgroundColor: colors.accentSoft,
  },
  prText: { color: colors.accent, fontSize: font.size.xs, fontWeight: '700' },
  detail: { paddingLeft: space.xl + space.md, paddingRight: space.sm, paddingBottom: space.sm, gap: 2 },
  detailText: { color: colors.textMuted, fontSize: font.size.xs },
  detailKey: { color: colors.textFaint, fontWeight: '600' },
  earlier: { paddingVertical: space.sm, paddingHorizontal: space.sm },
  earlierText: { color: colors.accent, fontSize: font.size.sm, fontWeight: '600' },
});
