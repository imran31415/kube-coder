/**
 * Hypervisor — the workspace-aware chat tab, on mobile. Talks to the same
 * /api/hypervisor facade as the dashboard SPA: a thread is a structured agent
 * session and the server returns a canonical event stream (no terminal, no
 * scraping), which buildTurns() folds into user bubbles + agent turns (prose +
 * expandable tool-activity chips). See charts/workspace/hypervisor_session.py.
 */
import { ChatAuthTurn } from '../components/ProviderAuthCard';
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Image,
  KeyboardAvoidingView,
  Modal,
  type NativeScrollEvent,
  type NativeSyntheticEvent,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  type TextInputKeyPressEvent,
  useWindowDimensions,
  View,
} from 'react-native';
import type { ScrollViewInstance } from 'react-native';
import Ionicons from '@expo/vector-icons/Ionicons';
import * as Clipboard from 'expo-clipboard';
import { AudioModule, RecordingPresets, setAudioModeAsync, useAudioRecorder } from 'expo-audio';
import { useIsFocused, useNavigation, useRoute } from '@react-navigation/native';
import { SafeAreaView, useSafeAreaInsets } from 'react-native-safe-area-context';
import { useImageAttachments } from '../util/useImageAttachments';
import { useVideoPlayer, VideoView } from 'expo-video';
import {
  authHeaders,
  createThread,
  deleteThread,
  fileDownloadBrowserUrl,
  fileRawUrl,
  fileViewUrl,
  getHypervisorConfig,
  getThreadDetail,
  listDeletedThreads,
  listProjects,
  listThreads,
  listWorkspaceDirs,
  previewFile,
  restoreThread,
  renameThread,
  sendThreadMessage,
  setThreadModel,
  stopThread,
  transcribeAudio,
} from '../api/client';
import { AppEmbed } from '../components/AppEmbed';
import { BoardRequestCards } from '../components/BoardRequestCards';
import { LinkedWorkButton, useLinkedWork } from '../components/LinkedWork';
import { BuildChip, LinkedBuildsContext } from '../components/BuildChip';
import { indexLinkedBuilds } from '../util/linkedWork';
import { WebView } from '../components/PlatformWebView';
import { Markdown } from '../components/Markdown';
import type { FilePreview, HvEvent, HypervisorConfig, HypervisorThread, Project, WorkdirOption } from '../api/types';
import {
  buildTurns,
  groupActivity,
  syncTranscript,
  turnCopyText,
  turnWindow,
  TURN_WINDOW,
  TURN_WINDOW_STEP,
  type HeldTranscript,
  type HvActivityBlock,
  type HvBlock,
  type HvRenderBlock,
} from '../util/hvTranscript';
import { useWindowVisible } from '../util/useWindowVisible';
import { useOnAwake } from '../store/useWorkspaceState';
import { isDownError, isDownMessage } from '../util/workspaceReach';
import {
  readSpeakPref,
  writeSpeakPref,
  speakableText,
  sentenceChunks,
  speakText,
  stopSpeaking,
} from '../util/voice';
import { EmptyState, ErrorBanner, ScreenHeader } from '../components/ui';
import { ChatSkeleton, ThreadListSkeleton } from '../components/Skeleton';
import { confirmAction } from '../util/confirm';
import { relativeTime } from '../util/format';
import { sheetMaxHeight } from '../util/sheetSizing';
import { dismissKeyboardThen, SHEET_SCROLL_KEYBOARD, useKeyboardHeight, useKeyboardVisible } from '../util/useKeyboard';
import { SearchPicker } from '../components/SearchPicker';
import {
  chatSettingsLabel,
  chatSettingsRows,
  chatSettingsShowsDot,
  compactChatHeader,
  pastChatsButton,
} from '../util/chatSettings';
import { composerKeyAction } from '../util/composerKeys';
import { isDesktop } from '../desktop/bridge';
import { ProjectBriefSheet } from '../components/ProjectBriefSheet';
import { MODE_OPTIONS, personaLabel } from '../util/threadMode';
import { assistantMarker, missingKeyMessage } from '../util/assistantReady';
import { chrome, colors, font, radius, round, space } from '../theme';
import { ContextGaugeChip } from '../components/ContextGaugeChip';
import { ChatStatusDot } from '../components/ChatStatusDot';
import { CHAT_LIST_POLL_MS, chatListPolls, chatRowLabel, threadListChanged } from '../util/chatStatusDot';
import { gaugeKey } from '../util/contextGauge';
import type { ContextGauge } from '../api/types';
import { openLink } from '../util/openLink';

// Checked once: the desktop shell injects its bridge before the bundle runs.
const DESKTOP = isDesktop();
/** What react-native-web passes onKeyPress: the React keyboard event, whose
 *  nativeEvent is the DOM KeyboardEvent. Native passes only nativeEvent.key. */
type WebKeyEvent = {
  key?: string;
  shiftKey?: boolean;
  nativeEvent?: { shiftKey?: boolean; isComposing?: boolean; keyCode?: number };
};

const SUGGESTIONS = [
  "What's running and how much CPU am I using?",
  'Spin up a task to run the tests',
  'Remember that I deploy with `make ship`',
];

/** Selectable in-chat models for an assistant id, from the loaded config
 *  (default first). Empty ⇒ that assistant offers no model choice, so no picker
 *  (mirrors the web `assistantModels`). */
function modelsFor(config: HypervisorConfig | null, assistantId: string | null | undefined): string[] {
  if (!assistantId) return [];
  return config?.assistants?.find((a) => a.id === assistantId)?.models ?? [];
}

/** Params other screens can pass when navigating to the Chat tab: seed +
 *  auto-send a first message (the Desktop composer), open an existing thread
 *  (its Activity feed), or hand off a Feed item to the AI CTO (#683 — the Feed
 *  used to navigate to a separate Cto screen, which no longer exists).
 *  Consumed once, then cleared. */
type HvParams =
  | {
      initialMessage?: string;
      openThreadId?: string;
      /** Start the seeded chat in this mode (persona) — 'cto' from the Feed. */
      mode?: string;
      /** File the seeded chat into this project. */
      projectId?: string;
    }
  | undefined;

/** The AI CTO's deterministic starter chips, shown for a new chat in CTO mode
 *  (#683). Nothing fires until one is tapped. */
const CTO_STARTERS = (project: string | null) => [
  'What should I focus on?',
  project ? `Where is ${project} at?` : 'What are we building?',
  'Break a goal into tasks',
];

export default function HypervisorScreen() {
  const insets = useSafeAreaInsets();
  const navigation = useNavigation();
  const route = useRoute();
  const keyboardVisible = useKeyboardVisible();
  const [config, setConfig] = useState<HypervisorConfig | null>(null);
  const [threads, setThreads] = useState<HypervisorThread[]>([]);
  const [threadsLoaded, setThreadsLoaded] = useState(false);
  const [deletedThreads, setDeletedThreads] = useState<HypervisorThread[]>([]);
  const [trashOpen, setTrashOpen] = useState(false);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [threadLoading, setThreadLoading] = useState(false);
  const [events, setEvents] = useState<HvEvent[]>([]);
  const [status, setStatus] = useState<string>('');
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const {
    attachments,
    pickImage,
    retryAttachment,
    removeAttachment,
    clearAttachments,
  } = useImageAttachments('hypervisor', setError);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  // How many turns from the tail to render (#525). ScrollView mounts every
  // child, so a long transcript kept every turn — and every inline WebView —
  // alive until the app crashed; we window to the tail and reveal older turns a
  // page at a time. Grows by TURN_WINDOW_STEP; reset when the thread changes.
  const [visibleTurns, setVisibleTurns] = useState(TURN_WINDOW);
  const [chatsOpen, setChatsOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  // The header drops the New label on a 320pt phone (#936).
  const { width: windowWidth } = useWindowDimensions();
  // Assistant chosen for the NEXT new chat (existing threads keep their own).
  const [selectedAssistant, setSelectedAssistant] = useState<string | undefined>(undefined);
  // Model chosen for the NEXT new chat (#308/#361, parity with web selectedModel).
  // '' falls back to the effective assistant's default (first of its `models`).
  // An open thread carries its own model instead (see chooseModel / thread.model).
  const [selectedModel, setSelectedModel] = useState('');
  // Folder the NEXT new chat starts in (#370, parity with web #345/#368) —
  // seeded from config.workdir so the picker shows the real server default.
  // '' omits workdir on create, letting the server default apply. A thread
  // keeps the folder it was created in for life.
  const [selectedWorkdir, setSelectedWorkdir] = useState('');
  // Mode + project for the NEXT new chat (#683) — the two bindings the AI CTO
  // screen used to own. Both are creation-time: the preamble lands once, on
  // turn 1, and a thread keeps the project it was filed into unless re-filed.
  const [selectedMode, setSelectedMode] = useState('');
  const [selectedProject, setSelectedProject] = useState('');
  const [projects, setProjects] = useState<Project[]>([]);
  const [briefOpen, setBriefOpen] = useState(false);
  const [dirs, setDirs] = useState<WorkdirOption[]>([]);
  const scrollRef = useRef<ScrollViewInstance | null>(null);
  const optimisticSeq = useRef(-1);
  // The transcript as last set, and which store the server built it from
  // (session_log vs capture — a flip re-stamps seqs). Every change to `events`
  // goes through setTranscript so the poll can compare against it without
  // calling setEvents (#833: see the poll below).
  const held = useRef<HeldTranscript>({ events: [], source: null });
  const statusNow = useRef(status);
  // Context/cache gauge (#946) for the open thread, refreshed by the thread
  // poll. Held apart from `threads` and set only when the turn it describes
  // changes, so an idle poll never queues a no-op update (#833).
  const [liveGauge, setLiveGauge] = useState<{ id: string; gauge: ContextGauge | null } | null>(null);
  const gaugeSeen = useRef('');
  statusNow.current = status;
  const focused = useIsFocused();
  const visible = useWindowVisible();
  // Whether the view is pinned to the bottom. We only auto-scroll on new events
  // while pinned — so scrolling up to read history isn't yanked back down by the
  // 2s poll. Starts true; onScroll flips it as the user scrolls.
  const pinnedRef = useRef(true);
  // Per-message copy feedback (issue #351, parity with the web chat): key of
  // the message whose button currently reads "Copied", reverted after a beat.
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copiedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (copiedTimer.current) clearTimeout(copiedTimer.current);
    },
    [],
  );

  // ── Voice (issue #396) — mobile leg of the dashboard's voice interface ────
  // STT: expo-audio records push-to-talk audio, POST /api/hypervisor/transcribe
  // turns it into text that lands in the draft (RN has no SpeechRecognition, so
  // unlike the web tier-0 path this always goes through the server — the mic
  // only shows when config.stt says a provider key is set). TTS: expo-speech
  // reads agent prose aloud, mirroring the web toggle + sentence chunking.
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [speakOn, setSpeakOn] = useState(false);
  const recorder = useAudioRecorder(RecordingPresets.HIGH_QUALITY);
  // Per-turn narration progress: which turn we're tracking and how many chars
  // of its speakable text have been enqueued.
  const spokenRef = useRef({ key: '', chars: 0 });

  useEffect(() => {
    void readSpeakPref().then(setSpeakOn);
    // Leaving the screen kills any queued speech.
    return () => stopSpeaking();
  }, []);

  function toggleSpeak() {
    setSpeakOn((v) => {
      const next = !v;
      void writeSpeakPref(next);
      if (!next) stopSpeaking();
      return next;
    });
  }

  async function toggleMic() {
    if (transcribing) return;
    if (recording) {
      // Stop → upload → transcript appended to the draft for review/editing —
      // voice is an input method into the existing send path, not a bypass.
      setRecording(false);
      setTranscribing(true);
      try {
        await recorder.stop();
        // Hand the audio session back to playback so spoken replies use the
        // main speaker instead of the (quiet) earpiece route on iOS.
        await setAudioModeAsync({ allowsRecording: false, playsInSilentMode: true });
        const uri = recorder.uri;
        if (uri) {
          const text = (await transcribeAudio(uri)).trim();
          if (text) setDraft((d) => (d.trim() ? `${d.trim()} ${text}` : text));
        }
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Transcription failed');
      } finally {
        setTranscribing(false);
      }
      return;
    }
    const perm = await AudioModule.requestRecordingPermissionsAsync();
    if (!perm.granted) {
      setError('Microphone access is off — enable it in Settings to dictate messages.');
      return;
    }
    try {
      await setAudioModeAsync({ allowsRecording: true, playsInSilentMode: true });
      await recorder.prepareToRecordAsync();
      recorder.record();
      setError(null);
      setRecording(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start recording');
    }
  }

  // Spoken replies: enqueue agent prose at sentence boundaries as it streams
  // in (playback starts before the turn completes); flush the remainder when
  // the turn goes idle. A turn first seen while NOT live — history loading on
  // thread open, or the toggle just flipped — is marked already-spoken so the
  // past is never narrated. Same tracking model as the web Chat.
  const liveTurn = sending || status === 'running';
  useEffect(() => {
    if (!speakOn) return;
    const t = buildTurns(events);
    const last = t[t.length - 1];
    if (!last || last.role !== 'agent') return;
    const key = `${activeId ?? ''}#${t.length - 1}`;
    const full = speakableText(last.blocks);
    if (spokenRef.current.key !== key) {
      spokenRef.current = { key, chars: liveTurn ? 0 : full.length };
    }
    if (full.length <= spokenRef.current.chars) return;
    const fresh = full.slice(spokenRef.current.chars);
    if (liveTurn) {
      const { complete } = sentenceChunks(fresh);
      if (!complete) return;
      speakText(complete);
      spokenRef.current.chars += complete.length;
    } else {
      speakText(fresh);
      spokenRef.current.chars = full.length;
    }
  }, [events, speakOn, liveTurn, activeId]);

  async function copyMessage(key: string, text: string) {
    if (!text) return;
    try {
      await Clipboard.setStringAsync(text);
      setCopiedKey(key);
      if (copiedTimer.current) clearTimeout(copiedTimer.current);
      copiedTimer.current = setTimeout(() => setCopiedKey(null), 1500);
    } catch {
      /* clipboard unavailable */
    }
  }

  const refreshThreads = useCallback(async () => {
    try {
      const next = await listThreads();
      setThreads((prev) => (threadListChanged(prev, next) ? next : prev));
    } catch {
      /* keep last-good */
    } finally {
      setThreadsLoaded(true);
    }
  }, []);

  const refreshDeletedThreads = useCallback(async () => {
    try {
      setDeletedThreads(await listDeletedThreads());
    } catch {
      /* keep last-good */
    }
  }, []);

  // The screen's one-shot loads. Run at mount and again each time the
  // workspace comes back (#926): this is the app's home screen, so it is very
  // often what was open when the workspace slept. Loaded once only, a wake left
  // it with no threads, no agent picker and a red "Your workspace is asleep."
  // until the app was restarted — which read as the wake not working.
  const prevDefaultRef = useRef<string | undefined>(undefined);
  const loadBasics = useCallback(() => {
    void getHypervisorConfig()
      .then((c) => {
        const prevDef = prevDefaultRef.current;
        prevDefaultRef.current = c.defaultAssistant;
        setConfig(c);
        const switched = Boolean(prevDef && prevDef !== c.defaultAssistant);
        setSelectedAssistant((prev) => (!prev || (switched && prev === prevDef) ? c.defaultAssistant : prev));
        setSelectedModel((prev) => (!prev || switched ? modelsFor(c, c.defaultAssistant)[0] || '' : prev));
        setSelectedWorkdir((prev) => prev || c.workdir || '');
      })
      .catch((e) => {
        // Away is the WakeBanner's to say, once; the reload below recovers.
        if (!isDownError(e)) setError(e instanceof Error ? e.message : 'Failed to load config');
      });
    // Folder choices for new chats; an empty list falls back to free text.
    void listWorkspaceDirs()
      .then(setDirs)
      .catch(() => setDirs([]));
    void refreshThreads();
    // The project registry backs the chat↔project binding and the brief sheet
    // (#683). Cheap and cached; a workspace with none just keeps both hidden.
    void listProjects()
      .then((ps) => setProjects(ps.filter((p) => p.status !== 'archived')))
      .catch(() => {
        /* an unprojected workspace is the normal case, not an error */
      });
  }, [refreshThreads]);

  useEffect(() => {
    loadBasics();
  }, [loadBasics]);

  useOnAwake(() => {
    // An error that only said the workspace was away is over now.
    setError((e) => (isDownMessage(e) ? null : e));
    loadBasics();
  });

  function setTranscript(next: HeldTranscript) {
    held.current = next;
    setEvents(next.events);
  }

  /** Read the open thread's news and set what changed — and nothing else.
   *
   *  #833: this used to re-read the whole transcript every 2 s and call
   *  `setEvents(prev => same ? prev : d.events)`. On an idle chat that update
   *  always bailed out, and React keeps a bailed-out update (and the closure
   *  holding that tick's transcript) queued until the component next renders
   *  — which an idle chat never does. A 2.5 MB thread grew the desktop web
   *  process by ~1 MB/s. Now the read is incremental and state is only set
   *  when the transcript or the status actually changed. */
  const pullTranscript = useCallback(async (id: string, alive: () => boolean = () => true) => {
    const before = held.current;
    try {
      const { detail, next } = await syncTranscript(before, (since) => getThreadDetail(id, since));
      // A late answer for a thread the user left, or one that lost a race with
      // an optimistic turn: the next poll reconciles.
      if (!alive() || detail.thread.id !== id || held.current !== before) return;
      if (next) setTranscript(next);
      if (detail.thread.status !== statusNow.current) setStatus(detail.thread.status);
      // An older server omits the field entirely: keep the list's value then.
      const g = detail.thread.context_gauge ?? null;
      const k = `${id}|${gaugeKey(g)}`;
      if (detail.thread.context_gauge !== undefined && k !== gaugeSeen.current) {
        gaugeSeen.current = k;
        setLiveGauge({ id, gauge: g });
      }
    } finally {
      if (alive()) setThreadLoading(false);
    }
  }, []);

  // Keep the chat list's status dots live while the sheet is open (#1124): a
  // chat that starts or finishes a turn blinks on/off without a manual
  // refresh. Nothing extra polls while the sheet is closed or the app is away.
  const listPolling = chatListPolls(chatsOpen, focused, visible);
  useEffect(() => {
    if (!listPolling) return;
    void refreshThreads();
    const timer = setInterval(() => void refreshThreads(), CHAT_LIST_POLL_MS);
    return () => clearInterval(timer);
  }, [listPolling, refreshThreads]);

  // Poll the open thread while it is on screen: the tab is focused and the
  // window can be seen. Coming back to it reads what was missed at once.
  const polling = !!activeId && focused && visible;
  useEffect(() => {
    if (!polling || !activeId) return;
    let alive = true;
    const tick = () => pullTranscript(activeId, () => alive).catch(() => {
      /* transient */
    });
    void tick();
    const timer = setInterval(tick, 2000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [activeId, polling, pullTranscript]);

  useEffect(() => {
    if (!pinnedRef.current) return;
    const t = setTimeout(() => scrollRef.current?.scrollToEnd({ animated: true }), 60);
    return () => clearTimeout(t);
  }, [events]);

  // A freshly opened thread starts pinned to the bottom, and re-windowed to the
  // tail so switching threads never inherits a huge revealed range (#525).
  useEffect(() => {
    pinnedRef.current = true;
    setVisibleTurns(TURN_WINDOW);
  }, [activeId]);

  function revealEarlier() {
    // Revealing older turns must not yank to the bottom — unpin so the
    // scroll-pin effect leaves the reader where they are.
    pinnedRef.current = false;
    setVisibleTurns((v) => v + TURN_WINDOW_STEP);
  }

  // Pinned when within ~80px of the bottom. Scrolling up unpins (so polls stop
  // pulling down); scrolling back to the bottom re-pins.
  function onTranscriptScroll(e: NativeSyntheticEvent<NativeScrollEvent>) {
    const { contentOffset, contentSize, layoutMeasurement } = e.nativeEvent;
    pinnedRef.current = contentSize.height - contentOffset.y - layoutMeasurement.height < 80;
  }

  // Deep-link handling: the Desktop composer navigates here with an
  // `initialMessage` to seed a fresh chat, and its Activity feed with an
  // `openThreadId` to reopen an existing one. Consume the params exactly once
  // (clear them) so switching back to this tab later doesn't resend.
  useEffect(() => {
    const params = route.params as HvParams;
    if (!params) return;
    // A Feed "Discuss with CTO" handoff (#470) arrives as mode + project +
    // message: apply the bindings BEFORE sending, so the thread is created
    // with them rather than re-filed afterwards.
    if (params.mode !== undefined) setSelectedMode(params.mode);
    if (params.projectId !== undefined) setSelectedProject(params.projectId);
    if (params.openThreadId) {
      openThread(params.openThreadId);
    } else if (params.initialMessage) {
      void send(params.initialMessage, {
        mode: params.mode,
        projectId: params.projectId,
      });
    }
    if (params.openThreadId || params.initialMessage) {
      // The tab navigator has no typed params for this screen; clear the
      // consumed ones so a later tab switch doesn't replay them.
      (navigation.setParams as (p: HvParams) => void)({
        initialMessage: undefined,
        openThreadId: undefined,
        mode: undefined,
        projectId: undefined,
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [route.params]);

  function openThread(id: string) {
    setActiveId(id); setThreadLoading(true);
    setTranscript({ events: [], source: null });
    setStatus(''); setError(null); setChatsOpen(false);
  }

  function newChat() {
    setActiveId(null); setThreadLoading(false);
    setTranscript({ events: [], source: null });
    setStatus(''); setError(null); setDraft(''); setChatsOpen(false);
  }

  async function removeThread(id: string) {
    try {
      await deleteThread(id);
    } catch {
      /* best effort */
    }
    if (activeId === id) newChat();
    void refreshThreads();
    // Keep the trash section in sync only if it's already been loaded.
    if (deletedThreads.length > 0 || trashOpen) void refreshDeletedThreads();
  }

  // Optimistically patch the in-memory list so the sheet + header update
  // instantly, then confirm against the server (rolling back on failure).
  async function renameThreadTitle(id: string, title: string) {
    const next = title.trim();
    if (!next) return;
    const prev = threads;
    setThreads((list) => list.map((t) => (t.id === id ? { ...t, title: next } : t)));
    try {
      await renameThread(id, next);
      void refreshThreads();
    } catch (e) {
      setThreads(prev);
      setError(e instanceof Error ? e.message : 'Failed to rename');
    }
  }

  function confirmRemove(t: HypervisorThread) {
    confirmAction({
      title: 'Delete chat?',
      message: t.title || 'New chat',
      confirmLabel: 'Delete',
      destructive: true,
      onConfirm: () => void removeThread(t.id),
    });
  }

  async function reviveThread(id: string) {
    try {
      await restoreThread(id);
    } catch {
      /* best effort */
    }
    void Promise.all([refreshThreads(), refreshDeletedThreads()]);
  }

  function toggleTrash() {
    setTrashOpen((v) => {
      const next = !v;
      if (next) void refreshDeletedThreads();
      return next;
    });
  }

  // Pick the assistant for the next new chat, resetting the model to that
  // assistant's default so the switcher never shows an off-list model (parity
  // with the web setSelectedAssistant).
  function chooseAssistant(id: string) {
    setSelectedAssistant(id);
    setSelectedModel(modelsFor(config, id)[0] ?? '');
  }

  // Switch the model (#308). With a thread open, updates it server-side (takes
  // effect next turn) and optimistically patches the list so the switcher
  // reflects it at once; with no thread open, just sets the new-chat default.
  async function chooseModel(model: string) {
    if (!activeId) {
      setSelectedModel(model);
      return;
    }
    const prev = threads;
    setThreads((list) => list.map((t) => (t.id === activeId ? { ...t, model } : t)));
    try {
      await setThreadModel(activeId, model);
      void refreshThreads();
    } catch (e) {
      setThreads(prev);
      setError(e instanceof Error ? e.message : 'Failed to switch model');
    }
  }

  /** `override` lets a handoff pass its bindings straight through: React state
   *  set in the same tick isn't readable here yet, and creating the thread
   *  first and re-filing it after would leave turn 1 running under the wrong
   *  preamble — the one thing a creation-time mode cannot recover from. */
  async function send(text?: string, override?: { mode?: string; projectId?: string }) {
    if (sending || attachments.some((a) => a.status === 'uploading')) return;
    // The button is disabled for this case; the gate lives here too because the
    // suggestion chips call send() directly (#702).
    if (!activeId && agentMissingKey) return;
    const msg = (text ?? draft).trim();
    const paths = attachments
      .filter((a) => a.status === 'ready' && a.path)
      .map((a) => a.path as string);
    if (!msg && paths.length === 0) return;
    // Append each uploaded image's absolute path on its own line — Claude reads
    // the image by path (same as the Build tab composer).
    const finalText = [msg, ...paths].filter(Boolean).join('\n');
    pinnedRef.current = true; // sending your own message re-pins to the bottom
    setSending(true);
    setError(null);
    setDraft('');
    clearAttachments();
    setStatus('running');
    // Optimistic user turn (negative seq so it never collides with server seqs).
    setTranscript({
      events: [
        ...held.current.events,
        { seq: optimisticSeq.current--, ts: Date.now() / 1000, role: 'user', type: 'message', text: finalText },
      ],
      source: held.current.source,
    });
    try {
      if (!activeId) {
        const mode = override?.mode ?? selectedMode;
        const projectId = override?.projectId ?? selectedProject;
        const thread = await createThread(
          finalText,
          selectedAssistant || config?.defaultAssistant,
          // A CTO chat omits the workdir so the server resolves it from the
          // bound project's record (#465); a plain chat sends the picker's.
          mode === 'cto' ? undefined : selectedWorkdir.trim() || undefined,
          // '' ⇒ omit so the server applies the assistant's default (#308).
          selectedModel || undefined,
          mode || undefined,
          projectId || undefined,
        );
        await refreshThreads();
        openThread(thread.id);
      } else {
        await sendThreadMessage(activeId, finalText);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to send');
    } finally {
      setSending(false);
    }
  }

  async function stop() {
    if (!activeId || stopping) return;
    setStopping(true);
    try {
      await stopThread(activeId);
      // Reflect the halt immediately rather than waiting for the next poll.
      await pullTranscript(activeId);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to stop');
    } finally {
      setStopping(false);
    }
  }

  if (config && config.enabled === false) {
    return (
      <SafeAreaView style={styles.root} edges={['top']}>
        <ScreenHeader title="Hypervisor" />
        <EmptyState icon="hardware-chip-outline" title="Hypervisor is disabled" subtitle="Enable it in the workspace chart (hypervisor.enabled)." />
      </SafeAreaView>
    );
  }

  const turns = buildTurns(events);
  // Bounded render window over the tail of the transcript (#525).
  const { start: turnStart, hidden: hiddenTurns } = turnWindow(turns.length, visibleTurns);
  const activeThread = threads.find((t) => t.id === activeId) || null;
  const activeGauge = liveGauge && liveGauge.id === activeId
    ? liveGauge.gauge
    : activeThread?.context_gauge ?? null;
  const agentName = (activeId ? activeThread?.assistant : selectedAssistant || config?.defaultAssistant) || 'agent';
  const working = status === 'running';
  const blocked = sending || working;
  // The agent a NEW chat would open on is installed but has no provider key
  // (#702). The composer stays typeable — losing a half-written draft to a
  // missing key would be its own bug — but Send is off and the notice says
  // which key to save. An OPEN thread is exempt: it exists already, and its
  // turns surface their own auth errors.
  const agentMissingKey = activeId
    ? null
    : missingKeyMessage(
        config?.assistants?.find(
          (a) => a.id === (selectedAssistant || config?.defaultAssistant),
        ),
      );
  const canSend =
    !agentMissingKey && (!!draft.trim() || attachments.some((a) => a.status === 'ready'));
  // react-native-web hands onKeyPress the React keydown event; preventing it
  // stops the newline (and RNW's own submit handling, which checks for it).
  function onComposerKey(e: TextInputKeyPressEvent) {
    const ev = e as unknown as WebKeyEvent;
    const action = composerKeyAction({
      key: ev.key ?? e.nativeEvent.key,
      shiftKey: ev.shiftKey ?? ev.nativeEvent?.shiftKey,
      isComposing: ev.nativeEvent?.isComposing,
      keyCode: ev.nativeEvent?.keyCode,
      desktop: DESKTOP,
      canSend: !blocked && canSend,
    });
    if (action === 'default') return;
    e.preventDefault();
    if (action === 'send') void send();
  }
  const empty = !activeId && events.length === 0;
  // Model switcher (#308): an open thread uses its own assistant + stored model;
  // a not-yet-created chat uses the new-chat assistant + its default. The picker
  // shows for both cases whenever the effective assistant offers a choice.
  const effectiveAssistant = activeId ? activeThread?.assistant : selectedAssistant || config?.defaultAssistant;
  const models = modelsFor(config, effectiveAssistant);
  const currentModel = activeId
    ? activeThread?.model || models[0] || ''
    : selectedModel || models[0] || '';
  // Mode (#683). A thread's mode is fixed at creation — the preamble lands once,
  // on turn 1 — so with a chat open this is a read-only badge, not a control.
  const openModeLabel = personaLabel(activeThread?.persona);
  const ctoComposing = !activeId && selectedMode === 'cto';
  // The brief belongs to the project a chat is filed into, whatever its mode
  // (#683) — the AI CTO screen is not a precondition for reading it.
  const briefProjectId = activeThread?.project_id || null;
  const selectedProjectName =
    projects.find((p) => p.id === selectedProject)?.name ?? null;
  const rows = chatSettingsRows({
    hasActiveId: !!activeId,
    hasThread: !!activeThread,
    assistantCount: config?.assistants?.length ?? 0,
    projectCount: projects.length,
    threadProjectId: activeThread?.project_id,
    modelCount: models.length,
    ctoComposing,
  });
  const settingsHint = { model: rows.model ? currentModel : undefined, speakOn };
  const pastChats = pastChatsButton(threads.length);
  // Linked work (#1157) adds a header button; the New label gives way to it.
  const linkedWork = useLinkedWork(activeId, working);
  // The transcript's Build chips (#1159) read the same list: no request of
  // their own, and a new index only when the list itself changed.
  const linkedBuilds = useMemo(() => indexLinkedBuilds(linkedWork), [linkedWork]);
  const compactHeader = compactChatHeader(windowWidth, linkedWork.length > 0 ? 1 : 0);

  return (
    <SafeAreaView style={styles.root} edges={['top']}>
      <ScreenHeader
        title={activeThread ? activeThread.title || 'Chat' : 'Hypervisor'}
        subtitle={
          activeThread
            ? `${openModeLabel ? `${openModeLabel} · ` : ''}via ${activeThread.assistant || agentName}`
            : 'Talk to your workspace'
        }
        right={
          <View style={styles.headerActions}>
            {/* What this chat started (#1157); absent until there is some. */}
            <LinkedWorkButton items={linkedWork} style={styles.settingsBtn} />
            {/* The project brief, for any chat filed into a project (#683). */}
            {briefProjectId && (
              <Pressable
                onPress={() => setBriefOpen(true)}
                hitSlop={8}
                accessibilityRole="button"
                accessibilityLabel="Open project brief"
                style={({ pressed }) => [styles.chatsBtn, pressed && { opacity: 0.6 }]}
              >
                <Ionicons name="reader-outline" size={16} color={colors.text} />
              </Pressable>
            )}
            {/* One options button instead of the inline pickers and speak
                toggle — they all live in ChatSettingsSheet. */}
            <Pressable
              onPress={() => dismissKeyboardThen(() => setSettingsOpen(true))}
              hitSlop={8}
              accessibilityRole="button"
              accessibilityLabel={chatSettingsLabel(settingsHint)}
              style={({ pressed }) => [styles.settingsBtn, pressed && { opacity: 0.6 }]}
            >
              <Ionicons name="options-outline" size={18} color={colors.text} />
              {chatSettingsShowsDot(settingsHint) && <View style={styles.settingsDot} />}
            </Pressable>
            {/* Past chats (#936) — one tap to the history, not a row inside
                the options sheet; the badge is the chat count. */}
            {pastChats && (
              <Pressable
                onPress={() => setChatsOpen(true)}
                hitSlop={8}
                accessibilityRole="button"
                accessibilityLabel={pastChats.label}
                style={({ pressed }) => [styles.settingsBtn, pressed && { opacity: 0.6 }]}
              >
                <Ionicons name="chatbubbles-outline" size={17} color={colors.text} />
                <View style={styles.chatsBadge} pointerEvents="none">
                  <Text style={styles.chatsBadgeText}>{pastChats.badge}</Text>
                </View>
              </Pressable>
            )}
            <Pressable
              onPress={newChat}
              hitSlop={8}
              accessibilityRole="button"
              accessibilityLabel="New chat"
              style={({ pressed }) => [styles.newBtn, compactHeader && styles.newBtnCompact, pressed && { opacity: 0.9 }]}
            >
              <Ionicons name="add" size={18} color={colors.accentText} />
              {!compactHeader && <Text style={styles.newBtnText}>New</Text>}
            </Pressable>
          </View>
        }
      />

      {/* Context-window + prompt-cache gauge for the latest turn (#946) —
          a slim strip under the header so the crowded header row (320pt
          phones, #936) keeps its buttons. Tap for the token split. */}
      {activeThread && activeGauge && (
        <View style={styles.gaugeStrip}>
          <ContextGaugeChip gauge={activeGauge} />
        </View>
      )}

      <ChatsSheet
        visible={chatsOpen}
        threads={threads}
        loading={!threadsLoaded && threads.length === 0}
        activeId={activeId}
        onClose={() => setChatsOpen(false)}
        onOpen={openThread}
        onDelete={confirmRemove}
        onRename={renameThreadTitle}
        onNew={newChat}
        deletedThreads={deletedThreads}
        trashOpen={trashOpen}
        onToggleTrash={toggleTrash}
        onRestore={(t) => void reviveThread(t.id)}
      />

      {/* Chat settings (the header's options button) — the Agent / Mode /
          Project / Model / Folder pickers that used to stack above the
          composer, plus the speak toggle that sat in the header. Same controls, same state and handlers; visibility rules
          live in util/chatSettings so the move is testable. */}
      <ChatSettingsSheet
        visible={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        speakOn={speakOn}
        onToggleSpeak={toggleSpeak}
        agentNotice={agentMissingKey}
      >
        {/* New-chat assistant picker — parity with the web Hypervisor agent
            select. Only shown when starting a NEW chat (no active thread) and
            more than one assistant is available; existing threads keep the
            assistant they were created with. */}
        {rows.agent && config && (
          <View style={styles.pickerRow}>
            <SearchPicker
              label="Agent"
              icon="hardware-chip-outline"
              value={selectedAssistant || config?.defaultAssistant || ''}
              onChange={chooseAssistant}
              options={config.assistants.map((a) => ({
                value: a.id,
                label: `${a.label || a.id}${assistantMarker(a)}`,
              }))}
            />
          </View>
        )}

        {/* Mode picker (#683) — which preamble a NEW chat is created with, the
            phone's half of the web sidebar's Mode control. It maps 1:1 onto the
            server's `persona` field, so there is no new server concept and
            existing CTO threads need no migration. Creation-time only: an open
            thread shows its mode in the header subtitle instead, because the
            preamble was delivered once, on turn 1.

            Unlike the web, this isn't gated on a capability flag — the mobile
            app doesn't read `ctoEnabled` today, exactly as the AI CTO drawer
            entry it replaces wasn't gated either. */}
        {rows.mode && (
          <View style={styles.pickerRow}>
            <SearchPicker
              label="Mode"
              icon="compass-outline"
              value={selectedMode}
              onChange={setSelectedMode}
              options={MODE_OPTIONS}
            />
          </View>
        )}

        {/* Project picker (#358/#683) — what a NEW chat is filed into, which
            also decides which brief its header can open. Hidden entirely in a
            workspace with no projects. An open chat shows its own binding,
            read-only: re-filing mid-thread is a web-side affordance and the
            phone's job here is to make the binding legible. */}
        {rows.project && (
          <View style={styles.pickerRow}>
            {activeThread ? (
              <SearchPicker
                label="Project"
                icon="albums-outline"
                value={activeThread.project_id || ''}
                placeholder="No project"
                disabled
                onChange={() => undefined}
                options={projects.map((p) => ({ value: p.id, label: p.name || p.id }))}
              />
            ) : (
              <SearchPicker
                label="Project"
                icon="albums-outline"
                value={selectedProject}
                emptyLabel="No project"
                onChange={setSelectedProject}
                options={projects.map((p) => {
                  const running = p.pulse?.running ?? 0;
                  const waiting = p.pulse?.waiting ?? 0;
                  // The AI CTO rail carried these as coloured dots; keep the
                  // signal as words rather than dropping it with the rail.
                  const hint = [
                    running ? `${running} running` : '',
                    waiting ? `${waiting} waiting` : '',
                  ]
                    .filter(Boolean)
                    .join(' · ');
                  return { value: p.id, label: p.name || p.id, hint: hint || undefined };
                })}
              />
            )}
          </View>
        )}

        {/* Model picker (#308/#361) — parity with the web hv-model-select. Shown
            whenever the effective assistant offers a model choice, for BOTH a
            new chat (sets the new-thread default) and an open thread (live-
            switches it; the change lands on the next turn). Disabled while a
            turn is running, matching the web `disabled={status === 'running'}`. */}
        {rows.model && (
          <View style={styles.pickerRow}>
            <SearchPicker
              label="Model"
              icon="cube-outline"
              value={currentModel}
              disabled={blocked}
              onChange={(m) => void chooseModel(m)}
              options={models.map((m) => ({ value: m, label: m }))}
            />
          </View>
        )}

        {/* New-chat folder picker (#370) — parity with the web sidebar Folder
            select (#345/#368). Only shown when starting a NEW chat; an open
            thread keeps the folder it was created in. The server default
            (config.workdir) is offered as the first chip since /api/workspace/
            dirs only lists folders UNDER it; when the list is empty entirely,
            fall back to free text like the web picker and NewTaskScreen. */}
        {/* An open chat shows the folder it actually runs in, read-only (#636,
            parity with web #637). Hiding the row entirely — what this did
            before — meant a phone user switching between chats across several
            repos had no way to tell which repo the open chat targets, which
            is the whole worry behind the request. The value is fixed at
            creation, so the control is disabled rather than editable. */}
        {rows.folder === 'thread' && activeThread ? (
          <View style={styles.pickerRow}>
            <SearchPicker
              label="Folder"
              icon="folder-outline"
              // An older thread with no recorded workdir gets the honest
              // placeholder rather than the server default dressed up as
              // this chat's folder — that guess is the bug web #637 fixed.
              value={activeThread.workdir || ''}
              placeholder="Its creation folder"
              disabled
              onChange={() => undefined}
              options={
                activeThread.workdir
                  ? [{ value: activeThread.workdir, label: activeThread.workdir }]
                  : []
              }
            />
          </View>
        ) : rows.folder === 'cto' ? (
          // A CTO chat starts in its bound project's folder — the server
          // resolves it from the project record, so this picker has nothing to
          // say. Showing a folder we deliberately don't send would lie.
          <View style={styles.pickerRow}>
            <SearchPicker
              label="Folder"
              icon="folder-outline"
              value=""
              placeholder="Its project's folder"
              disabled
              onChange={() => undefined}
              options={[]}
            />
          </View>
        ) : (
          <View style={styles.pickerRow}>
            <SearchPicker
              label="Folder"
              icon="folder-outline"
              value={selectedWorkdir}
              onChange={setSelectedWorkdir}
              // /api/workspace/dirs only lists folders UNDER the server root,
              // so a custom workdir has to remain typeable — the old rail fell
              // back to a free-text field for the same reason.
              allowCustom
              placeholder={config?.workdir || 'Workspace root'}
              options={[
                ...(config?.workdir && !dirs.some((d) => d.path === config.workdir)
                  ? [{ value: config.workdir, label: config.workdir }]
                  : []),
                ...dirs.map((d) => ({
                  value: d.path,
                  label: d.label ?? d.path,
                  hint: d.is_git_repo ? 'git' : undefined,
                })),
              ]}
            />
          </View>
        )}

      </ChatSettingsSheet>

      <KeyboardAvoidingView
        style={styles.flex}
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        keyboardVerticalOffset={0}
      >
        <LinkedBuildsContext.Provider value={linkedBuilds}>
        <ScrollView
          ref={scrollRef}
          style={styles.flex}
          contentContainerStyle={styles.transcript}
          onScroll={onTranscriptScroll}
          scrollEventThrottle={100}
        >
          {((activeId && threadLoading && turns.length === 0) ||
            (!config && !threadsLoaded && !error && !activeId && turns.length === 0)) ? (
            <ChatSkeleton />
          ) : empty ? (
            <View style={styles.welcome}>
              <EmptyState
                icon={ctoComposing ? 'compass-outline' : 'hardware-chip-outline'}
                title={ctoComposing ? 'AI CTO' : 'Kube-Coder'}
                subtitle={
                  ctoComposing
                    ? selectedProjectName
                      ? `I'm across ${selectedProjectName}. What do you want to move on?`
                      : 'I already know your workspace. What do you want to build or move on?'
                    : 'Ask about your workspace or tell it what to do — it reads live state and acts on it through your tools.'
                }
              />
              <View style={styles.suggests}>
                {(ctoComposing ? CTO_STARTERS(selectedProjectName) : SUGGESTIONS).map((s) => (
                  <Pressable key={s} onPress={() => void send(s)} style={styles.suggest} disabled={blocked}>
                    <Text style={styles.suggestText}>{s}</Text>
                  </Pressable>
                ))}
              </View>
            </View>
          ) : (
            <>
            {hiddenTurns > 0 && (
              <Pressable
                onPress={revealEarlier}
                accessibilityRole="button"
                accessibilityLabel={`Show ${hiddenTurns} earlier messages`}
                style={({ pressed }) => [styles.earlierBtn, pressed && { opacity: 0.6 }]}
              >
                <Ionicons name="chevron-up" size={14} color={colors.textMuted} />
                <Text style={styles.earlierText}>
                  Show {Math.min(hiddenTurns, TURN_WINDOW_STEP)} earlier
                  {Math.min(hiddenTurns, TURN_WINDOW_STEP) === 1 ? ' message' : ' messages'}
                </Text>
                <Text style={styles.earlierCount}>{hiddenTurns} hidden</Text>
              </Pressable>
            )}
            {turns.slice(turnStart).map((turn, wi) => {
              const i = turnStart + wi;
              return turn.role === 'user' ? (
                <View key={i} style={styles.userRow}>
                  <View style={styles.userBubble}>
                    <Text style={styles.userText} selectable>
                      {turn.text}
                    </Text>
                  </View>
                  <Pressable
                    onPress={() => void copyMessage(`u${i}`, turn.text)}
                    hitSlop={8}
                    accessibilityRole="button"
                    accessibilityLabel="Copy message"
                    style={({ pressed }) => [styles.msgCopy, pressed && { opacity: 0.6 }]}
                  >
                    <Ionicons
                      name={copiedKey === `u${i}` ? 'checkmark' : 'copy-outline'}
                      size={13}
                      color={copiedKey === `u${i}` ? colors.accent : colors.textFaint}
                    />
                    <Text style={[styles.msgCopyText, copiedKey === `u${i}` && { color: colors.accent }]}>
                      {copiedKey === `u${i}` ? 'Copied' : 'Copy'}
                    </Text>
                  </Pressable>
                </View>
              ) : (
                <View key={i} style={styles.agentRow}>
                  <View style={styles.agentHead}>
                    <Ionicons name="hardware-chip-outline" size={13} color={colors.textMuted} />
                    <Text style={styles.agentName}>Kube-Coder</Text>
                    <Text style={styles.agentVia}>via {agentName}</Text>
                    {working && i === turns.length - 1 && <Text style={styles.working}>· working…</Text>}
                    {turnCopyText(turn.blocks) ? (
                      <Pressable
                        onPress={() => void copyMessage(`a${i}`, turnCopyText(turn.blocks))}
                        hitSlop={8}
                        accessibilityRole="button"
                        accessibilityLabel="Copy message"
                        style={({ pressed }) => [styles.turnCopy, pressed && { opacity: 0.6 }]}
                      >
                        <Ionicons
                          name={copiedKey === `a${i}` ? 'checkmark' : 'copy-outline'}
                          size={13}
                          color={copiedKey === `a${i}` ? colors.accent : colors.textFaint}
                        />
                        <Text style={[styles.msgCopyText, copiedKey === `a${i}` && { color: colors.accent }]}>
                          {copiedKey === `a${i}` ? 'Copied' : 'Copy'}
                        </Text>
                      </Pressable>
                    ) : null}
                  </View>
                  {groupActivity(turn.blocks).map((b, j, all) => (
                    <Block
                      key={j}
                      block={b}
                      id={`${i}:${j}`}
                      expanded={expanded}
                      setExpanded={setExpanded}
                      interactive={i === turns.length - 1 && !working}
                      live={working && i === turns.length - 1 && j === all.length - 1}
                      onChoose={(t) => void send(t)}
                    />
                  ))}
                  <ChatAuthTurn blocks={turn.blocks} previous={turns[i - 1]} latest={i === turns.length - 1}
                    canRetry={!config?.readOnly && !blocked} working={working}
                    onRetry={(t) => send(t)} onUsePrompt={setDraft} />
                </View>
              );
            })}
            </>
          )}
          {!empty && working && turns[turns.length - 1]?.role !== 'agent' && (
            <View style={styles.agentRow}>
              <View style={styles.agentHead}>
                <Ionicons name="hardware-chip-outline" size={13} color={colors.textMuted} />
                <Text style={styles.agentName}>Kube-Coder</Text>
                <Text style={styles.working}>· working…</Text>
              </View>
            </View>
          )}
          {/* After the newest message, so a pending approval is on screen for a
              reader following the bottom. */}
          {activeId && (
            <BoardRequestCards
              key={activeId}
              threadId={activeId}
              onChange={() => {
                if (pinnedRef.current) setTimeout(() => scrollRef.current?.scrollToEnd({ animated: true }), 60);
              }}
            />
          )}
        </ScrollView>
        </LinkedBuildsContext.Provider>

        {error && <ErrorBanner message={error} />}

        {attachments.length > 0 && (
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            style={styles.attachStrip}
            contentContainerStyle={styles.attachStripInner}
          >
            {attachments.map((a) => (
              <View key={a.id} style={[styles.attachThumb, a.status === 'error' && styles.attachThumbErr]}>
                <Image source={{ uri: a.uri }} style={styles.attachImg} />
                {a.status === 'uploading' && <View style={styles.attachDim} />}
                {a.status === 'error' && (
                  <Pressable
                    style={[styles.attachDim, { alignItems: 'center', justifyContent: 'center' }]}
                    onPress={() => retryAttachment(a.id)}
                    accessibilityRole="button"
                    accessibilityLabel="Retry image upload"
                  >
                    <Ionicons name="refresh" size={18} color="#fff" />
                  </Pressable>
                )}
                <Pressable style={styles.attachX} onPress={() => removeAttachment(a.id)} hitSlop={6}>
                  <Ionicons name="close" size={11} color="#fff" />
                </Pressable>
              </View>
            ))}
          </ScrollView>
        )}

        {/* Installed but unauthenticated (#702) — the agent is offered so it can
            be found, and says what it wants instead of opening a chat whose
            every turn fails with "Authentication Fails". Send stays disabled
            while this is showing (see canSend above). */}
        {agentMissingKey ? (
          <Text style={styles.agentNeedsKey} accessibilityRole="alert">
            {agentMissingKey}
          </Text>
        ) : null}

        <View
          style={[
            styles.composer,
            // Keyboard up → it already covers the home indicator, so drop the
            // safe-area inset that would otherwise leave a gap under the input.
            { paddingBottom: keyboardVisible ? space.sm : Math.max(insets.bottom, space.sm) },
          ]}
        >
          <Pressable
            onPress={() => void pickImage()}
            disabled={blocked}
            style={[styles.attachBtn, blocked && styles.sendBtnOff]}
            hitSlop={6}
          >
            <Ionicons name="image-outline" size={20} color={colors.textMuted} />
          </Pressable>
          {/* Push-to-talk mic (issue #396): tap to record, tap again to stop —
              audio goes to /api/hypervisor/transcribe and the transcript lands
              in the draft. Only offered when the server has an STT key. */}
          {config?.stt && (
            <Pressable
              onPress={() => void toggleMic()}
              disabled={(blocked && !recording) || transcribing}
              accessibilityRole="button"
              accessibilityLabel={recording ? 'Stop recording' : 'Dictate a message'}
              accessibilityState={{ selected: recording }}
              style={[
                styles.attachBtn,
                recording && styles.micBtnOn,
                ((blocked && !recording) || transcribing) && styles.sendBtnOff,
              ]}
              hitSlop={6}
            >
              <Ionicons
                name={transcribing ? 'ellipsis-horizontal' : recording ? 'stop' : 'mic-outline'}
                size={20}
                color={recording ? colors.danger : colors.textMuted}
              />
            </Pressable>
          )}
          <TextInput
            style={styles.input}
            value={draft}
            onChangeText={setDraft}
            placeholder={
              working
                ? 'Kube-Coder is working…'
                : recording
                  ? 'Recording… tap the mic to stop'
                  : transcribing
                    ? 'Transcribing…'
                    : 'Message Kube-Coder…'
            }
            placeholderTextColor={colors.textFaint}
            multiline
            // Desktop (#936): Enter sends, through the same guard as the send
            // button; Shift+Enter and IME composition type as usual. A phone's
            // on-screen Enter stays a newline (composerKeyAction says so).
            onKeyPress={DESKTOP ? onComposerKey : undefined}
            // Lock input for the whole turn, not just the send request, so the
            // user can't queue a message the server would reject (409).
            editable={!blocked}
          />
          {working ? (
            <Pressable
              onPress={() => void stop()}
              disabled={stopping}
              accessibilityRole="button"
              accessibilityLabel="Stop the agent"
              style={[styles.sendBtn, styles.stopBtn, stopping && styles.sendBtnOff]}
            >
              <Ionicons name="stop" size={18} color={colors.accentText} />
            </Pressable>
          ) : (
            <Pressable
              onPress={() => void send()}
              disabled={blocked || !canSend}
              accessibilityRole="button"
              accessibilityLabel="Send message"
              style={[styles.sendBtn, (blocked || !canSend) && styles.sendBtnOff]}
            >
              <Ionicons name="arrow-up" size={20} color={colors.accentText} />
            </Pressable>
          )}
        </View>
      </KeyboardAvoidingView>

      {/* The deterministic project brief (#466), for any chat filed into a
          project (#683) — a sheet on the phone rather than a third column. */}
      <ProjectBriefSheet
        open={briefOpen}
        projectId={briefProjectId}
        onClose={() => setBriefOpen(false)}
        nav={navigation as unknown as { navigate: (tab: string, opts?: object) => void }}
      />
    </SafeAreaView>
  );
}

/**
 * Chat settings sheet — everything that used to crowd the chat: the pickers
 * that stacked above the composer (passed in as children, unchanged) and the
 * speak-replies toggle. Past chats has its own header button (#936). Same bottom-sheet shape as
 * ChatsSheet below. The pickers open their own sheets from inside this one,
 * which nests cleanly on iOS, Android and web.
 */
function ChatSettingsSheet({
  visible,
  onClose,
  speakOn,
  onToggleSpeak,
  agentNotice,
  children,
}: {
  visible: boolean;
  onClose: () => void;
  speakOn: boolean;
  onToggleSpeak: () => void;
  /** The missing-provider-key notice (#702), repeated beside the Agent picker
   *  so switching agents here shows its consequence before the sheet closes. */
  agentNotice: string | null;
  children: ReactNode;
}) {
  const insets = useSafeAreaInsets();
  const { height: screenHeight } = useWindowDimensions();
  return (
    <Modal visible={visible} animationType="slide" transparent onRequestClose={onClose}>
      <Pressable style={styles.sheetScrim} onPress={onClose} accessibilityLabel="Close chat settings" />
      <View
        style={[
          styles.sheet,
          { maxHeight: sheetMaxHeight(screenHeight), paddingBottom: Math.max(insets.bottom, space.md) },
        ]}
      >
        <View style={styles.sheetGrip} />
        <View style={styles.sheetHead}>
          <Text style={styles.sheetTitle}>Chat settings</Text>
          <Pressable onPress={onClose} hitSlop={10} accessibilityRole="button" accessibilityLabel="Close">
            <Ionicons name="close" size={18} color={colors.textMuted} />
          </Pressable>
        </View>
        <ScrollView style={styles.sheetList} contentContainerStyle={styles.settingsBody} {...SHEET_SCROLL_KEYBOARD}>
          {children}
          {agentNotice ? (
            <Text style={styles.agentNeedsKey} accessibilityRole="alert">
              {agentNotice}
            </Text>
          ) : null}

          <View style={styles.settingsDivider} />

          {/* Speak replies (issue #396) — on-device TTS via expo-speech; the
              preference persists per device, same key as the web. */}
          <Pressable
            onPress={onToggleSpeak}
            accessibilityRole="switch"
            accessibilityLabel="Speak replies aloud"
            accessibilityState={{ checked: speakOn }}
            style={({ pressed }) => [styles.settingsRow, pressed && { opacity: 0.7 }]}
          >
            <Ionicons
              name={speakOn ? 'volume-high' : 'volume-mute-outline'}
              size={18}
              color={speakOn ? colors.accent : colors.textMuted}
            />
            <Text style={styles.settingsRowText}>Speak replies</Text>
            {/* The row is the control; the switch is only its picture.
                pointerEvents="none" sends every tap to the row, so a tap on
                the switch itself can't toggle twice (row + switch), and the
                a11y props stop the toggle being announced twice. */}
            <View pointerEvents="none" importantForAccessibility="no-hide-descendants" accessibilityElementsHidden>
              <Switch
                value={speakOn}
                trackColor={{ false: colors.border, true: colors.accent }}
                thumbColor={colors.text}
              />
            </View>
          </Pressable>

        </ScrollView>
      </View>
    </Modal>
  );
}

/**
 * Past-chats sheet — the workspace's chat history as a first-class, discoverable
 * surface. Slides up from the bottom; each row switches on tap and deletes via
 * an explicit trash button (with a confirm), replacing the old undiscoverable
 * long-press on a cramped chip row.
 */
function ChatsSheet({
  visible, threads, loading, activeId, onClose, onOpen, onDelete, onRename,
  onNew, deletedThreads, trashOpen, onToggleTrash, onRestore,
}: {
  visible: boolean; threads: HypervisorThread[]; loading?: boolean;
  activeId: string | null; onClose: () => void; onOpen: (id: string) => void;
  onDelete: (t: HypervisorThread) => void; onRename: (id: string, title: string) => void;
  onNew: () => void; deletedThreads: HypervisorThread[]; trashOpen: boolean;
  onToggleTrash: () => void; onRestore: (t: HypervisorThread) => void;
}) {
  const insets = useSafeAreaInsets();
  // Inline rename: the row being edited plus its draft text.
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState('');
  // Renaming autofocuses a field inside this sheet, so the keyboard comes up
  // over a sheet sized against the full screen (#662).
  const { height: screenHeight } = useWindowDimensions();
  const keyboardHeight = useKeyboardHeight();
  const sheetHeight = sheetMaxHeight(screenHeight, keyboardHeight);

  function startRename(t: HypervisorThread) {
    setRenamingId(t.id);
    setDraftTitle(t.title || '');
  }
  function cancelRename() {
    setRenamingId(null);
    setDraftTitle('');
  }
  function commitRename(id: string) {
    const next = draftTitle.trim();
    if (next) onRename(id, next);
    cancelRename();
  }
  return (
    <Modal
      visible={visible}
      animationType="slide"
      transparent
      onRequestClose={() => {
        cancelRename();
        onClose();
      }}
    >
      <Pressable
        style={styles.sheetScrim}
        onPress={() => {
          cancelRename();
          onClose();
        }}
      />
      {/* Inside the Modal — the screen's KeyboardAvoidingView wraps the chat,
          not this sheet's separate native view hierarchy (#662). */}
      <KeyboardAvoidingView behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      <View
        style={[
          styles.sheet,
          { maxHeight: sheetHeight, paddingBottom: Math.max(insets.bottom, space.md) },
        ]}
      >
        <View style={styles.sheetGrip} />
        <View style={styles.sheetHead}>
          <Text style={styles.sheetTitle}>Chats</Text>
          <Pressable onPress={onNew} hitSlop={8} style={({ pressed }) => [styles.sheetNew, pressed && { opacity: 0.9 }]}>
            <Ionicons name="add" size={16} color={colors.accentText} />
            <Text style={styles.newBtnText}>New</Text>
          </Pressable>
        </View>
        <ScrollView style={styles.sheetList} contentContainerStyle={styles.sheetListInner}>
          {loading && threads.length === 0 && <ThreadListSkeleton count={5} />}
          {threads.map((t) => {
            const on = t.id === activeId;
            if (renamingId === t.id) {
              return (
                <View key={t.id} style={[styles.chatRow, styles.chatRowEditing, on && styles.chatRowOn]}>
                  <TextInput
                    style={styles.chatRenameInput}
                    value={draftTitle}
                    onChangeText={setDraftTitle}
                    autoFocus
                    maxLength={80}
                    returnKeyType="done"
                    onSubmitEditing={() => commitRename(t.id)}
                    placeholder="Chat name"
                    placeholderTextColor={colors.textFaint}
                    accessibilityLabel="Chat name"
                  />
                  <Pressable
                    onPress={() => commitRename(t.id)}
                    hitSlop={8}
                    accessibilityRole="button"
                    accessibilityLabel="Save name"
                    style={({ pressed }) => [styles.chatDel, pressed && { opacity: 0.6 }]}
                  >
                    <Ionicons name="checkmark" size={18} color={colors.accent} />
                  </Pressable>
                  <Pressable
                    onPress={cancelRename}
                    hitSlop={8}
                    accessibilityRole="button"
                    accessibilityLabel="Cancel rename"
                    style={({ pressed }) => [styles.chatDel, pressed && { opacity: 0.6 }]}
                  >
                    <Ionicons name="close" size={18} color={colors.textFaint} />
                  </Pressable>
                </View>
              );
            }
            return (
              <View key={t.id} style={[styles.chatRow, on && styles.chatRowOn]}>
                <Pressable
                  onPress={() => onOpen(t.id)}
                  onLongPress={() => startRename(t)}
                  style={styles.chatRowMain}
                  accessibilityRole="button"
                  accessibilityLabel={chatRowLabel(
                    t.title,
                    t.status,
                    [personaLabel(t.persona), t.assistant || 'agent', t.updated_at ? relativeTime(t.updated_at) : '']
                      .filter(Boolean)
                      .join(' · '),
                  )}
                >
                  <ChatStatusDot status={t.status} />
                  <View style={styles.chatRowBody}>
                    <Text numberOfLines={1} style={[styles.chatRowTitle, on && { color: colors.text }]}>
                      {t.title || 'New chat'}
                    </Text>
                    <View style={styles.chatRowMetaRow}>
                      {/* A thread's mode, read-only (#683) — CTO and board
                          chats live in this list now, so the list has to say
                          which is which. */}
                      {!!personaLabel(t.persona) && (
                        <Text style={styles.chatRowMode}>{personaLabel(t.persona)}</Text>
                      )}
                      <Text numberOfLines={1} style={styles.chatRowMeta}>
                        {t.assistant || 'agent'}
                        {t.updated_at ? ` · ${relativeTime(t.updated_at)}` : ''}
                      </Text>
                    </View>
                  </View>
                </Pressable>
                <Pressable
                  onPress={() => startRename(t)}
                  hitSlop={8}
                  accessibilityRole="button"
                  accessibilityLabel="Rename chat"
                  style={({ pressed }) => [styles.chatDel, pressed && { opacity: 0.6 }]}
                >
                  <Ionicons name="pencil" size={16} color={colors.textFaint} />
                </Pressable>
                <Pressable
                  onPress={() => onDelete(t)}
                  hitSlop={8}
                  accessibilityRole="button"
                  accessibilityLabel="Delete chat"
                  style={({ pressed }) => [styles.chatDel, pressed && { opacity: 0.6 }]}
                >
                  <Ionicons name="trash-outline" size={17} color={colors.textFaint} />
                </Pressable>
              </View>
            );
          })}
        </ScrollView>

        {/* Recently deleted — a collapsible trash so an accidental delete is
            recoverable (issue #260). Soft-deleted threads keep their files;
            Restore clears the tombstone. Server-side GC hard-purges old ones. */}
        <Pressable
          onPress={onToggleTrash}
          style={styles.trashToggle}
          accessibilityRole="button"
          accessibilityState={{ expanded: trashOpen }}
        >
          <Ionicons name={trashOpen ? 'chevron-down' : 'chevron-forward'} size={13} color={colors.textFaint} />
          <Text style={styles.trashToggleText}>Recently deleted</Text>
          {deletedThreads.length > 0 && (
            <View style={styles.trashCount}>
              <Text style={styles.trashCountText}>{deletedThreads.length}</Text>
            </View>
          )}
        </Pressable>
        {trashOpen && (
          <ScrollView style={styles.trashList} contentContainerStyle={styles.sheetListInner}>
            {deletedThreads.length === 0 && <Text style={styles.trashEmpty}>Nothing here.</Text>}
            {deletedThreads.map((t) => (
              <View key={t.id} style={styles.chatRow}>
                <View style={styles.chatRowMain}>
                  <View style={[styles.dot, { backgroundColor: colors.textFaint }]} />
                  <View style={styles.chatRowBody}>
                    <Text numberOfLines={1} style={[styles.chatRowTitle, styles.chatRowTitleDeleted]}>
                      {t.title || 'New chat'}
                    </Text>
                    <Text numberOfLines={1} style={styles.chatRowMeta}>
                      {t.assistant || 'agent'}
                    </Text>
                  </View>
                </View>
                <Pressable
                  onPress={() => onRestore(t)}
                  hitSlop={8}
                  accessibilityRole="button"
                  accessibilityLabel="Restore chat"
                  style={({ pressed }) => [styles.restoreBtn, pressed && { opacity: 0.6 }]}
                >
                  <Text style={styles.restoreBtnText}>Restore</Text>
                </Pressable>
              </View>
            ))}
          </ScrollView>
        )}
      </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}

function Block({
  block,
  id,
  expanded,
  setExpanded,
  interactive,
  live,
  onChoose,
}: {
  block: HvRenderBlock;
  id: string;
  expanded: Set<string>;
  setExpanded: (s: Set<string>) => void;
  interactive: boolean;
  /** Trailing block of the last turn while the agent is working. */
  live?: boolean;
  onChoose: (text: string) => void;
}) {
  if (block.kind === 'activity_group') {
    return (
      <ActivityGroup
        block={block}
        id={id}
        expanded={expanded}
        setExpanded={setExpanded}
        live={live}
      />
    );
  }
  if (block.kind === 'prose') {
    return <Markdown text={block.text} />;
  }
  if (block.kind === 'embed') {
    return <EmbedBlock port={block.port} title={block.title} height={block.height} />;
  }
  if (block.kind === 'media') {
    return <MediaBlock block={block} />;
  }
  if (block.kind === 'file') {
    return <FileBlock block={block} />;
  }
  if (block.kind === 'build') {
    return <BuildChip taskId={block.taskId} />;
  }
  if (block.kind === 'choice') {
    return <ChoiceBlock question={block.question} options={block.options} interactive={interactive} onChoose={onChoose} />;
  }
  return <ActivityRow block={block} id={id} expanded={expanded} setExpanded={setExpanded} />;
}

/** One tool/command run — collapsed to its label, tap to see the raw detail. */
function ActivityRow({
  block,
  id,
  expanded,
  setExpanded,
}: {
  block: HvActivityBlock;
  id: string;
  expanded: Set<string>;
  setExpanded: (s: Set<string>) => void;
}) {
  const navigation = useNavigation();
  const open = expanded.has(id);
  const toggle = () => {
    const next = new Set(expanded);
    open ? next.delete(id) : next.add(id);
    setExpanded(next);
  };
  return (
    <View style={[styles.activity, block.error && styles.activityErr]}>
      <Pressable
        onPress={toggle}
        style={styles.activityHead}
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
      >
        <Ionicons name="terminal-outline" size={13} color={block.error ? colors.danger : colors.textMuted} />
        <Text style={[styles.activityLabel, block.error && { color: colors.danger }]} numberOfLines={1}>
          {block.label}
        </Text>
        <Ionicons name={open ? 'chevron-up' : 'chevron-down'} size={14} color={colors.textFaint} />
      </Pressable>
      {block.authRequired && !block.auth && (
        <Pressable accessibilityRole="link" onPress={() => navigation.navigate('Settings' as never)}>
          <Text style={styles.activityDetail}>Check this agent's authentication and provider setup in Provider settings, then retry your message. Open settings →</Text>
        </Pressable>
      )}
      {open && block.detail ? <Text style={styles.activityDetail}>{block.detail}</Text> : null}
    </View>
  );
}

/** A run of consecutive tool calls folded into one row (#546) — a turn with 20
 *  full-width chips was several screens of scrolling before the reply. Expands
 *  to the same ActivityRow per call, so per-call detail is unchanged. A run
 *  containing a failure starts expanded; the shared `expanded` Set holds the
 *  *flip* of that default, so tapping still collapses it. */
function ActivityGroup({
  block,
  id,
  expanded,
  setExpanded,
  live,
}: {
  block: Extract<HvRenderBlock, { kind: 'activity_group' }>;
  id: string;
  expanded: Set<string>;
  setExpanded: (s: Set<string>) => void;
  live?: boolean;
}) {
  const flipped = expanded.has(id);
  const failed = block.errors > 0;
  const open = failed ? !flipped : flipped;
  const toggle = () => {
    const next = new Set(expanded);
    flipped ? next.delete(id) : next.add(id);
    setExpanded(next);
  };
  const hint = !open && live ? block.items[block.items.length - 1]?.label : '';
  return (
    <View style={[styles.activity, failed && styles.activityErr]}>
      <Pressable
        onPress={toggle}
        style={styles.activityHead}
        accessibilityRole="button"
        accessibilityState={{ expanded: open }}
      >
        <Ionicons name="terminal-outline" size={13} color={failed ? colors.danger : colors.textMuted} />
        <Text style={[styles.activityLabel, failed && { color: colors.danger }]} numberOfLines={1}>
          {block.label}
          {hint ? <Text style={styles.activityHint}> · {hint}…</Text> : null}
        </Text>
        <Ionicons name={open ? 'chevron-up' : 'chevron-down'} size={14} color={colors.textFaint} />
      </Pressable>
      {open ? (
        <View style={styles.activityGroupBody}>
          {block.items.map((b, k) => (
            <ActivityRow key={k} block={b} id={`${id}:${k}`} expanded={expanded} setExpanded={setExpanded} />
          ))}
        </View>
      ) : null}
    </View>
  );
}

/** A multiple-choice prompt (a ```choice block the backend parsed into a choice
 *  event). Each option is a tappable button that sends it as the next message —
 *  no typing "1". Only the latest turn's picker is interactive; older ones are
 *  disabled. The composer stays open to type a different answer. */
function ChoiceBlock({
  question,
  options,
  interactive,
  onChoose,
}: {
  question?: string;
  options: string[];
  interactive: boolean;
  onChoose: (text: string) => void;
}) {
  return (
    <View style={styles.choice}>
      {question ? <Text style={styles.choiceQ}>{question}</Text> : null}
      {options.map((o, i) => (
        <Pressable
          key={i}
          onPress={() => interactive && onChoose(o)}
          disabled={!interactive}
          style={({ pressed }) => [styles.choiceOpt, pressed && interactive && styles.choiceOptOn, !interactive && styles.choiceOptOff]}
        >
          <Text style={styles.choiceNum}>{i + 1}</Text>
          <Text style={styles.choiceText}>{o}</Text>
        </Pressable>
      ))}
      {interactive ? <Text style={styles.choiceHint}>Or type your own answer below.</Text> : null}
    </View>
  );
}

/** Live app preview: the existing AppEmbed WebView in a fixed-height box so it
 *  lays out inside the scrolling transcript. */
function EmbedBlock({ port, title, height }: { port: number; title?: string; height?: number }) {
  const h = height && height >= 120 ? height : 260;
  return (
    <View style={styles.embed}>
      <View style={styles.embedHead}>
        <Ionicons name="globe-outline" size={12} color={colors.textMuted} />
        <Text style={styles.embedTitle} numberOfLines={1}>
          {title || `App on :${port}`}
        </Text>
      </View>
      <View style={{ height: h }}>
        <AppEmbed port={port} name={title || `App :${port}`} compact />
      </View>
    </View>
  );
}

/** An inline image or video. Workspace files go through the authed
 *  /api/files/raw endpoint (Bearer header); external URLs are used directly. */
function MediaBlock({ block }: { block: Extract<HvBlock, { kind: 'media' }> }) {
  const src = block.url || (block.path ? fileRawUrl(block.path) : '');
  if (!src) return null;
  const headers = block.url ? undefined : authHeaders();
  const h = block.height && block.height >= 80 ? block.height : 320;
  if (block.mediaKind === 'video') {
    return <VideoBlock uri={src} headers={headers} height={h} title={block.title} />;
  }
  return (
    <View>
      <Image source={{ uri: src, headers }} style={[styles.mediaImg, { height: h }]} resizeMode="contain" />
      {block.title ? <Text style={styles.mediaCap}>{block.title}</Text> : null}
    </View>
  );
}

function VideoBlock({
  uri,
  headers,
  height,
  title,
}: {
  uri: string;
  headers?: Record<string, string>;
  height: number;
  title?: string;
}) {
  const player = useVideoPlayer({ uri, headers }, (p) => {
    p.loop = false;
  });
  return (
    <View>
      <VideoView player={player} style={[styles.mediaImg, { height }]} contentFit="contain" nativeControls />
      {title ? <Text style={styles.mediaCap}>{title}</Text> : null}
    </View>
  );
}

const MARKDOWN_RE = /\.(md|markdown|mdx)$/i;
// MIME types /api/files/view serves inline in a WebView (PDF direct; the rest
// CSP-sandboxed server-side). Kept in sync with the web FileBlock.
const FRAME_MIME = ['text/html', 'application/xhtml+xml', 'image/svg+xml', 'text/xml', 'application/xml'];

/** A document/file the agent asked to show (via show_file). We classify it with
 *  /api/files/preview and render inline: markdown formatted, text/code in a
 *  scrollable mono box, image/video streamed from /api/files/raw, and PDF/HTML/
 *  SVG/XML in a WebView pointed at /api/files/view. Anything else (or an Android
 *  PDF, which WebView can't render inline) falls back to an open/download card —
 *  parity with the web tab's FileBlock. */
function FileBlock({ block }: { block: Extract<HvBlock, { kind: 'file' }> }) {
  const { path, title, height } = block;
  const [preview, setPreview] = useState<FilePreview | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setPreview(null);
    setError(null);
    previewFile(path)
      .then((p) => alive && setPreview(p))
      .catch((e) => alive && setError(e instanceof Error ? e.message : 'Failed to load'));
    return () => {
      alive = false;
    };
  }, [path]);

  const name = path.split('/').pop() || path;
  const mime = preview?.mime || '';
  const isPdf = mime === 'application/pdf';
  const isFrame = isPdf || FRAME_MIME.includes(mime);
  const frameH = height && height >= 80 ? height : 420;
  // Android's system WebView has no built-in PDF viewer, so an inline <iframe>
  // to a PDF renders blank; fall back to the open/download card there (and on
  // any WebView load error) rather than showing an empty box.
  const androidPdf = isPdf && Platform.OS === 'android';

  const openExternally = () => void openLink(fileDownloadBrowserUrl(path)).catch(() => {});

  let body: ReactNode;
  if (error) {
    body = <Text style={styles.fileMsgErr}>Couldn’t load {name}: {error}</Text>;
  } else if (!preview) {
    body = <Text style={styles.fileMsg}>Loading {name}…</Text>;
  } else if (preview.kind === 'image') {
    body = (
      <Image
        source={{ uri: fileRawUrl(path), headers: authHeaders() }}
        style={[styles.mediaImg, { height: frameH }]}
        resizeMode="contain"
      />
    );
  } else if (preview.kind === 'video') {
    body = <VideoBlock uri={fileRawUrl(path)} headers={authHeaders()} height={frameH} title={title} />;
  } else if (isFrame && !androidPdf) {
    body = (
      <View style={[styles.fileFrame, { height: frameH }]}>
        <WebView
          source={{ uri: fileViewUrl(path), headers: authHeaders() }}
          style={styles.fileFrameWeb}
          originWhitelist={['*']}
          // A single self-contained doc: the Bearer header rides the top-level
          // request, so — unlike AppEmbed — no app-session cookie bootstrap is
          // needed. On a load failure, degrade to the open/download card.
          onError={() => setError('This file can’t be shown inline.')}
          startInLoadingState={false}
        />
      </View>
    );
  } else if (preview.kind === 'text' && (MARKDOWN_RE.test(path) || mime === 'text/markdown')) {
    body = (
      <ScrollView style={styles.fileScroll} contentContainerStyle={styles.fileScrollInner} nestedScrollEnabled>
        <Markdown text={preview.content} />
      </ScrollView>
    );
  } else if (preview.kind === 'text') {
    body = (
      <ScrollView style={styles.fileScroll} contentContainerStyle={styles.fileScrollInner} nestedScrollEnabled>
        <Text style={styles.fileCode}>{preview.content}</Text>
      </ScrollView>
    );
  } else {
    // binary (or an Android PDF) → an info card with an open/download action.
    body = (
      <View style={styles.fileFallback}>
        <Ionicons name="document-outline" size={32} color={colors.textFaint} />
        <Text style={styles.fileMsg}>
          {androidPdf ? 'PDFs open in your browser on Android.' : `${name} is a binary file.`}
        </Text>
        <Pressable onPress={openExternally} style={styles.fileOpenBtn}>
          <Ionicons name="open-outline" size={14} color={colors.accent} />
          <Text style={styles.fileOpenText}>Open / download</Text>
        </Pressable>
      </View>
    );
  }

  const truncated = preview?.kind === 'text' && preview.truncated;
  return (
    <View style={styles.embed}>
      <View style={styles.embedHead}>
        <Ionicons name="document-text-outline" size={12} color={colors.textMuted} />
        <Text style={styles.embedTitle} numberOfLines={1}>
          {title || name}
        </Text>
        <Pressable onPress={openExternally} hitSlop={8} style={({ pressed }) => pressed && { opacity: 0.6 }}>
          <Ionicons name="download-outline" size={15} color={colors.textMuted} />
        </Pressable>
      </View>
      {body}
      {truncated ? <Text style={styles.fileNote}>Preview truncated — open for the full file.</Text> : null}
    </View>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.bg },
  flex: { flex: 1 },
  newBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 3,
    backgroundColor: colors.accent,
    paddingHorizontal: space.md,
    paddingVertical: space.xs + 2,
    borderRadius: radius.md,
    ...chrome.primary,
  },
  newBtnText: { color: colors.accentText, fontWeight: '700', fontSize: font.size.sm },
  // Icon-only New on a 320pt phone — the same 34pt square as its neighbours.
  newBtnCompact: { width: 34, height: 34, paddingHorizontal: 0, paddingVertical: 0, justifyContent: 'center' },
  headerActions: { flexDirection: 'row', alignItems: 'center', gap: space.sm },
  gaugeStrip: {
    flexDirection: 'row',
    justifyContent: 'flex-end',
    paddingHorizontal: space.lg,
    paddingVertical: space.xs,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderBottomColor: colors.border,
    backgroundColor: colors.bgElevated,
  },
  chatsBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
    paddingHorizontal: space.md,
    height: 34,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.card,
    ...chrome.raised,
  },
  chatsBtnText: { color: colors.text, fontWeight: '600', fontSize: font.size.sm },
  // The header's chat-settings button — same footprint as the brief button.
  settingsBtn: {
    width: 34,
    height: 34,
    borderRadius: radius.md,
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.card,
    ...chrome.raised,
  },
  // Lit while replies are read aloud — the one setting worth a glance.
  settingsDot: {
    position: 'absolute',
    top: 5,
    right: 5,
    width: 6,
    height: 6,
    borderRadius: 3,
    backgroundColor: colors.accent,
  },
  // The Past chats button's count. Neutral, not accent: it is a count of
  // history, not something new waiting (that is the settings dot's colour).
  chatsBadge: {
    position: 'absolute',
    top: -6,
    right: -6,
    minWidth: 17,
    height: 17,
    paddingHorizontal: 4,
    borderRadius: round(9),
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.surface3,
    borderWidth: 1.5,
    borderColor: colors.bg,
  },
  chatsBadgeText: { color: colors.text, fontSize: 10, fontWeight: '700', lineHeight: 12 },
  // Chat settings sheet
  settingsBody: { paddingBottom: space.sm },
  settingsDivider: {
    height: 1,
    backgroundColor: colors.border,
    marginHorizontal: space.md,
    marginVertical: space.sm,
  },
  settingsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.sm,
    minHeight: 44,
    paddingHorizontal: space.lg,
  },
  settingsRowText: { flex: 1, color: colors.text, fontSize: font.size.md },
  dot: { width: 7, height: 7, borderRadius: 4 },
  // Past-chats sheet
  sheetScrim: { flex: 1, backgroundColor: 'rgba(0,0,0,0.5)' },
  sheet: {
    backgroundColor: colors.bgElevated,
    borderTopLeftRadius: radius.xl,
    borderTopRightRadius: radius.xl,
    borderTopWidth: 1,
    borderColor: colors.border,
    paddingTop: space.sm,
    maxHeight: '75%',
  },
  sheetGrip: {
    alignSelf: 'center',
    width: 36,
    height: 4,
    borderRadius: radius.pill,
    backgroundColor: colors.borderStrong,
    marginBottom: space.sm,
  },
  sheetHead: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: space.lg,
    paddingBottom: space.sm,
  },
  sheetTitle: { color: colors.text, fontSize: font.size.lg, fontWeight: '700' },
  sheetNew: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 3,
    backgroundColor: colors.accent,
    paddingHorizontal: space.md,
    paddingVertical: space.xs + 1,
    borderRadius: radius.md,
  },
  sheetList: { flexGrow: 0 },
  sheetListInner: { paddingHorizontal: space.md, paddingBottom: space.sm, gap: space.xs },
  chatRow: {
    flexDirection: 'row',
    alignItems: 'center',
    borderRadius: radius.md,
  },
  chatRowOn: { backgroundColor: colors.accentSoft },
  chatRowEditing: { paddingLeft: space.sm, paddingVertical: space.xs },
  chatRenameInput: {
    flex: 1,
    minWidth: 0,
    color: colors.text,
    fontSize: font.size.md,
    fontWeight: '500',
    backgroundColor: colors.surface2,
    borderWidth: 1,
    borderColor: colors.accent,
    borderRadius: radius.sm,
    paddingHorizontal: space.sm,
    paddingVertical: space.xs + 2,
    ...chrome.well,
  },
  chatRowMain: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.sm,
    paddingVertical: space.sm + 2,
    paddingHorizontal: space.sm,
    minWidth: 0,
  },
  chatRowBody: { flex: 1, minWidth: 0, gap: 2 },
  chatRowTitle: { color: colors.textMuted, fontSize: font.size.md, fontWeight: '500' },
  chatRowMetaRow: { flexDirection: 'row', alignItems: 'center', gap: 5 },
  chatRowMeta: { color: colors.textFaint, fontSize: font.size.xs, flexShrink: 1 },
  // The thread's mode (#683) — a badge, not a control: a thread's persona is
  // fixed at creation because its preamble is delivered once, on turn 1.
  chatRowMode: {
    color: colors.textMuted,
    fontSize: font.size.xs,
    paddingHorizontal: 5,
    paddingVertical: 1,
    borderRadius: radius.pill,
    backgroundColor: colors.accentSoft,
    overflow: 'hidden',
  },
  chatDel: {
    width: 40,
    height: 40,
    alignItems: 'center',
    justifyContent: 'center',
  },
  trashToggle: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: space.lg,
    paddingVertical: space.sm,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
  trashToggleText: {
    color: colors.textFaint,
    fontSize: font.size.xs,
    fontWeight: '700',
    textTransform: 'uppercase',
    letterSpacing: 0.4,
  },
  trashCount: {
    minWidth: 18,
    height: 18,
    borderRadius: round(9),
    paddingHorizontal: 5,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.surface2,
  },
  trashCountText: { color: colors.textMuted, fontSize: 10, fontWeight: '700' },
  trashList: { flexGrow: 0, maxHeight: 220 },
  trashEmpty: { color: colors.textFaint, fontSize: font.size.sm, paddingHorizontal: space.md, paddingVertical: space.sm },
  chatRowTitleDeleted: { textDecorationLine: 'line-through', color: colors.textFaint },
  restoreBtn: {
    paddingHorizontal: space.md,
    paddingVertical: 6,
    marginRight: space.sm,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
    ...chrome.raised,
  },
  restoreBtnText: { color: colors.textMuted, fontSize: font.size.xs, fontWeight: '600' },
  transcript: { padding: space.lg, gap: space.md },
  // "Show earlier messages" — head of a windowed transcript (#525).
  earlierBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    alignSelf: 'center',
    gap: 6,
    paddingVertical: 6,
    paddingHorizontal: 12,
    borderRadius: radius.pill,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.card,
    ...chrome.raised,
  },
  earlierText: { color: colors.textMuted, fontSize: font.size.xs, fontWeight: '600' },
  earlierCount: {
    color: colors.textFaint,
    fontSize: font.size.xs,
    paddingLeft: 6,
    marginLeft: 2,
    borderLeftWidth: 1,
    borderLeftColor: colors.border,
  },
  welcome: { paddingTop: space.xxl, gap: space.lg },
  suggests: { gap: space.sm, paddingHorizontal: space.lg },
  suggest: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    paddingHorizontal: space.md,
    paddingVertical: space.md,
    backgroundColor: colors.card,
  },
  suggestText: { color: colors.textMuted, fontSize: font.size.sm },
  userRow: { alignItems: 'flex-end' },
  // Per-message copy affordances (issue #351).
  msgCopy: { flexDirection: 'row', alignItems: 'center', gap: 4, paddingHorizontal: 6, paddingVertical: 3, marginTop: 2 },
  msgCopyText: { color: colors.textFaint, fontSize: font.size.xs, fontWeight: '600' },
  turnCopy: { marginLeft: 'auto', flexDirection: 'row', alignItems: 'center', gap: 4, paddingHorizontal: 6, paddingVertical: 2 },
  userBubble: {
    maxWidth: '86%',
    backgroundColor: colors.surface2,
    borderRadius: radius.lg,
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
  },
  userText: { color: colors.text, fontSize: font.size.md, lineHeight: 21 },
  agentRow: { gap: space.sm },
  agentHead: { flexDirection: 'row', alignItems: 'center', gap: 6 },
  agentName: { color: colors.text, fontWeight: '700', fontSize: font.size.sm },
  agentVia: { color: colors.textFaint, fontSize: font.size.xs },
  working: { color: colors.textFaint, fontSize: font.size.xs, fontStyle: 'italic' },
  choice: { gap: space.sm, marginTop: space.xs },
  choiceQ: { color: colors.text, fontSize: font.size.md, fontWeight: '600', lineHeight: 21 },
  choiceOpt: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: space.sm,
    minHeight: 44,
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    backgroundColor: colors.card,
  },
  choiceOptOn: { borderColor: colors.accent, backgroundColor: colors.accentSoft },
  choiceOptOff: { opacity: 0.55 },
  choiceNum: {
    width: 20,
    height: 20,
    borderRadius: round(10),
    textAlign: 'center',
    lineHeight: 20,
    fontSize: font.size.xs,
    fontWeight: '700',
    color: colors.textMuted,
    backgroundColor: colors.surface2,
    overflow: 'hidden',
  },
  choiceText: { flex: 1, color: colors.text, fontSize: font.size.md },
  choiceHint: { color: colors.textFaint, fontSize: font.size.xs, fontStyle: 'italic' },
  activity: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    backgroundColor: colors.card,
    overflow: 'hidden',
  },
  activityErr: { borderColor: colors.danger },
  activityHead: { flexDirection: 'row', alignItems: 'center', gap: 8, padding: space.sm },
  activityLabel: { flex: 1, color: colors.textMuted, fontSize: font.size.sm, fontWeight: '600' },
  activityDetail: {
    color: colors.textMuted,
    fontSize: font.size.xs,
    fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace',
    padding: space.sm,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
  activityHint: { color: colors.textFaint, fontWeight: '400' },
  // Expanded group: an indent rail so the nested runs read as children.
  activityGroupBody: {
    gap: space.xs,
    padding: space.sm,
    marginLeft: space.sm,
    borderTopWidth: 1,
    borderTopColor: colors.border,
    borderLeftWidth: 2,
    borderLeftColor: colors.border,
  },
  // One picker per row: the pickers are self-labelling, and stacking them
  // keeps each at a full touch height instead of competing for a rail.
  pickerRow: { paddingHorizontal: space.md, paddingBottom: space.xs },
  // Installed-but-unauthenticated agent (#702) — sits under the Agent picker
  // and explains why Send is off. Warning hue, not the error red: it is an
  // action the user can take in Settings, not a failure that already happened.
  agentNeedsKey: {
    paddingHorizontal: space.md,
    paddingBottom: space.xs,
    color: colors.warning,
    fontSize: font.size.sm,
  },
  composer: {
    flexDirection: 'row',
    alignItems: 'flex-end',
    gap: space.sm,
    paddingHorizontal: space.md,
    paddingTop: space.sm,
    borderTopWidth: 1,
    borderTopColor: colors.border,
    backgroundColor: colors.bgElevated,
  },
  input: {
    flex: 1,
    maxHeight: 120,
    color: colors.text,
    fontSize: font.size.md,
    backgroundColor: colors.surface2,
    borderRadius: radius.md,
    paddingHorizontal: space.md,
    paddingVertical: space.sm,
    ...chrome.well,
  },
  sendBtn: {
    width: 40,
    height: 40,
    borderRadius: radius.md,
    backgroundColor: colors.accent,
    alignItems: 'center',
    justifyContent: 'center',
    ...chrome.primary,
  },
  sendBtnOff: { opacity: 0.4 },
  stopBtn: { backgroundColor: colors.danger },
  attachBtn: {
    width: 40,
    height: 40,
    borderRadius: radius.md,
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.surface2,
    ...chrome.raised,
  },
  // Voice interface (issue #396): a hot mic is unmissable.
  micBtnOn: { borderColor: colors.danger, backgroundColor: colors.danger + '22' },
  attachStrip: {
    maxHeight: 72,
    borderTopWidth: 1,
    borderTopColor: colors.border,
    backgroundColor: colors.bgElevated,
  },
  attachStripInner: { gap: space.sm, padding: space.sm },
  attachThumb: {
    width: 56,
    height: 56,
    borderRadius: radius.sm,
    overflow: 'hidden',
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.surface2,
  },
  attachThumbErr: { borderColor: colors.danger },
  attachImg: { width: '100%', height: '100%' },
  attachDim: {
    position: 'absolute',
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    backgroundColor: 'rgba(0,0,0,0.4)',
  },
  attachX: {
    position: 'absolute',
    top: 2,
    right: 2,
    width: 16,
    height: 16,
    borderRadius: round(8),
    backgroundColor: 'rgba(0,0,0,0.6)',
    alignItems: 'center',
    justifyContent: 'center',
  },
  embed: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    overflow: 'hidden',
    backgroundColor: colors.card,
  },
  embedHead: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    paddingHorizontal: space.md,
    paddingVertical: 6,
    borderBottomWidth: 1,
    borderBottomColor: colors.border,
    backgroundColor: colors.surface2,
  },
  embedTitle: { flex: 1, color: colors.textMuted, fontSize: font.size.sm, fontWeight: '600' },
  mediaImg: {
    width: '100%',
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.md,
    backgroundColor: colors.surface2,
  },
  mediaCap: { marginTop: 4, color: colors.textFaint, fontSize: font.size.xs },
  // show_file blocks — reuse the embed frame chrome above, plus these bodies.
  fileFrame: { backgroundColor: '#fff' },
  fileFrameWeb: { flex: 1, backgroundColor: '#fff' },
  fileScroll: { maxHeight: 380, backgroundColor: colors.bg },
  fileScrollInner: { padding: space.md },
  fileCode: { color: colors.text, fontSize: font.size.xs, fontFamily: font.mono, lineHeight: 17 },
  fileMsg: { color: colors.textMuted, fontSize: font.size.sm, textAlign: 'center', padding: space.md },
  fileMsgErr: { color: colors.danger, fontSize: font.size.sm, padding: space.md },
  fileFallback: { alignItems: 'center', gap: space.sm, paddingVertical: space.xl },
  fileOpenBtn: { flexDirection: 'row', alignItems: 'center', gap: 5 },
  fileOpenText: { color: colors.accent, fontSize: font.size.sm, fontWeight: '600' },
  fileNote: {
    color: colors.textFaint,
    fontSize: font.size.xs,
    paddingHorizontal: space.md,
    paddingVertical: space.xs,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
});
