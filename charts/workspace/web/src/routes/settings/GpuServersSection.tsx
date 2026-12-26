import { useEffect, useState } from 'preact/hooks';
import {
  listGpuServers,
  saveGpuServer,
  deleteGpuServer,
  setDefaultGpuServer,
  testGpuServer,
  type GpuProbeResult,
  type GpuServerEntry,
  type GpuServerInput,
} from '../../api/gpuServers';
import { Button } from '../../components/primitives/Button';
import { Input } from '../../components/primitives/Input';
import { Pill } from '../../components/primitives/Pill';
import { Icon } from '../../components/Icon';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { pushToast } from '../../store/ui';
import { writeClipboard } from '../../util/clipboard';

function formatVramGb(mb: number): string {
  return `${(mb / 1024).toFixed(mb >= 10240 ? 0 : 1)} GB`;
}

function probeSummary(probe: GpuProbeResult | null): { tone: 'success' | 'danger' | 'neutral'; label: string } {
  if (!probe) return { tone: 'neutral', label: 'untested' };
  if (!probe.ok) return { tone: 'danger', label: 'unreachable' };
  if (probe.gpus && probe.gpus.length > 0) {
    const g = probe.gpus[0];
    const countPrefix = probe.gpus.length > 1 ? `${probe.gpus.length}× ` : '';
    return {
      tone: 'success',
      label: `${countPrefix}${g.name} · ${formatVramGb(g.memory_total_mb)}`,
    };
  }
  if (probe.api_ok) {
    return { tone: 'success', label: 'API connected' };
  }
  return { tone: 'success', label: 'SSH connected' };
}

export function GpuServersSection() {
  const [servers, setServers] = useState<GpuServerEntry[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null);

  const [name, setName] = useState('');
  const [host, setHost] = useState('');
  const [port, setPort] = useState('22');
  const [username, setUsername] = useState('ubuntu');
  const [remoteWorkdir, setRemoteWorkdir] = useState('');
  const [sshKey, setSshKey] = useState('');
  const [apiBaseUrl, setApiBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [isDefault, setIsDefault] = useState(true);

  async function refresh() {
    try {
      const r = await listGpuServers();
      setServers(r.servers);
    } catch {
      // server unavailable — keep list null so the section still renders cleanly
    }
  }
  useEffect(() => { void refresh(); }, []);

  function resetForm() {
    setEditing(null);
    setName('');
    setHost('');
    setPort('22');
    setUsername('ubuntu');
    setRemoteWorkdir('');
    setSshKey('');
    setApiBaseUrl('');
    setApiKey('');
    setIsDefault(!servers || servers.length === 0);
  }

  function startEdit(s: GpuServerEntry) {
    setEditing(s.name);
    setName(s.name);
    setHost(s.host);
    setPort(String(s.port || 22));
    setUsername(s.username || 'ubuntu');
    setRemoteWorkdir(s.remote_workdir || '');
    setSshKey('');
    setApiBaseUrl(s.api_base_url || '');
    setApiKey('');
    setIsDefault(s.is_default);
  }

  async function onSave() {
    const cleanName = name.trim();
    const cleanHost = host.trim();
    const cleanUrl = apiBaseUrl.trim();
    if (!cleanName) {
      pushToast('Server name is required.', { kind: 'danger' });
      return;
    }
    if (!cleanHost && !cleanUrl) {
      pushToast('Provide an SSH host or an inference API URL.', { kind: 'danger' });
      return;
    }
    const portNum = parseInt(port.trim() || '22', 10);
    if (cleanHost && (Number.isNaN(portNum) || portNum < 1 || portNum > 65535)) {
      pushToast('SSH port must be between 1 and 65535.', { kind: 'danger' });
      return;
    }

    const payload: GpuServerInput = {
      name: cleanName,
      host: cleanHost,
      port: portNum,
      username: username.trim() || 'root',
      remote_workdir: remoteWorkdir.trim(),
      api_base_url: cleanUrl,
      is_default: isDefault,
    };
    if (sshKey.trim()) payload.ssh_key = sshKey;
    if (apiKey.trim()) payload.api_key = apiKey;

    setBusy('save');
    try {
      const r = await saveGpuServer(payload);
      setServers(r.servers);
      pushToast(editing ? `Updated GPU server "${cleanName}"` : `Saved GPU server "${cleanName}"`, {
        kind: 'success',
      });
      resetForm();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Save failed', { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function onTest(serverName: string) {
    setBusy(`test:${serverName}`);
    try {
      const r = await testGpuServer(serverName);
      setServers(r.servers);
      if (r.ok) {
        const summary = probeSummary(r.probe).label;
        const lat = r.probe.latency_ms != null ? ` (${r.probe.latency_ms} ms)` : '';
        pushToast(`Connected to ${serverName}: ${summary}${lat}`, { kind: 'success' });
      } else {
        pushToast(r.probe.error || `Connection test failed for ${serverName}`, { kind: 'danger' });
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Connection test failed', { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function onSetDefault(serverName: string) {
    setBusy(`default:${serverName}`);
    try {
      const r = await setDefaultGpuServer(serverName);
      setServers(r.servers);
      pushToast(`"${serverName}" is now the default GPU server (ssh kc-gpu).`, { kind: 'success' });
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Update failed', { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function onDelete(serverName: string) {
    setBusy(`delete:${serverName}`);
    setDeleteTarget(null);
    try {
      const r = await deleteGpuServer(serverName);
      setServers(r.servers);
      if (editing === serverName) resetForm();
      pushToast(`Removed GPU server "${serverName}"`, { kind: 'success' });
    } catch (err) {
      pushToast(err instanceof Error ? err.message : 'Delete failed', { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function copyCommand(alias: string) {
    const cmd = `ssh ${alias} nvidia-smi`;
    try {
      await writeClipboard(cmd);
      pushToast(`Copied "${cmd}"`, { kind: 'success' });
    } catch {
      pushToast(cmd, { kind: 'info' });
    }
  }

  return (
    <section class="settings-section">
      <h2 class="settings-section-title">Remote GPU servers</h2>
      <p class="settings-row-hint muted">
        Connect an external GPU server (RunPod, Lambda, Vast.ai, DigitalOcean GPU Droplet, or your
        own machine) for CUDA training, benchmarking, and inference testing. Profiles and write-only
        SSH keys are stored with <code>0600</code> permissions on your workspace PVC and automatically
        synced into <code>~/.ssh/config</code> (<code>ssh kc-gpu</code>) and{' '}
        <code>/home/dev/.claude-tasks/gpu.env</code> so terminals and agents can use the GPU immediately.
      </p>

      {servers && servers.length > 0 && (
        <div class="settings-subs">
          {servers.map((s) => {
            const status = probeSummary(s.last_probe);
            const isBusy = busy !== null && busy.endsWith(`:${s.name}`);
            return (
              <div class="settings-sub-row" key={s.name}>
                <div class="settings-sub-label">
                  <span class="settings-sub-name">{s.name}</span>
                  {s.is_default && (
                    <Pill tone="accent" mono>
                      default · kc-gpu
                    </Pill>
                  )}
                  <Pill tone={status.tone} mono>
                    {status.label}
                  </Pill>
                  {s.last_probe?.cuda_available && (
                    <Pill tone="success" mono>
                      CUDA ready
                    </Pill>
                  )}
                </div>

                <div class="settings-sub-control" style={{ gap: 'var(--size-2)', flexWrap: 'wrap' }}>
                  <Button
                    variant="secondary"
                    type="button"
                    disabled={isBusy}
                    onClick={() => onTest(s.name)}
                  >
                    <Icon name="play" size={14} />{' '}
                    {busy === `test:${s.name}` ? 'Probing…' : 'Test & probe'}
                  </Button>
                  {s.ssh_alias && (
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={isBusy}
                      onClick={() => copyCommand(s.ssh_alias)}
                    >
                      <Icon name="copy" size={14} /> ssh {s.ssh_alias}
                    </Button>
                  )}
                  {!s.is_default && (
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={isBusy}
                      onClick={() => onSetDefault(s.name)}
                    >
                      Set default
                    </Button>
                  )}
                  <Button
                    variant="secondary"
                    type="button"
                    disabled={isBusy}
                    onClick={() => startEdit(s)}
                  >
                    <Icon name="pencil" size={14} /> Edit
                  </Button>
                  <Button
                    variant="secondary"
                    type="button"
                    disabled={isBusy}
                    onClick={() => setDeleteTarget(s.name)}
                  >
                    <Icon name="trash" size={14} /> Remove
                  </Button>
                </div>

                <div class="settings-sub-note settings-radio-hint muted" style={{ fontFamily: 'var(--font-mono)' }}>
                  {s.host && (
                    <>
                      {s.username}@{s.host}:{s.port}
                      {s.has_ssh_key ? ' · SSH key stored' : ' · no SSH key'}
                      {s.remote_workdir ? ` · dir: ${s.remote_workdir}` : ''}
                    </>
                  )}
                  {s.host && s.api_base_url ? ' · ' : ''}
                  {s.api_base_url && (
                    <>
                      API: {s.api_base_url}
                      {s.has_api_key ? ` (key ${s.api_key_hint})` : ''}
                    </>
                  )}
                  {s.last_probe?.error && (
                    <div style={{ color: 'var(--tone-danger, #f87171)', marginTop: '4px' }}>
                      Last probe error: {s.last_probe.error}
                    </div>
                  )}
                  {s.last_probe?.ok && s.last_probe.gpus.length > 0 && (
                    <div style={{ marginTop: '4px' }}>
                      {s.last_probe.gpus
                        .map(
                          (g) =>
                            `${g.name} (${formatVramGb(g.memory_free_mb)} free / ${formatVramGb(g.memory_total_mb)}` +
                            `${g.driver ? `, driver ${g.driver}` : ''})`,
                        )
                        .join(' · ')}
                      {s.last_probe.latency_ms != null ? ` · ${s.last_probe.latency_ms}ms` : ''}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      <div class="settings-row">
        <div class="settings-row-label">
          {editing ? `Edit "${editing}"` : 'Add GPU server'}
          <div class="settings-radio-hint muted">
            Configure SSH access for running training scripts (<code>ssh kc-gpu</code>), an
            optional OpenAI-compatible inference endpoint (vLLM / Ollama / TGI), or both. Private
            keys and API tokens are stored write-only and never returned by the API.
          </div>
        </div>
        <div class="settings-row-control settings-row-control-stack" style={{ gap: 'var(--size-2)' }}>
          <Input
            fullWidth
            aria-label="GPU server name"
            value={name}
            disabled={editing !== null}
            placeholder="Name (e.g. runpod-l4, lambda-a100)"
            onInput={(e) => setName((e.target as HTMLInputElement).value)}
          />
          <div style={{ display: 'flex', gap: 'var(--size-2)', width: '100%' }}>
            <Input
              fullWidth
              aria-label="SSH host or IP"
              value={host}
              placeholder="SSH host or IP (e.g. 203.0.113.10)"
              onInput={(e) => setHost((e.target as HTMLInputElement).value)}
            />
            <Input
              aria-label="SSH port"
              value={port}
              style={{ width: '96px' }}
              placeholder="Port (22)"
              onInput={(e) => setPort((e.target as HTMLInputElement).value)}
            />
          </div>
          <div style={{ display: 'flex', gap: 'var(--size-2)', width: '100%' }}>
            <Input
              fullWidth
              aria-label="SSH username"
              value={username}
              placeholder="SSH username (e.g. ubuntu or root)"
              onInput={(e) => setUsername((e.target as HTMLInputElement).value)}
            />
            <Input
              fullWidth
              aria-label="Remote working directory"
              value={remoteWorkdir}
              placeholder="Remote workdir (optional, e.g. ~/workspace)"
              onInput={(e) => setRemoteWorkdir((e.target as HTMLInputElement).value)}
            />
          </div>
          <textarea
            class="kc-input"
            aria-label="SSH private key"
            rows={4}
            style={{ width: '100%', fontFamily: 'var(--font-mono)', fontSize: '12px' }}
            value={sshKey}
            placeholder={
              editing
                ? 'SSH private key (leave blank to keep stored key)'
                : 'SSH private key (optional — paste -----BEGIN OPENSSH PRIVATE KEY----- ...)'
            }
            onInput={(e) => setSshKey((e.target as HTMLTextAreaElement).value)}
          />
          <Input
            fullWidth
            aria-label="Inference API URL"
            value={apiBaseUrl}
            placeholder="Inference API URL (optional, e.g. https://gpu.example.com/v1)"
            onInput={(e) => setApiBaseUrl((e.target as HTMLInputElement).value)}
          />
          <Input
            fullWidth
            aria-label="Inference API key"
            type="password"
            value={apiKey}
            placeholder={
              editing
                ? 'Inference API key (leave blank to keep stored key)'
                : 'Inference API key (optional, stored write-only)'
            }
            onInput={(e) => setApiKey((e.target as HTMLInputElement).value)}
          />
          <label class="settings-radio" style={{ alignItems: 'center' }}>
            <input
              type="checkbox"
              checked={isDefault}
              onChange={(e) => setIsDefault((e.target as HTMLInputElement).checked)}
            />
            <span class="settings-radio-label">Set as default workspace GPU (<code>ssh kc-gpu</code>)</span>
          </label>
          <div style={{ display: 'flex', gap: 'var(--size-2)' }}>
            <Button
              variant="primary"
              type="button"
              disabled={busy === 'save' || !name.trim() || (!host.trim() && !apiBaseUrl.trim())}
              onClick={onSave}
            >
              <Icon name="plus" size={14} />{' '}
              {busy === 'save' ? 'Saving…' : editing ? 'Save changes' : 'Add GPU server'}
            </Button>
            {editing && (
              <Button variant="secondary" type="button" onClick={resetForm}>
                Cancel
              </Button>
            )}
          </div>
        </div>
      </div>

      <ConfirmDialog
        open={deleteTarget !== null}
        title={`Remove GPU server "${deleteTarget ?? ''}"?`}
        body="Removes the server profile, deletes its stored SSH private key from the workspace PVC, and updates ~/.ssh/config."
        confirmLabel="Remove"
        destructive
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (deleteTarget) void onDelete(deleteTarget);
        }}
      />
    </section>
  );
}
