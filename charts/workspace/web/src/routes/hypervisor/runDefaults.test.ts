import { describe, expect, it } from 'vitest';
import type { Project } from '../../api/projects';
import {
  ago,
  lastStartedChat,
  newChatPrefill,
  projectFolder,
  projectSetsModel,
  recentModels,
  recentProjects,
} from './runDefaults';

const OFFERED = ['default', 'opus', 'sonnet', 'haiku', 'fable'];

function project(id: string, extra: Partial<Project> = {}): Project {
  return {
    id, name: id, workdirs: [], repo: '', memory_namespace: '', status: 'active', north_star: '',
    last_seen_at: null, created_at: 1, updated_at: 1, ...extra,
  } as Project;
}

describe('recentModels', () => {
  it('returns the 3 most recently used models for this assistant, newest first', () => {
    const threads = [
      { assistant: 'claude', model: 'opus', updated_at: 50, created_at: 1 },
      { assistant: 'claude', model: 'default', updated_at: 90, created_at: 1 },
      { assistant: 'claude', model: 'opus', updated_at: 80, created_at: 1 },
      { assistant: 'codex', model: 'gpt-5', updated_at: 99, created_at: 1 },
      { assistant: 'claude', model: 'fable', updated_at: 70, created_at: 1 },
      { assistant: 'claude', model: 'sonnet', updated_at: 10, created_at: 1 },
    ];
    expect(recentModels(threads, 'claude', OFFERED, 'default')).toEqual(['default', 'opus', 'fable']);
  });

  it('tops up from the assistant list when there is little history', () => {
    expect(recentModels([], 'claude', OFFERED, '')).toEqual(['default', 'opus', 'sonnet']);
    const one = [{ assistant: 'claude', model: 'haiku', updated_at: 5, created_at: 1 }];
    expect(recentModels(one, 'claude', OFFERED, '')).toEqual(['haiku', 'default', 'opus']);
  });

  it('never drops the current model, and skips models the assistant no longer offers', () => {
    const threads = [
      { assistant: 'claude', model: 'retired-model', updated_at: 99, created_at: 1 },
      { assistant: 'claude', model: 'opus', updated_at: 90, created_at: 1 },
    ];
    expect(recentModels(threads, 'claude', OFFERED, 'haiku')).toEqual(['opus', 'default', 'haiku']);
  });

  it('returns nothing for an assistant with no model choice', () => {
    expect(recentModels([], 'ante', [], '')).toEqual([]);
  });
});

describe('recentProjects', () => {
  const projects = ['umi', 'kube-coder', 'sales', 'notes', 'docs', 'smush'].map((id) => project(id));
  const threads = [
    { project_id: 'umi', updated_at: 100, created_at: 1 },
    { project_id: 'sales', updated_at: 300, created_at: 1 },
    { project_id: 'umi', updated_at: 500, created_at: 1 },
    { project_id: 'gone', updated_at: 999, created_at: 1 }, // archived: skipped
    { project_id: '', updated_at: 800, created_at: 1 },
    { project_id: 'kube-coder', updated_at: 200, created_at: 1 },
  ];

  it('ranks projects by their latest chat and caps the list', () => {
    const rows = recentProjects(threads, projects, '', 4);
    expect(rows.map((r) => r.project.id)).toEqual(['umi', 'sales', 'kube-coder', 'notes']);
    expect(rows[0].lastAt).toBe(500);
    expect(rows[3].lastAt).toBeNull(); // topped up from the registry
  });

  it('keeps the current project visible even when it is not recent', () => {
    const rows = recentProjects(threads, projects, 'smush', 4);
    expect(rows.map((r) => r.project.id)).toEqual(['smush', 'umi', 'sales', 'kube-coder']);
  });

  it('is empty without projects', () => {
    expect(recentProjects(threads, [], 'umi')).toEqual([]);
  });
});

describe('lastStartedChat / newChatPrefill', () => {
  const projects = [project('umi'), project('kube-coder')];

  it('picks the chat created most recently, not the one touched most recently', () => {
    const t = lastStartedChat([
      { id: 'a', created_at: 10, updated_at: 999 },
      { id: 'b', created_at: 20, updated_at: 21 },
    ]);
    expect(t?.id).toBe('b');
    expect(lastStartedChat([])).toBeNull();
  });

  it('copies project and model from the last chat', () => {
    expect(
      newChatPrefill({ project_id: 'umi', model: 'opus', assistant: 'claude' }, projects, 'claude', OFFERED),
    ).toEqual({ project: 'umi', model: 'opus' });
  });

  it('copies "no project" too', () => {
    expect(
      newChatPrefill({ project_id: '', model: 'opus', assistant: 'claude' }, projects, 'claude', OFFERED).project,
    ).toBe('');
  });

  it('drops what cannot be honoured', () => {
    // archived project, a model the assistant dropped, a different agent
    expect(
      newChatPrefill({ project_id: 'gone', model: 'retired', assistant: 'claude' }, projects, 'claude', OFFERED),
    ).toEqual({ project: null, model: null });
    expect(
      newChatPrefill({ project_id: 'umi', model: 'opus', assistant: 'codex' }, projects, 'claude', OFFERED).model,
    ).toBeNull();
    expect(newChatPrefill(null, projects, 'claude', OFFERED)).toEqual({ project: null, model: null });
  });
});

describe('project helpers', () => {
  it('a saved project model beats "same as last chat"', () => {
    expect(projectSetsModel(project('umi', { default_model: 'opus' }))).toBe(true);
    expect(projectSetsModel(project('umi'))).toBe(false);
    expect(projectSetsModel(null)).toBe(false);
  });

  it('a project folder is its first workdir', () => {
    expect(projectFolder(project('umi', { workdirs: ['/home/dev/umi', '/home/dev/x'] }))).toBe('/home/dev/umi');
    expect(projectFolder(project('umi'))).toBe('');
    expect(projectFolder(null)).toBe('');
  });

  it('formats an age compactly', () => {
    const now = 1_800_000_000;
    expect(ago(null, now)).toBe('');
    expect(ago(now - 30, now)).toBe('now');
    expect(ago(now - 600, now)).toBe('10m');
    expect(ago(now - 7200, now)).toBe('2h');
    expect(ago(now - 86400 * 2, now)).toBe('2d');
    expect(ago(now - 86400 * 21, now)).toBe('3w');
  });
});
