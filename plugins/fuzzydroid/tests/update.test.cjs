// Adapted from devdroid's core plugin tests (plugins/devdroid/tests/update.test.cjs,
// https://github.com/inbarajaldrin/devdroid) for fuzzydroid's plugins, runtimes and rename.
require('./support/environment.cjs');
const test=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const path=require('node:path');
const {machine}=require('./support/fixture.cjs');

async function prepare(f,platform='darwin'){const {planUpdate}=await import('../scripts/update.mjs');return planUpdate({env:f.env,fetcher:f.fetcher,platform});}
const marker=(f,kind)=>fs.readFileSync(path.join(f.states[kind].venv_path,'marker'),'utf8');
const toml=(f,kind)=>fs.readFileSync(path.join(f.config,kind+'.toml'),'utf8');

test('preview has intervening notes and runtimes, makes no mutations; applying requires confirmation',async t=>{
  const f=machine(t),plan=await prepare(f);
  assert.match(plan.notes,/New update/);assert.doesNotMatch(plan.notes,/Old\./);assert.equal(plan.latest,'1.1.0');assert.equal(plan.installed,'1.0.0');
  assert.deepEqual(plan.runtimes,['fusion','kicad','isaacsim','isaaclab']);assert.deepEqual(plan.migrations,[]);
  assert.equal(plan.installedTag,true);assert.deepEqual(plan.installedOffers.claude,['fuzzydroid','fusion','kicad','isaacsim','isaaclab','robo-render','robo-docs']);
  assert.deepEqual(plan.runtimeVersions,{fusion:'1.0.0',kicad:'1.0.0',isaacsim:'1.0.0',isaaclab:'1.0.0'});
  assert.ok(f.calls().every(c=>c.args.includes('list')));assert.deepEqual(f.runtimeCalls(),[]);
  const {applyUpdate}=await import('../scripts/update.mjs');await assert.rejects(applyUpdate(plan,{env:f.env,platform:'darwin'}),/confirm/i);assert.equal(marker(f,'fusion'),'venv 1.0.0');
});
test('success pins and updates both hosts, then upgrades each runtime with the new plugin code and checks it',async t=>{
  const f=machine(t),plan=await prepare(f),{applyUpdate}=await import('../scripts/update.mjs');
  // The saved notice of this release, which the update makes stale.
  const notice=path.join(f.env.XDG_CACHE_HOME,'fuzzydroid/update.json');f.put(notice,{key:'k',checkedAt:Date.now(),result:{installed:'1.0.0',latest:'1.1.0',update_available:true}});
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);assert.match(result.message,/all good on v1.1.0/);
  assert.equal(fs.existsSync(notice),false,'the saved notice is gone');
  const calls=f.calls();
  assert.ok(calls.some(c=>c.bin==='claude'&&c.args.join(' ')==='plugin marketplace add example/market#v1.1.0'));
  assert.match(fs.readFileSync(path.join(f.env.CODEX_HOME,'config.toml'),'utf8'),/\[marketplaces\.fuzzydroid\]\nref = "v1\.1\.0"\nsource_type = "git"\nsource = "https:\/\/github\.com\/example\/market\.git"/);
  assert.ok(calls.some(c=>c.bin==='codex'&&c.args.join(' ')==='plugin marketplace upgrade fuzzydroid'));
  for(const name of ['fuzzydroid','fusion','kicad','isaacsim','isaaclab','robo-render','robo-docs'])assert.ok(calls.some(c=>c.bin==='claude'&&c.args[1]==='update'&&c.args[2]===name+'@fuzzydroid'),name);
  assert.ok(calls.some(c=>c.bin==='codex'&&c.args[1]==='add'&&c.args[2]==='robo-docs@fuzzydroid'));
  assert.ok(!calls.some(c=>c.args.includes('other@elsewhere')));
  // Every runtime was set up from the updated (v1.1.0) plugin folder, then its doctor ran there.
  const runtime=f.runtimeCalls();
  for(const kind of ['fusion','kicad','isaacsim','isaaclab']){
    const steps=runtime.filter(c=>c.kind===kind);
    assert.deepEqual(steps.map(c=>[c.action,c.version]),[['setup','1.1.0'],['doctor','1.1.0']],kind);
    assert.equal(steps[0].root,path.join(f.home,'claude-cache',kind,'1.1.0'));assert.equal(steps[0].env,steps[0].root);
    assert.equal(marker(f,kind),'venv 1.1.0');
  }
  assert.equal(fs.readFileSync(path.join(f.states.fusion.addin_path,'fusion_bridge.py'),'utf8'),'# 1.1.0\n');
  assert.equal(fs.readFileSync(f.states.kicad.loader_path,'utf8'),'loader 1.1.0');
  // Runtime choices recorded at first setup are passed back to the new setup.
  const uv=f.calls().filter(c=>c.bin==='uv');
  const kicad=uv.find(c=>c.args.includes('setup')).args;
  // KiCad's setup finds kicad-cli itself, starting from the one it recorded.
  assert.deepEqual(kicad.slice(kicad.indexOf('--plugin-root')),['--plugin-root',path.join(f.home,'claude-cache/kicad/1.1.0'),'--plugin-dir',path.dirname(f.states.kicad.loader_path)]);
  const isaacsim=uv.find(c=>c.args.includes('fuzzydroid_isaacsim.setup')).args.join(' ');
  assert.match(isaacsim,/--variant pip --isaac-python .*--isaac-root .*--kit-config .*--mcp-port 9009 --ros --ros-distro humble --rmw rmw_cyclonedds_cpp --ros-domain-id 0 --ros-localhost-only 1$/);
  assert.match(uv.find(c=>c.args.includes('fuzzydroid_isaaclab.setup')).args.join(' '),/--variant source --lab-root \S+IsaacLab --mcp-port 9010$/);
  // Checks that need Fusion or KiCad running are reported, not failed.
  const fusion=result.runtimes.find(r=>r.plugin==='fusion');assert.deepEqual(fusion.health.ignored.map(r=>r.name),['bridge']);
  assert.deepEqual(result.runtimes.find(r=>r.plugin==='kicad').health.ignored.map(r=>r.name),['ipc','native']);
  // Neither app runs, so neither needs a restart.
  assert.deepEqual(result.notes,[]);assert.deepEqual(result.pending,[]);
  assert.deepEqual(result.skipped,[]);assert.match(result.reload,/reload-plugins/);
  const receipt=JSON.parse(fs.readFileSync(path.join(result.backup,'receipt.json'),'utf8'));assert.deepEqual(receipt.backups.map(b=>b.kind),['fusion','kicad','isaacsim','isaaclab']);
  assert.equal(JSON.parse(fs.readFileSync(path.join(f.env.XDG_CACHE_HOME,'fuzzydroid/last-update.json'),'utf8')).ok,true);
  assert.match(fs.readFileSync(path.join(f.env.CODEX_HOME,'config.toml'),'utf8'),/^# keep this comment\n\[plugins\."robo-docs@fuzzydroid"\]\nenabled = false\n/);
});
test('robodocs becomes robo-docs in both apps, keeping scope and the disabled choice',async t=>{
  const {planUpdate,applyUpdate}=await import('../scripts/update.mjs');
  for(const [scope,enabled]of [['user',false],['project',true],['local',false]]){
    const f=machine(t,{legacyRename:true,runtimes:[],scope,renamedEnabled:enabled});
    const plan=await planUpdate({env:f.env,fetcher:f.fetcher,platform:'darwin'});
    assert.match(plan.notes,/robodocs is now robo-docs/);assert.deepEqual(plan.migrations.map(m=>[m.host,m.from,m.to,m.scope]),[['claude','robodocs','robo-docs',scope],['codex','robodocs','robo-docs',undefined]]);
    const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);
    const claude=JSON.parse(fs.readFileSync(path.join(f.home,'claude-list.json'))),codex=JSON.parse(fs.readFileSync(path.join(f.home,'codex-list.json'))).installed;
    for(const rows of [claude,codex])assert.ok(!rows.some(r=>(r.id||r.pluginId)==='robodocs@fuzzydroid'));
    assert.deepEqual(claude.filter(r=>r.id==='robo-docs@fuzzydroid').map(r=>[r.scope,r.enabled,r.version]),[[scope,enabled,'1.1.0']]);
    if(scope!=='user')assert.equal(f.calls().find(c=>c.bin==='claude'&&c.args[1]==='install').cwd,fs.realpathSync(path.join(f.home,'project')));
    // Codex no longer lists robodocs; the updater found it by its settings table and removed it.
    assert.match(fs.readFileSync(path.join(f.env.CODEX_HOME,'config.toml'),'utf8'),new RegExp('\\[plugins\\."robo-docs@fuzzydroid"\\]\\s+enabled = '+enabled));
    assert.doesNotMatch(fs.readFileSync(path.join(f.env.CODEX_HOME,'config.toml'),'utf8'),/robodocs/);assert.equal(fs.existsSync(path.join(f.env.CODEX_HOME,'plugins/cache/fuzzydroid/robodocs')),false);
    assert.ok(!f.calls().some(c=>c.args[1]==='update'&&c.args[2]==='robodocs@fuzzydroid'));
    assert.ok(result.completed.includes('claude:removed robodocs@fuzzydroid')&&result.completed.includes('codex:removed robodocs@fuzzydroid'));
    const again=await planUpdate({env:f.env,fetcher:f.fetcher,platform:'darwin'});assert.deepEqual(again.migrations,[]);
  }
});
test('a missing or stale replacement leaves robodocs installed; a retry completes it',async t=>{
  const {applyUpdate}=await import('../scripts/update.mjs');
  for(const [app,fail]of [['claude','FAIL_AT'],['claude','STALE_RENAME'],['codex','FAIL_AT']]){
    const f=machine(t,{legacyRename:true,runtimes:[]});f.env[fail]=fail==='FAIL_AT'?'rename-install':'1';f.env.FAIL_APP=app;
    const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,false);
    const rows=JSON.parse(fs.readFileSync(path.join(f.home,app+'-list.json')));
    assert.ok((app==='claude'?rows:rows.installed).some(r=>(r.id||r.pluginId)==='robodocs@fuzzydroid'));
    assert.ok(!f.calls().some(c=>c.bin===app&&['uninstall','remove'].includes(c.args[1])&&c.args[2]==='robodocs@fuzzydroid'));
    if(fail==='FAIL_AT'){delete f.env.FAIL_AT;const retry=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(retry.ok,true,retry.error);}
  }
});
test('a failed health check restores every upgraded runtime and rechecks it with the previous code',async t=>{
  const f=machine(t),plan=await prepare(f),{applyUpdate}=await import('../scripts/update.mjs');f.env.FAIL_DOCTOR='isaacsim';
  const before=Object.fromEntries(['fusion','kicad','isaacsim','isaaclab'].map(k=>[k,toml(f,k)]));
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.match(result.error,/isaacsim is unhealthy after its upgrade: venv: python not found/);assert.equal(result.rolledBack,true,JSON.stringify(result.rollbackErrors));
  for(const kind of ['fusion','kicad','isaacsim'])assert.equal(marker(f,kind),'venv 1.0.0',kind);
  for(const kind of ['fusion','kicad','isaacsim'])assert.equal(toml(f,kind),before[kind],kind);
  // isaaclab comes after isaacsim, so it was never touched.
  assert.equal(marker(f,'isaaclab'),'venv 1.0.0');assert.ok(!f.runtimeCalls().some(c=>c.kind==='isaaclab'));
  assert.equal(fs.readFileSync(path.join(f.states.fusion.addin_path,'fusion_bridge.py'),'utf8'),'# 1.0.0\n');
  assert.equal(fs.readFileSync(f.list,'utf8'),'{"loadedScripts":["listed by 1.0.0"]}');
  assert.equal(fs.readFileSync(f.states.kicad.loader_path,'utf8'),'loader 1.0.0');
  assert.equal(fs.readFileSync(f.states.isaacsim.kit_config,'utf8'),'{"persistent":{"exts":"1.0.0"}}');
  assert.deepEqual(result.rechecked.map(r=>[r.plugin,r.checked,r.ok]),[['isaacsim',true,true],['kicad',true,true],['fusion',true,true]]);
  assert.deepEqual(f.runtimeCalls().filter(c=>c.action==='doctor').slice(-3).map(c=>[c.kind,c.version]),[['isaacsim','1.0.0'],['kicad','1.0.0'],['fusion','1.0.0']]);
  assert.match(result.recovery,/example\/market#v1\.0\.0/);assert.ok(fs.existsSync(path.join(result.backup,'receipt.json')));
  assert.equal(JSON.parse(fs.readFileSync(path.join(f.env.XDG_CACHE_HOME,'fuzzydroid/last-update.json'),'utf8')).ok,false);
});
test('a failed setup rolls back too, and the lock is released for a retry',async t=>{
  const f=machine(t),{applyUpdate}=await import('../scripts/update.mjs');f.env.FAIL_SETUP='kicad';
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.match(result.error,/kicad setup failed \(exit 1\): kicad setup exploded/);assert.equal(result.rolledBack,true);
  assert.equal(marker(f,'fusion'),'venv 1.0.0');assert.equal(fs.existsSync(path.join(f.env.XDG_CACHE_HOME,'fuzzydroid/update.lock')),false);
  delete f.env.FAIL_SETUP;
  const retry=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(retry.ok,true,retry.error);assert.equal(marker(f,'kicad'),'venv 1.1.0');
});
test('plugin update failure leaves runtimes untouched and reports recovery',async t=>{
  const f=machine(t),plan=await prepare(f),{applyUpdate}=await import('../scripts/update.mjs');f.env.FAIL_AT='plugin';
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.deepEqual(f.runtimeCalls(),[]);assert.equal(result.backup,undefined);assert.match(result.recovery,/v1.0.0/);
});
test('absent runtimes are skipped without installing them; robo-render and robo-docs need none',async t=>{
  const f=machine(t,{runtimes:[],uv:false}),plan=await prepare(f),{applyUpdate}=await import('../scripts/update.mjs');
  assert.deepEqual(plan.runtimes,[]);
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);
  assert.deepEqual(result.skipped,['fusion runtime not installed','kicad runtime not installed','isaacsim runtime not installed','isaaclab runtime not installed']);
  assert.ok(!f.calls().some(c=>c.bin==='uv'));assert.equal(fs.existsSync(path.join(f.home,'.local/share/fuzzydroid')),false);
});
test('a runtime whose plugin is not installed is left unchanged; upgrades without uv refuse before any change',async t=>{
  const f=machine(t,{runtimes:['fusion','kicad'],plugins:['fuzzydroid','fusion','robo-render']}),{applyUpdate}=await import('../scripts/update.mjs');
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);
  assert.ok(result.skipped.includes('kicad runtime left unchanged: the kicad plugin is not installed'));assert.equal(marker(f,'kicad'),'venv 1.0.0');assert.equal(marker(f,'fusion'),'venv 1.1.0');
  const g=machine(t,{runtimes:['fusion'],uv:false});
  const refused=await applyUpdate(await prepare(g),{env:g.env,confirmed:true,platform:'darwin'});
  assert.equal(refused.ok,false);assert.match(refused.error,/needs uv on PATH/);assert.ok(!g.calls().some(c=>c.args[1]==='update'||c.args[2]==='marketplace'));
});
test('an explicit branch and a plain git source are kept through planning and provider refresh',async t=>{
  const f=machine(t,{runtimes:[]}),{planUpdate,applyUpdate}=await import('../scripts/update.mjs');f.env.FUZZYDROID_UPDATE_CHANNEL='prerelease';f.env.FUZZYDROID_UPDATE_REF='test-release';
  const plan=await planUpdate({env:f.env,platform:'darwin',fetcher:async url=>({ok:true,json:async()=>({content:Buffer.from(url.includes('CHANGELOG')?'## 1.1.0\n\nPreview.':'{"version":"1.1.0"}').toString('base64')})})});
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);
  assert.ok(f.calls().some(c=>c.bin==='claude'&&c.args.includes('example/market#test-release')));assert.match(fs.readFileSync(path.join(f.env.CODEX_HOME,'config.toml'),'utf8'),/ref = "test-release"/);
  const {applyUpdate:apply}=await import('../scripts/update.mjs'),g=machine(t,{runtimes:[]}),url='http://127.0.0.1:1/fuzzydroid.git';
  g.put(path.join(g.env.CLAUDE_CONFIG_DIR,'plugins/known_marketplaces.json'),{fuzzydroid:{source:{source:'git',url},installLocation:path.join(g.home,'marketplace')}});g.env.FIXTURE_SOURCE_URL=url;
  const plain=await prepare(g);assert.deepEqual([plain.repo,plain.ref,plain.latest],[url,'v1.1.0','1.1.0']);assert.match(plain.notes,/From git/);
  assert.equal((await apply(plain,{env:g.env,confirmed:true,platform:'darwin'})).ok,true);
  assert.ok(g.calls().some(c=>c.bin==='claude'&&c.args.join(' ')==='plugin marketplace add '+url+'#v1.1.0'));assert.match(fs.readFileSync(path.join(g.env.CODEX_HOME,'config.toml'),'utf8'),new RegExp('ref = "v1\\.1\\.0"\nsource_type = "git"\nsource = "'+url.replace(/[.]/g,'\\.')+'"'));
});
test('a marketplace declared in Claude settings and Codex config is moved to the reviewed tag in place',async t=>{
  const f=machine(t,{runtimes:[]}),{applyUpdate}=await import('../scripts/update.mjs'),url='http://127.0.0.1:1/fuzzydroid.git';
  const settings=path.join(f.env.CLAUDE_CONFIG_DIR,'settings.json'),config=path.join(f.env.CODEX_HOME,'config.toml');
  f.put(settings,JSON.stringify({enabledPlugins:{'fusion@fuzzydroid':true},extraKnownMarketplaces:{fuzzydroid:{source:{source:'git',url,ref:'v1.0.0'}},other:{source:{source:'github',repo:'a/b'}}}},null,2));
  f.put(path.join(f.env.CLAUDE_CONFIG_DIR,'plugins/known_marketplaces.json'),{fuzzydroid:{source:{source:'git',url,ref:'v1.0.0'},installLocation:path.join(f.home,'marketplace')}});
  fs.writeFileSync(config,'[marketplaces.fuzzydroid] # pinned\nsource_type = "git"\nsource = "'+url+'"\nref = "v1.0.0"\n\n'+fs.readFileSync(config,'utf8').replace(/\n\[marketplaces\.fuzzydroid\][^[]*$/,''));
  f.env.FIXTURE_SOURCE_URL=url;
  const plan={...(await prepare(f)),ref:'v1.1.0'};assert.equal(plan.repo,url);
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);
  const after=JSON.parse(fs.readFileSync(settings,'utf8'));
  assert.deepEqual(after.extraKnownMarketplaces,{fuzzydroid:{source:{source:'git',url,ref:'v1.1.0'}},other:{source:{source:'github',repo:'a/b'}}});assert.deepEqual(after.enabledPlugins,{'fusion@fuzzydroid':true});
  assert.ok(f.calls().some(c=>c.bin==='claude'&&c.args.join(' ')==='plugin marketplace add '+url+'#v1.1.0'));
  assert.match(fs.readFileSync(config,'utf8'),new RegExp('^\\[marketplaces\\.fuzzydroid\\] # pinned\\nsource_type = "git"\\nsource = "'+url.replace(/[.]/g,'\\.')+'"\\nref = "v1\\.1\\.0"\\n'));
  assert.ok(!f.calls().some(c=>c.bin==='codex'&&c.args[2]==='add'));assert.ok(f.calls().some(c=>c.bin==='codex'&&c.args.join(' ')==='plugin marketplace upgrade fuzzydroid'));
  assert.match(result.message,/all good/);
});
test('a refused marketplace registration puts the Claude declaration back and changes no plugin',async t=>{
  const f=machine(t,{runtimes:[]}),{applyUpdate}=await import('../scripts/update.mjs');
  const settings=path.join(f.env.CLAUDE_CONFIG_DIR,'settings.json'),original=JSON.stringify({extraKnownMarketplaces:{fuzzydroid:{source:{source:'github',repo:'example/market'}}}});
  f.put(settings,original);f.env.FAIL_AT='claude-pin';
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.match(result.error,/marketplace add failed/);assert.equal(fs.readFileSync(settings,'utf8'),original);
  assert.ok(!f.calls().some(c=>c.args[1]==='update'));assert.match(result.recovery,/extraKnownMarketplaces\.fuzzydroid\.source\.ref/);
  const {setTomlKeys}=await import('../scripts/update.mjs');
  assert.equal(setTomlKeys('a = 1\n[marketplaces."fuzzydroid"]\nsource = "x"\n[next]\nref = "keep"\n','marketplaces.fuzzydroid',{ref:'v2',source:'y'}),'a = 1\n[marketplaces."fuzzydroid"]\nref = "v2"\nsource = "y"\n[next]\nref = "keep"\n');
});
test('private source override is previewed and used by both hosts; token stays out of disk and argv',async t=>{
  const f=machine(t,{runtimes:[]}),{planUpdate,applyUpdate}=await import('../scripts/update.mjs');const token='private-fixture-secret';f.env.GH_TOKEN=token;f.env.FUZZYDROID_UPDATE_SOURCE='example/private-trial';f.env.FUZZYDROID_UPDATE_CHANNEL='prerelease';
  const plan=await planUpdate({env:f.env,platform:'darwin',fetcher:async(url,options)=>{assert.match(url,/example\/private-trial/);assert.equal(options.headers.Authorization,'Bearer '+token);return {ok:true,json:async()=>url.includes('releases?')?[{tag_name:'v1.1.0',body:'Trial'}]:{content:Buffer.from('## 1.1.0\n\nTrial.').toString('base64')}};}});
  assert.equal(plan.repo,'example/private-trial');assert.ok(!JSON.stringify(plan).includes(token));const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true);assert.ok(!JSON.stringify(result).includes(token));assert.ok(!JSON.stringify(f.calls()).includes(token));assert.ok(!fs.readFileSync(path.join(f.env.XDG_CACHE_HOME,'fuzzydroid/last-update.json'),'utf8').includes(token));assert.ok(f.calls().some(c=>c.args.includes('example/private-trial#v1.1.0')));
});
test('a stale, altered or older plan is refused before any change',async t=>{
  const f=machine(t,{runtimes:[]}),plan=await prepare(f),{applyUpdate}=await import('../scripts/update.mjs');
  await assert.rejects(applyUpdate({...plan,createdAt:Date.now()-3600001},{env:f.env,confirmed:true,platform:'darwin'}),/over an hour old/);
  await assert.rejects(applyUpdate({...plan,latest:'0.9.0'},{env:f.env,confirmed:true,platform:'darwin'}),/older/);
  await assert.rejects(applyUpdate({...plan,repo:'--upload-pack=evil'},{env:f.env,confirmed:true,platform:'darwin'}),/Invalid update plan/);
  const changed=await applyUpdate({...plan,providers:plan.providers.map(p=>({...p,plugins:p.plugins.slice(1)}))},{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(changed.ok,false);assert.match(changed.error,/changed since the preview/);
  assert.ok(f.calls().every(c=>c.args.includes('list')));
});
test('installs recorded as 0.1.0, 0.2.0, a commit or no version are older than 0.3.0, and the update brings them to it',async t=>{
  const {planUpdate,applyUpdate}=await import('../scripts/update.mjs'),{compare,numbered}=await import('../scripts/common.mjs');
  for(const [recorded,installed]of [['0.1.0','0.1.0'],['0.2.0','0.2.0'],['a1b2c3d4e5f6','unnumbered'],[null,'unnumbered']]){
    // fuzzydroid's releases before 0.3.0 have no tags.
    const f=machine(t,{installed:recorded,legacyRename:true,fusionLayout:'link',tags:[]});f.env.FIXTURE_LATEST='0.3.0';
    assert.ok(compare(numbered(recorded),'0.3.0')<0,String(recorded));
    const plan=await planUpdate({env:f.env,fetcher:f.fetcher,platform:'darwin'});
    assert.equal(plan.installed,installed);assert.equal(plan.latest,'0.3.0');assert.equal(plan.installedTag,false);
    assert.match(plan.notes,/^## 0\.3\.0/m);assert.match(plan.notes,/robodocs is now robo-docs/);
    if(installed==='unnumbered')assert.match(plan.notes,/^## 0\.2\.0/m);
    const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);
    for(const kind of ['fusion','kicad','isaacsim','isaaclab'])assert.equal(marker(f,kind),'venv 0.3.0',kind);
    assert.match(toml(f,'fusion'),/plugin_version = "0\.3\.0"/);assert.match(toml(f,'fusion'),/addin_mode = "copy"/);
    assert.equal(fs.lstatSync(f.states.fusion.addin_symlink_path).isSymbolicLink(),false);
    assert.ok(JSON.parse(fs.readFileSync(path.join(f.home,'claude-list.json'))).filter(r=>r.id.endsWith('@fuzzydroid')).every(r=>r.version==='0.3.0'));
  }
});
test('a runtime set up by an older release brings the notes since then, even when the plugins are current',async t=>{
  const f=machine(t,{runtimes:['fusion'],runtimeVersion:'0.2.0'}),{applyUpdate}=await import('../scripts/update.mjs');
  const plan=await prepare(f);
  assert.equal(plan.installed,'1.0.0');assert.deepEqual(plan.runtimeVersions,{fusion:'0.2.0'});assert.match(plan.notes,/## 1\.0\.0/);assert.doesNotMatch(plan.notes,/## 0\.2\.0/);
  // Already on the latest plugins, the update still sets the lagging runtime up.
  const g=machine(t,{runtimes:['fusion'],installed:'1.1.0',runtimeVersion:'1.0.0'}),again=await prepare(g);
  assert.equal(again.installed,'1.1.0');assert.match(again.notes,/^## 1\.1\.0/m);
  const result=await applyUpdate(again,{env:g.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);assert.match(toml(g,'fusion'),/plugin_version = "1\.1\.0"/);
});
test('with Fusion running, its setup leaves Fusion pending, puts its runtime back, and the rest of the update completes',async t=>{
  const f=machine(t),{applyUpdate}=await import('../scripts/update.mjs');f.env.FUSION_RUNNING='1';
  const before=toml(f,'fusion');
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,true,result.error);
  assert.deepEqual(result.pending.map(p=>[p.plugin,p.remedy,p.functional]),[['fusion','Quit Fusion (or ask your agent to), then run the update again.',true]]);
  assert.match(result.pending[0].reason,/fusion setup did not run \(exit 3\)/);
  assert.equal(result.message,'Updated to v1.1.0, except the fusion runtime: Quit Fusion (or ask your agent to), then run the update again.');
  // The venv the setup had already changed stays, so Fusion's tools run the new code; the add-in and state file are untouched.
  assert.equal(marker(f,'fusion'),'venv 1.1.0');assert.equal(toml(f,'fusion'),before);assert.equal(fs.readFileSync(path.join(f.states.fusion.addin_path,'fusion_bridge.py'),'utf8'),'# 1.0.0\n');
  for(const kind of ['kicad','isaacsim','isaaclab'])assert.equal(marker(f,kind),'venv 1.1.0',kind);
  assert.ok(!f.runtimeCalls().some(c=>c.kind==='fusion'&&c.action==='doctor'));
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(f.env.XDG_CACHE_HOME,'fuzzydroid/last-update.json'),'utf8')).pending.map(p=>p.plugin),['fusion']);
  // Once Fusion is closed, the same update again finishes it.
  delete f.env.FUSION_RUNNING;
  const again=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(again.ok,true,again.error);assert.match(again.message,/all good on v1\.1\.0/);
  assert.equal(marker(f,'fusion'),'venv 1.1.0');assert.match(toml(f,'fusion'),/plugin_version = "1\.1\.0"/);
});
test('a linked Fusion add-in from an earlier install becomes a copy, and a failed update puts the link and Fusion\'s add-in list back',async t=>{
  const {applyUpdate}=await import('../scripts/update.mjs');
  const f=machine(t,{fusionLayout:'link'}),link=f.states.fusion.addin_symlink_path;f.env.FAIL_DOCTOR='isaaclab';
  const failed=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(failed.ok,false);assert.equal(failed.rolledBack,true,JSON.stringify(failed.rollbackErrors));
  assert.equal(fs.readlinkSync(link),path.join(f.home,'claude-cache/fusion/1.0.0/addin/fusion_bridge'));
  assert.equal(fs.readFileSync(f.list,'utf8'),'{"loadedScripts":["listed by 1.0.0"]}');assert.doesNotMatch(toml(f,'fusion'),/addin_path/);
  delete f.env.FAIL_DOCTOR;
  const done=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(done.ok,true,done.error);
  assert.equal(fs.lstatSync(link).isDirectory(),true);assert.equal(fs.readFileSync(path.join(link,'fusion_bridge.py'),'utf8'),'# 1.1.0\n');
  assert.equal(fs.readFileSync(f.list,'utf8'),'{"loadedScripts":["pruned by 1.1.0"]}');assert.match(toml(f,'fusion'),/addin_mode = "copy"/);
});
test('restarts are asked for only when an app still runs the previous code',async t=>{
  const f=machine(t,{runtimes:['fusion','kicad']}),{applyUpdate}=await import('../scripts/update.mjs');
  f.env.FUSION_BRIDGE='bridge_restart_required: Fusion runs add-in code with fingerprint a, but the installed files have fingerprint b';f.env.KICAD_STALE='1';
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);
  assert.equal(result.notes.length,2);assert.match(result.notes[0],/Fusion still runs the previous add-in\. Save your work, then restart Fusion \(or ask your agent to\) to load the new one\./);assert.match(result.notes[1],/Restart PCB Editor/);
});
test('a KiCad download failure is named by its type, and the update rolls back',async t=>{
  const f=machine(t,{runtimes:['fusion','kicad']}),{applyUpdate}=await import('../scripts/update.mjs');f.env.KICAD_DOWNLOAD_FAILS='1';
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.match(result.error,/kicad setup failed \(exit 1\): DownloadError: kicad-python archive failed its checksum twice Check the network, then run the update again\./);
  assert.equal(result.rolledBack,true);assert.equal(marker(f,'kicad'),'venv 1.0.0');assert.equal(marker(f,'fusion'),'venv 1.0.0');
});
test('a failed update from a release with no tag in the repository names no tag to return to',async t=>{
  const f=machine(t,{runtimes:[],tags:[]}),{applyUpdate}=await import('../scripts/update.mjs');
  const plan=await prepare(f);assert.equal(plan.installedTag,false);assert.equal(plan.installedOffers,undefined);
  f.env.FAIL_AT='plugin';const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,false);
  assert.match(result.recovery,/no tag to return to.*Fix the reported problem, then run the update again/);assert.doesNotMatch(result.recovery,/v1\.0\.0/);
  const g=machine(t,{runtimes:[],installed:'a1b2c3d4e5f6'});g.env.FAIL_AT='plugin';
  const unnumbered=await applyUpdate(await prepare(g),{env:g.env,confirmed:true,platform:'darwin'});
  assert.match(unnumbered.recovery,/^The installed plugins are from before numbered releases and have no tag to return to/);
});
// Each app's fuzzydroid plugins as a person would check them: Claude Code's list, and Codex's list,
// settings tables and cached copies (Codex keeps a table and copy it no longer lists).
function plugins(f){
  const config=fs.readFileSync(path.join(f.env.CODEX_HOME,'config.toml'),'utf8'),cache=path.join(f.env.CODEX_HOME,'plugins/cache/fuzzydroid');
  const enabled=id=>{const section=config.split('[plugins.'+JSON.stringify(id)+']')[1]?.split('\n[')[0];return section?section.includes('enabled = true'):true;};
  const codex=JSON.parse(fs.readFileSync(path.join(f.home,'codex-list.json'))).installed.map(r=>[r.pluginId,enabled(r.pluginId),JSON.parse(fs.readFileSync(path.join(cache,r.name,r.version,'.codex-plugin/plugin.json'))).version]).sort();
  return {
    claude:JSON.parse(fs.readFileSync(path.join(f.home,'claude-list.json'))).map(r=>[r.id,r.scope,r.version,r.enabled,r.projectPath||'']).sort(),
    codex,codexTables:[...config.matchAll(/^\[plugins\."([^"]+)"\]/gm)].map(m=>m[1]).filter(id=>!codex.some(r=>r[0]===id)),
    codexCache:fs.readdirSync(cache).filter(name=>!codex.some(r=>r[0]===name+'@fuzzydroid')),
  };
}
// Do what the printed recovery says, as a person would: set the refs it names, then run each
// command after "then run", from the folder a "(from DIR)" note names. Every command must succeed.
function followRecovery(f,text){
  const ref=text.match(/pin the fuzzydroid marketplace back to (v[\d.]+)/)[1],config=path.join(f.env.CODEX_HOME,'config.toml');
  const toml=fs.readFileSync(config,'utf8'),pinned=/(\[marketplaces\.fuzzydroid\][^[]*?ref = )"[^"]*"/;
  fs.writeFileSync(config,pinned.test(toml)?toml.replace(pinned,'$1"'+ref+'"'):toml.replace('[marketplaces.fuzzydroid]\n','[marketplaces.fuzzydroid]\nref = "'+ref+'"\n'));
  for(const part of text.split(' | '))for(let step of part.slice(part.indexOf('then run ')+9).replace(/\. Keep the runtime backup until verified\.$/,'').split('; ')){
    let cwd=f.home,disabled;
    const off=step.match(/^(.*) \(it was disabled: set enabled = false under \[plugins\."(.+)"\] in config\.toml afterwards\)$/);if(off)[,step,disabled]=off;
    const from=step.match(/^(.*) \(from (.*)\)$/);if(from)[,step,cwd]=from;
    const [bin,...args]=step.split(' '),program=path.join(f.home,'bin',bin);
    const run=require('node:child_process').spawnSync(process.platform==='win32'?process.execPath:program,process.platform==='win32'?[program+'.js',...args]:args,{cwd,env:f.env,encoding:'utf8'});
    assert.equal(run.status,0,step+' failed: '+run.stderr);
    if(disabled)fs.writeFileSync(config,fs.readFileSync(config,'utf8').replace('[plugins.'+JSON.stringify(disabled)+']\nenabled = true','[plugins.'+JSON.stringify(disabled)+']\nenabled = false'));
  }
}
test('following the recovery after a late failure returns each app to exactly the plugins it had, without what the old release lacks',async t=>{
  // The installed 1.0.0 tag has no core (it was installed by hand from 1.1.0) and still has
  // robodocs. The update fails at the end, after robodocs has moved.
  const f=machine(t,{legacyRename:true,runtimes:['isaaclab'],scope:'project',offers:['fusion','kicad','isaacsim','isaaclab','robo-render','robodocs']}),{applyUpdate}=await import('../scripts/update.mjs');
  const rows=JSON.parse(fs.readFileSync(path.join(f.home,'claude-list.json')));const core=rows.find(r=>r.id==='fuzzydroid@fuzzydroid');core.version='1.1.0';core.installPath=path.join(f.home,'claude-cache/fuzzydroid/1.1.0');f.put(path.join(f.home,'claude-list.json'),rows);
  f.put(path.join(core.installPath,'.claude-plugin/plugin.json'),{name:'fuzzydroid',version:'1.1.0'});
  fs.rmSync(f.codexRoot('fuzzydroid'),{recursive:true});f.put(path.join(f.env.CODEX_HOME,'plugins/cache/fuzzydroid/fuzzydroid/1.1.0/.codex-plugin/plugin.json'),{name:'fuzzydroid',version:'1.1.0'});
  const listed=JSON.parse(fs.readFileSync(path.join(f.home,'codex-list.json')));listed.installed.find(r=>r.name==='fuzzydroid').version='1.1.0';f.put(path.join(f.home,'codex-list.json'),listed);
  f.put(path.join(f.home,'offers.json'),{'v1.0.0':['fusion','kicad','isaacsim','isaaclab','robo-render','robodocs']});
  const before=plugins(f);f.env.FAIL_DOCTOR='isaaclab';
  const plan=await prepare(f);assert.equal(plan.installed,'1.0.0');assert.equal(plan.installedTag,true);
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.ok(result.completed.includes('claude:removed robodocs@fuzzydroid'));assert.equal(result.rolledBack,true);
  assert.match(result.recovery,/v1\.0\.0 has no fuzzydroid core, so these steps remove it\. To update again later, take the ref these steps set back out of settings\.json and config\.toml, then install the core again: in Claude Code, run claude plugin marketplace add example\/market, claude plugin marketplace update fuzzydroid and claude plugin install fuzzydroid@fuzzydroid --scope user; in Codex, run codex plugin marketplace upgrade fuzzydroid and codex plugin add fuzzydroid@fuzzydroid\. Then update as usual\./);
  followRecovery(f,result.recovery);
  const after=plugins(f),notCore=r=>r[0]!=='fuzzydroid@fuzzydroid';
  assert.deepEqual(after.claude,before.claude.filter(notCore).map(r=>r[0].endsWith('@fuzzydroid')?[r[0],r[1],'1.0.0',r[3],r[4]]:r));
  assert.deepEqual(after.codex,before.codex.filter(notCore).map(r=>[r[0],r[1],'1.0.0']));
  assert.deepEqual([after.codexTables,after.codexCache],[before.codexTables,before.codexCache]);
});
test('a plugin that did not install the new release stops the update before robodocs moves or the other app changes',async t=>{
  const f=machine(t,{legacyRename:true,runtimes:[],offers:['fuzzydroid','fusion','kicad','isaacsim','isaaclab','robo-render','robodocs']}),{applyUpdate}=await import('../scripts/update.mjs');
  const before=plugins(f);f.env.STALE_PLUGIN='kicad@fuzzydroid';
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.match(result.error,/claude kicad@fuzzydroid did not install v1\.1\.0/);
  assert.ok(!f.calls().some(c=>c.args[1]==='install'&&c.args[2]==='robo-docs@fuzzydroid'));assert.ok(!f.calls().some(c=>c.bin==='codex'&&['add','remove'].includes(c.args[1])));
  // Codex's add enables its target, so the hint says how to keep a disabled plugin disabled.
  assert.match(result.recovery,/codex plugin add robodocs@fuzzydroid \(it was disabled: set enabled = false under \[plugins\."robodocs@fuzzydroid"\] in config\.toml afterwards\)/);
  delete f.env.STALE_PLUGIN;followRecovery(f,result.recovery);
  assert.deepEqual(plugins(f),before);
});
test('a release whose CHANGELOG.md has no notes for it is refused before any change',async t=>{
  const f=machine(t),{planUpdate}=await import('../scripts/update.mjs');
  const fetcher=async(url,options)=>url.includes('CHANGELOG')?{ok:true,json:async()=>({content:Buffer.from('# Changelog\n\n## 1.0.0\n\nOld.').toString('base64')})}:f.fetcher(url,options);
  await assert.rejects(planUpdate({env:f.env,fetcher,platform:'darwin'}),/CHANGELOG\.md has no release notes between the installed and selected versions/);
  assert.ok(f.calls().every(c=>c.args.includes('list')));
});
// The update as /fuzzydroid:update runs it: its own process, applying a saved plan. On Windows it
// runs through applyUpdate with the macOS layout the fixture lays out, as the other tests do.
const {spawn}=require('node:child_process');
const asMac=`const fs=require('node:fs');import(${JSON.stringify(require('node:url').pathToFileURL(path.join(__dirname,'../scripts/update.mjs')).href)}).then(async m=>{const r=await m.applyUpdate(JSON.parse(fs.readFileSync(process.argv[1],'utf8')),{confirmed:true,platform:'darwin'});console.log(JSON.stringify(r,null,2));if(!r.ok)process.exitCode=r.interrupted?128+{SIGHUP:1,SIGINT:2,SIGTERM:15}[r.interrupted]:1;})`;
function applying(f,plan,extra={}){
  const file=path.join(f.home,'plan.json');fs.writeFileSync(file,JSON.stringify(plan));
  const args=process.platform==='win32'?['-e',asMac,file]:[path.join(__dirname,'../scripts/update.mjs'),'apply','--plan',file,'--yes'];
  const child=spawn(process.execPath,args,{env:{...f.env,...extra},stdio:['ignore','pipe','pipe']});
  let out='';child.stdout.on('data',d=>out+=d);child.stderr.on('data',d=>out+=d);
  const exited=new Promise(resolve=>child.on('exit',(code,signal)=>resolve({code,signal,out})));
  // Resolves once the held runtime's setup is under way, with the setup's own process id.
  const held=async()=>{for(let i=0;i<300;i++){const file=path.join(f.home,'held');if(fs.existsSync(file)&&fs.readFileSync(file,'utf8'))return Number(fs.readFileSync(file,'utf8'));await new Promise(r=>setTimeout(r,50));}throw Error('the setup never started: '+out);};
  return {child,exited,held};
}
const cacheFile=(f,name)=>path.join(f.env.XDG_CACHE_HOME,'fuzzydroid',name);
const alive=pid=>{try{process.kill(pid,0);return true;}catch{return false;}};
test('an update stopped by a signal puts back the runtimes it changed, releases its lock and says it was interrupted',async t=>{
  if(process.platform==='win32')return t.skip('POSIX signals');
  const f=machine(t,{runtimes:['fusion','kicad']}),plan=await prepare(f);
  const run=applying(f,plan,{FIXTURE_HOLD:'kicad'}),setup=await run.held();
  assert.equal(marker(f,'kicad'),'venv 1.1.0');run.child.kill('SIGTERM');
  const {code,out}=await run.exited,result=JSON.parse(out.slice(out.indexOf('{')));
  assert.equal(code,143);assert.equal(result.ok,false);assert.match(result.error,/The update was interrupted \(SIGTERM\)/);assert.equal(result.rolledBack,true,JSON.stringify(result));
  for(const kind of ['fusion','kicad'])assert.equal(marker(f,kind),'venv 1.0.0',kind);
  assert.equal(alive(setup),false,'the setup it was running was stopped too');
  assert.equal(fs.existsSync(cacheFile(f,'update.lock')),false);assert.equal(JSON.parse(fs.readFileSync(cacheFile(f,'last-update.json'))).ok,false);
  const retry=await (await import('../scripts/update.mjs')).applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(retry.ok,true,retry.error);
});
// Ends a process at once: taskkill /F on Windows, SIGKILL elsewhere.
const hardKill=pid=>process.platform==='win32'?require('node:child_process').spawnSync('taskkill',['/F','/PID',String(pid)]):process.kill(pid,'SIGKILL');
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const deadPid=()=>require('node:child_process').spawnSync(process.execPath,['-e','']).pid;
const machineId=()=>({host:require('node:os').hostname(),boot:Date.now()-require('node:os').uptime()*1000});
test('an update killed outright leaves its lock: the next plan says so, and restore waits for its setup, then puts the runtimes back',async t=>{
  const f=machine(t,{runtimes:['fusion','kicad']}),{planUpdate,applyUpdate,restoreInterrupted}=await import('../scripts/update.mjs'),plan=await prepare(f);
  const run=applying(f,plan,{FIXTURE_HOLD:'kicad'}),setup=await run.held();
  hardKill(run.child.pid);await run.exited;
  assert.equal(marker(f,'kicad'),'venv 1.1.0');assert.equal(fs.existsSync(cacheFile(f,'update.lock')),true);
  const error=await planUpdate({env:f.env,fetcher:f.fetcher,platform:'darwin'}).catch(e=>e);
  assert.equal(error.code,'UPDATE_INTERRUPTED');assert.match(error.message,/An update to v1\.1\.0 was interrupted \(process \d+ is gone\)/);assert.match(error.message,/update\.mjs" restore/);assert.ok(error.message.includes(cacheFile(f,'update.lock')));
  await assert.rejects(applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'}),/was interrupted/);
  // Its setup outlived it: restore waits for it.
  const busy=await restoreInterrupted({env:f.env,platform:'darwin'}).catch(e=>e);
  assert.equal(busy.code,'SETUP_RUNNING');assert.match(busy.message,/still running: process \d+/);if(process.platform!=='win32')assert.match(busy.message,new RegExp('process '+setup+'\\b'));
  hardKill(setup);
  let restored;for(let i=0;i<100;i++){restored=await restoreInterrupted({env:f.env,platform:'darwin'}).catch(e=>e);if(restored.code!=='SETUP_RUNNING')break;await sleep(100);}
  assert.equal(restored.ok,false,restored.message);assert.equal(restored.rolledBack,true,JSON.stringify(restored));assert.match(restored.error,/The update to v1\.1\.0 was interrupted/);assert.match(restored.recovery,/v1\.0\.0/);
  for(const kind of ['fusion','kicad'])assert.equal(marker(f,kind),'venv 1.0.0',kind);
  assert.equal(fs.existsSync(cacheFile(f,'update.lock')),false);
  const retry=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});assert.equal(retry.ok,true,retry.error);
  await assert.rejects(restoreInterrupted({env:f.env,platform:'darwin'}),/No interrupted fuzzydroid update/);
});
test('a second signal while the update waits for its setup ends it at once, leaving the lock for restore',async t=>{
  if(process.platform==='win32')return t.skip('POSIX signals');
  const f=machine(t,{runtimes:['fusion','kicad']}),{restoreInterrupted}=await import('../scripts/update.mjs'),plan=await prepare(f);
  const run=applying(f,plan,{FIXTURE_HOLD:'kicad',FIXTURE_HOLD_STUBBORN:'1'}),setup=await run.held();
  run.child.kill('SIGTERM');await sleep(700);assert.equal(run.child.exitCode,null,'the update still waits for its setup');run.child.kill('SIGINT');
  const {code,out}=await run.exited,result=JSON.parse(out.slice(out.indexOf('{')));
  assert.equal(code,130);assert.equal(result.ok,false);assert.match(result.error,/stopped again \(SIGINT\).*update\.mjs" restore/);
  assert.equal(fs.existsSync(cacheFile(f,'update.lock')),true);assert.match(JSON.parse(fs.readFileSync(cacheFile(f,'last-update.json'))).error,/stopped again/);
  process.kill(setup,'SIGKILL');await sleep(300);
  const restored=await restoreInterrupted({env:f.env,platform:'darwin'});assert.equal(restored.rolledBack,true,JSON.stringify(restored));
  for(const kind of ['fusion','kicad'])assert.equal(marker(f,kind),'venv 1.0.0',kind);
});
test('a lock is stale when its process is gone or not ours, or it is from another computer or an earlier boot; restore --force takes over a live one',async t=>{
  const f=machine(t,{runtimes:[]}),{restoreInterrupted}=await import('../scripts/update.mjs'),lock=cacheFile(f,'update.lock');
  const owner=o=>{fs.rmSync(lock,{recursive:true,force:true});f.put(path.join(lock,'owner.json'),o);};
  const {host,boot}=machineId();
  // Process 1 belongs to the system, so signalling it is refused (EPERM): it is no update of this user's.
  for(const o of [...(process.platform==='win32'?[]:[{pid:1,host,boot}]),{pid:deadPid(),host,boot},{pid:process.pid,host:'another-computer',boot},{pid:process.pid,host,boot:boot-86400000}]){
    owner(o);const error=await prepare(f).catch(e=>e);assert.equal(error.code,'UPDATE_INTERRUPTED',JSON.stringify(o)+' '+error.message);assert.ok(error.message.includes(lock),error.message);
  }
  owner({pid:process.pid,host,boot,startedAt:Date.now()});
  const busy=await prepare(f).catch(e=>e);assert.equal(busy.code,'UPDATE_RUNNING');assert.ok(busy.message.includes(lock));assert.match(busy.message,/restore --force/);
  await assert.rejects(restoreInterrupted({env:f.env,platform:'darwin'}),e=>e.code==='UPDATE_RUNNING');
  const forced=await restoreInterrupted({env:f.env,platform:'darwin',force:true});assert.equal(forced.ok,false);assert.equal(fs.existsSync(lock),false);
});
test('a lock its update marked done is released, not restored',async t=>{
  const f=machine(t,{runtimes:['fusion']}),{restoreInterrupted}=await import('../scripts/update.mjs'),lock=cacheFile(f,'update.lock');
  f.put(path.join(lock,'owner.json'),{pid:deadPid(),...machineId(),latest:'1.1.0',done:true});
  await assert.rejects(restoreInterrupted({env:f.env,platform:'darwin'}),e=>e.code==='NOTHING_TO_RESTORE');
  f.put(path.join(lock,'owner.json'),{pid:deadPid(),...machineId(),latest:'1.1.0',done:true});
  const plan=await prepare(f);assert.equal(plan.latest,'1.1.0');assert.equal(fs.existsSync(lock),false);
});
test('restore disables again a plugin an update killed between adding and disabling it left enabled',async t=>{
  const f=machine(t,{runtimes:['fusion']}),{restoreInterrupted}=await import('../scripts/update.mjs'),plan=await prepare(f);
  assert.ok(plan.providers.every(p=>p.plugins.find(x=>x.name==='robo-docs').enabled===false));
  const run=applying(f,plan,{FIXTURE_HOLD:'fusion'}),setup=await run.held();hardKill(run.child.pid);await run.exited;hardKill(setup);
  // As if the kill came between Codex's add, which enables, and the update disabling it again.
  const list=path.join(f.home,'claude-list.json'),rows=JSON.parse(fs.readFileSync(list));rows.find(r=>r.id==='robo-docs@fuzzydroid').enabled=true;f.put(list,rows);
  const config=path.join(f.env.CODEX_HOME,'config.toml');fs.writeFileSync(config,fs.readFileSync(config,'utf8').replace('[plugins."robo-docs@fuzzydroid"]\nenabled = false','[plugins."robo-docs@fuzzydroid"]\nenabled = true'));
  let restored;for(let i=0;i<100;i++){restored=await restoreInterrupted({env:f.env,platform:'darwin'}).catch(e=>e);if(restored.code!=='SETUP_RUNNING')break;await sleep(100);}
  assert.deepEqual(restored.redisabled,['claude:robo-docs@fuzzydroid','codex:robo-docs@fuzzydroid'],JSON.stringify(restored));
  assert.equal(JSON.parse(fs.readFileSync(list)).find(r=>r.id==='robo-docs@fuzzydroid').enabled,false);
  assert.match(fs.readFileSync(config,'utf8'),/\[plugins\."robo-docs@fuzzydroid"\]\nenabled = false/);
});
test('a runtime set up from Codex\'s plugin folder gets its previous folder back on a rollback, when Codex keeps the new one active',async t=>{
  const f=machine(t,{runtimes:['fusion'],runtimeHost:'codex'}),{applyUpdate}=await import('../scripts/update.mjs');f.env.FAIL_DOCTOR='fusion';
  const before=f.codexRoot('fusion');
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.equal(result.rolledBack,true,JSON.stringify(result));
  // Codex removed the 1.0.0 folder when it added 1.1.0; the update put it back, and 1.1.0 stays the one Codex runs.
  assert.ok(fs.existsSync(path.join(before,'.codex-plugin/plugin.json')));assert.deepEqual(fs.readdirSync(path.dirname(before)).sort(),['1.0.0','1.1.0']);
  assert.deepEqual(result.rechecked.map(r=>[r.plugin,r.checked,r.ok,r.functional]),[['fusion',true,true,true]]);
  assert.equal(f.runtimeCalls().at(-1).root,before);
});
test('a runtime whose previous Codex plugin folder cannot come back is reported not functional, not rolled back',async t=>{
  const f=machine(t,{runtimes:['fusion'],runtimeHost:'codex',installed:null}),{applyUpdate}=await import('../scripts/update.mjs');f.env.FAIL_DOCTOR='fusion';
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,false);assert.equal(result.rolledBack,false);
  // Codex runs a local folder before any numbered one, so putting local back would undo the update of its plugin.
  assert.deepEqual(fs.readdirSync(path.join(f.env.CODEX_HOME,'plugins/cache/fuzzydroid/fusion')),['1.1.0']);
  assert.deepEqual(result.rechecked.map(r=>[r.plugin,r.checked,r.functional]),[['fusion',false,false]]);
  assert.match(result.rollbackErrors.join(' '),/fusion: restored, but not functional until recovery: it runs from .*fusion[\\/]local, which Codex removed\. Fix the reported problem, then run the update again; it sets fusion up again from v1\.1\.0\./);
});
test('with Fusion running and its setup changing nothing, a pending Fusion whose plugin folder Codex removed says it cannot run',async t=>{
  const f=machine(t,{runtimes:['fusion'],runtimeHost:'codex',installed:null}),{applyUpdate}=await import('../scripts/update.mjs');f.env.FUSION_RUNNING='before-venv';
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.ok,true,result.error);
  assert.deepEqual(result.pending.map(p=>[p.plugin,p.functional,p.remedy]),[['fusion',false,'Fusion\'s tools cannot run until this update finishes: save your work, quit Fusion yourself, then run the update again.']]);
  // A numbered previous folder comes back instead, and Fusion's tools keep working.
  const g=machine(t,{runtimes:['fusion'],runtimeHost:'codex'});g.env.FUSION_RUNNING='before-venv';
  const kept=await applyUpdate(await prepare(g),{env:g.env,confirmed:true,platform:'darwin'});
  assert.deepEqual(kept.pending.map(p=>[p.plugin,p.functional,p.remedy]),[['fusion',true,'Quit Fusion (or ask your agent to), then run the update again.']]);assert.ok(fs.existsSync(g.codexRoot('fusion')));
});
test('the update adds the core to Codex when Codex has fuzzydroid plugins but no core',async t=>{
  const f=machine(t,{runtimes:[]}),{applyUpdate}=await import('../scripts/update.mjs');
  const listed=JSON.parse(fs.readFileSync(path.join(f.home,'codex-list.json')));listed.installed=listed.installed.filter(r=>r.name!=='fuzzydroid');f.put(path.join(f.home,'codex-list.json'),listed);fs.rmSync(f.codexRoot('fuzzydroid'),{recursive:true});
  const plan=await prepare(f);assert.deepEqual(plan.additions,[{host:'codex',plugin:'fuzzydroid'}]);
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);
  assert.ok(f.calls().some(c=>c.bin==='codex'&&c.args.join(' ')==='plugin add fuzzydroid@fuzzydroid --json'));assert.ok(result.completed.includes('codex:added fuzzydroid@fuzzydroid'));
  assert.ok(JSON.parse(fs.readFileSync(path.join(f.home,'codex-list.json'))).installed.some(r=>r.pluginId==='fuzzydroid@fuzzydroid'&&r.version==='1.1.0'));
  assert.deepEqual((await prepare(f)).additions,[]);
});
test('a Codex marketplace declared outside config.toml is reported before any change',async t=>{
  const f=machine(t,{runtimes:[]}),config=path.join(f.env.CODEX_HOME,'config.toml');
  fs.writeFileSync(config,fs.readFileSync(config,'utf8').replace(/\n\[marketplaces\.fuzzydroid\][^[]*$/,''));
  const error=await prepare(f).catch(e=>e);
  assert.equal(error.code,'MARKETPLACE_ELSEWHERE');assert.match(error.message,/Codex declares the fuzzydroid marketplace outside .*config\.toml .*where the update cannot move it to v1\.1\.0\. Move its \[marketplaces\.fuzzydroid\] table into .*config\.toml, then run the update again\./);
  assert.ok(f.calls().every(c=>c.args.includes('list')));
});
test('a Codex marketplace with no git source (a repository\'s own) leaves Codex out of the update and says so',async t=>{
  const f=machine(t,{runtimes:[]}),{applyUpdate}=await import('../scripts/update.mjs');f.env.FIXTURE_LOCAL_MARKET='1';
  const plan=await prepare(f);assert.deepEqual(plan.providers.map(p=>p.host),['claude']);assert.match(plan.untouched.join(' '),/Codex: its fuzzydroid marketplace .* has no git source/);
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);assert.ok(!f.calls().some(c=>c.bin==='codex'&&c.args[1]==='add'));
});
test('a project-scope plugin whose project folder is gone is left out of the update, which says how to remove it',async t=>{
  const f=machine(t,{runtimes:[],scope:'project'}),{applyUpdate}=await import('../scripts/update.mjs');fs.rmSync(path.join(f.home,'project'),{recursive:true});
  const plan=await prepare(f);
  assert.ok(!plan.providers.find(p=>p.host==='claude').plugins.some(p=>p.id==='robo-docs@fuzzydroid'));
  const said=/robo-docs@fuzzydroid is installed for the project at .*project, which no longer exists, so the update leaves it as it is\. Restore that folder, or recreate it and run claude plugin uninstall robo-docs@fuzzydroid --scope project in it\./;
  assert.match(plan.untouched.join(' '),said);
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});assert.equal(result.ok,true,result.error);assert.match(result.untouched.join(' '),said);
  assert.ok(!f.calls().some(c=>c.args.includes('robo-docs@fuzzydroid')&&c.bin==='claude'));
});
test('a Codex marketplace written as an inline table is named, not mistaken for one declared elsewhere',async t=>{
  const f=machine(t,{runtimes:[]}),config=path.join(f.env.CODEX_HOME,'config.toml');
  fs.writeFileSync(config,fs.readFileSync(config,'utf8').replace(/\n\[marketplaces\.fuzzydroid\][^[]*$/,'\n[marketplaces]\nfuzzydroid = { source_type = "git", source = "https://github.com/example/market.git" }\n'));
  const error=await prepare(f).catch(e=>e);
  assert.equal(error.code,'MARKETPLACE_INLINE',error.message);assert.match(error.message,/Write it as a \[marketplaces\.fuzzydroid\] table/);
});
test('a previous Codex folder that Codex removed only partly is put back whole',async t=>{
  const f=machine(t,{runtimes:['fusion'],runtimeHost:'codex'}),{applyUpdate}=await import('../scripts/update.mjs');f.env.FAIL_DOCTOR='fusion';f.env.FIXTURE_PARTIAL_REMOVE='1';
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.rolledBack,true,JSON.stringify(result.rollbackErrors));assert.ok(fs.existsSync(path.join(f.codexRoot('fusion'),'.codex-plugin/plugin.json')));
  assert.deepEqual(result.rechecked.map(r=>[r.plugin,r.checked,r.ok]),[['fusion',true,true]]);
});
test('a Codex folder is recognised through a symlinked path, as a venv records the resolved one',async t=>{
  const f=machine(t,{runtimes:['fusion'],runtimeHost:'codex'}),{applyUpdate}=await import('../scripts/update.mjs');f.env.FAIL_DOCTOR='fusion';
  // Codex's home reached through a link, as /tmp is on macOS.
  const alias=path.join(f.home,'alias');fs.symlinkSync(f.home,alias,process.platform==='win32'?'junction':'dir');f.env.CODEX_HOME=path.join(alias,'.codex');
  const result=await applyUpdate(await prepare(f),{env:f.env,confirmed:true,platform:'darwin'});
  assert.equal(result.rolledBack,true,JSON.stringify(result.rollbackErrors));assert.ok(fs.existsSync(f.codexRoot('fusion')));
});
test('a not-functional runtime is promised its files back from the recovery only when the recovery installs that very folder',async t=>{
  // Codex's folder is local (no version), but the plan counts the install as the tagged 1.0.0, as
  // after a marketplace refresh by hand: the recovery installs a 1.0.0 folder, not local.
  const f=machine(t,{runtimes:['fusion'],runtimeHost:'codex',installed:null}),{applyUpdate}=await import('../scripts/update.mjs');f.env.FAIL_DOCTOR='fusion';
  const plan={...(await prepare(f)),installedTag:true,installedOffers:{claude:['fuzzydroid','fusion','kicad','isaacsim','isaaclab','robo-render','robo-docs'],codex:['fuzzydroid','fusion','robo-render','robo-docs']},installed:'1.0.0'};
  const result=await applyUpdate(plan,{env:f.env,confirmed:true,platform:'darwin'});
  assert.match(result.rollbackErrors.join(' '),/fusion[\\/]local, which Codex removed\. Fix the reported problem, then run the update again; it sets fusion up again from v1\.1\.0\./);
});
