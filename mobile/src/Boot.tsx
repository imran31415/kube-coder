/**
 * Root component: applies the saved skin, then loads the app.
 *
 * App (and every screen under it) copies colours out of ./theme into
 * StyleSheets as its module loads, so nothing here may import it, or anything
 * else that reads the theme, statically. See ./skin.
 */
import React, { useEffect, useState, type ComponentType } from 'react';
import { Appearance, Platform, View } from 'react-native';

import { loadSkin } from './skin';
import { getItem } from './store/storage';
import { applySkin } from './theme';

export default function Boot() {
  const [App, setApp] = useState<ComponentType | null>(null);
  useEffect(() => {
    let cancelled = false;
    void loadSkin(getItem).then((skin) => {
      if (cancelled) return;
      applySkin(skin);
      // The app is dark-only (app.config.ts), so its alerts and keyboards are
      // too. Retro is a light look: ask for light ones.
      if (skin === 'retro' && Platform.OS !== 'web') Appearance.setColorScheme('light');
      const app = (require('../App') as { default: ComponentType }).default;
      setApp(() => app);
    });
    return () => {
      cancelled = true;
    };
  }, []);
  // The splash colour, for the frame or two the read takes.
  return App ? <App /> : <View style={{ flex: 1, backgroundColor: '#12171f' }} />;
}
