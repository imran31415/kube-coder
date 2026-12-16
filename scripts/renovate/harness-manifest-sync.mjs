#!/usr/bin/env node
// Keep charts/workspace/harness_manifest.json in lockstep with the pinned
// agent-harness ARGs in devlaptop/Dockerfile (#1039).
//
// When Renovate (or a human) bumps a harness version ARG in devlaptop/Dockerfile,
// harness_install_test.py fails until harness_manifest.json carries the matching
// version AND its verified digest. This script updates the manifest from the
// Dockerfile's ARGs, fetching fresh integrity/SHA digests from upstream
// registries/manifests and failing closed on any missing or malformed digest:
//
//   node scripts/renovate/harness-manifest-sync.mjs [--check] [Dockerfile] [manifest.json]
//
// With --check, exits non-zero if the manifest is out of sync without writing.
import fs from 'node:fs';

const args = process.argv.slice(2);
const checkOnly = args.includes('--check');
const positional = args.filter((a) => a !== '--check');
const DOCKERFILE = positional[0] ?? 'devlaptop/Dockerfile';
const MANIFEST = positional[1] ?? 'charts/workspace/harness_manifest.json';

function parseDockerfileArgs(src) {
  const out = {};
  for (const m of src.matchAll(/^ARG (\w+)=(\S+)$/gm)) {
    out[m[1]] = m[2];
  }
  return out;
}

async function fetchJson(url, headers = {}) {
  const res = await fetch(url, {
    headers: { 'User-Agent': 'kube-coder-renovate', ...headers },
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status} fetching ${url}`);
  }
  return res.json();
}

async function fetchText(url, headers = {}) {
  const res = await fetch(url, {
    headers: { 'User-Agent': 'kube-coder-renovate', ...headers },
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status} fetching ${url}`);
  }
  return res.text();
}

async function npmIntegrity(pkg, version) {
  const url = `https://registry.npmjs.org/${encodeURIComponent(pkg).replace('%2F', '/')}/${encodeURIComponent(version)}`;
  const meta = await fetchJson(url);
  const integrity = meta?.dist?.integrity;
  if (typeof integrity !== 'string' || !/^sha(256|384|512)-[A-Za-z0-9+/]+=*$/.test(integrity)) {
    throw new Error(`${pkg}@${version}: missing or invalid dist.integrity (${integrity})`);
  }
  return integrity;
}

async function anteArtifacts(version) {
  const url = `https://download.ante.run/releases/${version}/manifest.json`;
  const data = await fetchJson(url);
  const map = { amd64: 'linux-x86_64', arm64: 'linux-arm64' };
  const out = {};
  for (const [arch, key] of Object.entries(map)) {
    const bin = data?.binaries?.[key];
    if (!bin?.url || !/^[a-f0-9]{64}$/.test(bin?.sha256 || '')) {
      throw new Error(`ante ${version}: missing url/sha256 for ${key}`);
    }
    out[arch] = { url: bin.url, sha256: bin.sha256 };
  }
  return out;
}

async function librefangArtifacts(version) {
  const map = { amd64: 'x86_64', arm64: 'aarch64' };
  const base = `https://github.com/librefang/librefang/releases/download/${version}`;
  const out = {};
  for (const [arch, lfArch] of Object.entries(map)) {
    const asset = `librefang-${lfArch}-unknown-linux-musl.tar.gz`;
    const sidecar = (await fetchText(`${base}/${asset}.sha256`)).trim();
    const sha256 = sidecar.split(/\s+/)[0];
    if (!/^[a-f0-9]{64}$/.test(sha256)) {
      throw new Error(`librefang ${version}: invalid sha256 sidecar for ${asset}: ${sidecar}`);
    }
    out[arch] = { url: `${base}/${asset}`, sha256 };
  }
  return out;
}

function agyArtifacts(dfArgs) {
  const v = dfArgs.AGY_VERSION;
  const b = dfArgs.AGY_BUILD;
  const amd64 = dfArgs.AGY_SHA512_AMD64;
  const arm64 = dfArgs.AGY_SHA512_ARM64;
  if (!v || !b || !/^[a-f0-9]{128}$/.test(amd64 || '') || !/^[a-f0-9]{128}$/.test(arm64 || '')) {
    throw new Error('agy: missing AGY_VERSION / AGY_BUILD / AGY_SHA512_{AMD64,ARM64} in Dockerfile');
  }
  return {
    version: v,
    artifacts: {
      amd64: {
        url: `https://storage.googleapis.com/antigravity-public/antigravity-cli/${v}-${b}/linux-x64/cli_linux_x64.tar.gz`,
        sha512: amd64,
      },
      arm64: {
        url: `https://storage.googleapis.com/antigravity-public/antigravity-cli/${v}-${b}/linux-arm/cli_linux_arm64.tar.gz`,
        sha512: arm64,
      },
    },
  };
}

function dshOverrides(dfArgs) {
  const overrides = {};
  if (dfArgs.DSH_OVERRIDE_UNDICI) overrides.undici = dfArgs.DSH_OVERRIDE_UNDICI;
  if (dfArgs.DSH_OVERRIDE_FFLATE) overrides.fflate = dfArgs.DSH_OVERRIDE_FFLATE;
  if (dfArgs.DSH_OVERRIDE_MCP_CLIENT) {
    overrides['@modelcontextprotocol/client'] = dfArgs.DSH_OVERRIDE_MCP_CLIENT;
  }
  return overrides;
}

async function main() {
  const dfArgs = parseDockerfileArgs(fs.readFileSync(DOCKERFILE, 'utf8'));
  const raw = fs.readFileSync(MANIFEST, 'utf8');
  const manifest = JSON.parse(raw);
  const h = manifest.harnesses;
  let changed = false;

  const npmPairs = [
    ['claude', 'CLAUDE_CODE_VERSION'],
    ['opencode', 'OPENCODE_VERSION'],
    ['codex', 'CODEX_VERSION'],
    ['dsh', 'DSH_VERSION'],
  ];

  for (const [id, arg] of npmPairs) {
    const nextVer = dfArgs[arg];
    if (!nextVer || !h[id]) continue;
    if (h[id].version !== nextVer) {
      const integrity = await npmIntegrity(h[id].package, nextVer);
      console.log(`harness-manifest-sync: ${id} ${h[id].version} -> ${nextVer}`);
      h[id].version = nextVer;
      h[id].integrity = integrity;
      changed = true;
    }
  }

  if (h.dsh) {
    const nextOverrides = dshOverrides(dfArgs);
    const curOverrides = h.dsh.overrides || {};
    if (JSON.stringify(curOverrides) !== JSON.stringify(nextOverrides)) {
      console.log(`harness-manifest-sync: dsh overrides -> ${JSON.stringify(nextOverrides)}`);
      if (Object.keys(nextOverrides).length > 0) {
        h.dsh.overrides = nextOverrides;
      } else {
        delete h.dsh.overrides;
      }
      changed = true;
    }
  }

  if (dfArgs.ANTE_VERSION && h.ante && h.ante.version !== dfArgs.ANTE_VERSION) {
    const artifacts = await anteArtifacts(dfArgs.ANTE_VERSION);
    console.log(`harness-manifest-sync: ante ${h.ante.version} -> ${dfArgs.ANTE_VERSION}`);
    h.ante.version = dfArgs.ANTE_VERSION;
    h.ante.artifacts = artifacts;
    changed = true;
  }

  if (dfArgs.LIBREFANG_VERSION && h.librefang && h.librefang.version !== dfArgs.LIBREFANG_VERSION) {
    const artifacts = await librefangArtifacts(dfArgs.LIBREFANG_VERSION);
    console.log(`harness-manifest-sync: librefang ${h.librefang.version} -> ${dfArgs.LIBREFANG_VERSION}`);
    h.librefang.version = dfArgs.LIBREFANG_VERSION;
    h.librefang.artifacts = artifacts;
    changed = true;
  }

  if (dfArgs.AGY_VERSION && h.agy) {
    const agy = agyArtifacts(dfArgs);
    if (
      h.agy.version !== agy.version ||
      JSON.stringify(h.agy.artifacts) !== JSON.stringify(agy.artifacts)
    ) {
      console.log(`harness-manifest-sync: agy ${h.agy.version} -> ${agy.version}`);
      h.agy.version = agy.version;
      h.agy.artifacts = agy.artifacts;
      changed = true;
    }
  }

  if (!changed) {
    console.log('harness-manifest-sync: harness_manifest.json is already in sync with devlaptop/Dockerfile');
    return;
  }

  if (checkOnly) {
    console.error('harness-manifest-sync: harness_manifest.json is out of sync; run `node scripts/renovate/harness-manifest-sync.mjs`');
    process.exit(1);
  }

  fs.writeFileSync(MANIFEST, `${JSON.stringify(manifest, null, 2)}\n`, 'utf8');
  console.log(`harness-manifest-sync: updated ${MANIFEST}`);
}

main().catch((err) => {
  console.error(`harness-manifest-sync: ${err.message}`);
  process.exit(1);
});
