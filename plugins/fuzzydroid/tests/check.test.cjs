// Copied from devdroid's core plugin (plugins/devdroid/tests/check.test.cjs,
// https://github.com/inbarajaldrin/devdroid) and adapted for fuzzydroid, with tests for git sources,
// settings locations and Codex's marketplace table added.
require('./support/environment.cjs');
const test=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const path=require('node:path');const os=require('node:os');const {execFileSync}=require('node:child_process');
const repo='example/market';
const release=(version,extra={})=>({tag_name:'v'+version,body:'Notes for '+version,draft:false,prerelease:version.split('+')[0].includes('-'),...extra});
function fixture(t){const root=fs.mkdtempSync(path.join(os.tmpdir(),'fuzzydroid-check-'));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));return root;}
test('version check: newer, same and older versions; cache suppresses repeat requests',async t=>{
  const {checkUpdate}=await import('../scripts/check.mjs');
  for(const latest of ['1.1.0','1.0.0','0.9.0','1.1.0+build-one','1.0.0+build-one']){const cache=fixture(t);let calls=0;const options={installed:'1.0.0',repo,cache,now:1000,settings:{channel:'stable'},fetcher:async(url,options)=>{calls++;assert.equal(url,'https://api.github.com/repos/example/market/releases/latest');assert.ok(options.signal);assert.equal(options.headers.Authorization,undefined);return {ok:true,json:async()=>release(latest)};}};
    const result=await checkUpdate(options);assert.equal(result.update_available,latest.startsWith('1.1.0'));assert.equal(result.latest,latest);await checkUpdate(options);assert.equal(calls,1);
  }
});
test('version check: error and offline are silent and cached, and keep the last notice until a check succeeds',async t=>{
  const {checkUpdate}=await import('../scripts/check.mjs'),{savedNotice}=await import('../scripts/session-start.mjs');
  for(const fetcher of [async()=>{throw Error('offline');},async()=>({ok:false,status:500})]){
    const cache=fixture(t),config={channel:'stable',source:repo},base={installed:'1.0.0',repo,cache,settings:config};
    const notice=()=>savedNotice({env:{},installed:'1.0.0',config,cache});
    await checkUpdate({...base,now:1,fetcher:async()=>({ok:true,json:async()=>release('1.1.0')})});assert.match(notice(),/v1\.1\.0 is available/);
    const result=await checkUpdate({...base,now:86400002,fetcher});assert.equal(result?.latest,'1.1.0');assert.match(notice(),/v1\.1\.0 is available/);
    let calls=0;assert.equal((await checkUpdate({...base,now:86400003,fetcher:async()=>{calls++;throw Error();}}))?.latest,'1.1.0');assert.equal(calls,0);
    // A check that succeeds replaces it; another installed version never shows it.
    await checkUpdate({...base,now:2*86400004,fetcher:async()=>({ok:true,json:async()=>release('1.0.0')})});assert.equal(notice(),null);
    const other=fixture(t);await checkUpdate({...base,cache:other,now:1,fetcher:async()=>({ok:true,json:async()=>release('1.1.0')})});
    assert.equal(await checkUpdate({...base,cache:other,installed:'1.1.0',now:2,fetcher}),null);
  }
});
test('version check: disabled by setting or environment makes no request and creates no cache',async t=>{
  const {checkUpdate}=await import('../scripts/check.mjs');
  for(const options of [{settings:{checkUpdates:false}},{env:{FUZZYDROID_NO_UPDATE_CHECK:'1'}}]){const root=fixture(t),cache=path.join(root,'cache');assert.equal(await checkUpdate({installed:'1.0.0',repo,cache,fetcher:()=>{throw Error('must not call');},...options}),null);assert.equal(fs.existsSync(cache),false);}
});
test('stable ignores pre-releases; opt-in selects highest semver, not API ordering',async t=>{
  const {checkUpdate}=await import('../scripts/check.mjs');const releases=[release('1.0.1-test.2'),release('1.0.1-test.10'),release('9.0.0',{draft:true}),release('1.0.0')];
  const stable=await checkUpdate({installed:'1.0.0',repo,cache:fixture(t),settings:{channel:'stable'},fetcher:async()=>({ok:true,json:async()=>release('1.0.1-test.10')})});assert.equal(stable,null);
  const preview=await checkUpdate({installed:'1.0.0',repo,cache:fixture(t),settings:{channel:'prerelease'},fetcher:async url=>{assert.match(url,/releases\?per_page=100$/);return {ok:true,json:async()=>releases};}});assert.equal(preview.latest,'1.0.1-test.10');assert.equal(preview.update_available,true);
});
test('branch/tag channel reads manifest and changelog at the selected ref and isolates its cache',async t=>{
  const {checkUpdate}=await import('../scripts/check.mjs');const cache=fixture(t);let urls=[];
  const result=await checkUpdate({installed:'1.0.0',repo,cache,settings:{channel:'prerelease',ref:'release/test'},fetcher:async url=>{urls.push(url);return {ok:true,json:async()=>({content:Buffer.from(url.includes('CHANGELOG')?'# Changelog\n\n## 1.1.0-test.1\n\nTry it.':'{"version":"1.1.0-test.1"}').toString('base64')})};}});
  assert.equal(result.latest,'1.1.0-test.1');assert.match(urls[0],/ref=release%2Ftest/);assert.match(urls[0],/plugins\/fuzzydroid\/\.claude-plugin\/plugin\.json/);assert.equal(urls.length,2);
  let called=0;await checkUpdate({installed:'1.0.0',repo,cache,settings:{channel:'stable'},fetcher:async()=>{called++;return {ok:true,json:async()=>release('1.0.0')};}});assert.equal(called,1);
});
test('source override uses a private repository and token in a header only, never cache',async t=>{
  const {checkUpdate}=await import('../scripts/check.mjs'),{settings}=await import('../scripts/common.mjs');const cache=fixture(t),token='secret-fixture-token';
  const env={...process.env,GH_TOKEN:token,FUZZYDROID_UPDATE_SOURCE:'example/private-trial',FUZZYDROID_UPDATE_CHANNEL:'prerelease'};
  assert.equal(settings(env).source,'example/private-trial');assert.equal(settings(env).channel,'prerelease');
  const result=await checkUpdate({installed:'1.0.0',repo,cache,env,settings:settings(env),fetcher:async(url,options)=>{assert.match(url,/repos\/example\/private-trial\/releases/);assert.equal(options.headers.Authorization,'Bearer '+token);assert.ok(!url.includes(token));return {ok:true,json:async()=>[release('1.0.1-test.1')]};}});
  assert.equal(result.latest,'1.0.1-test.1');assert.ok(!JSON.stringify(result).includes(token));assert.ok(!fs.readFileSync(path.join(cache,'update.json'),'utf8').includes(token));
});
test('private repository uses gh login when available; missing authentication is silent',async t=>{
  const {checkUpdate}=await import('../scripts/check.mjs');
  for(const authenticated of [true,false]){
    const root=fixture(t),bin=path.join(root,'bin');fs.mkdirSync(bin);const calls=path.join(root,'argv.json');
    // gh as a program the updater can start: a script with a shebang, or on Windows a .cmd launcher.
    const gh=path.join(bin,process.platform==='win32'?'gh.js':'gh');
    if(process.platform==='win32')fs.writeFileSync(path.join(bin,'gh.cmd'),`@"${process.execPath}" "%~dp0gh.js" %*\r\n`);
    fs.writeFileSync(gh,`#!${process.execPath}\nconst fs=require('node:fs');fs.writeFileSync(${JSON.stringify(calls)},JSON.stringify(process.argv.slice(2)));${authenticated?`console.log(JSON.stringify([${JSON.stringify(release('1.0.1-test.1'))}]))`:'console.error("not logged in");process.exit(1)'};\n`,{mode:0o700});
    const env={...process.env,PATH:bin};delete env.GH_TOKEN;delete env.GITHUB_TOKEN;
    const result=await checkUpdate({installed:'1.0.0',cache:path.join(root,'cache'),env,settings:{source:'example/private-trial',channel:'prerelease'},fetcher:async()=>({ok:false,status:404})});
    assert.equal(result?.latest||null,authenticated?'1.0.1-test.1':null);assert.ok(JSON.parse(fs.readFileSync(calls)).includes('repos/example/private-trial/releases?per_page=100'));
  }
});

// A plain git repository: releases are vX.Y.Z tags and notes live in CHANGELOG.md at the tag.
function gitRepository(t){
  const real=process.env.FUZZYDROID_TEST_GIT;if(!real){t.skip('git is not installed');return null;}
  const root=fixture(t),work=path.join(root,'work'),bare=path.join(root,'market.git'),env={...process.env,PATH:path.dirname(real)+path.delimiter+process.env.PATH,GIT_CONFIG_NOSYSTEM:'1',GIT_AUTHOR_NAME:'t',GIT_AUTHOR_EMAIL:'t@example.com',GIT_COMMITTER_NAME:'t',GIT_COMMITTER_EMAIL:'t@example.com'};
  const git=(...args)=>execFileSync(real,args,{cwd:work,env,encoding:'utf8',stdio:['ignore','pipe','pipe']});
  fs.mkdirSync(path.join(work,'plugins/fuzzydroid/.claude-plugin'),{recursive:true});git('init','-q','-b','main');
  for(const version of ['1.0.0','1.1.0','1.2.0-test.1']){
    fs.writeFileSync(path.join(work,'plugins/fuzzydroid/.claude-plugin/plugin.json'),JSON.stringify({name:'fuzzydroid',version}));
    fs.writeFileSync(path.join(work,'CHANGELOG.md'),'# Changelog\n\n## '+version+'\n\nNotes for '+version+'.\n');
    git('add','-A');git('commit','-q','-m',version);// One annotated tag: reading a file must peel the tag to its commit.
    git('tag',...(version==='1.1.0'?['-a','-m','annotated']:[]),'v'+version);
  }
  git('tag','not-a-release');
  execFileSync(real,['clone','-q','--bare',work,bare],{env});
  return {url:'file://'+bare,env};
}
test('git source: stable picks the highest final tag, pre-release opts in, notes come from the tag',async t=>{
  const source=gitRepository(t);if(!source)return;
  const {latestRelease,contents,gitTags,notesBetween}=await import('../scripts/common.mjs');
  assert.deepEqual(gitTags(source.url,source.env).sort(),['v1.0.0','v1.1.0','v1.2.0-test.1']);
  const stable=await latestRelease({repo:source.url,settings:{channel:'stable'},env:source.env,fetcher:()=>{throw Error('no GitHub API for git sources');}});
  assert.deepEqual([stable.latest,stable.ref],['1.1.0','v1.1.0']);
  const preview=await latestRelease({repo:source.url,settings:{channel:'prerelease'},env:source.env});assert.equal(preview.latest,'1.2.0-test.1');
  const changelog=await contents(source.url,'CHANGELOG.md','v1.1.0',undefined,source.env);
  assert.equal(notesBetween(changelog,'1.0.0','1.1.0'),'## 1.1.0\n\nNotes for 1.1.0.');
  const pinned=await latestRelease({repo:source.url,settings:{channel:'stable',ref:'v1.0.0'},env:source.env});assert.equal(pinned.latest,'1.0.0');
  const {checkUpdate}=await import('../scripts/check.mjs');
  assert.equal((await checkUpdate({installed:'1.0.0',repo:source.url,cache:fixture(t),settings:{channel:'stable'},env:source.env})).update_available,true);
});
test('git source: an unreachable repository is silent in the check and named in an explicit read',async t=>{
  const {checkUpdate}=await import('../scripts/check.mjs'),{latestRelease}=await import('../scripts/common.mjs');
  const real=process.env.FUZZYDROID_TEST_GIT;if(!real)return t.skip('git is not installed');
  const env={...process.env,PATH:path.dirname(real)+path.delimiter+process.env.PATH},url='file://'+path.join(fixture(t),'missing.git');
  assert.equal(await checkUpdate({installed:'1.0.0',repo:url,cache:fixture(t),settings:{channel:'stable'},env}),null);
  await assert.rejects(latestRelease({repo:url,settings:{channel:'stable'},env}),/Cannot read git repository/);
});
test('sources: GitHub forms become owner/repo, other git URLs are kept, anything else is refused',async t=>{
  const {sourceRepo,settings}=await import('../scripts/common.mjs');
  assert.equal(sourceRepo({source:'github',repo:'inbarajaldrin/fuzzydroid'}),'inbarajaldrin/fuzzydroid');
  assert.equal(sourceRepo({sourceType:'git',source:'https://github.com/inbarajaldrin/fuzzydroid.git'}),'inbarajaldrin/fuzzydroid');
  assert.equal(sourceRepo({source:'git',url:'http://127.0.0.1:8080/fuzzydroid.git'}),'http://127.0.0.1:8080/fuzzydroid.git');
  assert.equal(sourceRepo({source:'git',url:'git@example.com:team/fuzzydroid.git#v1.0.0'}),'git@example.com:team/fuzzydroid.git');
  for(const bad of [{source:'./plugins'},{url:'-uhack'},{url:'http://exa mple/x'},{}])assert.throws(()=>sourceRepo(bad));
  const env={...process.env,FUZZYDROID_UPDATE_SOURCE:'ssh://git@example.com/team/fuzzydroid.git'};assert.equal(settings(env).source,env.FUZZYDROID_UPDATE_SOURCE);
  for(const bad of ['--upload-pack=x','not a source','../escape'])assert.throws(()=>settings({...process.env,FUZZYDROID_UPDATE_SOURCE:bad}),/owner\/repo or a git URL/);
  assert.throws(()=>settings({...process.env,FUZZYDROID_UPDATE_CHANNEL:'nightly'}),/stable or prerelease/);
});
test('settings and cache live in fuzzydroid folders, beside the plugins\' state on each platform',async t=>{
  const {locations,settings}=await import('../scripts/common.mjs');
  const home=fixture(t),unix=locations({HOME:home},'darwin'),posix=path.posix.join;
  assert.equal(unix.settings,posix(home,'.config/fuzzydroid/settings.json'));assert.equal(unix.cache,posix(home,'.cache/fuzzydroid'));assert.equal(unix.data,posix(home,'.local/share/fuzzydroid'));
  assert.equal(locations({HOME:home,XDG_CACHE_HOME:posix(home,'x')},'linux').cache,posix(home,'x/fuzzydroid'));
  const windows=locations({USERPROFILE:home,APPDATA:path.join(home,'Roaming'),LOCALAPPDATA:path.join(home,'Local')},'win32');
  const win=path.win32.join;
  assert.equal(windows.settings,win(home,'Roaming','fuzzydroid','settings.json'));assert.equal(windows.cache,win(home,'Local','fuzzydroid','cache'));assert.equal(windows.data,win(home,'Local','fuzzydroid'));
  // Windows environment names are case-insensitive.
  assert.equal(locations({UserProfile:home,AppData:'C:\\A',LocalAppData:'C:\\L'},'win32').config,'C:\\A\\fuzzydroid');
  // Settings are read from this platform's folder.
  const env=process.platform==='win32'?{USERPROFILE:home,APPDATA:path.join(home,'Roaming'),LOCALAPPDATA:path.join(home,'Local')}:{HOME:home},file=locations(env).settings;
  fs.mkdirSync(path.dirname(file),{recursive:true});fs.writeFileSync(file,JSON.stringify({checkUpdates:false,channel:'prerelease'}));
  assert.deepEqual(settings(env),{checkUpdates:false,channel:'prerelease'});
  assert.equal(settings({...env,FUZZYDROID_UPDATE_CHANNEL:'stable'}).channel,'stable');
});
test('the registered source comes from Claude Code, else from Codex\'s marketplace table',async t=>{
  const {marketplaceSource,tomlTable}=await import('../scripts/common.mjs');
  const home=fixture(t),env={HOME:home,USERPROFILE:home,APPDATA:path.join(home,'Roaming'),LOCALAPPDATA:path.join(home,'Local'),CLAUDE_CONFIG_DIR:path.join(home,'claude'),CODEX_HOME:path.join(home,'codex')};
  assert.throws(()=>marketplaceSource(env),/No registered fuzzydroid marketplace/);
  fs.mkdirSync(env.CODEX_HOME,{recursive:true});
  fs.writeFileSync(path.join(env.CODEX_HOME,'config.toml'),'model = "x"\n[marketplaces.other]\nsource = "https://github.com/a/b.git"\n\n[marketplaces."fuzzydroid"] # mine\nsource_type = "git"\nsource = \'https://github.com/inbarajaldrin/fuzzydroid.git\'\nref = "v1.0.0"\n');
  assert.deepEqual(marketplaceSource(env),{repo:'inbarajaldrin/fuzzydroid',ref:'v1.0.0'});
  fs.mkdirSync(path.join(env.CLAUDE_CONFIG_DIR,'plugins'),{recursive:true});
  fs.writeFileSync(path.join(env.CLAUDE_CONFIG_DIR,'plugins/known_marketplaces.json'),JSON.stringify({fuzzydroid:{source:{source:'git',url:'http://127.0.0.1:9/fuzzydroid.git',ref:'v1.1.0'}}}));
  assert.deepEqual(marketplaceSource(env),{repo:'http://127.0.0.1:9/fuzzydroid.git',ref:'v1.1.0'});
  assert.deepEqual(tomlTable('venv_path = "C:\\\\Users\\\\a\\\\venv"\nnative_enabled = false\nmcp_port = 9010\nlist = [1]\n',null),{venv_path:'C:\\Users\\a\\venv',native_enabled:false,mcp_port:9010});
});

test('session start shows the saved notice only for this installed version and source',async t=>{
  const {savedNotice}=await import('../scripts/session-start.mjs');
  const cache=fixture(t),env={},config={source:repo,channel:'prerelease'};
  const save=(installed,update_available)=>fs.writeFileSync(path.join(cache,'update.json'),JSON.stringify({key:JSON.stringify([repo,'prerelease','',installed]),checkedAt:1,result:{installed,latest:'1.0.0',update_available}}));
  save('0.0.0-test.0',true);
  assert.equal(savedNotice({env,installed:'0.0.0-test.0',config,cache}),'fuzzydroid v1.0.0 is available (you have v0.0.0-test.0). Run /fuzzydroid:update');
  assert.equal(savedNotice({env:{CODEX_THREAD_ID:'fixture'},installed:'0.0.0-test.0',config,cache}),'fuzzydroid v1.0.0 is available (you have v0.0.0-test.0). Run $fuzzydroid:update');
  assert.equal(savedNotice({env,installed:'1.0.0',config,cache}),null);
  save('0.0.0-test.0',false);assert.equal(savedNotice({env,installed:'0.0.0-test.0',config,cache}),null);
  save('0.0.0-test.0',true);assert.equal(savedNotice({env:{FUZZYDROID_NO_UPDATE_CHECK:'1'},installed:'0.0.0-test.0',config,cache}),null);
});
test('the session-start hook is synchronous, prints only a saved notice and never fails the session',async t=>{
  const hooks=JSON.parse(fs.readFileSync(path.join(__dirname,'../hooks/hooks.json'),'utf8')).hooks.SessionStart[0].hooks[0];
  assert.equal(hooks.async,undefined);assert.match(hooks.command,/scripts\/session-start\.mjs/);
  const home=fixture(t),script=path.join(__dirname,'../scripts/session-start.mjs');
  const quiet=execFileSync(process.execPath,[script],{env:{...process.env,HOME:home},encoding:'utf8'});assert.equal(quiet,'');
});
test('session start names runtimes set up by an older release than the installed plugins, and only theirs',async t=>{
  const {laggingNotice}=await import('../scripts/session-start.mjs');
  const home=fixture(t),config=path.join(home,'.config/fuzzydroid'),cache=path.join(home,'cache/fuzzydroid'),root=path.join(cache,'fuzzydroid/0.3.0'),env={HOME:home};
  fs.mkdirSync(config,{recursive:true});for(const name of ['fuzzydroid/0.3.0','fusion/0.3.0','kicad/0.3.0'])fs.mkdirSync(path.join(cache,name),{recursive:true});
  const state=(kind,version)=>fs.writeFileSync(path.join(config,kind+'.toml'),'venv_path = "/v"\n'+(version?'plugin_version = "'+version+'"\n':''));
  assert.equal(laggingNotice({env,platform:'darwin',installed:'0.3.0',root}),null);
  state('fusion','0.3.0');state('kicad','0.3.0');assert.equal(laggingNotice({env,platform:'darwin',installed:'0.3.0',root}),null);
  state('fusion','0.2.0');state('kicad',null);
  // isaacsim's state is older too, but its plugin is not installed beside the core.
  state('isaacsim','0.1.0');
  assert.equal(laggingNotice({env,platform:'darwin',installed:'0.3.0',root}),'fuzzydroid: the Fusion 360 and KiCad setup is from an older release than v0.3.0. Run /fuzzydroid:update to bring it up to date.');
  assert.match(laggingNotice({env:{...env,CODEX_THREAD_ID:'x'},platform:'darwin',installed:'0.3.0',root}),/Run \$fuzzydroid:update/);
});
test('the session-start hook runs when a session starts, resumes or forks, not after /clear or compaction',()=>{
  const hooks=JSON.parse(fs.readFileSync(path.join(__dirname,'..','hooks','hooks.json'),'utf8')).hooks.SessionStart;
  assert.equal(hooks.length,1);const matcher=new RegExp('^(?:'+hooks[0].matcher+')$');
  assert.deepEqual(['startup','resume','clear','compact','fork'].filter(source=>matcher.test(source)),['startup','resume','fork']);
});
