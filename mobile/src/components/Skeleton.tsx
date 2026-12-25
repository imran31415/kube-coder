/**
 * Lightweight, dark-only, native-driver loading skeletons for the mobile app.
 *
 * Animates ONLY opacity on the native UI thread (`useNativeDriver: true`) and
 * respects OS Reduce Motion so cold loads and thread switches settle smoothly
 * into place with zero layout jump or empty-state flash.
 */
import React, { useEffect, useRef } from 'react';
import { AccessibilityInfo, Animated, StyleSheet, View, type DimensionValue } from 'react-native';
import { chrome, colors, radius, space } from '../theme';

function useSkeletonOpacity(): Animated.Value {
  const opacity = useRef(new Animated.Value(0.45)).current;

  useEffect(() => {
    let active = true;
    let loop: Animated.CompositeAnimation | null = null;

    const start = () => {
      if (!active) return;
      loop = Animated.loop(
        Animated.sequence([
          Animated.timing(opacity, {
            toValue: 0.82,
            duration: 820,
            useNativeDriver: true,
          }),
          Animated.timing(opacity, {
            toValue: 0.38,
            duration: 820,
            useNativeDriver: true,
          }),
        ]),
      );
      loop.start();
    };

    if (typeof AccessibilityInfo?.isReduceMotionEnabled === 'function') {
      void AccessibilityInfo.isReduceMotionEnabled()
        .then((reduced) => {
          if (!active) return;
          if (reduced) {
            opacity.setValue(0.5);
          } else {
            start();
          }
        })
        .catch(() => start());
    } else {
      start();
    }

    return () => {
      active = false;
      loop?.stop();
    };
  }, [opacity]);

  return opacity;
}

function Bar({
  width,
  height = 11,
  opacity,
  round = false,
}: {
  width: DimensionValue;
  height?: number;
  opacity: Animated.Value;
  round?: boolean;
}) {
  return (
    <Animated.View
      style={[
        styles.bar,
        {
          width,
          height,
          borderRadius: round ? height / 2 : radius.sm,
          opacity,
        },
      ]}
    />
  );
}

/** Chat transcript placeholder matching HypervisorScreen's alternating turns. */
export function ChatSkeleton({ label = 'Loading conversation' }: { label?: string }) {
  const opacity = useSkeletonOpacity();
  return (
    <View
      style={styles.chatWrap}
      accessible
      accessibilityRole="progressbar"
      accessibilityLabel={label}
      importantForAccessibility="no-hide-descendants"
    >
      <View style={styles.userRow}>
        <View style={styles.userBubble}>
          <Bar width="78%" opacity={opacity} />
          <Bar width="52%" opacity={opacity} />
        </View>
      </View>
      <View style={styles.turnRow}>
        <Bar width={26} height={26} opacity={opacity} round />
        <View style={styles.turnBody}>
          <Bar width="28%" height={9} opacity={opacity} />
          <Bar width="94%" opacity={opacity} />
          <Bar width="84%" opacity={opacity} />
          <Bar width="58%" opacity={opacity} />
        </View>
      </View>
      <View style={styles.userRow}>
        <View style={[styles.userBubble, styles.userBubbleShort]}>
          <Bar width="80%" opacity={opacity} />
        </View>
      </View>
      <View style={styles.turnRow}>
        <Bar width={26} height={26} opacity={opacity} round />
        <View style={styles.turnBody}>
          <Bar width="24%" height={9} opacity={opacity} />
          <Bar width="90%" opacity={opacity} />
          <Bar width="66%" opacity={opacity} />
        </View>
      </View>
    </View>
  );
}

/** ChatsSheet thread list placeholder. */
export function ThreadListSkeleton({
  count = 5,
  label = 'Loading chats',
}: {
  count?: number;
  label?: string;
}) {
  const opacity = useSkeletonOpacity();
  const widths: DimensionValue[] = ['74%', '58%', '82%', '64%', '70%'];
  return (
    <View
      style={styles.listWrap}
      accessible
      accessibilityRole="progressbar"
      accessibilityLabel={label}
      importantForAccessibility="no-hide-descendants"
    >
      {Array.from({ length: count }).map((_, i) => (
        <View key={i} style={styles.threadRow}>
          <Bar width={8} height={8} opacity={opacity} round />
          <View style={styles.turnBody}>
            <Bar width={widths[i % widths.length]} opacity={opacity} />
            <Bar width="34%" height={9} opacity={opacity} />
          </View>
        </View>
      ))}
    </View>
  );
}

export type CardSkeletonVariant = 'card' | 'feed' | 'file' | 'compact';

/** Layout-matched list/card placeholder for Mission, Tasks, Apps, Board, Feed, Files, Memory. */
export function CardListSkeleton({
  count = 4,
  variant = 'card',
  label = 'Loading',
}: {
  count?: number;
  variant?: CardSkeletonVariant;
  label?: string;
}) {
  const opacity = useSkeletonOpacity();
  const widths: DimensionValue[] = ['72%', '60%', '84%', '66%', '76%'];
  return (
    <View
      style={styles.cardList}
      accessible
      accessibilityRole="progressbar"
      accessibilityLabel={label}
      importantForAccessibility="no-hide-descendants"
    >
      {Array.from({ length: count }).map((_, i) =>
        variant === 'file' ? (
          <View key={i} style={styles.fileRow}>
            <Bar width={18} height={18} opacity={opacity} />
            <Bar width={widths[i % widths.length]} opacity={opacity} />
          </View>
        ) : (
          <View
            key={i}
            style={[
              styles.card,
              variant === 'compact' && styles.cardCompact,
              variant === 'feed' && styles.cardFeed,
            ]}
          >
            <Bar width="32%" height={9} opacity={opacity} />
            <Bar width={widths[i % widths.length]} height={13} opacity={opacity} />
            {variant !== 'compact' && <Bar width="86%" height={10} opacity={opacity} />}
          </View>
        ),
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  bar: {
    backgroundColor: colors.surface2,
  },
  chatWrap: {
    flex: 1,
    gap: space.lg,
    paddingTop: space.md,
    paddingBottom: space.xl,
  },
  userRow: {
    alignItems: 'flex-end',
  },
  userBubble: {
    width: '72%',
    maxWidth: 320,
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.lg,
    paddingHorizontal: space.md,
    paddingVertical: space.md,
    gap: 8,
  },
  userBubbleShort: {
    width: '52%',
    maxWidth: 210,
  },
  turnRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: space.sm,
  },
  turnBody: {
    flex: 1,
    gap: 8,
    paddingTop: 2,
  },
  listWrap: {
    gap: space.xs,
    paddingVertical: space.sm,
  },
  threadRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.sm,
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    paddingHorizontal: space.md,
    paddingVertical: space.sm + 2,
  },
  cardList: {
    flex: 1,
    paddingHorizontal: space.md,
    paddingTop: space.sm,
    gap: space.sm,
  },
  card: {
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    padding: space.md,
    gap: 9,
    ...chrome.raised,
  },
  cardCompact: {
    paddingVertical: space.sm + 2,
    gap: 7,
  },
  cardFeed: {
    borderLeftWidth: 3,
    borderLeftColor: colors.border,
  },
  fileRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.sm,
    paddingVertical: space.sm + 2,
    paddingHorizontal: space.xs,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
  },
});
