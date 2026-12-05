# Authenticate an agent in Chat

When an agent reports a missing or rejected credential, Chat shows an
**Authentication required** message. Select **Provider settings** to open the
workspace's authentication options. Expand the section named after your agent.
The original error remains available in the expandable error details.

Credentials belong to the workspace. Signing in on your laptop does not, by
itself, sign in the agent running inside the workspace.

| Agent | Authentication path |
| --- | --- |
| Claude Code | Use **Connect Claude account** in Provider settings and follow the sign-in flow, or save an **Anthropic API key** there. |
| Codex | Select **Open workspace terminal** and run `codex login` for ChatGPT sign-in. For API-key authentication, use `codex login --with-api-key`, which reads the key from standard input. The OpenAI field in Provider settings is for voice transcription, not Codex sign-in. |
| Antigravity | Save a **Gemini API key** in Provider settings, or use **Sign in with Google** there: open the link, sign in, and paste the code (or the address of the page you land on) back into Settings. A saved API key takes precedence over the Google sign-in. To disconnect Google, open the workspace terminal, run `agy` and type `/logout` — agy has no way to sign out from Settings. To stop using the key, remove it in Provider settings. |
| Ante CLI | Run `ante` in the workspace terminal to configure its provider. Save that provider's supported key in Provider settings, or follow the provider's sign-in options in Ante. Available options depend on the installed Ante version. |
| DeepSeek Harness | Save a **DeepSeek API key** in Provider settings. |
| OpenRouter | Save an **OpenRouter API key** in Provider settings. This agent uses OpenCode with OpenRouter. |
| DeepSeek | Save a **DeepSeek API key** in Provider settings. This agent uses OpenCode with DeepSeek. |
| OpenCode Zen | Save an **OpenCode Zen API key** in Provider settings. If its gateway was not enabled when the workspace started, ask the workspace administrator to enable it. |
| LibreFang | Opt-in: if it is not offered at all, ask the workspace administrator to set `assistant.librefang.enabled: true`. Once offered, configure the agent's provider in the workspace terminal and save its supported provider key in Provider settings. |
| Opensource GPU | This uses the workspace fallback endpoint. Ask the workspace administrator to configure authentication if that endpoint requires it. |

After setup, return to Chat, select **Use prompt again**, and send the message.
Claude's connection status refreshes when you return to the chat window.
Settings also lets you choose your **default agent**: the agent new chats,
Builds and first-time setup use. It is saved in the workspace and survives
reloads and restarts; a new workspace starts on Claude.
Ante can also show **Agent setup required** if its configured provider is
unavailable and its local fallback fails; check its provider configuration as
well as credentials.

An existing conversation keeps the agent it was created with. Select **New**
to choose a different agent. Where supported, the model picker can change the
model within the same agent while the conversation is idle; the next message
uses that model. Previous errors retain the conversation's actual agent label.
