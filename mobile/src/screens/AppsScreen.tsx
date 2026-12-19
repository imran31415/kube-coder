/** Applications: web apps running in the workspace, embeddable in-app.
 *
 *  Sectioned by the `kind` the server's probe reports (#988, #998), like the
 *  web dashboard's Apps page: Web apps (openable), Other services (listening,
 *  but no page to open) and Agent & tool internals (collapsed). A server that
 *  sends no `kind` lands every row in Web apps, as the flat list was. */
import Ionicons from '@expo/vector-icons/Ionicons';
import { useNavigation } from '@react-navigation/native';
import React, { useCallback, useState } from 'react';
import {
  Pressable,
  RefreshControl,
  SectionList,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { getWorkspaceMode, listApps } from '../api/client';
import { Card, EmptyState, ErrorBanner, ScreenHeader } from '../components/ui';
import { CardListSkeleton } from '../components/Skeleton';
import type { AppsNav } from '../navigation';
import type { AppEntry } from '../api/types';
import { colors, font, radius, space } from '../theme';
import { groupApps, isOpenable, kindReason, type AppSection } from '../util/appSections';
import { usePolling } from '../util/usePolling';

const STATUS_META: Record<AppEntry['status'], { color: string; label: string }> = {
  running: { color: colors.success, label: 'running' },
  stopped: { color: colors.killed, label: 'stopped' },
  blocked: { color: colors.warning, label: 'reserved' },
};

function appTitle(app: AppEntry): string {
  return app.name || `Port ${app.port}`;
}

interface Section {
  key: AppSection;
  title: string;
  hint?: string;
  /** Every row in the section, whether or not it is shown. */
  count: number;
  data: AppEntry[];
}

export default function AppsScreen() {
  const nav = useNavigation<AppsNav>();
  const [apps, setApps] = useState<AppEntry[] | null>(null);
  const [t3Enabled, setT3Enabled] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Agent ports are noise to most people: collapsed until asked for.
  const [showInternals, setShowInternals] = useState(false);

  const load = useCallback(async () => {
    try {
      setApps(await listApps());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
      setApps((prev) => prev ?? []);
    }
    try {
      const mode = await getWorkspaceMode();
      setT3Enabled(Boolean(mode.t3Enabled));
    } catch {
      /* keep last-known capability state */
    }
  }, []);

  // Listeners come and go as the user's dev servers start/stop; poll gently
  // while this tab is focused (usePolling also fires immediately on focus).
  usePolling(load, 6000);

  const onRefresh = async () => {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  };

  const openScan = (port: number) =>
    // Carry the app this button belongs to, and reset the Security stack:
    // tab state persists, so a bare navigate() restored whatever scan was
    // last open instead of the start form, and dropped the port so the form
    // fell back to a different app entirely.
    nav.getParent()?.navigate('Security', {
      screen: 'ScanList',
      params: { startPort: port },
      initial: false,
    });

  const sections: Section[] = [];
  if (apps) {
    const g = groupApps(apps);
    sections.push({ key: 'web', title: 'Web apps', count: g.web.length, data: g.web });
    if (g.other.length > 0) {
      sections.push({
        key: 'other',
        title: 'Other services',
        hint: 'Listening, but nothing here serves a web page.',
        count: g.other.length,
        data: g.other,
      });
    }
    if (g.internal.length > 0) {
      sections.push({
        key: 'internal',
        title: 'Agent & tool internals',
        hint: 'Ports the agent CLIs in this workspace hold for themselves. Nothing to open here.',
        count: g.internal.length,
        data: showInternals ? g.internal : [],
      });
    }
  }

  const renderWebRow = (item: AppEntry) => {
    const meta = STATUS_META[item.status] ?? STATUS_META.stopped;
    const openable = isOpenable(item);
    return (
      <Card
        style={styles.row}
        onPress={
          openable
            ? () => nav.navigate('AppView', { port: item.port, name: appTitle(item) })
            : undefined
        }
      >
        <View style={[styles.appIcon, !openable && { opacity: 0.5 }]}>
          <Ionicons name="globe-outline" size={20} color={colors.accent} />
        </View>
        <View style={styles.rowMain}>
          <View style={styles.rowTitle}>
            <Text style={[styles.name, !openable && { color: colors.textMuted }]} numberOfLines={1}>
              {appTitle(item)}
            </Text>
            {item.pinned ? <Ionicons name="pin" size={12} color={colors.textFaint} /> : null}
          </View>
          <View style={styles.rowMeta}>
            <View style={[styles.dot, { backgroundColor: meta.color }]} />
            <Text style={[styles.metaText, { color: meta.color }]}>{meta.label}</Text>
            <Text style={styles.metaDim}>·</Text>
            <Text style={styles.metaDim}>
              {item.addr}:{item.port}
            </Text>
          </View>
        </View>
        {/* Security scanning (#726). Only on an app that is really
            running — this is where people discover the feature, next
            to the thing it acts on. */}
        {openable ? (
          <TouchableOpacity
            style={styles.scanButton}
            accessibilityRole="button"
            accessibilityLabel={`Scan ${appTitle(item)} for security holes`}
            onPress={() => openScan(item.port)}
          >
            <Ionicons name="shield-checkmark-outline" size={18} color={colors.textMuted} />
          </TouchableOpacity>
        ) : null}
        {openable ? <Ionicons name="chevron-forward" size={18} color={colors.textFaint} /> : null}
      </Card>
    );
  };

  /** Port · process · reason. Not openable: there is no page behind it. */
  const renderServiceRow = (item: AppEntry) => (
    <View
      style={styles.svcRow}
      accessible
      accessibilityLabel={`Port ${item.port}, ${item.owner?.comm ?? 'unknown process'}, ${kindReason(item.kind)}`}
    >
      <Text style={styles.svcPort}>{`:${item.port}`}</Text>
      <View style={styles.rowMain}>
        <Text style={styles.svcProc} numberOfLines={1}>
          {item.owner ? item.owner.comm : 'unknown'}
          {item.name ? <Text style={styles.svcDim}> · {item.name}</Text> : null}
        </Text>
        <Text style={styles.svcDim} numberOfLines={1}>
          {kindReason(item.kind)}
        </Text>
      </View>
      {/* An HTTP API can still be scanned, as on the web page. */}
      {item.kind === 'http' ? (
        <TouchableOpacity
          style={styles.scanButton}
          accessibilityRole="button"
          accessibilityLabel={`Scan port ${item.port} for security holes`}
          onPress={() => openScan(item.port)}
        >
          <Ionicons name="shield-checkmark-outline" size={18} color={colors.textMuted} />
        </TouchableOpacity>
      ) : null}
    </View>
  );

  const renderSectionHeader = ({ section }: { section: Section }) => {
    if (section.key === 'internal') {
      return (
        <View style={styles.sectionHead}>
          <Pressable
            style={styles.sectionToggle}
            onPress={() => setShowInternals((v) => !v)}
            accessibilityRole="button"
            accessibilityState={{ expanded: showInternals }}
            accessibilityLabel={`Agent and tool internals, ${section.count} agent ${section.count === 1 ? 'port' : 'ports'}`}
          >
            <Ionicons
              name={showInternals ? 'chevron-down' : 'chevron-forward'}
              size={14}
              color={colors.textMuted}
            />
            <Text style={styles.sectionTitle}>{section.title}</Text>
            <Text style={styles.sectionCount}>
              · {section.count} agent {section.count === 1 ? 'port' : 'ports'}
            </Text>
          </Pressable>
          {showInternals && section.hint ? <Text style={styles.sectionHint}>{section.hint}</Text> : null}
        </View>
      );
    }
    return (
      <View style={styles.sectionHead}>
        <Text style={styles.sectionTitle}>{section.title}</Text>
        {section.hint ? <Text style={styles.sectionHint}>{section.hint}</Text> : null}
      </View>
    );
  };

  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <ScreenHeader title="Apps" subtitle="Web apps running in your workspace" />

      {error && apps !== null && apps.length > 0 ? <ErrorBanner message={error} /> : null}

      {apps === null ? (
        <CardListSkeleton count={3} variant="compact" label="Finding running apps" />
      ) : apps.length === 0 && !t3Enabled ? (
        error ? (
          <EmptyState
            icon="cloud-offline-outline"
            title="Couldn't load apps"
            subtitle={error}
          />
        ) : (
          <EmptyState
            icon="globe-outline"
            title="No apps running"
            subtitle="Start a dev server in your workspace (e.g. on port 3000) and it shows up here, ready to preview."
          />
        )
      ) : (
        <SectionList
          sections={sections}
          keyExtractor={(a) => String(a.port)}
          contentContainerStyle={styles.list}
          showsVerticalScrollIndicator={false}
          stickySectionHeadersEnabled={false}
          refreshControl={
            <RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={colors.accent} />
          }
          ListHeaderComponent={
            t3Enabled ? (
              <View>
                <View style={styles.sectionHead}>
                  <Text style={styles.sectionTitle}>System apps</Text>
                </View>
                <Card
                  style={styles.row}
                  onPress={() => nav.getParent()?.navigate('T3' as never)}
                >
                  <View style={styles.appIcon}>
                    <Ionicons name="code-slash-outline" size={20} color={colors.accent} />
                  </View>
                  <View style={styles.rowMain}>
                    <View style={styles.rowTitle}>
                      <Text style={styles.name} numberOfLines={1}>
                        T3 Code
                      </Text>
                    </View>
                    <View style={styles.rowMeta}>
                      <View style={[styles.dot, { backgroundColor: colors.success }]} />
                      <Text style={[styles.metaText, { color: colors.success }]}>built-in</Text>
                      <Text style={styles.metaDim}>·</Text>
                      <Text style={styles.metaDim} numberOfLines={1}>
                        Multi-agent coding UI
                      </Text>
                    </View>
                  </View>
                  <Ionicons name="chevron-forward" size={18} color={colors.textFaint} />
                </Card>
              </View>
            ) : undefined
          }
          renderSectionHeader={renderSectionHeader}
          renderSectionFooter={({ section }) =>
            section.key === 'web' && section.count === 0 ? (
              <Card style={styles.emptyWeb}>
                <Ionicons name="globe-outline" size={20} color={colors.textFaint} />
                <View style={styles.rowMain}>
                  <Text style={styles.emptyWebTitle}>No web apps running</Text>
                  <Text style={styles.svcDim}>Start a dev server or pin a port.</Text>
                </View>
              </Card>
            ) : null
          }
          ItemSeparatorComponent={() => <View style={{ height: space.md }} />}
          renderItem={({ item, section }) =>
            section.key === 'web' ? renderWebRow(item) : renderServiceRow(item)
          }
        />
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  list: { paddingHorizontal: space.lg, paddingBottom: space.xl },
  sectionHead: { paddingTop: space.lg, paddingBottom: space.sm, gap: 4 },
  sectionToggle: { flexDirection: 'row', alignItems: 'center', gap: 6, minHeight: 44 },
  sectionTitle: {
    color: colors.textMuted,
    fontSize: font.size.xs,
    fontWeight: '700',
    textTransform: 'uppercase',
    letterSpacing: 0.5,
  },
  sectionCount: { color: colors.textFaint, fontSize: font.size.xs },
  sectionHint: { color: colors.textFaint, fontSize: font.size.xs },
  svcRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.md,
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
    minHeight: 44,
    borderRadius: radius.md,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: colors.border,
  },
  svcPort: { color: colors.text, fontSize: font.size.sm, fontFamily: font.mono, minWidth: 56 },
  svcProc: { color: colors.textMuted, fontSize: font.size.sm, fontWeight: '600' },
  svcDim: { color: colors.textFaint, fontSize: font.size.xs },
  emptyWeb: { flexDirection: 'row', alignItems: 'center', gap: space.md },
  emptyWebTitle: { color: colors.textMuted, fontSize: font.size.sm, fontWeight: '700' },
  row: { flexDirection: 'row', alignItems: 'center', gap: space.md },
  // 44pt touch target, as every tappable control on this screen has.
  scanButton: { minWidth: 44, minHeight: 44, alignItems: 'center', justifyContent: 'center' },
  appIcon: {
    width: 42,
    height: 42,
    borderRadius: radius.md,
    backgroundColor: colors.accent + '1a',
    alignItems: 'center',
    justifyContent: 'center',
  },
  rowMain: { flex: 1, gap: 3 },
  rowTitle: { flexDirection: 'row', alignItems: 'center', gap: 6 },
  name: { color: colors.text, fontSize: font.size.md, fontWeight: '700', flexShrink: 1 },
  rowMeta: { flexDirection: 'row', alignItems: 'center', gap: 6 },
  dot: { width: 7, height: 7, borderRadius: 4 },
  metaText: { fontSize: font.size.xs, fontWeight: '700', textTransform: 'uppercase', letterSpacing: 0.5 },
  metaDim: { color: colors.textFaint, fontSize: font.size.xs, fontFamily: font.mono },
});
