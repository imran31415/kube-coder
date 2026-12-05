import React, { useState } from 'react';
import { Modal, Pressable, StyleSheet, Text, View } from 'react-native';
import type { ContextGauge } from '../api/types';
import { colors, font, radius, space } from '../theme';
import { gaugeView, type GaugeTone } from '../util/contextGauge';

const TONE: Record<GaugeTone, string> = {
  ok: colors.success,
  high: colors.warning,
  critical: colors.danger,
  unknown: colors.textFaint,
};

/**
 * Context-window + prompt-cache gauge (#946) for the Hypervisor chat and Build
 * detail — parity with the web ContextGauge. A compact chip (context bar + %,
 * cache share or "cold"); tapping it opens the latest turn's token split and,
 * when the cache went cold, the likely cause. All numbers come from the server.
 */
export function ContextGaugeChip({ gauge }: { gauge: ContextGauge | null | undefined }) {
  const [open, setOpen] = useState(false);
  if (!gauge) return null;
  const v = gaugeView(gauge);
  const tone = TONE[v.tone];
  return (
    <>
      <Pressable
        onPress={() => setOpen(true)}
        hitSlop={6}
        accessibilityRole="button"
        accessibilityLabel={v.summary}
        accessibilityHint="Shows the last turn's token split"
        testID="context-gauge"
        style={({ pressed }) => [
          styles.chip,
          v.tone === 'critical' && { borderColor: colors.dangerBorder },
          pressed && { opacity: 0.7 },
        ]}
      >
        <Text style={styles.label}>ctx</Text>
        {v.barPct !== null && (
          <View style={styles.track}>
            <View style={[styles.fill, { width: `${Math.max(3, v.barPct)}%`, backgroundColor: tone }]} />
          </View>
        )}
        <Text style={styles.value}>{v.contextLabel}</Text>
        {v.cacheLabel ? (
          <>
            <Text style={styles.label}>· cache</Text>
            <Text style={[styles.value, v.cold && { color: colors.warning }]}>{v.cacheLabel}</Text>
          </>
        ) : null}
      </Pressable>
      <Modal visible={open} transparent animationType="fade" onRequestClose={() => setOpen(false)}>
        <Pressable style={styles.backdrop} onPress={() => setOpen(false)} accessibilityLabel="Close">
          <View style={styles.card} accessibilityRole="summary">
            <Text style={styles.title} numberOfLines={2}>{v.title}</Text>
            {v.barPct !== null && (
              <View style={[styles.track, styles.trackWide]}>
                <View style={[styles.fill, { width: `${Math.max(2, v.barPct)}%`, backgroundColor: tone }]} />
              </View>
            )}
            {v.rows.map(([k, val]) => (
              <View key={k} style={styles.row}>
                <Text style={styles.rowKey}>{k}</Text>
                <Text style={styles.rowVal}>{val}</Text>
              </View>
            ))}
            {v.notes.map((n) => (
              <Text key={n} style={[styles.note, v.tone === 'critical' && n === gauge.context.warning && { color: colors.danger }]}>
                {n}
              </Text>
            ))}
          </View>
        </Pressable>
      </Modal>
    </>
  );
}

const styles = StyleSheet.create({
  chip: {
    flexDirection: 'row',
    alignItems: 'center',
    alignSelf: 'flex-start',
    gap: 5,
    height: 24,
    paddingHorizontal: space.sm,
    borderRadius: radius.pill,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
    backgroundColor: colors.surface2,
  },
  label: { color: colors.textFaint, fontSize: font.size.xs },
  value: { color: colors.text, fontSize: font.size.xs, fontFamily: font.mono, fontWeight: '600' },
  track: {
    width: 32,
    height: 6,
    borderRadius: radius.pill,
    backgroundColor: colors.surface3,
    overflow: 'hidden',
  },
  trackWide: { width: '100%', marginBottom: space.sm },
  fill: { height: '100%', borderRadius: radius.pill },
  backdrop: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.45)',
    justifyContent: 'center',
    paddingHorizontal: space.lg,
  },
  card: {
    alignSelf: 'center',
    width: '100%',
    maxWidth: 360,
    padding: space.lg,
    borderRadius: radius.xl,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
    backgroundColor: colors.bgElevated,
    gap: 6,
  },
  title: { color: colors.text, fontSize: font.size.md, fontWeight: '600', marginBottom: space.xs },
  row: { flexDirection: 'row', justifyContent: 'space-between', gap: space.md },
  rowKey: { color: colors.textMuted, fontSize: font.size.sm },
  rowVal: { color: colors.text, fontSize: font.size.sm, fontFamily: font.mono, flexShrink: 1, textAlign: 'right' },
  note: { color: colors.warning, fontSize: font.size.sm, marginTop: space.xs },
});
