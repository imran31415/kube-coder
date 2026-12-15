/** Settings card for on-demand agent CLI harnesses (#1039 slice 2).
 *  Mirrors web's HarnessesSection: lists every harness from harness_manifest.json
 *  with Installed / Built-in / Update available / Available status and lets the
 *  user install or update onto the workspace PVC without rebuilding the image. */
import React, { useEffect, useState } from 'react';
import { ActivityIndicator, StyleSheet, Text, View } from 'react-native';
import { installHarness, listHarnesses, type HarnessStatus } from '../api/client';
import { colors, font, radius, space } from '../theme';
import { Button, Card, Label } from './ui';

const POLL_MS = 2000;

function stateMeta(h: HarnessStatus): { label: string; color: string } {
  if (h.installing || h.state === 'installing') {
    return { label: 'Installing…', color: colors.accent };
  }
  switch (h.state) {
    case 'installed':
      return { label: 'Installed', color: colors.success };
    case 'outdated':
      return { label: 'Update', color: colors.warning };
    case 'image':
      return { label: 'Built-in', color: colors.success };
    case 'available':
    default:
      return { label: 'Available', color: colors.textMuted };
  }
}

function actionLabel(h: HarnessStatus): string {
  if (h.installing || h.state === 'installing') return 'Installing…';
  if (h.state === 'outdated') return 'Update';
  if (h.state === 'installed') return 'Installed';
  if (h.state === 'image') return 'Pin to PVC';
  return 'Install';
}

export function HarnessesCard({ readOnly }: { readOnly?: boolean }) {
  const [rows, setRows] = useState<HarnessStatus[] | null>(null);
  const [starting, setStarting] = useState<Record<string, boolean>>({});
  const [note, setNote] = useState<string | null>(null);

  async function refresh() {
    try {
      setRows(await listHarnesses());
    } catch {
      // Older server without /api/harnesses — keep hidden.
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  const anyInstalling = Boolean(rows?.some((h) => h.installing || h.state === 'installing'));

  useEffect(() => {
    if (!anyInstalling) return;
    const timer = setInterval(() => {
      void refresh();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [anyInstalling]);

  if (!rows || rows.length === 0) return null;

  async function onInstall(h: HarnessStatus) {
    setStarting((s) => ({ ...s, [h.id]: true }));
    setNote(null);
    try {
      const res = await installHarness(h.id);
      setRows((prev) =>
        prev
          ? prev.map((r) => (r.id === h.id ? { ...r, ...(res.harness || {}) } : r))
          : prev,
      );
      if (res.harness?.state === 'installed') {
        setNote(`${h.title} ${h.pinned_version} is ready.`);
      }
    } catch (e) {
      setNote((e as Error).message || `Could not install ${h.title}.`);
    } finally {
      setStarting((s) => ({ ...s, [h.id]: false }));
    }
  }

  return (
    <Card style={{ gap: space.md, marginTop: space.lg }}>
      <Label>Agent harnesses</Label>
      <Text style={styles.help}>
        Install or update pinned, digest-verified agent CLIs onto your workspace volume on demand.
      </Text>

      {rows.map((h) => {
        const meta = stateMeta(h);
        const busy = Boolean(starting[h.id] || h.installing || h.state === 'installing');
        const done = h.state === 'installed' && !busy;
        const ver =
          h.state === 'outdated' && h.installed_version
            ? `${h.installed_version} → ${h.pinned_version}`
            : h.pinned_version;
        return (
          <View key={h.id} style={styles.row}>
            <View style={styles.info}>
              <View style={styles.titleRow}>
                <Text style={styles.title}>{h.title}</Text>
                <View style={[styles.pill, { borderColor: meta.color + '59' }]}>
                  <Text style={[styles.pillText, { color: meta.color }]}>{meta.label}</Text>
                </View>
              </View>
              <Text style={styles.ver}>{ver}</Text>
              {h.log ? <Text style={styles.log}>{h.log}</Text> : null}
              {h.error && !busy ? <Text style={styles.err}>{h.error}</Text> : null}
            </View>
            {!readOnly ? (
              busy ? (
                <ActivityIndicator size="small" color={colors.accent} />
              ) : (
                <Button
                  title={actionLabel(h)}
                  variant={h.state === 'available' || h.state === 'outdated' ? 'primary' : 'secondary'}
                  disabled={done}
                  onPress={() => void onInstall(h)}
                />
              )
            ) : null}
          </View>
        );
      })}

      {note ? <Text style={styles.note}>{note}</Text> : null}
    </Card>
  );
}

const styles = StyleSheet.create({
  help: { color: colors.textMuted, fontSize: font.size.sm, lineHeight: 19 },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: space.md,
    paddingTop: space.sm,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.border,
  },
  info: { flex: 1, gap: 4 },
  titleRow: { flexDirection: 'row', alignItems: 'center', gap: space.sm, flexWrap: 'wrap' },
  title: { color: colors.text, fontSize: font.size.md, fontWeight: '600' },
  pill: {
    borderWidth: 1,
    borderRadius: radius.sm,
    paddingHorizontal: 6,
    paddingVertical: 2,
  },
  pillText: { fontSize: font.size.xs, fontWeight: '600' },
  ver: { color: colors.textFaint, fontSize: font.size.xs, fontFamily: font.mono },
  log: { color: colors.textMuted, fontSize: font.size.xs },
  err: { color: colors.danger, fontSize: font.size.xs },
  note: { color: colors.textMuted, fontSize: font.size.sm },
});
