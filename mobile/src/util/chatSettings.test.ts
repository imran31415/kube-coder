import { describe, expect, it } from 'vitest';
import {
  chatSettingsLabel,
  chatSettingsRows,
  chatSettingsShowsDot,
  compactChatHeader,
  pastChatsButton,
  type ChatSettingsInput,
} from './chatSettings';

const NEW_CHAT: ChatSettingsInput = {
  hasActiveId: false,
  hasThread: false,
  assistantCount: 2,
  projectCount: 3,
  threadProjectId: null,
  modelCount: 2,
  ctoComposing: false,
};

describe('chatSettingsRows', () => {
  it('offers every control for a new chat in a full workspace', () => {
    expect(chatSettingsRows(NEW_CHAT)).toEqual({
      agent: true,
      mode: true,
      project: true,
      model: true,
      folder: 'editable',
      sound: true,
    });
  });

  it('hides the agent picker when there is only one assistant', () => {
    expect(chatSettingsRows({ ...NEW_CHAT, assistantCount: 1 }).agent).toBe(false);
  });

  it('drops the creation-time pickers once a chat is open', () => {
    const rows = chatSettingsRows({ ...NEW_CHAT, hasActiveId: true, hasThread: true });
    expect(rows.agent).toBe(false);
    expect(rows.mode).toBe(false);
    // The folder stays visible, read-only, so the user can see which repo
    // the open chat targets (#636).
    expect(rows.folder).toBe('thread');
    // The model live-switches an open thread (#308).
    expect(rows.model).toBe(true);
  });

  it('keeps the agent picker off while a just-created chat has no record yet', () => {
    const rows = chatSettingsRows({ ...NEW_CHAT, hasActiveId: true, hasThread: false });
    expect(rows.agent).toBe(false);
    // Mode and Folder key on the thread record, exactly as the inline rows did.
    expect(rows.mode).toBe(true);
    expect(rows.folder).toBe('editable');
  });

  it('shows a CTO chat its project folder instead of the picker', () => {
    expect(chatSettingsRows({ ...NEW_CHAT, ctoComposing: true }).folder).toBe('cto');
  });

  it('hides the project picker in a workspace with no projects', () => {
    expect(chatSettingsRows({ ...NEW_CHAT, projectCount: 0 }).project).toBe(false);
  });

  it("still shows an open chat's project binding with no registry loaded", () => {
    expect(
      chatSettingsRows({ ...NEW_CHAT, hasActiveId: true, hasThread: true, projectCount: 0, threadProjectId: 'p1' }).project,
    ).toBe(true);
  });

  it('hides the model picker when the assistant offers no choice', () => {
    expect(chatSettingsRows({ ...NEW_CHAT, modelCount: 0 }).model).toBe(false);
  });

  it('no longer lists past chats — the header has its own button (#936)', () => {
    expect(chatSettingsRows(NEW_CHAT)).not.toHaveProperty('chats');
  });

  it('always offers the sound toggle', () => {
    expect(chatSettingsRows({ ...NEW_CHAT, modelCount: 0 }).sound).toBe(true);
  });
});

describe('chatSettingsLabel', () => {
  it('names the model and speech state', () => {
    expect(chatSettingsLabel({ model: 'opus', speakOn: true })).toBe(
      'Chat settings, model opus, speaking replies',
    );
  });

  it('omits the model when there is none', () => {
    expect(chatSettingsLabel({ speakOn: false })).toBe('Chat settings, replies muted');
  });
});

describe('chatSettingsShowsDot', () => {
  it('marks the button only while replies are spoken', () => {
    expect(chatSettingsShowsDot({ speakOn: true })).toBe(true);
    expect(chatSettingsShowsDot({ speakOn: false, model: 'opus' })).toBe(false);
  });
});

describe('pastChatsButton', () => {
  it('is hidden until there is a chat to list', () => {
    expect(pastChatsButton(0)).toBeNull();
  });

  it('labels the button with the count', () => {
    expect(pastChatsButton(1)).toEqual({ label: 'Past chats, 1', badge: '1' });
    expect(pastChatsButton(42)).toEqual({ label: 'Past chats, 42', badge: '42' });
  });

  it('caps the badge but keeps the real count in the label', () => {
    expect(pastChatsButton(99)?.badge).toBe('99');
    expect(pastChatsButton(150)).toEqual({ label: 'Past chats, 150', badge: '99+' });
  });
});

describe('compactChatHeader', () => {
  it('drops the New label on a 320pt phone only', () => {
    expect(compactChatHeader(320)).toBe(true);
    expect(compactChatHeader(359)).toBe(true);
    expect(compactChatHeader(360)).toBe(false);
    expect(compactChatHeader(390)).toBe(false);
    expect(compactChatHeader(1280)).toBe(false);
  });

  it('drops it on a 390pt phone too once Linked work adds a button (#1157)', () => {
    expect(compactChatHeader(390, 1)).toBe(true);
    expect(compactChatHeader(403, 1)).toBe(true);
    expect(compactChatHeader(404, 1)).toBe(false);
    expect(compactChatHeader(1280, 1)).toBe(false);
    expect(compactChatHeader(390, 0)).toBe(false);
  });
});
