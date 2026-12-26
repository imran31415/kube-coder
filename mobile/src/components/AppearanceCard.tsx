/** Settings → Appearance: the app's skin. */
import { reloadAppAsync } from 'expo';
import React, { useState } from 'react';
import { Appearance, Platform, Pressable, StyleSheet, Text, View } from 'react-native';

import { SKINS, saveSkin, type Skin } from '../skin';
import { getItem, setItem } from '../store/storage';
import { chrome, colors, currentSkin, font, radius, space } from '../theme';
import { confirmAction } from '../util/confirm';
import { Card, Label } from './ui';

export function AppearanceCard() {
  const active = currentSkin();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function change(next: Skin) {
    setBusy(true);
    setError('');
    if (!(await saveSkin(next, { getItem, setItem }))) {
      setBusy(false);
      setError('Could not save the skin on this device.');
      return;
    }
    // Boot's light override outlives a JS reload, so drop it here.
    if (next === 'default' && Platform.OS !== 'web') Appearance.setColorScheme('unspecified');
    try {
      await reloadAppAsync('Skin changed');
    } catch {
      setBusy(false);
      setError('Saved. Close and reopen the app to see it.');
    }
  }

  function pick(next: Skin, label: string) {
    if (next === active) return;
    confirmAction({
      title: `Switch to the ${label} skin?`,
      message: 'The app reloads to apply it. Any message you have not sent is lost.',
      confirmLabel: 'Switch',
      onConfirm: () => void change(next),
    });
  }

  return (
    <Card style={{ gap: space.md }}>
      <Label style={{ marginBottom: 0 }}>Appearance</Label>
      <View style={styles.row} accessibilityRole="radiogroup" accessibilityLabel="Skin">
        {SKINS.map((s) => {
          const on = s.id === active;
          return (
            <Pressable
              key={s.id}
              onPress={() => pick(s.id, s.label)}
              disabled={busy}
              accessibilityRole="radio"
              accessibilityLabel={`${s.label} skin`}
              // aria-*, not accessibilityState: react-native-web drops the latter's
              // `checked`, and React Native reads both.
              aria-checked={on}
              aria-disabled={busy}
              style={[styles.option, on && styles.optionOn]}
            >
              <Text style={[styles.optionText, on && styles.optionTextOn]}>{s.label}</Text>
            </Pressable>
          );
        })}
      </View>
      <Text style={styles.hint}>
        Retro is a 90s desktop look: beveled gray windows and navy title bars. Saved on this device
        only.
      </Text>
      {error ? (
        <Text style={styles.error} accessibilityRole="alert">
          {error}
        </Text>
      ) : null}
    </Card>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', gap: space.sm },
  option: {
    flex: 1,
    minHeight: 44,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.surface2,
    ...chrome.raised,
  },
  optionOn: { borderColor: colors.accent, backgroundColor: colors.accentSoft, ...chrome.pressed },
  optionText: { color: colors.textMuted, fontSize: font.size.sm, fontWeight: '600' },
  optionTextOn: { color: colors.text, fontWeight: '700' },
  hint: { color: colors.textMuted, fontSize: font.size.sm, lineHeight: 19 },
  error: { color: colors.danger, fontSize: font.size.sm },
});
