/**
 * A chat's status dot in the Hypervisor chat list (#1124). A running chat's
 * dot blinks green (opacity + scale, native driver); with Reduce Motion on it
 * holds still and wears a ring so it stays distinct from an idle grey dot.
 * Decorative — the row's accessibilityLabel says the status (chatRowLabel).
 */
import React, { useEffect, useRef, useState } from 'react';
import { AccessibilityInfo, Animated, StyleSheet } from 'react-native';
import { colors, shadow } from '../theme';
import { chatStatusDot } from '../util/chatStatusDot';

function useReduceMotion(): boolean {
  const [reduce, setReduce] = useState(false);
  useEffect(() => {
    let dead = false;
    if (typeof AccessibilityInfo?.isReduceMotionEnabled !== 'function') return;
    void AccessibilityInfo.isReduceMotionEnabled()
      .then((v) => !dead && setReduce(v))
      .catch(() => {});
    const sub = AccessibilityInfo.addEventListener?.('reduceMotionChanged', setReduce);
    return () => {
      dead = true;
      sub?.remove();
    };
  }, []);
  return reduce;
}

export function ChatStatusDot({ status }: { status: string | undefined | null }) {
  const dot = chatStatusDot(status);
  const color = colors[dot.tone];
  const reduceMotion = useReduceMotion();
  const animate = dot.blink && !reduceMotion;
  const opacity = useRef(new Animated.Value(1)).current;
  const scale = useRef(new Animated.Value(1)).current;

  useEffect(() => {
    if (!animate) {
      opacity.setValue(1);
      scale.setValue(1);
      return;
    }
    const step = (o: number, s: number) =>
      Animated.parallel([
        Animated.timing(opacity, { toValue: o, duration: 550, useNativeDriver: true }),
        Animated.timing(scale, { toValue: s, duration: 550, useNativeDriver: true }),
      ]);
    const loop = Animated.loop(Animated.sequence([step(0.2, 0.7), step(1, 1)]));
    loop.start();
    return () => loop.stop();
  }, [animate, opacity, scale]);

  return (
    <Animated.View
      testID={dot.blink ? 'chat-dot-running' : undefined}
      accessible={false}
      importantForAccessibility="no-hide-descendants"
      accessibilityElementsHidden
      style={[
        styles.dot,
        { backgroundColor: color },
        dot.blink && styles.live,
        dot.glow && shadow.glow(color),
        dot.blink && reduceMotion && styles.still,
        animate && { opacity, transform: [{ scale }] },
      ]}
    />
  );
}

const styles = StyleSheet.create({
  dot: { width: 7, height: 7, borderRadius: 5 },
  // Slightly larger while live, in the same 7pt layout box (no row shift).
  live: { width: 9, height: 9, margin: -1 },
  // Reduce Motion: no blink, so a ring keeps it from reading as a plain dot.
  still: { width: 11, height: 11, margin: -2, borderWidth: 2, borderColor: colors.successBorder },
});
