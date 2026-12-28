/**
 * kube-coder mobile — root component.
 *
 * Boot flow: hydrate saved connection from secure storage → if no host+token,
 * show Onboarding; otherwise render the tab navigator. The demo/screenshot
 * build (EXPO_PUBLIC_MOCK=1) skips onboarding and starts straight in the app
 * with mock data.
 */
import { NavigationContainer, DefaultTheme } from '@react-navigation/native';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { StatusBar } from 'expo-status-bar';
import React, { useEffect } from 'react';
import { Linking, Platform, StyleSheet, Text, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import OnboardingScreen from './src/screens/OnboardingScreen';
import HypervisorScreen from './src/screens/HypervisorScreen';
import { lazyScreen } from './src/components/LazyScreen';
import { NavDrawer, NavSidebar } from './src/components/NavDrawer';
import { useWideLayout } from './src/components/WideLayout';
import { WakeBanner } from './src/components/WakeBanner';
import { MenuButton } from './src/components/ui';
import type {
  AppsStackParams,
  DocsStackParams,
  SecurityStackParams,
  TasksStackParams,
} from './src/navigation';
import { hasController, hydrate, isConfigured } from './src/store/config';
import { navigationRef, setActiveTab } from './src/store/nav';
import { HOME_SCREEN } from './src/navGroups';
import {
  initPush,
  registerForPush,
  replayParkedNotificationTap,
} from './src/push/notifications';
import { useConfig } from './src/store/useConfig';
import { handleConnectLink } from './src/store/connect';
import { connectPrompt } from './src/util/connectPrompt';
import { initDesktop, onNavigatorReady, saveDesktopNavState } from './src/desktop/desktopApp';
import { initWindowVisibility } from './src/util/useWindowVisible';
import { colors, currentSkin, font } from './src/theme';

// The home screen (Chat) and Onboarding load with the shell; every other
// screen loads the first time it is opened (#833, src/screenRegistry.ts).
const DesktopScreen = lazyScreen('Desktop');
const TasksScreen = lazyScreen('TaskList');
const TaskDetailScreen = lazyScreen('TaskDetail');
const NewTaskScreen = lazyScreen('NewTask');
const AppsScreen = lazyScreen('AppList');
const AppViewScreen = lazyScreen('AppView');
const T3Screen = lazyScreen('T3');
const WalkieScreen = lazyScreen('Walkie');
const MissionControlScreen = lazyScreen('MissionControl');
const FeedScreen = lazyScreen('Feed');
const BoardScreen = lazyScreen('Board');
const PullsScreen = lazyScreen('Pulls');
const UsageScreen = lazyScreen('Usage');
const SecurityScreen = lazyScreen('ScanList');
const ScanDetailScreen = lazyScreen('ScanDetail');
const MemoryScreen = lazyScreen('Memory');
const FilesScreen = lazyScreen('Files');
const SkillsScreen = lazyScreen('Skills');
const TriggersScreen = lazyScreen('Triggers');
const DocsScreen = lazyScreen('DocsList');
const DocsArticleScreen = lazyScreen('DocsArticle');
const MetricsScreen = lazyScreen('Metrics');
const SettingsScreen = lazyScreen('Settings');
const ControllerScreen = lazyScreen('Controller');

const navTheme = {
  ...DefaultTheme,
  dark: currentSkin() !== 'retro',
  colors: {
    ...DefaultTheme.colors,
    background: colors.bg,
    card: colors.bgElevated,
    text: colors.text,
    border: colors.border,
    primary: colors.accent,
  },
};

const headerOptions = {
  headerStyle: { backgroundColor: colors.bgElevated },
  headerTintColor: colors.text,
  headerTitleStyle: { fontWeight: '700' as const },
  contentStyle: { backgroundColor: colors.bg },
};

/** Stack screenOptions with a dead-end guard: if a screen sits at the bottom
 *  of its stack (e.g. a deep link landed on a detail screen with nothing
 *  beneath it), there is no back button — lead with the ☰ menu instead so
 *  every screen keeps a way out. Otherwise leave headerLeft alone: setting it
 *  at all replaces the default back button. */
function stackScreenOptions({
  route,
  navigation,
}: {
  route: { key: string };
  navigation: { getState: () => { routes: { key: string }[] } };
}) {
  const first = navigation.getState().routes[0]?.key === route.key;
  return { ...headerOptions, ...(first ? { headerLeft: () => <MenuButton /> } : null) };
}

const Stack = createNativeStackNavigator<TasksStackParams>();
function TasksStack() {
  return (
    <Stack.Navigator screenOptions={stackScreenOptions}>
      <Stack.Screen name="TaskList" component={TasksScreen} options={{ headerShown: false }} />
      <Stack.Screen name="TaskDetail" component={TaskDetailScreen} options={{ title: 'Task' }} />
      <Stack.Screen
        name="NewTask"
        component={NewTaskScreen}
        options={{ title: 'New task', presentation: 'modal' }}
      />
    </Stack.Navigator>
  );
}

const AppsStackNav = createNativeStackNavigator<AppsStackParams>();
function AppsStack() {
  return (
    <AppsStackNav.Navigator screenOptions={stackScreenOptions}>
      <AppsStackNav.Screen name="AppList" component={AppsScreen} options={{ headerShown: false }} />
      <AppsStackNav.Screen name="AppView" component={AppViewScreen} options={{ title: 'App' }} />
    </AppsStackNav.Navigator>
  );
}

const SecurityStackNav = createNativeStackNavigator<SecurityStackParams>();
function SecurityStack() {
  return (
    <SecurityStackNav.Navigator screenOptions={stackScreenOptions}>
      <SecurityStackNav.Screen
        name="ScanList"
        component={SecurityScreen}
        options={{ headerShown: false }}
      />
      <SecurityStackNav.Screen
        name="ScanDetail"
        component={ScanDetailScreen}
        options={{ title: 'Scan' }}
      />
    </SecurityStackNav.Navigator>
  );
}

const DocsStackNav = createNativeStackNavigator<DocsStackParams>();
function DocsStack() {
  return (
    <DocsStackNav.Navigator screenOptions={stackScreenOptions}>
      <DocsStackNav.Screen name="DocsList" component={DocsScreen} options={{ headerShown: false }} />
      <DocsStackNav.Screen name="DocsArticle" component={DocsArticleScreen} options={{ title: 'Docs' }} />
    </DocsStackNav.Navigator>
  );
}

const Tab = createBottomTabNavigator();

function MainTabs() {
  // The bottom tab bar was replaced by a hamburger drawer (too many
  // destinations for a 3–5 slot bar). The tab navigator still owns the screens
  // + their state; we just render no bar (tabBar={() => null}) and drive
  // navigation from the NavDrawer overlay. Chat (Hypervisor) is first and the
  // initial route, so it's the home.
  // The Controller screen is only registered once a controller connection
  // exists — with none, the app is unchanged.
  //
  // A desktop-width window in the desktop app (#833) shows the drawer's panel
  // as a permanent sidebar instead. The navigator keeps the same place in the
  // tree either way (the pane), so resizing across the breakpoint keeps its
  // state rather than remounting every screen.
  const showController = hasController(useConfig());
  const wide = useWideLayout();
  return (
    <View style={wide ? styles.wideHost : styles.tabsHost}>
      {wide ? <NavSidebar /> : null}
      <View style={styles.pane}>
        <Tab.Navigator
          tabBar={() => null}
          initialRouteName={HOME_SCREEN}
          backBehavior="history"
          screenOptions={{ headerShown: false }}
          screenListeners={{
            state: (e) => {
              const st = e.data?.state as { index?: number; routeNames?: string[] } | undefined;
              if (st && typeof st.index === 'number' && st.routeNames) {
                setActiveTab(st.routeNames[st.index]);
              }
            },
          }}
        >
          <Tab.Screen name="Hypervisor" component={HypervisorScreen} />
          <Tab.Screen name="Desktop" component={DesktopScreen} />
          <Tab.Screen name="Walkie" component={WalkieScreen} />
          <Tab.Screen name="MissionControl" component={MissionControlScreen} />
          <Tab.Screen name="Feed" component={FeedScreen} />
          <Tab.Screen name="Board" component={BoardScreen} />
          <Tab.Screen name="Tasks" component={TasksStack} />
          <Tab.Screen name="Pulls" component={PullsScreen} />
          <Tab.Screen name="Security" component={SecurityStack} />
          <Tab.Screen name="Apps" component={AppsStack} />
          <Tab.Screen name="T3" component={T3Screen} />
          <Tab.Screen name="Memory" component={MemoryScreen} />
          <Tab.Screen name="Files" component={FilesScreen} />
          <Tab.Screen name="Skills" component={SkillsScreen} />
          <Tab.Screen name="Triggers" component={TriggersScreen} />
          <Tab.Screen name="Docs" component={DocsStack} />
          <Tab.Screen name="Metrics" component={MetricsScreen} />
          {showController && <Tab.Screen name="Controller" component={ControllerScreen} />}
          <Tab.Screen name="Usage" component={UsageScreen} />
          <Tab.Screen name="Settings" component={SettingsScreen} />
        </Tab.Navigator>
        <WakeBanner />
      </View>
      {wide ? null : <NavDrawer />}
    </View>
  );
}

function Gate() {
  const cfg = useConfig();
  if (!cfg.loaded) {
    return (
      <View style={styles.boot}>
        <Text style={styles.bootText}>kube-coder</Text>
      </View>
    );
  }
  return isConfigured() ? <MainTabs /> : <OnboardingScreen />;
}

export default function App() {
  useEffect(() => {
    // Install the notification display handler + tap→navigate listener, route
    // the tap that launched the app, then register once the saved connection
    // is hydrated (registerForPush no-ops until host+token are present).
    const detach = initPush();
    // The desktop app's live events, deep links and notification clicks
    // (#833). A no-op on the phone and in a browser.
    const detachDesktop = initDesktop();
    // Whether the window can be seen: polling and spinners pause while it
    // cannot (#833).
    const detachVisibility = initWindowVisibility();
    // The dashboard's "Open in app" link (#963), once the saved connection is
    // known so the prompt can say what it replaces. Phones only: the desktop
    // core reaches nothing but the connected host.
    let disposed = false;
    let links: { remove(): void } | null = null;
    const onLink = (url: string | null | undefined) => {
      if (url) void handleConnectLink(url, connectPrompt);
    };
    hydrate().then(() => {
      void registerForPush();
      if (disposed || (Platform.OS !== 'ios' && Platform.OS !== 'android')) return;
      Linking.getInitialURL().then(onLink, () => {});
      links = Linking.addEventListener('url', ({ url }) => onLink(url));
    });
    return () => {
      disposed = true;
      links?.remove();
      detach();
      detachDesktop();
      detachVisibility();
    };
  }, []);
  return (
    <SafeAreaProvider>
      {/* A cold-start tap lands while Gate still shows the boot screen, with
          no navigator to route to; onReady is when it can be replayed. In the
          desktop app a rebuilt window first returns to its last screen. */}
      <NavigationContainer
        theme={navTheme}
        ref={navigationRef}
        onReady={() => onNavigatorReady(replayParkedNotificationTap)}
        onStateChange={saveDesktopNavState}
      >
        <StatusBar style={currentSkin() === 'retro' ? 'dark' : 'light'} />
        <Gate />
      </NavigationContainer>
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  tabsHost: { flex: 1 },
  wideHost: { flex: 1, flexDirection: 'row' },
  pane: { flex: 1 },
  boot: { flex: 1, backgroundColor: colors.bg, alignItems: 'center', justifyContent: 'center' },
  bootText: { color: colors.text, fontSize: font.size.xl, fontWeight: '800' },
});
