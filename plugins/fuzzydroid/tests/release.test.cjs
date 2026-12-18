// Copied from devdroid's core plugin (plugins/devdroid/tests/release.test.cjs,
// https://github.com/inbarajaldrin/devdroid) and adapted for fuzzydroid's tools/release.mjs, whose
// bump regenerates Codex manifests and whose check also requires release notes.
require('./support/environment.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {execFileSync} = require('node:child_process');

const REPO = path.resolve(__dirname, '../../..');
function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'fuzzydroid-version-'));
  t.after(() => fs.rmSync(root, {recursive:true, force:true}));
  fs.mkdirSync(path.join(root,'.claude-plugin'));
  fs.writeFileSync(path.join(root,'.claude-plugin/marketplace.json'),JSON.stringify({plugins:[{name:'one',source:'./plugins/one'},{name:'two',source:'./plugins/two'}]}));
  fs.writeFileSync(path.join(root,'VERSION'),'1.0.0\n');
  fs.writeFileSync(path.join(root,'CHANGELOG.md'),'# Changelog\n\n## 1.0.0\n\nFirst release.\n');
  for (const name of ['one','two']) for (const host of ['claude','codex']) {
    const dir=path.join(root,'plugins',name,`.${host}-plugin`);
    fs.mkdirSync(dir,{recursive:true});fs.writeFileSync(path.join(dir,'plugin.json'),JSON.stringify({name,version:'1.0.0',description:'keep me'}));
  }
  return root;
}
// Stands in for tools/sync_plugins.py: the Codex manifest copies the Claude one.
const sync=root=>{for(const name of ['one','two'])fs.copyFileSync(path.join(root,'plugins',name,'.claude-plugin/plugin.json'),path.join(root,'plugins',name,'.codex-plugin/plugin.json'));};
test('bump writes VERSION and every Claude manifest, regenerates Codex ones and keeps other fields, including prereleases',async t=>{
  const {bump,check}=await import('../../../tools/release.mjs');const root=fixture(t);let regenerated=0;
  assert.equal(bump(root,'1.1.0-test.1',{sync:r=>{regenerated++;sync(r);}}),'1.1.0-test.1');assert.equal(regenerated,1);
  for(const name of ['one','two'])for(const host of ['claude','codex'])assert.deepEqual(JSON.parse(fs.readFileSync(path.join(root,'plugins',name,`.${host}-plugin/plugin.json`))),{name,version:'1.1.0-test.1',description:'keep me'});
  assert.throws(()=>check(root),/No release notes for 1\.1\.0-test\.1/);
  fs.appendFileSync(path.join(root,'CHANGELOG.md'),'\n## 1.1.0-test.1\n\nTrial.\n');assert.equal(check(root),'1.1.0-test.1');
});
test('invalid semver and missing manifests refuse before changing files',async t=>{
  const {bump}=await import('../../../tools/release.mjs');const root=fixture(t);
  for(const version of ['v1.0.0','01.0.0','1.0','1.0.0-test.01','1.0.0\n'])assert.throws(()=>bump(root,version,{sync}));
  fs.unlinkSync(path.join(root,'plugins/two/.codex-plugin/plugin.json'));assert.throws(()=>bump(root,'1.1.0',{sync}));
  assert.equal(fs.readFileSync(path.join(root,'VERSION'),'utf8'),'1.0.0\n');
  assert.equal(JSON.parse(fs.readFileSync(path.join(root,'plugins/one/.claude-plugin/plugin.json'))).version,'1.0.0');
});
test('check fails on disagreement, a marketplace version or missing release notes',async t=>{
  const {check}=await import('../../../tools/release.mjs');const root=fixture(t);
  assert.equal(check(root),'1.0.0');
  fs.writeFileSync(path.join(root,'plugins/two/.codex-plugin/plugin.json'),JSON.stringify({name:'two',version:'0.9.0'}));assert.throws(()=>check(root),/two/);
  fs.writeFileSync(path.join(root,'plugins/two/.codex-plugin/plugin.json'),JSON.stringify({name:'two'}));assert.throws(()=>check(root),/is undefined; expected 1\.0\.0/);
  fs.writeFileSync(path.join(root,'plugins/two/.codex-plugin/plugin.json'),JSON.stringify({name:'two',version:'1.0.0'}));
  const marketplace=path.join(root,'.claude-plugin/marketplace.json'),data=JSON.parse(fs.readFileSync(marketplace));data.plugins[0].version='1.0.0';fs.writeFileSync(marketplace,JSON.stringify(data));assert.throws(()=>check(root),/marketplace/);
  delete data.plugins[0].version;fs.writeFileSync(marketplace,JSON.stringify(data));fs.writeFileSync(path.join(root,'CHANGELOG.md'),'# Changelog\n');assert.throws(()=>check(root),/No release notes/);
});
test('release notes extract the requested entry exactly, excluding other releases',async t=>{
  const {releaseNotes}=await import('../../../tools/release.mjs'),root=fixture(t);
  fs.writeFileSync(path.join(root,'CHANGELOG.md'),'# Changelog\n\n## 1.1.0 — 2026-12-03\n\nNew behavior.\n\n## 1.0.0 — 2026-12-02\n\nFirst release.\n');
  assert.equal(releaseNotes(root,'1.1.0'),'New behavior.');assert.equal(releaseNotes(root,'1.0.0'),'First release.');assert.throws(()=>releaseNotes(root,'0.9.0'),/release notes/i);
});
test('this repository passes its own release check, and bump regenerates its Codex manifests in sync',async t=>{
  const {check,bump}=await import('../../../tools/release.mjs');
  assert.equal(check(REPO),fs.readFileSync(path.join(REPO,'VERSION'),'utf8').trim());
  // Bump a copy of the repository's release files through the real generator.
  const root=fs.mkdtempSync(path.join(os.tmpdir(),'fuzzydroid-bump-'));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
  for(const entry of ['VERSION','CHANGELOG.md','.claude-plugin','.agents','tools/sync_plugins.py'])fs.cpSync(path.join(REPO,entry),path.join(root,entry),{recursive:true});
  // The plugins the catalog ships, not whatever folders a checkout holds (a stray .DS_Store or an ignored leftover).
  const plugins=JSON.parse(fs.readFileSync(path.join(REPO,'.claude-plugin','marketplace.json'),'utf8')).plugins.map(p=>path.basename(p.source));
  for(const name of plugins)for(const host of ['claude','codex'])fs.cpSync(path.join(REPO,'plugins',name,`.${host}-plugin`),path.join(root,'plugins',name,`.${host}-plugin`),{recursive:true});
  for(const name of plugins)if(fs.existsSync(path.join(REPO,'plugins',name,'.mcp.json')))fs.copyFileSync(path.join(REPO,'plugins',name,'.mcp.json'),path.join(root,'plugins',name,'.mcp.json'));
  for(const name of ['fusion','kicad','isaacsim','isaaclab'])fs.cpSync(path.join(REPO,'plugins',name,'lib'),path.join(root,'plugins',name,'lib'),{recursive:true,filter:file=>!/[\\/](\.venv|__pycache__|\.pytest_cache|\.ruff_cache)([\\/]|$)/.test(file)});
  const before=fs.readFileSync(path.join(root,'plugins/fusion/.claude-plugin/plugin.json'),'utf8');
  assert.equal(bump(root,'9.9.9'),'9.9.9');
  execFileSync(process.env.PYTHON||(process.platform==='win32'?'python':'python3'),[path.join(root,'tools/sync_plugins.py'),'--check'],{cwd:root});
  assert.equal(JSON.parse(fs.readFileSync(path.join(root,'plugins/fusion/.codex-plugin/plugin.json'))).version,'9.9.9');
  // Only the version line of a manifest changes.
  assert.equal(fs.readFileSync(path.join(root,'plugins/fusion/.claude-plugin/plugin.json'),'utf8'),before.replace(/"version": "[^"]*"/,'"version": "9.9.9"'));
  for(const name of ['fusion','kicad','isaacsim','isaaclab']){
    const lib=path.join(root,'plugins',name,'lib','fuzzydroid_'+name);
    assert.match(fs.readFileSync(path.join(lib,'pyproject.toml'),'utf8'),/^\[project\][^]*?^version = "9\.9\.9"$/m,name);
    assert.match(fs.readFileSync(path.join(lib,'fuzzydroid_'+name,'__init__.py'),'utf8'),/^__version__ = "9\.9\.9"$/m,name);
    assert.match(fs.readFileSync(path.join(lib,'uv.lock'),'utf8'),new RegExp('name = "fuzzydroid-'+name+'"\\nversion = "9\\.9\\.9"'),name);
  }
});
test('every runtime package carries VERSION, and setup records it through __version__',async t=>{
  const {bump,check}=await import('../../../tools/release.mjs');const root=fixture(t);
  const lib=path.join(root,'plugins/one/lib/fuzzydroid_one'),pkg=path.join(lib,'fuzzydroid_one');fs.mkdirSync(pkg,{recursive:true});
  fs.writeFileSync(path.join(lib,'pyproject.toml'),'[build-system]\nrequires = ["hatchling"]\n\n[project]\nname = "fuzzydroid-one"\nauthors = [\n  { name = "x" },\n]\nversion = "1.0.0"\n\n[tool.ruff]\ntarget-version = "py311"\n');
  fs.writeFileSync(path.join(pkg,'__init__.py'),'__version__ = "1.0.0"\nPLUGIN_VERSION = __version__\n');
  fs.writeFileSync(path.join(lib,'uv.lock'),'[[package]]\nname = "click"\nversion = "8.0.0"\n\n[[package]]\nname = "fuzzydroid-one"\nversion = "1.0.0"\nsource = { editable = "." }\n');
  assert.equal(check(root),'1.0.0');
  for(const [file,from,to,message]of [['pyproject.toml','version = "1.0.0"','version = "0.2.0"',/pyproject\.toml is 0\.2\.0; expected 1\.0\.0/],['fuzzydroid_one/__init__.py','__version__ = "1.0.0"','__version__ = "0.1.0"',/__init__\.py is 0\.1\.0/],['uv.lock','version = "1.0.0"','version = "0.9.0"',/uv\.lock is 0\.9\.0/],['fuzzydroid_one/__init__.py','PLUGIN_VERSION = __version__','PLUGIN_VERSION = "1.0.0"',/write PLUGIN_VERSION out/]]){
    const target=path.join(lib,file),original=fs.readFileSync(target,'utf8');fs.writeFileSync(target,original.replace(from,to));
    assert.throws(()=>check(root),message);fs.writeFileSync(target,original);
  }
  bump(root,'1.2.0',{sync});
  assert.match(fs.readFileSync(path.join(lib,'pyproject.toml'),'utf8'),/version = "1\.2\.0"\n\n\[tool\.ruff\]\ntarget-version = "py311"/);
  assert.match(fs.readFileSync(path.join(lib,'uv.lock'),'utf8'),/name = "click"\nversion = "8\.0\.0"[^]*name = "fuzzydroid-one"\nversion = "1\.2\.0"/);
  assert.equal(fs.readFileSync(path.join(pkg,'__init__.py'),'utf8'),'__version__ = "1.2.0"\nPLUGIN_VERSION = __version__\n');
});
test('a release tag must name VERSION',async t=>{
  const {check}=await import('../../../tools/release.mjs'),root=fixture(t);
  assert.equal(check(root,{tag:'v1.0.0'}),'1.0.0');
  for(const tag of ['v1.0.1','1.0.0','v1.0.0-rc.1'])assert.throws(()=>check(root,{tag}),new RegExp('Tag '+tag.replaceAll('.','\\.')+' does not match VERSION 1\\.0\\.0'));
  const cli=args=>require('node:child_process').spawnSync(process.execPath,[path.join(REPO,'tools/release.mjs'),...args],{encoding:'utf8'});
  const current=fs.readFileSync(path.join(REPO,'VERSION'),'utf8').trim();
  assert.equal(cli(['check','--tag','v'+current]).status,0);assert.equal(cli(['check','--tag','v0.0.0']).status,1);
});
