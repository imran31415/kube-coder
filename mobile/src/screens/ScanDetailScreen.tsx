/** One security scan (#726) — live progress, then its report: a summary,
 *  the findings, and the evidence for each. */
import Ionicons from '@expo/vector-icons/Ionicons';
import type { RouteProp } from '@react-navigation/native';
import { useRoute } from '@react-navigation/native';
import * as Clipboard from 'expo-clipboard';
import React, { useCallback, useEffect, useState } from 'react';
import { ScrollView, StyleSheet, Text, TouchableOpacity, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { getScan, getScanReport, setFindingDisposition, stopScan } from '../api/client';
import { Markdown } from '../components/Markdown';
import { Button, Card, ErrorBanner, Loading } from '../components/ui';
import type { Finding, ScanCounts, ScanDetail, ScanReport, Severity } from '../api/types';
import { SCAN_SEVERITIES } from '../api/types';
import type { SecurityStackParams } from '../navigation';
import { colors, currentSkin, font, radius, round, space } from '../theme';
import { shareText } from '../util/shareText';
import { usePolling } from '../util/usePolling';
import {
  FINDING_FACTS,
  MORE_SECTIONS,
  SEVERITY_COLORS,
  SEVERITY_COLORS_RETRO,
  STATUS_LABELS,
  emptyFindingsText,
  evidenceParts,
  fieldText,
  findingWhere,
  fixFirstFindings,
  groupFindings,
  isLiveScan,
  scanTitle,
  severityLabel,
  severityOf,
} from '../util/scans';

const severityPalette = currentSkin() === 'retro' ? SEVERITY_COLORS_RETRO : SEVERITY_COLORS;
const severityColor = (severity: Severity | '') =>
  severity ? severityPalette[severity] : colors.textMuted;

export default function ScanDetailScreen() {
  const route = useRoute<RouteProp<SecurityStackParams, 'ScanDetail'>>();
  const { id } = route.params;
  const [scan, setScan] = useState<ScanDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);

  const load = useCallback(async () => {
    try {
      setScan(await getScan(id));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [id]);

  // A scan rewrites its findings as it confirms them, so this fills in while
  // it runs rather than showing a frozen screen for minutes at a time.
  usePolling(load, 6000, ['scan.']);

  // Clear the previous scan the moment the route is re-pointed at a new one.
  // A push tapped while this screen is already mounted updates `params` on
  // the existing route key rather than mounting a fresh screen, and
  // usePolling's effect is keyed on the interval only -- so the screen kept
  // rendering the old scan's status, spend and findings for up to 6s while
  // `id` had already moved, and a "Stop scan" tap in that window acted on
  // the NEW scan while describing the old one.
  useEffect(() => {
    setScan(null);
    setError(null);
    void load();
  }, [id, load]);

  if (!scan) {
    return (
      <SafeAreaView style={styles.safe} edges={['bottom']}>
        {error ? <ErrorBanner message={error} /> : <Loading label="Loading scan" />}
      </SafeAreaView>
    );
  }

  const live = isLiveScan(scan);
  const dispositions = scan.dispositions ?? {};
  const { open, dismissed } = groupFindings(scan.findings ?? [], dispositions);
  const first = fixFirstFindings(scan);
  const caveats = scan.caveats ?? [];
  const card = (finding: Finding, isDismissed: boolean) => (
    <FindingCard
      key={finding.id}
      scanId={scan.id}
      finding={finding}
      evidenceId={scan.evidence_ids?.[finding.id]}
      dismissed={isDismissed}
      onChanged={load}
    />
  );

  async function stop() {
    setStopping(true);
    try {
      await stopScan(id);
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setStopping(false);
    }
  }

  return (
    <SafeAreaView style={styles.safe} edges={['bottom']}>
      <ScrollView contentContainerStyle={styles.body}>
        {/* Name, state, what to fix first — what fits a phone. The address
            the scanner used is an internal container address and is left off. */}
        <Card style={styles.head}>
          <View style={styles.titleRow}>
            <Text style={styles.title} numberOfLines={2}>
              {scanTitle(scan)}
            </Text>
            {live ? (
              <View style={styles.liveBadge} accessibilityLabel="Scanning">
                <View style={styles.liveDot} />
                <Text style={styles.liveText}>Scanning</Text>
              </View>
            ) : (
              <Text style={styles.status}>
                {STATUS_LABELS[scan.status] ?? scan.status}
              </Text>
            )}
          </View>
          {/* Never a bare count: a finished scan's sentence says what was
              actually done. While it runs, the badge already says so. */}
          {live ? null : <Text style={styles.summary}>{scan.summary}</Text>}
          {/* Two at most, named by the server so this screen, the dashboard
              and the report all point at the same ones. */}
          {first.map((f, i) => (
            <View key={f.id} style={styles.fixRow}>
              <Text style={styles.fixLabel}>{i === 0 ? 'Fix first' : 'Then'}</Text>
              <Text style={styles.fixTitle}>{fieldText(f.title) || f.id}</Text>
            </View>
          ))}
          {scan.counts?.total ? <Counts counts={scan.counts} /> : null}
          {/* Inline, not an ErrorBanner: the banner is for a request that
              failed, and clips to two lines -- the reason is the answer. */}
          {scan.error ? (
            <View
              style={[
                styles.reason,
                scan.status === 'failed' ? styles.reasonFailed : null,
              ]}
            >
              <Text style={styles.reasonLabel}>Why it ended</Text>
              <Text style={styles.reasonText}>{scan.error}</Text>
            </View>
          ) : null}
          {/* The scanner's own account of what it never reached. Above the
              findings, because an empty list under this means "not checked",
              not "clean". */}
          {caveats.length ? (
            <View style={styles.reason}>
              <Text style={styles.reasonLabel}>Not fully covered</Text>
              {caveats.map((c) => (
                <Text key={c} style={styles.reasonText}>
                  {'• '}
                  {c}
                </Text>
              ))}
            </View>
          ) : null}
          {scan.budget_note ? (
            <Text style={styles.budgetNote}>{scan.budget_note}</Text>
          ) : null}
          {live ? (
            <Button
              title={stopping ? 'Stopping…' : 'Stop scan'}
              onPress={stop}
              disabled={stopping}
              variant="danger"
            />
          ) : null}
          {scan.download ? <ShareReport scanId={scan.id} /> : null}
        </Card>

        <Text style={styles.sectionTitle}>Findings and evidence</Text>

        {open.length + dismissed.length === 0 ? (
          <Text style={styles.empty}>{emptyFindingsText(scan)}</Text>
        ) : null}
        {open.map((f) => card(f, false))}
        {/* Set apart at the end, never hidden. */}
        {dismissed.length ? <Text style={styles.groupTitle}>Dismissed</Text> : null}
        {dismissed.map((f) => card(f, true))}

        {scan.report ? <NotesCard report={scan.report} /> : null}
      </ScrollView>
    </SafeAreaView>
  );
}

/** How many findings at each severity. Shown only when there are some: a row
 *  of zeros over a scan that never ran would read as an all-clear. */
function Counts({ counts }: { counts: ScanCounts }) {
  const levels = [
    ...SCAN_SEVERITIES.map((s) => ({ key: s as Severity | '', count: counts[s] })),
    { key: '' as Severity | '', count: counts.other },
  ].filter((l) => l.key || l.count > 0);
  return (
    <View style={styles.counts}>
      {levels.map((l) => (
        <View key={l.key || 'unrated'} style={styles.count}>
          <Text style={[styles.countNumber, { color: l.count ? severityColor(l.key) : colors.textMuted }]}>
            {l.count}
          </Text>
          <Text style={styles.countLabel}>{severityLabel(l.key)}</Text>
        </View>
      ))}
    </View>
  );
}

/**
 * Send the scan's report on, through the phone's own share sheet.
 *
 * The report is fetched when asked for, not kept on the screen: it can be
 * long, and most visits never share it. A failure is one short line under
 * the button, which then offers to try again.
 */
function ShareReport({ scanId }: { scanId: string }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ text: string; failed: boolean } | null>(null);

  async function share() {
    setBusy(true);
    setNote(null);
    let report;
    try {
      report = await getScanReport(scanId);
    } catch {
      setNote({ text: 'Could not get the report.', failed: true });
      return;
    } finally {
      // Busy only while fetching: the share sheet can stay open for minutes.
      setBusy(false);
    }
    try {
      const how = await shareText(report.name, report.text);
      if (how === 'copied') setNote({ text: 'Report copied.', failed: false });
    } catch {
      setNote({ text: 'Could not share the report.', failed: true });
    }
  }

  return (
    <>
      <Button
        title={busy ? 'Preparing…' : note?.failed ? 'Try again' : 'Share report'}
        icon="share-outline"
        onPress={() => void share()}
        disabled={busy}
      />
      {note ? (
        <Text style={note.failed ? styles.noteFailed : styles.note} accessibilityRole={note.failed ? 'alert' : undefined}>
          {note.text}
        </Text>
      ) : null}
    </>
  );
}

/**
 * The scanner's own write-up, closed to begin with.
 *
 * The screen above is the report now, built from the findings; this free
 * text was written by the scanner's model, and runs to several screens. The
 * file is named underneath because it is saved on the workspace and outlives
 * this screen.
 */
function NotesCard({ report }: { report: ScanReport }) {
  const [open, setOpen] = useState(false);
  return (
    <Card style={styles.notes}>
      <TouchableOpacity
        style={styles.foldHead}
        onPress={() => setOpen(!open)}
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
      >
        <Text style={styles.notesTitle}>Scanner notes</Text>
        <Ionicons
          name={open ? 'chevron-up' : 'chevron-down'}
          size={18}
          color={colors.textMuted}
        />
      </TouchableOpacity>
      {open ? (
        <>
          <Markdown text={report.text} />
          {report.location ? (
            <Text style={styles.notesFile} selectable>
              Saved in this workspace as {report.location}
            </Text>
          ) : null}
        </>
      ) : null}
    </Card>
  );
}

/**
 * One finding, in the scanner's own words.
 *
 * A plain card: only the severity carries colour, so a critical finding
 * stands out from a low one. Closed to begin with, because a reproduction
 * can be pages long and a list where every finding is open cannot be read
 * on a phone. Open, it leads with why it matters, the proof and the fix.
 */
function FindingCard({
  scanId,
  finding,
  evidenceId,
  dismissed,
  onChanged,
}: {
  scanId: string;
  finding: Finding;
  evidenceId?: string;
  dismissed: boolean;
  onChanged: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [more, setMore] = useState(false);
  const [failed, setFailed] = useState(false);
  const severity = severityOf(finding);
  const tone = severityColor(severity);
  const where = findingWhere(finding);
  const impact = fieldText(finding.impact);
  const fix = fieldText(finding.remediation_steps);
  const facts = FINDING_FACTS.map((f) => ({ ...f, value: fieldText(finding[f.key]) }))
    .filter((f) => f.value);
  const sections = MORE_SECTIONS.map((s) => ({ ...s, value: fieldText(finding[s.key]) }))
    .filter((s) => s.value);

  async function toggleDisposition() {
    setFailed(false);
    try {
      await setFindingDisposition(scanId, finding.id, dismissed ? 'open' : 'dismissed');
      onChanged();
    } catch {
      setFailed(true);
    }
  }

  return (
    <Card style={dismissed ? styles.findingDismissed : styles.finding} accent={tone}>
      <TouchableOpacity
        style={styles.findingHead}
        onPress={() => setOpen(!open)}
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
      >
        <View style={styles.findingHeadText}>
          <View style={styles.findingTags}>
            <Text style={[styles.severity, { color: tone }]}>{severityLabel(severity)}</Text>
            {evidenceId ? <Text style={styles.evidenceId}>{evidenceId}</Text> : null}
          </View>
          <Text style={styles.findingTitle} numberOfLines={open ? undefined : 2}>
            {fieldText(finding.title) || finding.id}
          </Text>
          {where ? (
            <Text style={styles.where} numberOfLines={open ? undefined : 1}>
              {where}
            </Text>
          ) : null}
        </View>
        <Ionicons
          name={open ? 'chevron-up' : 'chevron-down'}
          size={18}
          color={colors.textMuted}
        />
      </TouchableOpacity>

      {open ? (
        <View style={styles.findingBody}>
          {impact ? <Section label="Why it matters" text={impact} /> : null}
          <Evidence finding={finding} />
          {fix ? <Section label="How to fix it" text={fix} /> : null}

          {facts.length || sections.length ? (
            <TouchableOpacity
              style={styles.foldHead}
              onPress={() => setMore(!more)}
              accessibilityRole="button"
              accessibilityState={{ expanded: more }}
            >
              <Text style={styles.moreTitle}>More detail</Text>
              <Ionicons
                name={more ? 'chevron-up' : 'chevron-down'}
                size={16}
                color={colors.textMuted}
              />
            </TouchableOpacity>
          ) : null}
          {more ? (
            <>
              {facts.length ? (
                <Text style={styles.facts}>
                  {/* The scanner writes "CWE-89": do not say CWE twice. */}
                  {facts
                    .map((f) => (f.value.startsWith(f.label) ? f.value : `${f.label} ${f.value}`))
                    .join('   ')}
                </Text>
              ) : null}
              {sections.map((s) => (
                <Section key={s.key} label={s.label} text={s.value} />
              ))}
            </>
          ) : null}

          <Button
            title={dismissed ? 'Restore' : 'Dismiss'}
            onPress={toggleDisposition}
            variant="secondary"
          />
          {failed ? (
            <Text style={styles.noteFailed} accessibilityRole="alert">
              Could not save that. Try again.
            </Text>
          ) : null}
        </View>
      ) : null}
    </Card>
  );
}

function Section({ label, text }: { label: string; text: string }) {
  return (
    <View style={styles.section}>
      <Text style={styles.heading}>{label}</Text>
      <Markdown text={text} />
    </View>
  );
}

type EvidenceTab = 'what' | 'reproduce';

const EVIDENCE_TABS: { key: EvidenceTab; label: string }[] = [
  { key: 'what', label: 'What happened' },
  { key: 'reproduce', label: 'Reproduce' },
];

/**
 * The proof for one finding: what the scanner saw, and how to see it again.
 * A side with nothing in it is not offered, and the script can be copied,
 * because pasting it into a terminal is the whole point of it.
 */
function Evidence({ finding }: { finding: Finding }) {
  const [picked, setPicked] = useState<EvidenceTab>('what');
  const [copied, setCopied] = useState(false);
  const parts = evidenceParts(finding);
  const filled: Record<EvidenceTab, boolean> = {
    what: Boolean(parts.what),
    reproduce: Boolean(parts.steps || parts.script),
  };
  const tabs = EVIDENCE_TABS.filter((t) => filled[t.key]);
  const tab = filled[picked] ? picked : tabs[0]?.key;

  async function copy() {
    try {
      await Clipboard.setStringAsync(parts.script);
      setCopied(true);
    } catch {
      /* the script stays on screen, selectable */
    }
  }

  return (
    <View style={styles.evidence}>
      <Text style={styles.heading}>Evidence</Text>
      {tabs.length > 1 ? (
        <View style={styles.tabs} accessibilityRole="tablist">
          {tabs.map((t) => (
            <TouchableOpacity
              key={t.key}
              style={[styles.tab, t.key === tab ? styles.tabOn : null]}
              onPress={() => setPicked(t.key)}
              accessibilityRole="tab"
              accessibilityState={{ selected: t.key === tab }}
            >
              <Text style={t.key === tab ? styles.tabTextOn : styles.tabText}>{t.label}</Text>
            </TouchableOpacity>
          ))}
        </View>
      ) : null}
      {tab === 'what' ? <Markdown text={parts.what} /> : null}
      {tab === 'reproduce' ? (
        <>
          {parts.steps ? <Markdown text={parts.steps} /> : null}
          {parts.script ? (
            <>
              <Text style={styles.code} selectable>
                {parts.script}
              </Text>
              <Button
                title={copied ? 'Copied' : 'Copy script'}
                icon="copy-outline"
                variant="secondary"
                onPress={() => void copy()}
              />
            </>
          ) : null}
        </>
      ) : null}
      {tab ? null : (
        <Text style={styles.empty}>The scanner recorded no evidence for this finding.</Text>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  body: { padding: space.md, gap: space.sm },
  head: { gap: space.sm },
  titleRow: { flexDirection: 'row', alignItems: 'center', gap: space.sm },
  title: { flex: 1, color: colors.text, fontSize: font.size.lg, fontWeight: '700' },
  liveBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingVertical: 3,
    paddingHorizontal: 10,
    borderRadius: round(999),
    borderWidth: 1,
    borderColor: colors.infoBorder,
    backgroundColor: colors.infoSoft,
  },
  liveDot: { width: 7, height: 7, borderRadius: 4, backgroundColor: colors.info },
  liveText: { color: colors.info, fontSize: font.size.xs, fontWeight: '600' },
  status: { color: colors.textMuted, fontSize: font.size.xs },
  summary: { color: colors.text, fontSize: font.size.sm, lineHeight: 20 },
  fixRow: { flexDirection: 'row', gap: space.sm },
  fixLabel: { width: 58, color: colors.textMuted, fontSize: font.size.sm, lineHeight: 20 },
  fixTitle: { flex: 1, color: colors.text, fontSize: font.size.sm, fontWeight: '600', lineHeight: 20 },
  counts: { flexDirection: 'row', gap: space.sm },
  count: { flex: 1 },
  countNumber: { fontSize: font.size.xl, fontWeight: '700' },
  countLabel: { color: colors.textMuted, fontSize: font.size.xs },
  reason: {
    gap: 2,
    paddingLeft: space.sm,
    borderLeftWidth: 2,
    borderLeftColor: colors.warning,
  },
  reasonFailed: { borderLeftColor: colors.danger },
  reasonLabel: { color: colors.textMuted, fontSize: font.size.xs, fontWeight: '600' },
  reasonText: { color: colors.text, fontSize: font.size.sm, lineHeight: 20 },
  budgetNote: { color: colors.textMuted, fontSize: font.size.xs, lineHeight: 18 },
  note: { color: colors.textMuted, fontSize: font.size.xs, lineHeight: 18 },
  noteFailed: { color: colors.danger, fontSize: font.size.xs, lineHeight: 18 },
  notes: { gap: space.sm, marginTop: space.sm },
  // 44pt so an expand target is comfortable.
  foldHead: { flexDirection: 'row', alignItems: 'center', gap: space.sm, minHeight: 44 },
  notesTitle: { flex: 1, color: colors.text, fontSize: font.size.md, fontWeight: '700' },
  notesFile: { color: colors.textMuted, fontSize: font.size.xs, lineHeight: 18 },
  sectionTitle: {
    color: colors.text,
    fontSize: font.size.md,
    fontWeight: '700',
    marginTop: space.sm,
  },
  groupTitle: {
    color: colors.textMuted,
    fontSize: font.size.xs,
    fontWeight: '600',
    marginTop: space.sm,
  },
  empty: { color: colors.textMuted, fontSize: font.size.sm, lineHeight: 20 },
  finding: { gap: 6 },
  // Card takes a single style object rather than an array, so the dismissed
  // variant carries the base values too.
  findingDismissed: { gap: 6, opacity: 0.55 },
  findingHead: { flexDirection: 'row', alignItems: 'center', gap: space.sm, minHeight: 44 },
  findingHeadText: { flex: 1, gap: 2 },
  findingTags: { flexDirection: 'row', alignItems: 'center', gap: space.sm },
  severity: { fontSize: font.size.xs, fontWeight: '700' },
  evidenceId: { color: colors.textMuted, fontSize: font.size.xs, fontFamily: font.mono },
  findingTitle: { color: colors.text, fontSize: font.size.md, fontWeight: '600' },
  where: { color: colors.textMuted, fontSize: font.size.xs },
  findingBody: { gap: space.sm, marginTop: space.sm },
  section: { gap: 4 },
  heading: { color: colors.text, fontSize: font.size.sm, fontWeight: '700' },
  moreTitle: { flex: 1, color: colors.textMuted, fontSize: font.size.sm },
  facts: { color: colors.textMuted, fontSize: font.size.xs, lineHeight: 18 },
  evidence: {
    gap: space.sm,
    padding: space.sm,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.sm,
  },
  tabs: { flexDirection: 'row', borderBottomWidth: 1, borderBottomColor: colors.border },
  tab: { minHeight: 44, justifyContent: 'center', paddingHorizontal: space.sm },
  tabOn: { borderBottomWidth: 2, borderBottomColor: colors.accent },
  tabText: { color: colors.textMuted, fontSize: font.size.sm, fontWeight: '600' },
  tabTextOn: { color: colors.text, fontSize: font.size.sm, fontWeight: '600' },
  code: {
    color: colors.text,
    fontSize: font.size.xs,
    fontFamily: font.mono,
    backgroundColor: colors.bg,
    borderRadius: radius.sm,
    padding: space.sm,
  },
});
