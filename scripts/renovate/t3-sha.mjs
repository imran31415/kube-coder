#!/usr/bin/env node
// Re-pin T3 Code's per-arch tarball SHA-256 after a T3_VERSION bump.
//
// devlaptop/Dockerfile verifies each download against T3_SHA256_AMD64 /
// _ARM64, taken from GitHub's release API (`assets[].digest`). Renovate runs
// this as a postUpgradeTask (see renovate.json); run it by hand after a manual
// bump too:
//
//   node scripts/renovate/t3-sha.mjs [path/to/Dockerfile]
//
// Fails closed: any missing release, asset or digest exits non-zero and leaves
// the file untouched.
import { repinReleaseDigests } from './release-digests.mjs';

await repinReleaseDigests({
  label: 't3',
  file: process.argv[2] ?? 'devlaptop/Dockerfile',
  repo: 'pingdotgg/t3code',
  versionArg: 'T3_VERSION',
  tag: (v) => `v${v}`,
  pins: (v) => ({
    T3_SHA256_AMD64: `t3-${v}-linux-x64.tar.gz`,
    T3_SHA256_ARM64: `t3-${v}-linux-arm64.tar.gz`,
  }),
});
