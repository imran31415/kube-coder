/** Settings: show connection, disconnect. */
import React, { useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Button, Card, Label, ScreenHeader } from '../components/ui';
import { AppearanceCard } from '../components/AppearanceCard';
import { ControllerConnectModal } from '../components/ControllerConnectModal';
import { GitIdentityCard } from '../components/GitIdentityCard';
import { McpServersCard } from '../components/McpServersCard';
import { NotificationsCard } from '../components/NotificationsCard';
import { ProviderKeysCard } from '../components/ProviderKeysCard';
import { HarnessesCard } from '../components/HarnessesCard';
import { VoiceSettingsCard } from '../components/VoiceSettingsCard';
import { MessagingCard } from '../components/MessagingCard';
import { UpdatesCard } from '../components/UpdatesCard';
import { mockSleep } from '../mock/mockData';
import {
  clearConnection,
  clearControllerConnection,
  exitDemoMode,
  hasController,
  isDemoHost,
} from '../store/config';
import { isDesktop } from '../desktop/bridge';
import { unregisterForPush } from '../push/notifications';
import { useConfig } from '../store/useConfig';
import { reportDown } from '../store/workspaceState';
import { colors, font, round, space } from '../theme';
import { confirmAction } from '../util/confirm';
import { SLEEPING } from '../util/workspaceReach';

function mask(t: string): string {
  return t ? t.slice(0, 4) + '••••••••' + t.slice(-2) : '';
}

function simulateSleep(): void {
  mockSleep.asleep = true;
  reportDown(SLEEPING);
}

export default function SettingsScreen() {
  const cfg = useConfig();
  const masked = mask(cfg.token);
  const isDemo = isDemoHost(cfg.host);
  const [ctrlModal, setCtrlModal] = useState(false);
  const controllerOn = hasController(cfg);

  function disconnect() {
    confirmAction({
      title: isDemo ? 'Leave the public demo?' : 'Disconnect this workspace?',
      message: isDemo
        ? "You'll return to the connect screen, where you can enter your own workspace host and token."
        : 'Your saved host and API token will be removed from this device.',
      confirmLabel: isDemo ? 'Leave demo' : 'Disconnect',
      destructive: true,
      // Drop the push registration first: it needs the host/token that
      // clearConnection is about to erase, and leaving it behind would keep
      // the old workspace pushing to this phone.
      onConfirm: async () => {
        await unregisterForPush();
        await clearConnection();
      },
    });
  }

  function leaveDemoMode() {
    confirmAction({
      title: 'Exit demo mode?',
      message:
        "The sample data goes away and you'll return to the connect screen, where you can enter your own workspace host and API token.",
      confirmLabel: 'Exit demo',
      onConfirm: exitDemoMode,
    });
  }

  function disconnectController() {
    confirmAction({
      title: 'Disconnect controller?',
      message: 'The saved controller host and admin token will be removed from this device.',
      confirmLabel: 'Disconnect',
      destructive: true,
      onConfirm: clearControllerConnection,
    });
  }

  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <ScreenHeader title="Settings" subtitle="Connection, identity & updates" />
      <ScrollView contentContainerStyle={styles.list} showsVerticalScrollIndicator={false}>
        {cfg.mock ? (
          // Demo mode (App Review 2.1(a)): say plainly what this is, and lead
          // with the way out, so nobody mistakes the sample data for theirs.
          <Card style={{ gap: space.md }}>
            <View style={styles.demoBadge}>
              <Text style={styles.demoText}>DEMO MODE</Text>
            </View>
            <Text style={styles.value}>You're exploring a sample workspace.</Text>
            <Text style={styles.ctrlHelp}>
              Everything here is sample data held on this device. Actions work against it, nothing
              is sent to a server, and sign-ins are simulated. Exit to connect your own workspace.
            </Text>
            <Button
              title="Exit demo mode"
              icon="log-out-outline"
              variant="danger"
              onPress={leaveDemoMode}
            />
          </Card>
        ) : (
          <Card style={{ gap: space.md }}>
            <View>
              <Label>Workspace host</Label>
              <Text style={styles.value}>{cfg.host || '—'}</Text>
            </View>
            <View>
              <Label>API token</Label>
              <Text style={[styles.value, { fontFamily: font.mono }]}>{masked || '—'}</Text>
            </View>
            {isDemo ? (
              <View style={styles.demoBadge}>
                <Text style={styles.demoText}>PUBLIC DEMO — read-only</Text>
              </View>
            ) : null}
          </Card>
        )}

        {!cfg.mock ? (
          <Button
            title={isDemo ? 'Leave demo' : 'Disconnect'}
            icon="log-out-outline"
            variant="danger"
            onPress={disconnect}
            style={{ marginTop: space.sm }}
          />
        ) : (
          // Shows the sleeping-workspace flow (#728) without a cluster.
          <Button
            title="Simulate a sleeping workspace"
            icon="moon-outline"
            variant="secondary"
            onPress={simulateSleep}
            style={{ marginTop: space.sm }}
          />
        )}

        <AppearanceCard />

        {/* Push on/off for this phone (#685). Not on the public demo, which
            refuses registration; in demo mode it saves the choice but never
            asks for permission (there is no workspace to push from). */}
        {!isDemo ? <NotificationsCard /> : null}

        {/* Read-only on the public demo. In demo mode every card is live
            against the mock backend, so a reviewer can use each of them. */}
        <ProviderKeysCard readOnly={isDemo} />

        <HarnessesCard readOnly={isDemo} />

        <VoiceSettingsCard readOnly={isDemo} />

        <McpServersCard readOnly={isDemo} />

        <MessagingCard readOnly={isDemo} />

        <GitIdentityCard readOnly={isDemo} />

        <UpdatesCard readOnly={isDemo} />

        {/* Admin controller — a second, optional connection. Not in the
            desktop app yet (#833): its core talks to one host, the workspace. */}
        {isDesktop() && !cfg.mock ? null : (
          <Card style={{ gap: space.md, marginTop: space.lg }}>
            <View style={styles.ctrlHead}>
              <Label>Controller (admin)</Label>
              <Text style={[styles.ctrlState, { color: controllerOn ? colors.success : colors.textFaint }]}>
                {controllerOn ? 'Connected' : 'Not connected'}
              </Text>
            </View>
            {controllerOn ? (
              <>
                <View>
                  <Label>Controller host</Label>
                  <Text style={styles.value}>{cfg.controllerHost || (cfg.mock ? 'demo controller' : '—')}</Text>
                </View>
                <View>
                  <Label>Admin token</Label>
                  <Text style={[styles.value, { fontFamily: font.mono }]}>
                    {mask(cfg.controllerToken) || (cfg.mock ? 'demo' : '—')}
                  </Text>
                </View>
              </>
            ) : (
              <Text style={styles.ctrlHelp}>
                Manage all workspaces (list, start/stop, capacity) from a controller. Reveal a host + admin token on
                the controller web console's “Mobile access” card.
              </Text>
            )}
            {!cfg.mock ? (
              controllerOn ? (
                <Button title="Disconnect controller" variant="secondary" icon="log-out-outline" onPress={disconnectController} />
              ) : (
                <Button title="Add controller" icon="server-outline" onPress={() => setCtrlModal(true)} />
              )
            ) : null}
          </Card>
        )}

        <Text style={styles.about}>
          kube-coder mobile · drive your workspace from anywhere. Tasks, memory and
          metrics talk to your workspace over the Bearer-token API.
        </Text>
      </ScrollView>
      <ControllerConnectModal visible={ctrlModal} onClose={() => setCtrlModal(false)} />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  list: { paddingHorizontal: space.lg, paddingBottom: space.xl, gap: space.md },
  value: { color: colors.text, fontSize: font.size.md },
  demoBadge: {
    backgroundColor: colors.warning + '22',
    borderRadius: round(8),
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
    alignSelf: 'flex-start',
  },
  demoText: { color: colors.warning, fontSize: font.size.xs, fontWeight: '700', letterSpacing: 0.5 },
  ctrlHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  ctrlState: { fontSize: font.size.xs, fontWeight: '700', textTransform: 'uppercase', letterSpacing: 0.5 },
  ctrlHelp: { color: colors.textMuted, fontSize: font.size.sm, lineHeight: 19 },
  about: { color: colors.textFaint, fontSize: font.size.sm, lineHeight: 20, marginTop: space.lg },
});
