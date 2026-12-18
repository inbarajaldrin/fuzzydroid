// Copied from devdroid's core plugin (plugins/devdroid/tests/support/environment.cjs,
// https://github.com/inbarajaldrin/devdroid) and adapted for fuzzydroid: it makes its own
// throwaway home instead of devdroid's shared test-support folder.
//
// Core tests use only their own CLI fixtures and injected GitHub responses: the real Claude Code,
// Codex, gh and uv are replaced by programs that refuse to run, the home folder is a throwaway,
// and the network is closed except for localhost.
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const {execFileSync} = require('node:child_process');

if (!process.env.FUZZYDROID_CORE_TESTS) {
  process.env.FUZZYDROID_CORE_TESTS = '1';
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'fuzzydroid-core-tests-')));
  process.on('exit', () => fs.rmSync(root, {recursive: true, force: true}));
  process.env.FUZZYDROID_TEST_ROOT = root;
  process.env.HOME = path.join(root, 'home');
  fs.mkdirSync(process.env.HOME, {recursive: true});
  for (const key of ['GH_TOKEN', 'GITHUB_TOKEN', 'GH_CONFIG_DIR', 'FUZZYDROID_UPDATE_SOURCE', 'FUZZYDROID_UPDATE_CHANNEL', 'FUZZYDROID_UPDATE_REF', 'FUZZYDROID_NO_UPDATE_CHECK', 'XDG_CACHE_HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'CLAUDE_PLUGIN_ROOT', 'PLUGIN_ROOT', 'CODEX_THREAD_ID']) delete process.env[key];
  // Tests that exercise a plain git source run the real git against a local repository.
  try { process.env.FUZZYDROID_TEST_GIT = execFileSync(process.platform === 'win32' ? 'where' : 'which', ['git'], {encoding: 'utf8'}).split(/\r?\n/)[0]; } catch { /* git-backed tests skip */ }
  const bin = path.join(root, 'core-fixture-bin');
  fs.mkdirSync(bin, {recursive: true, mode: 0o700});
  for (const name of ['claude', 'codex', 'gh', 'uv', 'git', 'systemctl', 'launchctl', 'ssh', 'npm', 'curl', 'wget', 'osascript', 'open', 'xdg-open']) {
    fs.writeFileSync(path.join(bin, name), '#!/bin/sh\necho "No core fixture for ' + name + '" >&2\nexit 99\n', {mode: 0o700});
  }
  const quote = value => "'" + value.replaceAll("'", "'\\''") + "'";
  fs.writeFileSync(path.join(bin, 'node'), '#!/bin/sh\nexec ' + quote(process.execPath) + ' "$@"\n', {mode: 0o700});
  process.env.PATH = bin + path.delimiter + (process.env.PATH || '');
}
const preload = '--require=' + JSON.stringify(__filename);
if (!(process.env.NODE_OPTIONS || '').includes(preload)) process.env.NODE_OPTIONS = [process.env.NODE_OPTIONS, preload].filter(Boolean).join(' ');
globalThis.fetch = async () => {
  process.exitCode = 1;
  throw new Error('Core tests must inject a GitHub response');
};
const connect = net.Socket.prototype.connect;
net.Socket.prototype.connect = function(...args) {
  const normalized = Array.isArray(args[0]) ? args[0] : args;
  const options = normalized[0];
  const host = typeof options === 'object' ? options.host || options.hostname : typeof normalized[1] === 'string' ? normalized[1] : undefined;
  if (host && !['localhost', '127.0.0.1', '::1', '[::1]'].includes(host)) {
    process.exitCode = 1;
    throw new Error('External network is forbidden in core tests: ' + host);
  }
  return Reflect.apply(connect, this, args);
};
