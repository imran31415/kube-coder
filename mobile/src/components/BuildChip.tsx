import { createContext, type ReactNode, useContext, useMemo } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';
import Ionicons from '@expo/vector-icons/Ionicons';
import { useNavigation } from '@react-navigation/native';
import type { LinkedBuild, LinkedItem } from '../api/types';
import { colors, font, radius, space } from '../theme';
import { buildChipView, indexLinkedBuilds, type BuildChipView } from '../util/linkedWork';

type Nav = { navigate: (tab: string, opts?: object) => void };

/** The open chat's Linked work Builds by task id (#1159). HypervisorScreen
 *  provides it from the list `useLinkedWork` already polls, whose state only
 *  changes when the answer did, so a chip makes no request of its own. */
export const LinkedBuildsContext = createContext<ReadonlyMap<string, LinkedBuild>>(new Map());

/** Hands the chat's Linked work list to the Build chips under it, indexed
 *  once per change of the list itself. */
export function LinkedBuildsProvider({ items, children }: { items: LinkedItem[]; children: ReactNode }) {
  const index = useMemo(() => indexLinkedBuilds(items), [items]);
  return <LinkedBuildsContext.Provider value={index}>{children}</LinkedBuildsContext.Provider>;
}

const TONE: Record<BuildChipView['tone'], string> = {
  running: colors.running,
  waiting: colors.waiting,
  done: colors.textFaint,
  failed: colors.error,
  unknown: colors.borderStrong,
};

/**
 * A Build a chat turn started, in place of the generic `create task` row
 * (#1159): its short title and a live status dot. A tap opens TaskDetail, as
 * its Linked work row does. `taskId` absent: the call has no result yet.
 */
export function BuildChip({ taskId }: { taskId?: string }) {
  const builds = useContext(LinkedBuildsContext);
  const nav = useNavigation<Nav>();
  if (!taskId) {
    return (
      <View style={[styles.chip, styles.starting]} accessibilityLabel="Build starting">
        <ActivityIndicator size="small" color={colors.textFaint} style={styles.spinner} />
        <Ionicons name="construct-outline" size={13} color={colors.textMuted} />
        <Text style={styles.kind}>Build</Text>
        <Text style={[styles.title, styles.startingText]} numberOfLines={1}>starting…</Text>
      </View>
    );
  }
  const v = buildChipView(taskId, builds.get(taskId));
  return (
    <Pressable
      onPress={() => nav.navigate('Tasks', { screen: 'TaskDetail', params: { id: taskId }, initial: false })}
      accessibilityRole="link"
      accessibilityLabel={`Started Build: ${v.title}${v.status ? `, ${v.status}` : ''}`}
      testID={`build-chip-${taskId}`}
      style={({ pressed }) => [styles.chip, v.needs && styles.needs, pressed && { opacity: 0.7 }]}
    >
      <View style={[styles.dot, { backgroundColor: TONE[v.tone] }]} />
      <Ionicons name="construct-outline" size={13} color={colors.textMuted} />
      <Text style={styles.kind}>Build</Text>
      <Text style={[styles.title, !v.linked && styles.unlinked]} numberOfLines={1}>{v.title}</Text>
      {v.status ? (
        <Text style={[styles.status, v.needs && { color: colors.waiting, fontWeight: '700' }, v.tone === 'failed' && { color: colors.error }]}
          numberOfLines={1}>
          {v.status}
        </Text>
      ) : null}
      <Ionicons name="chevron-forward" size={13} color={colors.textFaint} />
    </Pressable>
  );
}

const styles = StyleSheet.create({
  chip: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.sm,
    alignSelf: 'flex-start',
    maxWidth: '100%',
    minHeight: 40,
    paddingHorizontal: space.md,
    paddingVertical: space.xs,
    marginVertical: 2,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.card,
  },
  needs: {
    borderColor: colors.waiting,
    backgroundColor: 'rgba(245,158,11,0.10)',
    borderLeftWidth: 3,
  },
  starting: { opacity: 0.85 },
  spinner: { transform: [{ scale: 0.6 }], width: 10, height: 10 },
  dot: { width: 8, height: 8, borderRadius: 4 },
  kind: { flexShrink: 0, color: colors.textFaint, fontSize: font.size.xs, fontWeight: '700' },
  title: { flexShrink: 1, color: colors.text, fontSize: font.size.sm, fontWeight: '500' },
  startingText: { color: colors.textFaint, fontStyle: 'italic' },
  unlinked: { color: colors.textMuted, fontFamily: font.mono },
  status: { flexShrink: 0, color: colors.textFaint, fontSize: font.size.xs },
});
