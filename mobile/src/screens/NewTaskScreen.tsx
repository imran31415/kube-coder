/** Create a new coding-agent task (assistant chosen in the picker; defaults to
 *  the workspace default assistant). */
import { useNavigation } from '@react-navigation/native';
import { useHeaderHeight } from '@react-navigation/elements';
import React, { useEffect, useState } from 'react';
import {
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { createTask, listAssistants, listWorkspaceDirs, type Assistant } from '../api/client';
import type { WorkdirOption } from '../api/types';
import { isGitWorkdir } from '../util/worktree';
import { Button, Label } from '../components/ui';
import {
  assistantMarker,
  isAssistantReady,
  missingKeyMessage,
} from '../util/assistantReady';
import type { TasksNav } from '../navigation';
import { chrome, colors, font, radius, space } from '../theme';

// Shown until the backend list loads (or if it fails) so the picker is never
// empty. The live list from /api/claude/assistants replaces this and reflects
// exactly what the workspace has enabled (incl. Codex once logged in).
const FALLBACK_ASSISTANTS: Assistant[] = [
  { id: 'claude', label: 'Claude Code', default: true },
  { id: 'ante', label: 'Ante CLI' },
  { id: 'codex', label: 'Codex' },
];

export default function NewTaskScreen() {
  const nav = useNavigation<TasksNav>();
  const headerHeight = useHeaderHeight();
  const [prompt, setPrompt] = useState('');
  const [workdir, setWorkdir] = useState('/home/dev');
  const [assistants, setAssistants] = useState<Assistant[]>(FALLBACK_ASSISTANTS);
  const [assistant, setAssistant] = useState('claude');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dirs, setDirs] = useState<WorkdirOption[]>([]);
  const [isolate, setIsolate] = useState(false);
  // Offered only where the server will accept it: a git folder, or a folder
  // inside one (the workdir is free text here).
  const canIsolate = isGitWorkdir(workdir, dirs);

  useEffect(() => {
    void listAssistants()
      .then((list) => {
        if (list.length === 0) return;
        setAssistants(list);
        // Default the selection to the backend's default (or first) assistant.
        setAssistant(list.find((a) => a.default)?.id ?? list[0].id);
      })
      .catch(() => {/* keep the fallback list */});
    void listWorkspaceDirs().then(setDirs).catch(() => setDirs([]));
  }, []);

  const selected = assistants.find((a) => a.id === assistant);
  const assistantName = selected?.label || 'the assistant';
  // Installed but keyless (#702): the chip stays so the agent is discoverable,
  // and says what it wants — but it cannot start a task, or the user lands in a
  // terminal that fails on its first turn. The list reloads on every mount, so
  // saving the key in Settings makes it startable next time, no redeploy.
  const missingKey = missingKeyMessage(selected);
  const notReady = !isAssistantReady(selected);

  async function submit() {
    if (!prompt.trim() || notReady) return;
    setBusy(true);
    setError(null);
    try {
      const t = await createTask({
        prompt: prompt.trim(),
        workdir,
        assistant,
        ...(canIsolate && isolate ? { isolate: true } : {}),
      });
      nav.replace('TaskDetail', { id: t.id });
    } catch (e) {
      // The prompt stays in the form — surface why it didn't start instead of
      // silently doing nothing.
      setError(e instanceof Error ? e.message : 'Failed to start the task');
    } finally {
      setBusy(false);
    }
  }

  return (
    <SafeAreaView style={styles.safe} edges={['bottom']}>
      <KeyboardAvoidingView
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        keyboardVerticalOffset={headerHeight}
        style={{ flex: 1 }}
      >
        <ScrollView
          contentContainerStyle={styles.scroll}
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="interactive"
        >
          <Label>Prompt</Label>
          <TextInput
            value={prompt}
            onChangeText={setPrompt}
            placeholder={`Describe the task for ${assistantName}…`}
            placeholderTextColor={colors.textFaint}
            style={styles.prompt}
            multiline
            autoFocus
          />

          <Label style={{ marginTop: space.xl }}>Working directory</Label>
          <TextInput
            value={workdir}
            onChangeText={setWorkdir}
            autoCapitalize="none"
            autoCorrect={false}
            style={styles.input}
          />

          {canIsolate ? (
            <View style={styles.isoRow}>
              <View style={{ flex: 1 }}>
                <Text style={styles.isoTitle}>Isolated worktree</Text>
                <Text style={styles.isoHint}>
                  Its own branch, folder and port, so tasks on this repo at the same time can't
                  overwrite each other.
                </Text>
              </View>
              <Switch
                value={isolate}
                onValueChange={setIsolate}
                accessibilityLabel="Isolated worktree"
                trackColor={{ true: colors.accent, false: colors.border }}
              />
            </View>
          ) : null}

          <Label style={{ marginTop: space.xl }}>Assistant</Label>
          <View style={styles.chips}>
            {assistants.map((a) => (
              <Pressable
                key={a.id}
                onPress={() => setAssistant(a.id)}
                style={[styles.chip, assistant === a.id && styles.chipActive]}
              >
                <Text style={[styles.chipText, assistant === a.id && styles.chipTextActive]}>
                  {a.label || a.id}{a.free ? ' · free' : ''}{assistantMarker(a)}
                </Text>
              </Pressable>
            ))}
          </View>

          {missingKey ? (
            <Text style={styles.disclosure} accessibilityRole="alert">
              {missingKey}
            </Text>
          ) : null}

          {selected?.trainingDisclosure ? (
            <Text style={styles.disclosure} accessibilityRole="text">
              ⚠️ Free {selected.label} models may use your prompts and code to improve the
              model — avoid confidential data. Add your own key in Settings → Provider keys.
            </Text>
          ) : null}

          {error ? (
            <Text style={styles.error} accessibilityRole="alert">
              {error}
            </Text>
          ) : null}

          <Button
            title="Start task"
            icon="rocket-outline"
            onPress={submit}
            loading={busy}
            disabled={!prompt.trim() || notReady}
            style={{ marginTop: error ? space.md : space.xxl }}
          />
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: colors.bg },
  isoRow: {
    minHeight: 44,
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.md,
    marginTop: space.md,
  },
  isoTitle: { color: colors.text, fontSize: font.size.md, fontWeight: '600' },
  isoHint: { color: colors.textFaint, fontSize: font.size.xs, marginTop: 2 },
  scroll: { padding: space.lg, paddingBottom: space.xxl },
  prompt: {
    backgroundColor: colors.bgElevated,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    color: colors.text,
    fontSize: font.size.md,
    padding: space.lg,
    minHeight: 130,
    textAlignVertical: 'top',
    lineHeight: 22,
    ...chrome.well,
  },
  input: {
    backgroundColor: colors.bgElevated,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    color: colors.text,
    fontSize: font.size.md,
    paddingHorizontal: space.lg,
    height: 50,
    fontFamily: font.mono,
    ...chrome.well,
  },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: space.sm },
  chip: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.pill,
    paddingHorizontal: space.lg,
    paddingVertical: space.sm,
    ...chrome.raised,
  },
  chipActive: { backgroundColor: colors.accent + '22', borderColor: colors.accent },
  chipText: { color: colors.textMuted, fontSize: font.size.sm, fontWeight: '500' },
  chipTextActive: { color: colors.accent, fontWeight: '700' },
  error: { color: colors.danger, fontSize: font.size.sm, marginTop: space.xl, lineHeight: 19 },
  disclosure: {
    color: colors.textMuted,
    fontSize: font.size.sm,
    marginTop: space.lg,
    lineHeight: 19,
  },
});
