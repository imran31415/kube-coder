/**
 * Usage (#1164): one card per provider account the agents run on, each
 * answering "how much do I have left, and when does it reset?". Native
 * parity for the web /usage page; the words and the order come from
 * util/usageFormat, the same rules the web page uses.
 *
 * The server caches each provider for 5 minutes, so this screen polls at
 * that pace, only while it is focused and the app is in front. A poll that
 * changes nothing is dropped before it reaches state (#833).
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Linking, Pressable, RefreshControl, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import Ionicons from '@expo/vector-icons/Ionicons';
import { getUsageLimits } from '../api/client';
import type { UsageBalance, UsageLimits, UsageProvider, UsageState, UsageWindow } from '../api/usageTypes';
import { CardListSkeleton } from '../components/Skeleton';
import { Button, Card, EmptyState, ScreenHeader } from '../components/ui';
import { useOnAwake, useWorkspaceState } from '../store/useWorkspaceState';
import { colors, font, radius, space } from '../theme';
import {
  exactTime,
  formatMoney,
  formatPercent,
  isShown,
  lockedLine,
  providerTone,
  resetsIn,
  sortProviders,
  sourceLine,
  spendLine,
  windowTone,
  type UsageTone,
} from '../util/usageFormat';
import { usePolling } from '../util/usePolling';

const POLL_MS = 5 * 60_000;

const TONE_COLOR: Record<UsageTone, string> = {
  ok: colors.accent,
  warn: colors.warning,
  danger: colors.danger,
  none: colors.textFaint,
};

const STATE_PILL: Partial<Record<UsageState, { text: string; color: string }>> = {
  stale: { text: 'Needs sign-in', color: colors.warning },
  error: { text: 'Not available', color: colors.danger },
  unsupported: { text: 'No usage API', color: colors.textMuted },
  pending: { text: 'Checking…', color: colors.textMuted },
};

/** Re-render every minute so "resets in" stays true without a request. */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(id);
  }, []);
  return now;
}

export default function UsageScreen() {
  const [data, setData] = useState<UsageLimits | null>(null);
  const [failed, setFailed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [showHidden, setShowHidden] = useState(false);
  const away = useWorkspaceState().reach !== 'awake';
  const lastKey = useRef('');
  const blockedUntil = useRef(0);
  const now = useNow();

  const load = useCallback(async (refresh = false) => {
    try {
      const next = await getUsageLimits(refresh);
      // The top-level stamps change on every call; the cards may not.
      const key = JSON.stringify([next.providers, next.spend_days]);
      if (key !== lastKey.current) {
        lastKey.current = key;
        setData(next);
      }
      setFailed(false);
      if (refresh) blockedUntil.current = Date.now() + Math.max(0, next.refresh_in) * 1000;
    } catch {
      setFailed(true);
    }
  }, []);
  usePolling(load, POLL_MS);
  useOnAwake(load);

  const onRefresh = async () => {
    setRefreshing(true);
    // Inside the throttle the server would re-read nothing: just re-ask.
    await load(Date.now() >= blockedUntil.current);
    setRefreshing(false);
  };

  const sorted = data ? sortProviders(data.providers) : [];
  const shown = sorted.filter(isShown);
  const hidden = sorted.filter((p) => !isShown(p));

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      <ScreenHeader title="Usage" subtitle="Each provider's limit and when it resets" />
      {!data ? (
        failed ? (
          away ? (
            <EmptyState icon="moon-outline" title="Workspace not available" subtitle="Wake it from the bar below to see usage." />
          ) : (
            <EmptyState
              icon="cloud-offline-outline"
              title="Could not load usage."
              action={<Button title="Retry" variant="secondary" onPress={() => void load(true)} />}
            />
          )
        ) : (
          <CardListSkeleton count={3} label="Loading usage" />
        )
      ) : (
        <ScrollView
          contentContainerStyle={styles.list}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={colors.accent} />}
        >
          {failed && !away && <Text style={styles.staleLine}>Not updated. Could not load usage.</Text>}
          {shown.length === 0 ? (
            <EmptyState
              icon="speedometer-outline"
              title="No provider is connected"
              subtitle="Sign in to Claude or Codex, or add a provider key in Settings, to see its limits here."
            />
          ) : (
            shown.map((p) => <ProviderCard key={p.provider} p={p} now={now} />)
          )}
          {hidden.length > 0 && (
            <Card style={styles.card}>
              <Pressable
                style={styles.hiddenHead}
                accessibilityRole="button"
                accessibilityState={{ expanded: showHidden }}
                accessibilityLabel={`Not connected, ${hidden.length}`}
                onPress={() => setShowHidden((v) => !v)}
              >
                <Text style={styles.cardTitle}>
                  Not connected <Text style={styles.count}>{hidden.length}</Text>
                </Text>
                <Ionicons name={showHidden ? 'chevron-down' : 'chevron-forward'} size={14} color={colors.textFaint} />
              </Pressable>
              {showHidden &&
                hidden.map((p) => (
                  <View key={p.provider} style={styles.hiddenRow}>
                    <Text style={styles.rowName}>{p.label}</Text>
                    <Text style={styles.muted}>{p.message}</Text>
                  </View>
                ))}
            </Card>
          )}
          <Text style={styles.footnote}>
            Provider numbers come from each provider's own usage report and are cached for 5 minutes. KubeCoder spend
            is KubeCoder's own estimate for Builds and chats it ran.
          </Text>
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

function ProviderCard({ p, now }: { p: UsageProvider; now: number }) {
  const tone = providerTone(p);
  const pill = STATE_PILL[p.state];
  const source = sourceLine(p, now);
  const href = p.console_url && /^https:\/\//.test(p.console_url) ? p.console_url : null;
  return (
    <Card style={tone === 'warn' || tone === 'danger' ? { ...styles.card, borderColor: TONE_COLOR[tone] } : styles.card}>
      <View style={styles.head}>
        <Text style={styles.cardTitle} accessibilityRole="header">
          {p.label}
        </Text>
        {p.plan ? <Text style={styles.plan}>{p.plan}</Text> : null}
        <View style={{ flex: 1 }} />
        {pill ? (
          <View style={[styles.pill, { borderColor: pill.color + '59' }]}>
            <Text style={[styles.pillText, { color: pill.color }]}>{pill.text}</Text>
          </View>
        ) : null}
      </View>

      {tone === 'danger' ? (
        <View style={styles.locked} accessibilityRole="alert">
          <Text style={styles.lockedText}>{lockedLine(p, now)}</Text>
        </View>
      ) : null}

      {p.windows.map((w, i) => (
        <WindowRow key={`${w.name}-${w.scope}-${i}`} w={w} now={now} />
      ))}
      {p.balances.map((b, i) => (
        <BalanceRow key={`${b.label}-${b.currency}-${i}`} b={b} />
      ))}

      {p.message ? <Text style={styles.muted}>{p.message}</Text> : null}

      {p.own_spend ? (
        <View style={styles.spend}>
          <Text style={styles.spendText}>
            <Text style={styles.rowName}>KubeCoder spend </Text>
            {spendLine(p.own_spend)}
          </Text>
          <Text style={styles.caption}>KubeCoder's own estimate</Text>
        </View>
      ) : null}

      {source || href ? (
        <View style={styles.foot}>
          {source ? <Text style={styles.caption}>{source}</Text> : <View />}
          {href ? (
            <Pressable accessibilityRole="link" onPress={() => void Linking.openURL(href)} hitSlop={10}>
              <Text style={styles.link}>Open {p.provider === 'codex' ? 'ChatGPT' : 'console'}</Text>
            </Pressable>
          ) : null}
        </View>
      ) : null}
    </Card>
  );
}

function WindowRow({ w, now }: { w: UsageWindow; now: number }) {
  const tone = windowTone(w);
  const used = w.used_percent;
  const reset = resetsIn(w.resets_at, now);
  const label = w.scope && w.scope !== 'all models' ? `${w.name} · ${w.scope}` : w.name;
  const pct = used == null ? w.note || '—' : `${formatPercent(used)} used`;
  return (
    <View
      style={styles.window}
      accessible
      accessibilityLabel={[label, pct, reset, reset ? exactTime(w.resets_at) : ''].filter(Boolean).join(', ')}
    >
      <View style={styles.windowLine}>
        <Text style={styles.rowName}>{label}</Text>
        <Text style={[styles.pct, tone === 'warn' || tone === 'danger' ? styles.pctStrong : null]}>{pct}</Text>
      </View>
      <View style={styles.track}>
        <View
          style={[
            styles.fill,
            { width: `${Math.min(100, Math.max(0, used ?? 0))}%`, backgroundColor: TONE_COLOR[tone] },
          ]}
        />
      </View>
      {reset ? <Text style={styles.caption}>{reset}</Text> : null}
    </View>
  );
}

function BalanceRow({ b }: { b: UsageBalance }) {
  return (
    <View style={styles.windowLine}>
      <Text style={styles.rowName}>{b.label}</Text>
      <Text style={styles.amount}>
        {formatMoney(b.amount, b.currency)}
        {b.limit != null ? <Text style={styles.muted}> of {formatMoney(b.limit, b.currency)}</Text> : null}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: colors.bg },
  list: { paddingHorizontal: space.lg, paddingBottom: space.xxl, gap: space.md },
  card: { padding: space.lg, gap: space.md },
  head: { flexDirection: 'row', alignItems: 'center', flexWrap: 'wrap', gap: space.sm },
  cardTitle: { color: colors.text, fontSize: font.size.md, fontWeight: '600' },
  plan: { color: colors.textMuted, fontSize: font.size.sm },
  count: { color: colors.textFaint, fontWeight: '400' },
  pill: { borderWidth: 1, borderRadius: radius.pill, paddingVertical: 3, paddingHorizontal: 10 },
  pillText: { fontSize: font.size.xs, fontWeight: '600' },
  locked: { backgroundColor: colors.dangerSoft, borderLeftWidth: 3, borderLeftColor: colors.danger, padding: space.sm, borderRadius: radius.sm },
  lockedText: { color: colors.text, fontSize: font.size.sm },
  window: { gap: 6 },
  windowLine: { flexDirection: 'row', justifyContent: 'space-between', gap: space.sm },
  rowName: { color: colors.text, fontSize: font.size.sm, fontWeight: '500' },
  pct: { color: colors.textMuted, fontSize: font.size.sm, fontVariant: ['tabular-nums'] },
  pctStrong: { color: colors.text, fontWeight: '600' },
  track: { height: 8, borderRadius: radius.pill, backgroundColor: colors.surface3, overflow: 'hidden' },
  fill: { height: '100%', borderRadius: radius.pill },
  amount: { color: colors.text, fontSize: font.size.sm, fontWeight: '600', fontVariant: ['tabular-nums'] },
  muted: { color: colors.textMuted, fontSize: font.size.sm },
  caption: { color: colors.textFaint, fontSize: font.size.xs },
  spend: { borderTopWidth: StyleSheet.hairlineWidth, borderTopColor: colors.border, paddingTop: space.sm, gap: 2 },
  spendText: { color: colors.textMuted, fontSize: font.size.sm },
  foot: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: space.sm },
  link: { color: colors.accent, fontSize: font.size.xs, fontWeight: '600' },
  hiddenHead: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', minHeight: 44 },
  hiddenRow: { gap: 2 },
  staleLine: { color: colors.warning, fontSize: font.size.sm },
  footnote: { color: colors.textFaint, fontSize: font.size.xs, textAlign: 'center' },
});
