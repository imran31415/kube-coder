import { apiGet, apiPost } from './client';

// The workspace-wide default agent (#958): what new chats and Builds start on.
// `default_assistant` is the user's own choice ('' = none, use the workspace
// default from the chart); `effective` is what is actually used.
export interface DefaultAssistantView {
  default_assistant: string;
  effective: string;
  workspace_default: string;
}

export const getDefaultAssistant = () =>
  apiGet<DefaultAssistantView>('/api/settings/default-assistant');

/** Pass '' to clear the choice back to the workspace default. */
export const setDefaultAssistant = (assistant: string) =>
  apiPost<DefaultAssistantView & { ok: true }>('/api/settings/default-assistant', { assistant });
