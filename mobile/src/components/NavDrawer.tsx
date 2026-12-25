/** Slide-out navigation drawer that replaced the bottom tab bar. Opened by the
 *  ☰ button in every top-level screen header; lists all destinations and jumps
 *  to them. Built on core RN Modal + Animated (no extra native deps) so it
 *  works the same on device and the web export. The desktop app's wide layout
 *  (#833) shows the same panel as a permanent sidebar instead (NavSidebar). */
import Ionicons from '@expo/vector-icons/Ionicons';
import { LinearGradient } from 'expo-linear-gradient';
import React, { useEffect, useRef } from 'react';
import { Animated, Dimensions, Modal, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { closeDrawer, navigateTo, useActiveTab, useDrawerOpen } from '../store/nav';
import { hasController } from '../store/config';
import { useConfig } from '../store/useConfig';
import {
  CHAT_ITEM,
  WORKSPACE_DEFAULT,
  WORKSPACE_ICON,
  WORKSPACE_TITLE,
  inWorkspace,
  isWorkspaceExpanded,
  splitNavGroups,
  toggleWorkspace,
} from '../navGroups';
import { listFeed } from '../api/client';
import { onLiveEventDebounced } from '../store/liveEvents';
import { useWindowVisible } from '../util/useWindowVisible';
import { countBoardsAwaitingReview } from '../util/feed';
import { SIDEBAR_WIDTH } from '../util/wideLayout';
import type { NavItemDef } from '../navGroups';
import { chrome, colors, currentSkin, font, gradients, radius, space } from '../theme';

const WIDTH = Math.min(320, Math.round(Dimensions.get('window').width * 0.82));

/** One destination row. Shared by the scrolling list and the pinned tail so
 *  both keep the same hit area, active styling and accessibility label. */
function DrawerItem({ item, active, badge = 0 }: { item: NavItemDef; active: string; badge?: number }) {
  const on = item.name === active;
  const icon = (on ? item.icon.replace('-outline', '') : item.icon) as keyof typeof Ionicons.glyphMap;
  return (
    <Pressable
      onPress={() => navigateTo(item.name)}
      accessibilityRole="button"
      // Distinct from the label text so screen readers (and the nav guard) can
      // target the drawer entry unambiguously, even when a screen underneath
      // renders the same word. The count is appended rather than left to the
      // badge alone — a bare number beside a word reads as nothing at all.
      accessibilityLabel={badge > 0 ? `Go to ${item.label}, ${badge} waiting` : `Go to ${item.label}`}
      accessibilityState={{ selected: on }}
      style={({ pressed }) => [styles.item, on && styles.itemActive, pressed && styles.itemPressed]}
    >
      <Ionicons name={icon} size={20} color={on ? colors.accent : colors.textMuted} />
      <Text style={[styles.itemLabel, on && styles.itemLabelActive]}>{item.label}</Text>
      {badge > 0 ? (
        <View style={styles.badge}>
          <Text style={styles.badgeText}>{badge > 9 ? '9+' : String(badge)}</Text>
        </View>
      ) : null}
    </Pressable>
  );
}

export function NavDrawer() {
  const open = useDrawerOpen();
  const active = useActiveTab();
  const insets = useSafeAreaInsets();
  // Keep the Modal mounted through the close animation, then unmount.
  const [mounted, setMounted] = React.useState(open);
  const [boardWaiting, setBoardWaiting] = React.useState(0);
  const slide = useRef(new Animated.Value(0)).current; // 0 = hidden, 1 = shown

  // Counted from the FEED, once, on open — never polled, and never from the
  // boards API. Listing board items is an outbound call against someone else's
  // rate limit, and a badge is not worth spending that budget on a timer. The
  // web's WaitingBadge makes the same trade for the same reason.
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    listFeed()
      .then((items) => {
        if (!cancelled) setBoardWaiting(countBoardsAwaitingReview(items));
      })
      // A failed fetch shows NO badge. An error here would be a worse lie than
      // silence: the drawer is not the place to learn the workspace is down.
      .catch(() => {
        if (!cancelled) setBoardWaiting(0);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  useEffect(() => {
    if (open) setMounted(true);
    Animated.timing(slide, {
      toValue: open ? 1 : 0,
      duration: open ? 220 : 180,
      useNativeDriver: true,
    }).start(({ finished }) => {
      if (finished && !open) setMounted(false);
    });
  }, [open, slide]);

  if (!mounted) return null;

  const translateX = slide.interpolate({ inputRange: [0, 1], outputRange: [-WIDTH, 0] });
  const backdropOpacity = slide.interpolate({ inputRange: [0, 1], outputRange: [0, 1] });

  return (
    <Modal visible transparent animationType="none" onRequestClose={closeDrawer} statusBarTranslucent>
      <View style={styles.root}>
        <Animated.View style={[styles.backdrop, { opacity: backdropOpacity }]}>
          <Pressable style={StyleSheet.absoluteFill} onPress={closeDrawer} accessibilityLabel="Close menu" />
        </Animated.View>

        <Animated.View style={[styles.panel, { width: WIDTH, transform: [{ translateX }], paddingTop: insets.top + space.lg }]}>
          <NavPanelBody
            active={active}
            boardWaiting={boardWaiting}
            footer="kube-coder mobile"
            footerPad={insets.bottom + space.md}
          />
        </Animated.View>
      </View>
    </Modal>
  );
}

/** The panel's contents: brand, destinations, pinned tail and footer. One
 *  component for the phone's drawer and the desktop sidebar, so the two can
 *  never list different destinations. */
function NavPanelBody({
  active,
  boardWaiting,
  footer,
  footerPad,
}: {
  active: string;
  boardWaiting: number;
  footer: string;
  footerPad: number;
}) {
  const cfg = useConfig();
  // Same IA as the web dashboard's rail: Chat, then one Workspace disclosure
  // holding every other destination. A section whose items are all filtered
  // out (Controller unconfigured) drops entirely. The untitled tail
  // (Controller + Settings) comes back separately so it can be pinned in view
  // rather than scrolled off the bottom (#549).
  const { scrolling, pinned } = splitNavGroups({ controller: hasController(cfg) });
  const host = (cfg.controllerHost || cfg.host || '').replace(/^https?:\/\//, '');
  // Collapsed by default; open while the active screen lives inside it. The
  // drawer remounts this body on every open, so an explicit choice lasts as
  // long as the drawer (or, in the desktop sidebar, the window) does.
  const [disclosure, setDisclosure] = React.useState(WORKSPACE_DEFAULT);
  const expanded = isWorkspaceExpanded(disclosure, active);
  // Collapsed over the screen you're on: tint the header, like the web rail,
  // so you never lose your place.
  const tint = !expanded && inWorkspace(active);
  const chevron = (expanded ? 'chevron-down' : 'chevron-forward') as keyof typeof Ionicons.glyphMap;

  return (
    <>
      <View style={styles.brandRow}>
        <LinearGradient colors={gradients.brand} start={{ x: 0, y: 0 }} end={{ x: 1, y: 1 }} style={styles.brandMark}>
          <Text style={styles.brandGlyph}>{'</>'}</Text>
        </LinearGradient>
        <View style={{ flexShrink: 1 }}>
          <Text style={[styles.brandName, chrome.titleText]}>kube-coder</Text>
          {host ? (
            <Text style={[styles.brandHost, chrome.titleSubtext]} numberOfLines={1}>
              {host}
            </Text>
          ) : null}
        </View>
      </View>

      {/* The two top-level entries. Both sit above the scroller so they are
          always on screen, however long Workspace's list is. */}
      <View style={styles.top}>
        <DrawerItem item={CHAT_ITEM} active={active} />
        <Pressable
          onPress={() => setDisclosure((d) => toggleWorkspace(d, active))}
          accessibilityRole="button"
          // "Show/Hide" rather than "Go to": this row opens a list, it does
          // not navigate — and the scripted drivers key off the difference.
          accessibilityLabel={`${expanded ? 'Hide' : 'Show'} ${WORKSPACE_TITLE}`}
          accessibilityState={{ expanded }}
          style={({ pressed }) => [styles.item, pressed && styles.itemPressed]}
        >
          <Ionicons
            name={WORKSPACE_ICON as keyof typeof Ionicons.glyphMap}
            size={20}
            color={tint ? colors.accent : colors.textMuted}
          />
          <Text style={[styles.itemLabel, tint && styles.itemLabelTint]}>{WORKSPACE_TITLE}</Text>
          <Ionicons name={chevron} size={16} color={tint ? colors.accent : colors.textFaint} style={styles.chevron} />
        </Pressable>
      </View>

      {/* Scrollable: Workspace's list is taller than a short phone screen,
          and a plain View silently clipped the tail off the bottom — on iOS
          it did worse than clip, drawing rows outside the parent frame where
          hitTest: never reaches them (#549). The scroll indicator stays on:
          something is always below the fold and needs to say so. */}
      {expanded ? (
        <ScrollView style={styles.items} contentContainerStyle={styles.itemsInner}>
          {scrolling.map((g, gi) => (
            <View key={g.title ?? `group-${gi}`} style={[styles.group, gi > 0 && styles.groupGap]}>
              {g.title ? (
                <Text style={styles.groupTitle}>{g.title}</Text>
              ) : (
                <View style={styles.groupDivider} />
              )}
              {g.items.map((it) => (
                <DrawerItem
                  key={it.name}
                  item={it}
                  active={active}
                  badge={it.name === 'Board' ? boardWaiting : 0}
                />
              ))}
            </View>
          ))}
        </ScrollView>
      ) : (
        <View style={styles.items} />
      )}

      {/* Pinned tail (#549) — Controller + Settings close Workspace, and sit
          outside the scroller so they are always on screen while it is open,
          whatever the list above grows to. This was the reported bug:
          Settings was the last of 16 entries and never reachable on an
          iPhone. */}
      {expanded && pinned ? (
        <View style={styles.pinned}>
          {pinned.items.map((it) => (
            <DrawerItem key={it.name} item={it} active={active} />
          ))}
        </View>
      ) : null}

      <Text style={[styles.footer, { paddingBottom: footerPad }]}>{footer}</Text>
    </>
  );
}

/** The desktop app's wide layout (#833): the drawer's panel, always shown.
 *  Its Board badge is counted the way the drawer counts it — from the Feed,
 *  never from the boards API — on mount, on each navigation and when the
 *  desktop core reports a Feed event (a burst of them is one read). Never on a
 *  timer, and not while the window is hidden: showing it counts again. */
export function NavSidebar() {
  const active = useActiveTab();
  const visible = useWindowVisible();
  const [boardWaiting, setBoardWaiting] = React.useState(0);
  // Set only on a change: React queues even a no-op update until the next
  // render, and the sidebar can go a long time without one.
  const shown = React.useRef(0);

  useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    const show = (n: number) => {
      if (cancelled || n === shown.current) return;
      shown.current = n;
      setBoardWaiting(n);
    };
    const count = () =>
      listFeed()
        .then((items) => show(countBoardsAwaitingReview(items)))
        .catch(() => show(0));
    void count();
    const off = onLiveEventDebounced(['feed.'], () => void count());
    return () => {
      cancelled = true;
      off();
    };
  }, [active, visible]);

  return (
    <View style={[styles.sidebar, { width: SIDEBAR_WIDTH }]}>
      <NavPanelBody active={active} boardWaiting={boardWaiting} footer="kube-coder desktop" footerPad={space.md} />
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1 },
  sidebar: {
    backgroundColor: colors.bgElevated,
    borderRightWidth: 1,
    borderRightColor: colors.border,
    paddingHorizontal: space.md,
    paddingTop: space.lg,
    overflow: 'hidden',
  },
  backdrop: { position: 'absolute', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: 'rgba(0,0,0,0.55)' },
  panel: {
    position: 'absolute',
    top: 0,
    bottom: 0,
    left: 0,
    backgroundColor: colors.bgElevated,
    borderRightWidth: 1,
    borderRightColor: colors.border,
    paddingHorizontal: space.md,
    // Clip, don't spill. RN's default is `overflow: 'visible'`, and on iOS a
    // subview drawn outside its parent's frame is painted but never hit-tested
    // — which is how the drawer shipped a Settings row you could see and not
    // tap (#549). Clipping turns any future overflow into an obvious, both-
    // platform layout bug instead of a silent iOS-only dead control.
    overflow: 'hidden',
  },
  brandRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.md,
    paddingHorizontal: space.sm,
    paddingBottom: space.lg,
    borderBottomWidth: 1,
    borderBottomColor: colors.border,
    ...chrome.titleBar,
    // The navy bar runs edge to edge, so it undoes the panel's side padding.
    ...(currentSkin() === 'retro'
      ? { marginHorizontal: -space.md, paddingHorizontal: space.lg, paddingTop: space.lg }
      : null),
  },
  brandMark: { width: 36, height: 36, borderRadius: radius.sm, alignItems: 'center', justifyContent: 'center' },
  brandGlyph: { color: colors.accentText, fontSize: 14, fontWeight: '800', fontFamily: font.mono },
  brandName: { color: colors.text, fontSize: font.size.lg, fontWeight: '700', letterSpacing: -0.2 },
  brandHost: { color: colors.textFaint, fontSize: font.size.xs, marginTop: 1 },

  top: {
    gap: 2,
    paddingTop: space.md,
  },
  chevron: { marginLeft: 'auto' },
  itemLabelTint: { color: colors.accent },
  // Workspace's sections sit one step in, so they read as belonging to it.
  items: { marginTop: space.xs, flex: 1, marginLeft: space.md },
  itemsInner: { paddingBottom: space.md },
  // Auto-height (no flex) so the scroller above absorbs every leftover point
  // and this block keeps its natural size at the bottom of the panel. The
  // full-bleed rule (same treatment as the brand row) is what stops it reading
  // as the tail of whichever section the scroller happens to be cut off in.
  pinned: {
    gap: 2,
    paddingTop: space.sm,
    borderTopWidth: 1,
    borderTopColor: colors.border,
    marginHorizontal: -space.md,
    paddingHorizontal: space.md,
  },
  group: { gap: 2 },
  groupGap: { marginTop: space.md },
  groupTitle: {
    color: colors.textFaint,
    fontSize: font.size.xs,
    fontWeight: '700',
    letterSpacing: 0.8,
    textTransform: 'uppercase',
    paddingHorizontal: space.md,
    paddingBottom: space.xs,
  },
  groupDivider: { height: 1, backgroundColor: colors.border, marginBottom: space.sm, marginHorizontal: space.sm },
  item: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.md,
    paddingVertical: space.md,
    paddingHorizontal: space.md,
    borderRadius: radius.md,
  },
  itemActive: { backgroundColor: colors.accent + '1a', ...chrome.pressed },
  itemPressed: { backgroundColor: colors.cardHover },
  itemLabel: { color: colors.textMuted, fontSize: font.size.md, fontWeight: '600' },
  itemLabelActive: { color: colors.text },
  // marginLeft:auto rather than flex on the label — the label is allowed to
  // keep its natural width so a long one still truncates against the panel
  // edge, not against the badge.
  badge: {
    marginLeft: 'auto',
    minWidth: 20,
    paddingHorizontal: 6,
    paddingVertical: 1,
    borderRadius: radius.pill,
    backgroundColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
  },
  badgeText: { color: colors.accentText, fontSize: font.size.xs, fontWeight: '700' },

  footer: { color: colors.textFaint, fontSize: font.size.xs, paddingHorizontal: space.md, paddingTop: space.md },
});
