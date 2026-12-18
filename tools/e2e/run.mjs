#!/usr/bin/env node
// End-to-end test of a fuzzydroid release and /fuzzydroid:update, with the real Claude Code and
// Codex CLIs, a local git server standing in for GitHub, Fusion's real setup and doctor, and fake
// KiCad and Isaac runtimes. Everything happens in a throwaway work folder: its own home, Claude
// Code config folder, Codex home and uv caches. See tools/e2e/README.md.
//
//   node tools/e2e/run.mjs [--work DIR] [--keep] [--only legacy,full,codex,hooks] [--port N] [--baseline REF] [--legacy REF]
//                          [--fake-fusion] [--claude PATH] [--codex PATH] [--git PATH] [--uv PATH] [--python PATH]
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {spawn,spawnSync} from 'node:child_process';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {which,invocation} from '../../plugins/fuzzydroid/scripts/programs.mjs';
import {digest,runtimeSource} from '../../plugins/fuzzydroid/scripts/runtimes.mjs';

const REPO=fileURLToPath(new URL('../../',import.meta.url)),HERE=fileURLToPath(new URL('./',import.meta.url));
const windows=process.platform==='win32',mac=process.platform==='darwin';
const option=(name,fallback)=>{const i=process.argv.indexOf('--'+name);return i>0?process.argv[i+1]:fallback;};
const flag=name=>process.argv.includes('--'+name);
// The public release before numbered releases: robo-docs, robo-render and a copied Fusion add-in,
// with no manifest version.
const BASELINE=option('baseline','6c9e709');
// The last commit before robodocs became robo-docs: fusion 0.2.0 with a linked add-in, kicad 0.1.0,
// the rest unnumbered.
const LEGACY=option('legacy','0c4a54b');
const PORT=Number(option('port','47612'));
const ONLY=(option('only','legacy,full,codex,hooks')).split(',');
// A fake Fusion runtime, for a computer where Fusion's real doctor would reach a Fusion that
// another account runs (an administrator's doctor tries other accounts' bridges).
const FAKE_FUSION=flag('fake-fusion');
const work=path.resolve(option('work',fs.mkdtempSync(path.join(os.tmpdir(),'fzd-e2e-'))));
const out=path.join(work,'out');fs.rmSync(out,{recursive:true,force:true});fs.mkdirSync(out,{recursive:true});

// ── Output and checks ────────────────────────────────────────────────────────
let transcript=path.join(out,'0-setup.txt');
const log=(...parts)=>{const text=parts.join(' ');console.log(text);fs.appendFileSync(transcript,text+'\n');};
const section=title=>log(`\n========== ${title} ==========`);
const failures=[],passes=[];
function check(ok,what,detail=''){
  (ok?passes:failures).push(what);
  log(`${ok?'PASS':'FAIL'} ${what}${!ok&&detail?'\n     '+String(detail).split('\n').join('\n     '):''}`);
  return ok;
}
const stage=name=>{transcript=path.join(out,name+'.txt');console.log(`\n>>> ${name} (${path.relative(work,transcript)})`);};

// ── Tools ────────────────────────────────────────────────────────────────────
const real=name=>option(name)||which(name);
const tools={claude:real('claude'),codex:real('codex'),git:real('git'),uv:real('uv'),node:process.execPath};
for(const [name,file]of Object.entries(tools))if(!file)throw Error(`${name} is not on PATH; pass --${name} PATH`);
const run=(file,args,{cwd,env,input,timeout=900000}={})=>{
  const how=invocation(file,args,env||process.env);
  const result=spawnSync(how.file,how.args,{cwd,env:how.env?{...(env||process.env),...how.env}:env,input,encoding:'utf8',timeout,windowsHide:true,maxBuffer:64*1024*1024,...how.options});
  return {status:result.status??-1,stdout:result.stdout||'',stderr:(result.stderr||'')+(result.error?String(result.error):'')};
};
const gitEnv={...process.env,GIT_CONFIG_NOSYSTEM:'1',GIT_TERMINAL_PROMPT:'0',GIT_AUTHOR_NAME:'e2e',GIT_AUTHOR_EMAIL:'e2e@example.com',GIT_COMMITTER_NAME:'e2e',GIT_COMMITTER_EMAIL:'e2e@example.com'};
function git(args,cwd){const r=run(tools.git,args,{cwd,env:gitEnv});if(r.status!==0)throw Error(`git ${args.join(' ')}: ${r.stderr}`);return r.stdout.trim();}
// release.mjs regenerates the Codex manifests with Python.
const python=option('python')||which('python3')||which('python')||run(tools.uv,['python','find','3.11']).stdout.trim();

// ── The release repository and its server ────────────────────────────────────
section('the commit under test');
const head=git(['rev-parse','HEAD'],REPO);
const dirty=git(['status','--porcelain'],REPO);
log(`repository ${REPO}\ncommit ${head}${dirty?'\nNOTE: uncommitted changes are not part of the test; it runs the commit.':''}`);
log(`claude ${tools.claude} (${run(tools.claude,['--version']).stdout.trim()})\ncodex ${tools.codex} (${run(tools.codex,['--version']).stdout.trim()})\ngit ${tools.git}\nuv ${tools.uv}\nnode ${tools.node} (${process.version})\npython ${python}\nplatform ${process.platform} ${os.release()}`);
const src=path.join(work,'src'),served=path.join(work,'srv'),bare=path.join(served,'fuzzydroid.git');
fs.rmSync(src,{recursive:true,force:true});fs.rmSync(served,{recursive:true,force:true});
git(['clone','-q','--no-checkout',REPO,src]);git(['checkout','-q','--detach',head],src);
const BASE=fs.readFileSync(path.join(src,'VERSION'),'utf8').trim();
const NEXT=BASE.replace(/^(\d+)\.(\d+)\.(\d+).*$/,(_,a,b,c)=>`${a}.${b}.${Number(c)+1}`);
git(['tag','v'+BASE],src);
// The next release, as tools/release.mjs makes one, with release notes of its own.
const bump=run(tools.node,[path.join(src,'tools/release.mjs'),'bump',NEXT],{cwd:src,env:{...process.env,PYTHON:python}});
if(bump.status!==0)throw Error('release.mjs bump: '+bump.stderr);
const changelog=path.join(src,'CHANGELOG.md');
fs.writeFileSync(changelog,fs.readFileSync(changelog,'utf8').replace('# Changelog\n\n',`# Changelog\n\n## ${NEXT}\n\nEnd-to-end test release ${NEXT}: nothing changes for you.\n\n`));
const checked=run(tools.node,[path.join(src,'tools/release.mjs'),'check'],{cwd:src});
check(checked.status===0&&checked.stdout.trim()===NEXT,`release.mjs bump ${NEXT} leaves every version in agreement`,checked.stderr);
git(['commit','-qam','release '+NEXT],src);git(['tag','v'+NEXT],src);
git(['init','-q','--bare',bare]);git(['symbolic-ref','HEAD','refs/heads/main'],bare);
// Each scenario starts from a server with no releases: the tags an earlier scenario published go.
function resetServer(){for(const tag of git(['--git-dir',bare,'tag','-l'],src).split('\n').filter(Boolean))git(['--git-dir',bare,'tag','-d',tag],src);}
function publish(ref,label){
  const tags=git(['tag','--points-at',ref],src).split('\n').filter(Boolean);
  git(['push','-q','-f',bare,`${ref}^{commit}:refs/heads/main`,...tags.map(t=>`refs/tags/${t}:refs/tags/${t}`)],src);
  log(`published ${label}: main is ${git(['rev-parse','--short',ref+'^{commit}'],src)}${tags.length?', tags '+tags.join(' '):''}`);
}
const requests=path.join(work,'requests.log');fs.writeFileSync(requests,'');
const server=spawn(tools.node,[path.join(HERE,'serve.mjs'),served,String(PORT),requests,tools.git],{stdio:['ignore','pipe','inherit'],windowsHide:true});
await new Promise((resolve,reject)=>{server.stdout.on('data',d=>String(d).includes('listening')&&resolve());server.on('exit',code=>reject(Error('git server exited '+code)));});
const URL_=`http://127.0.0.1:${PORT}/fuzzydroid.git`;
log(`git server ${URL_} serving ${bare}; releases v${BASE} (the commit under test) and v${NEXT}`);
const refsFetched=()=>fs.readFileSync(requests,'utf8').split('\n').filter(l=>l.includes('/info/refs')).length;

// ── A throwaway machine ──────────────────────────────────────────────────────
const KEEP=windows?['SystemRoot','SystemDrive','windir','ComSpec','PATHEXT','TEMP','TMP','ProgramFiles','ProgramFiles(x86)','ProgramW6432','ProgramData','CommonProgramFiles','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS','OS','USERNAME','USERDOMAIN','COMPUTERNAME','PSModulePath','ALLUSERSPROFILE','PUBLIC']
  :['TMPDIR','USER','LOGNAME','LANG','LC_ALL','TERM'];
function machine(name){
  const root=path.join(work,name);fs.rmSync(root,{recursive:true,force:true});
  const home=path.join(root,'home'),bin=path.join(root,'bin');fs.mkdirSync(home,{recursive:true});fs.mkdirSync(bin);
  const env={};for(const key of KEEP){const value=Object.entries(process.env).find(([k])=>k.toUpperCase()===key.toUpperCase())?.[1];if(value!==undefined)env[key]=value;}
  const system=windows?[path.join(env.SystemRoot,'System32'),env.SystemRoot,path.join(env.SystemRoot,'System32','WindowsPowerShell','v1.0')]:['/usr/bin','/bin','/usr/sbin','/sbin'];
  const folders=[bin,...new Set(Object.values(tools).map(f=>path.dirname(f))),...system];
  Object.assign(env,{PATH:folders.join(path.delimiter),HOME:home,CLAUDE_CONFIG_DIR:path.join(home,'.claude'),CODEX_HOME:path.join(home,'.codex'),
    GIT_CONFIG_NOSYSTEM:'1',GIT_CONFIG_GLOBAL:path.join(home,'.gitconfig'),GIT_TERMINAL_PROMPT:'0',
    UV_CACHE_DIR:path.join(work,'uv-cache'),UV_PYTHON_INSTALL_DIR:path.join(work,'uv-python'),
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC:'1',DISABLE_AUTOUPDATER:'1',
    FZD_E2E_REAL_UV:tools.uv,FZD_E2E_LOG:path.join(root,'fake-runtimes.log'),...(FAKE_FUSION?{FZD_E2E_FAKE_FUSION:'1'}:{}),
    // Fusion's bridge is looked for only inside this home; no Fusion runs here.
    FUSION_BRIDGE_SOCKET:path.join(home,'no-fusion-here.sock')});
  if(windows)Object.assign(env,{USERPROFILE:home,APPDATA:path.join(home,'AppData','Roaming'),LOCALAPPDATA:path.join(home,'AppData','Local'),HOMEDRIVE:home.slice(0,2),HOMEPATH:home.slice(2)});
  for(const dir of [env.CODEX_HOME,env.APPDATA,env.LOCALAPPDATA].filter(Boolean))fs.mkdirSync(dir,{recursive:true});
  fs.writeFileSync(env.FZD_E2E_LOG,'');
  // uv: the fake runtimes' stand-in, through a launcher like the ones npm writes.
  const fakeUv=path.join(HERE,'fake-uv.mjs');
  if(windows)fs.writeFileSync(path.join(bin,'uv.cmd'),`@"${tools.node}" "${fakeUv}" %*\r\n`);
  else{fs.writeFileSync(path.join(bin,'uv'),`#!/bin/sh\nexec "${tools.node}" "${fakeUv}" "$@"\n`,{mode:0o755});
    // ps for Fusion's setup: Fusion runs only when FZD_E2E_FUSION_RUNNING says so.
    fs.writeFileSync(path.join(bin,'ps'),'#!/bin/sh\n[ -n "$FZD_E2E_FUSION_RUNNING" ] && echo "4242 /Applications/Autodesk Fusion.app/Contents/MacOS/Autodesk Fusion"\nexit 0\n',{mode:0o755});}
  const config=windows?path.join(env.APPDATA,'fuzzydroid'):path.join(home,'.config','fuzzydroid');
  const data=windows?path.join(env.LOCALAPPDATA,'fuzzydroid'):path.join(home,'.local','share','fuzzydroid');
  const fusion=windows?path.join(env.APPDATA,'Autodesk','Autodesk Fusion 360'):path.join(home,'Library','Application Support','Autodesk','Autodesk Fusion 360');
  const kicadPlugins=windows?path.join(env.APPDATA,'kicad','10.0','scripting','plugins'):mac?path.join(home,'Library','Preferences','kicad','10.0','scripting','plugins'):path.join(home,'.config','kicad','10.0','scripting','plugins');
  const project=path.join(home,'project');fs.mkdirSync(project);
  const m={name,root,home,env,config,data,fusion,kicadPlugins,project,uv:path.join(bin,windows?'uv.cmd':'uv'),addin:path.join(fusion,'API','AddIns','fusion_bridge'),list:path.join(fusion,'e2e-user','JSLoadedScriptsinfo')};
  m.sh=(file,args,options={})=>{
    const result=run(tools[file]||file,args,{cwd:home,...options,env:{...env,...options.env}});
    log(`$ ${file} ${args.join(' ')}${options.cwd?`   (in ${options.cwd})`:''}\n${(result.stdout+result.stderr).trim().split('\n').slice(0,options.lines??12).map(l=>'  '+l).join('\n')}${result.status?`\n  (exit ${result.status})`:''}`);
    return result;
  };
  m.json=(file,args,options)=>{const r=m.sh(file,args,{...options,lines:0});try{return JSON.parse(r.stdout);}catch{throw Error(`${file} ${args.join(' ')} returned no JSON: ${r.stdout}${r.stderr}`);}};
  m.claudePlugins=()=>m.json('claude',['plugin','list','--json']).filter(p=>p.id.endsWith('@fuzzydroid'));
  m.codexPlugins=()=>m.json('codex',['plugin','list','--json']).installed.filter(p=>p.marketplaceName==='fuzzydroid');
  m.root=id=>m.claudePlugins().find(p=>p.id===id&&p.scope==='user')?.installPath;
  m.state=kind=>{const file=path.join(config,kind+'.toml');return fs.existsSync(file)?Object.fromEntries(fs.readFileSync(file,'utf8').trim().split(/\r?\n/).filter(l=>l.includes(' = ')).map(l=>{const i=l.indexOf(' = ');let v=l.slice(i+3);try{v=JSON.parse(v);}catch{}return [l.slice(0,i),v];})):null;};
  return m;
}
// Each app's fuzzydroid plugins as a person would check them: Claude Code's list, and Codex's
// list, settings tables and cached copies (Codex keeps a table and copy it no longer lists).
function plugins(m){
  const config=fs.readFileSync(path.join(m.env.CODEX_HOME,'config.toml'),'utf8'),cache=path.join(m.env.CODEX_HOME,'plugins','cache','fuzzydroid');
  const enabled=id=>{const section=config.split('[plugins.'+JSON.stringify(id)+']')[1]?.split(/\r?\n\[/)[0];return section?/enabled = true/.test(section):true;};
  const cached=name=>{try{return fs.readdirSync(path.join(cache,name)).map(v=>JSON.parse(fs.readFileSync(path.join(cache,name,v,'.codex-plugin','plugin.json'),'utf8')).version||'unnumbered').join(',');}catch{return 'none';}};
  const codex=m.codexPlugins().map(r=>[r.pluginId,enabled(r.pluginId),cached(r.name)]).sort();
  return {
    claude:m.claudePlugins().map(r=>[r.id,r.scope,r.version,r.enabled,r.projectPath||'']).sort(),
    codex,codexTables:[...config.matchAll(/^\[plugins\."([^"]+@fuzzydroid)"\]/gm)].map(x=>x[1]).filter(id=>!codex.some(r=>r[0]===id)),
    codexCache:fs.existsSync(cache)?fs.readdirSync(cache).filter(name=>!codex.some(r=>r[0]===name+'@fuzzydroid')&&!name.startsWith('plugin-install-')):[],
  };
}
// Every file a runtime upgrade can change, by digest.
function runtimes(m){
  const files={};
  const add=file=>{if(fs.existsSync(file)||isLink(file))files[path.relative(m.home,file)]=digest(file);};
  if(fs.existsSync(m.config))for(const f of fs.readdirSync(m.config).filter(f=>f.endsWith('.toml')))add(path.join(m.config,f));
  for(const kind of ['fusion','kicad','isaacsim','isaaclab'])add(path.join(m.data,kind,'venv'));
  add(m.addin);add(m.list);add(path.join(m.kicadPlugins,'fzd_kicad_loader.py'));
  return files;
}
// A path as the venv records it: resolved through any link, as /tmp is on macOS.
const realPath=file=>{try{return fs.realpathSync(file);}catch{return file;}};
const isLink=file=>{try{return fs.lstatSync(file).isSymbolicLink();}catch{return false;}};
const diff=(a,b)=>JSON.stringify(a,null,1)===JSON.stringify(b,null,1)?'':`before ${JSON.stringify(a,null,1)}\nafter ${JSON.stringify(b,null,1)}`;

// Plan and apply an update with the installed core, as /fuzzydroid:update does.
// The plugin folders Codex keeps for a plugin, one per version.
const codexFolders=(m,name)=>{const base=path.join(m.env.CODEX_HOME,'plugins','cache','fuzzydroid',name);return fs.existsSync(base)?fs.readdirSync(base).filter(v=>!v.startsWith('.')).map(v=>path.join(base,v)):[];};
// The installed core's update script: Claude Code's, else Codex's.
const coreScript=m=>path.join(m.claudePlugins().find(p=>p.id==='fuzzydroid@fuzzydroid')?.installPath||codexFolders(m,'fuzzydroid')[0],'scripts','update.mjs');
const cacheOf=m=>windows?path.join(m.env.LOCALAPPDATA,'fuzzydroid','cache'):path.join(m.home,'.cache','fuzzydroid');
function update(m,label,extra={}){
  const script=coreScript(m);
  const planned=m.sh('node',[script,'plan'],{env:extra,lines:0});
  let plan;try{plan=JSON.parse(planned.stdout);}catch{check(false,`${label}: plan`,planned.stderr);return {};}
  fs.writeFileSync(path.join(out,`plan-${label}.json`),JSON.stringify(plan,null,2));
  log(`plan: installed ${plan.installed}${plan.installedTag?' (tagged)':' (no tag)'}, latest ${plan.latest}, ref ${plan.ref}, runtimes ${plan.runtimes.join(', ')||'none'} ${JSON.stringify(plan.runtimeVersions)}\n${plan.providers.map(p=>`  ${p.host}: `+p.plugins.map(x=>`${x.name} ${x.version}${x.enabled===false?' (disabled)':''}`).join(', ')).join('\n')}\nmigrations ${JSON.stringify(plan.migrations)}\nnotes:\n${plan.notes.split('\n').map(l=>'  | '+l).join('\n')}`);
  const applied=m.sh('node',[script,'apply','--plan',plan.planFile,'--yes'],{env:extra,lines:0});
  let result;try{result=JSON.parse(applied.stdout);}catch{check(false,`${label}: apply returns its result`,applied.stdout+applied.stderr);return {plan};}
  fs.writeFileSync(path.join(out,`apply-${label}.json`),JSON.stringify(result,null,2));
  log(`apply (exit ${applied.status}): ${JSON.stringify({ok:result.ok,message:result.message,error:result.error,rolledBack:result.rolledBack,rollbackErrors:result.rollbackErrors,pending:result.pending,skipped:result.skipped,notes:result.notes},null,1)}`);
  for(const r of result.runtimes||[])log(`  runtime ${r.plugin}: health ${r.health.ok?'ok':'FAILED'}; reported, not failing: ${r.health.ignored.map(i=>i.name+' ('+i.detail+')').join('; ')||'none'}`);
  if(result.rechecked)for(const r of result.rechecked)log(`  rechecked after rollback: ${JSON.stringify(r)}`);
  if(!result.ok)log(`recovery: ${result.recovery}`);
  return {plan,result};
}
// Do what a failed update's recovery says, as a person would: set the refs it names, then run each
// command after "then run", from the folder a "(from DIR)" note names.
function followRecovery(m,text){
  const ref=text.match(/pin the fuzzydroid marketplace back to (v[\d.]+)/)?.[1];
  if(!ref){log('recovery names no tag: nothing to run');return 0;}
  const settings=path.join(m.env.CLAUDE_CONFIG_DIR,'settings.json'),declared=fs.existsSync(settings)?JSON.parse(fs.readFileSync(settings,'utf8')):{};
  if(declared.extraKnownMarketplaces?.fuzzydroid){declared.extraKnownMarketplaces.fuzzydroid.source.ref=ref;fs.writeFileSync(settings,JSON.stringify(declared,null,2));log(`set extraKnownMarketplaces.fuzzydroid.source.ref = "${ref}" in settings.json`);}
  const config=path.join(m.env.CODEX_HOME,'config.toml'),toml=fs.readFileSync(config,'utf8'),pinned=/(\[marketplaces\.fuzzydroid\][^[]*?ref = )"[^"]*"/;
  fs.writeFileSync(config,pinned.test(toml)?toml.replace(pinned,'$1"'+ref+'"'):toml.replace(/\[marketplaces\.fuzzydroid\]\r?\n/,m=>m+'ref = "'+ref+'"\n'));log(`set ref = "${ref}" under [marketplaces.fuzzydroid] in config.toml`);
  let failed=0;
  for(const part of text.split(' | '))for(let step of part.slice(part.indexOf('then run ')+9).replace(/\. Keep the runtime backup until verified\.$/,'').split('; ')){
    let cwd=m.home,disabled;
    const off=step.match(/^(.*) \(it was disabled: set enabled = false under \[plugins\."(.+)"\] in config\.toml afterwards\)$/);if(off)[,step,disabled]=off;
    const from=step.match(/^(.*) \(from (.*)\)$/);if(from)[,step,cwd]=from;
    const [bin,...args]=step.split(' ');
    if(m.sh(bin,args,{cwd}).status!==0)failed++;
    if(disabled){const t=fs.readFileSync(config,'utf8'),h='[plugins.'+JSON.stringify(disabled)+']';fs.writeFileSync(config,t.replace(h+'\nenabled = true',h+'\nenabled = false'));log(`set enabled = false under ${h}`);}
  }
  return failed;
}
// The session-start hook as an app runs it: its command, with ${CLAUDE_PLUGIN_ROOT} filled in.
function sessionStart(m,core,extra={}){
  const command=JSON.parse(fs.readFileSync(path.join(core,'hooks','hooks.json'),'utf8')).hooks.SessionStart[0].hooks[0].command.replaceAll('${CLAUDE_PLUGIN_ROOT}',core);
  const env={...m.env,CLAUDE_PLUGIN_ROOT:core,...extra};
  const r=windows?spawnSync(env.ComSpec||'cmd.exe',['/d','/s','/c',`"${command}"`],{env,encoding:'utf8',windowsVerbatimArguments:true,windowsHide:true}):spawnSync('/bin/sh',['-c',command],{env,encoding:'utf8'});
  log(`session start${extra.PLUGIN_ROOT?' (Codex)':''}: ${command}\n  printed: ${JSON.stringify(r.stdout.trim())}${r.status?` (exit ${r.status}) ${r.stderr}`:''}`);
  return r.stdout.trim()?JSON.parse(r.stdout).systemMessage:'';
}
async function settled(m){
  // The detached check saves its result, then removes its lock.
  const cache=cacheOf(m);
  for(let i=0;i<100;i++){if(fs.existsSync(path.join(cache,'update.json'))&&!fs.existsSync(path.join(cache,'check.lock'))){try{if(JSON.parse(fs.readFileSync(path.join(cache,'update.json'),'utf8')).result!==undefined)return cache;}catch{/* being written */}}await new Promise(r=>setTimeout(r,200));}
  return cache;
}
function addinList(m,folders){
  fs.mkdirSync(path.dirname(m.list),{recursive:true});
  fs.writeFileSync(m.list,JSON.stringify({loadedScripts:folders.map(folder=>({name:'fusion_bridge',path:folder.replaceAll('\\','/')+'/fusion_bridge.py',location:3,isRemoved:false,isFavorite:false,runOnStartup:true}))},null,'\t'));
}
const uvRun=(root,pkg,args)=>['run','--no-project','--python','3.11','--with-editable',path.join(root,'lib',pkg),...args];
// The Fusion runtime as the legacy release's own setup made it, Fusion's add-in list as Fusion
// keeps it after starting with that install.
function legacyFusion(m){
  fs.mkdirSync(path.join(m.fusion,'API'),{recursive:true});
  const root=m.root('fusion@fuzzydroid');
  const setup=m.sh(m.uv,uvRun(root,'fuzzydroid_fusion',['python','-m','fuzzydroid_fusion.setup']),{env:{CLAUDE_PLUGIN_ROOT:root},lines:30});
  const state=m.state('fusion');
  check(setup.status===0&&state?.plugin_version==='0.2.0'&&state.addin_symlink_path===m.addin&&isLink(m.addin),'the legacy release\'s Fusion setup links the add-in and records 0.2.0',JSON.stringify(state));
  addinList(m,[m.addin,fs.realpathSync(m.addin)]);
}
// Fusion as the public release's own setup made it from `root`: a copied add-in, recorded as 0.2.0.
function publicFusion(m,root){
  fs.mkdirSync(path.join(m.fusion,'API'),{recursive:true});
  const setup=m.sh(m.uv,uvRun(root,'fuzzydroid_fusion',['python','-m','fuzzydroid_fusion.setup']),{env:{CLAUDE_PLUGIN_ROOT:root},lines:30});
  const state=m.state('fusion');
  check(setup.status===0&&state?.addin_mode==='copy'&&state.plugin_version===(FAKE_FUSION?'unnumbered':'0.2.0')&&!isLink(m.addin),'the public release\'s Fusion setup copies the add-in and records '+(FAKE_FUSION?'no version':'0.2.0'),JSON.stringify(state));
  addinList(m,[m.addin]);
}
// A fake runtime's state as its setup records it, its venv recording `root` as the plugin folder it runs from.
function fakeRuntime(m,kind,state,root){
  fs.mkdirSync(m.config,{recursive:true});
  fs.writeFileSync(path.join(m.config,kind+'.toml'),Object.entries(state).map(([k,v])=>`${k} = ${JSON.stringify(v)}`).join('\n')+'\n');
  fs.mkdirSync(state.venv_path,{recursive:true});fs.writeFileSync(path.join(state.venv_path,'marker'),`fake ${kind} venv from the earlier release\n`);
  const record=path.join(state.venv_path,...(windows?['Lib']:['lib','python3.11']),'site-packages',`fuzzydroid_${kind}-0.dist-info`);fs.mkdirSync(record,{recursive:true});
  fs.writeFileSync(path.join(record,'direct_url.json'),JSON.stringify({url:pathToFileURL(path.join(root,'lib','fuzzydroid_'+kind)).href,dir_info:{editable:true}}));
  log(`${kind}.toml: ${JSON.stringify(state)}; runs from ${path.relative(m.home,root)}`);
}
function disableInCodex(m,id){
  const toml=path.join(m.env.CODEX_HOME,'config.toml'),header='[plugins.'+JSON.stringify(id)+']';
  fs.writeFileSync(toml,fs.readFileSync(toml,'utf8').replace(header+'\nenabled = true',header+'\nenabled = false'));
}
// The fzd-fusion the runtime runs: its venv's, or with a fake runtime, the installed plugin's.
function fusionVersion(m){
  if(FAKE_FUSION)return m.sh(m.uv,uvRun(runtimeSource({kind:'fusion',state:m.state('fusion')})||m.root('fusion@fuzzydroid'),'fuzzydroid_fusion',['fzd-fusion','--version'])).stdout.trim();
  const cli=windows?path.join(m.data,'fusion','venv','Scripts','fzd-fusion.exe'):path.join(m.data,'fusion','venv','bin','fzd-fusion');
  return m.sh(cli,['--version']).stdout.trim();
}
// The release notes' steps for getting /fuzzydroid:update: in Claude Code, and in Codex, with or
// without adding the core there.
function byHand(m,{claude=true,codexCore=true}={}){
  section('get the update command by hand once, as the release notes say');
  if(claude){m.sh('claude',['plugin','marketplace','update','fuzzydroid']);m.sh('claude',['plugin','install','fuzzydroid@fuzzydroid','--scope','user']);}
  m.sh('codex',['plugin','marketplace','upgrade','fuzzydroid']);
  if(codexCore)m.sh('codex',['plugin','add','fuzzydroid@fuzzydroid','--json']);
  const codexFusion=path.join(m.env.CODEX_HOME,'plugins','cache','fuzzydroid','fusion');
  log(`Codex's copy of fusion after the marketplace refresh: ${fs.existsSync(codexFusion)?fs.readdirSync(codexFusion).map(v=>v+' '+(JSON.parse(fs.readFileSync(path.join(codexFusion,v,'.codex-plugin','plugin.json'),'utf8')).version||'unnumbered')).join(', '):'none'}`);
}
function fusionUpgraded(m,label){
  const state=m.state('fusion');
  check(state.plugin_version===BASE&&state.addin_mode==='copy'&&state.addin_path===m.addin&&!state.addin_symlink_path,`${label}: Fusion's state records v${BASE} and a copied add-in`,JSON.stringify(state));
  check(!isLink(m.addin)&&fs.existsSync(path.join(m.addin,'fusion_bridge.py')),`${label}: the add-in is a copy in Fusion's add-ins folder, not a link`);
  check(fusionVersion(m)===`fzd-fusion, version ${BASE}`,`${label}: fzd-fusion --version prints ${BASE}`);
  const listed=JSON.parse(fs.readFileSync(m.list,'utf8')).loadedScripts.map(e=>e.path);
  check(listed.length===1&&path.normalize(listed[0])===path.normalize(path.join(m.addin,'fusion_bridge.py').replaceAll('\\','/')),`${label}: Fusion's add-in list keeps only the installed copy`,JSON.stringify(listed));
}

// ── Scenario: Fusion linked by the legacy release, and robodocs ─────────────
if(ONLY.includes('legacy')){
  stage('1-legacy');const m=machine('legacy');
  section(`install the legacy release (${LEGACY}): fusion (recorded as 0.2.0) and robodocs (project scope, disabled), in both apps`);
  resetServer();publish(LEGACY,'the legacy release');
  m.sh('claude',['plugin','marketplace','add',URL_]);m.sh('claude',['plugin','install','fusion@fuzzydroid','--scope','user']);
  m.sh('claude',['plugin','install','robodocs@fuzzydroid','--scope','project'],{cwd:m.project});
  m.sh('claude',['plugin','disable','robodocs@fuzzydroid','--scope','project'],{cwd:m.project});
  m.sh('codex',['plugin','marketplace','add',URL_]);m.sh('codex',['plugin','add','fusion@fuzzydroid','--json']);m.sh('codex',['plugin','add','robodocs@fuzzydroid','--json']);
  disableInCodex(m,'robodocs@fuzzydroid');
  check(m.claudePlugins().find(p=>p.id==='fusion@fuzzydroid')?.version==='0.2.0','Claude Code lists fusion at 0.2.0');
  legacyFusion(m);
  publish('v'+BASE,`v${BASE}`);byHand(m);
  const before=runtimes(m);
  // The first update moves robodocs, whether Fusion runs then or not.
  const migrates=plan=>check(JSON.stringify(plan?.migrations?.map(x=>[x.host,x.from,x.to,x.scope||'']))===JSON.stringify([['claude','robodocs','robo-docs','project'],['codex','robodocs','robo-docs','']]),'the plan moves robodocs to robo-docs in both apps',JSON.stringify(plan?.migrations));
  if(mac||FAKE_FUSION){
    section('update while Fusion runs: Fusion\'s step waits, the rest completes');
    const {plan,result}=update(m,'legacy-fusion-running',{FZD_E2E_FUSION_RUNNING:'1'});
    migrates(plan);
    check(plan?.installed==='unnumbered','the plan counts the install as unnumbered (robodocs carries no version)',plan?.installed);
    check(plan?.installedTag===false,'an unnumbered install has no tag, so recovery would name none');
    check(result?.ok===true&&result.pending?.[0]?.plugin==='fusion'&&result.pending[0].functional===true&&/Quit Fusion \(or ask your agent to\), then run the update again/.test(result.message),'the update succeeds with Fusion pending and says to quit Fusion and then run the update again',result?.message);
    check(!diff(before,runtimes(m)),'Fusion\'s runtime is exactly as before: the linked add-in, venv, state and add-in list',diff(before,runtimes(m)));
    check(m.claudePlugins().every(p=>p.version===BASE),`every Claude Code plugin is on v${BASE}`);
    check(/Fusion 360 setup is from an older release/.test(sessionStart(m,m.root('fuzzydroid@fuzzydroid'))),'the next session start says Fusion\'s setup is behind');
  }else log('(Fusion-running step: on macOS, or with --fake-fusion, where the test can stand in for a running Fusion)');
  section('update with Fusion closed: robodocs becomes robo-docs');
  const {plan,result}=update(m,'legacy');
  if(!(mac||FAKE_FUSION))migrates(plan);
  check(/Still have robodocs\?\*\* The update replaces it with robo-docs/.test(plan?.notes.replace(/\s+/g,' ')||''),'the notes say the update replaces robodocs with robo-docs');
  check(new RegExp(`^## ${BASE.replaceAll('.','\\.')}`,'m').test(plan?.notes||''),`the plan shows the v${BASE} notes`);
  check(result?.ok===true&&result.message===`all good on v${BASE}`,'the update succeeds',JSON.stringify(result?.error||result?.message));
  check(result?.runtimes?.find(r=>r.plugin==='fusion')?.health.ok===true,'Fusion\'s doctor passes after its setup (bridge reported, not failing)');
  fusionUpgraded(m,'legacy');
  const now=plugins(m);
  check(now.claude.some(r=>r[0]==='robo-docs@fuzzydroid'&&r[1]==='project'&&r[3]===false)&&!now.claude.some(r=>r[0]==='robodocs@fuzzydroid'),'Claude Code: robo-docs in robodocs\' project scope, still disabled; robodocs gone',JSON.stringify(now.claude));
  check(now.codex.some(r=>r[0]==='robo-docs@fuzzydroid'&&r[1]===false)&&!now.codexTables.length&&!now.codexCache.includes('robodocs'),'Codex: robo-docs disabled like robodocs was; robodocs\' table and copy gone',JSON.stringify(now));
  check(now.codex.every(r=>r[2]===BASE),`every Codex plugin is on v${BASE}`,JSON.stringify(now.codex));
  check(!sessionStart(m,m.root('fuzzydroid@fuzzydroid')),'the next session start is quiet');
}

// ── Scenario: the public release, every plugin and runtime, notices, a failure and its recovery ──
if(ONLY.includes('full')){
  stage('2-full');const m=machine('full');
  section(`install the public release (${BASELINE}): robo-docs (project scope, disabled), robo-render and the four runtime plugins`);
  resetServer();publish(BASELINE,'the public release');
  m.sh('claude',['plugin','marketplace','add',URL_]);
  m.sh('claude',['plugin','install','robo-docs@fuzzydroid','--scope','project'],{cwd:m.project});
  m.sh('claude',['plugin','disable','robo-docs@fuzzydroid','--scope','project'],{cwd:m.project});
  for(const p of ['fusion','kicad','isaacsim','isaaclab','robo-render'])m.sh('claude',['plugin','install',p+'@fuzzydroid','--scope','user']);
  m.sh('codex',['plugin','marketplace','add',URL_]);for(const p of ['robo-docs','fusion','robo-render'])m.sh('codex',['plugin','add',p+'@fuzzydroid','--json']);
  disableInCodex(m,'robo-docs@fuzzydroid');
  publicFusion(m,m.root('fusion@fuzzydroid'));
  section('KiCad, Isaac Sim and Isaac Lab runtimes as their setups recorded them (fake runtimes)');
  const loader=path.join(m.kicadPlugins,'fzd_kicad_loader.py');fs.mkdirSync(m.kicadPlugins,{recursive:true});fs.writeFileSync(loader,'# fuzzydroid kicad loader from the public release\n');
  const states={
    kicad:{venv_path:path.join(m.data,'kicad','venv'),plugin_version:'0.1.0',plugin_root:m.root('kicad@fuzzydroid'),kicad_cli:windows?'C:\\Program Files\\KiCad\\10.0\\bin\\kicad-cli.exe':'/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli',native_enabled:true,loader_path:loader},
    isaacsim:{venv_path:path.join(m.data,'isaacsim','venv'),variant:mac?'viewer':'pip',mcp_port:9009},
    isaaclab:{venv_path:path.join(m.data,'isaaclab','venv'),variant:'source',lab_root:path.join(m.home,'IsaacLab'),mcp_port:9010},
  };
  for(const [kind,state]of Object.entries(states))fakeRuntime(m,kind,state,m.root(kind+'@fuzzydroid'));
  // Updating from Claude Code, without adding the core to Codex by hand: the update adds it there.
  publish('v'+BASE,`v${BASE}`);byHand(m,{codexCore:false});

  section(`update to v${BASE}: every runtime is set up again, and Codex gets the core`);
  let {plan,result}=update(m,'full-'+BASE);
  check(plan?.installed==='unnumbered','the plan counts the public release as unnumbered (its manifests carry no version)',plan?.installed);
  check(JSON.stringify(plan?.additions)===JSON.stringify([{host:'codex',plugin:'fuzzydroid'}]),'the plan adds the core to Codex',JSON.stringify(plan?.additions));
  check(result?.ok===true&&result.message===`all good on v${BASE}`,'the update succeeds',result?.error);
  let now=plugins(m);
  check(now.codex.some(r=>r[0]==='fuzzydroid@fuzzydroid'&&r[2]===BASE),'Codex has the core now',JSON.stringify(now.codex));
  check(now.claude.some(r=>r[0]==='robo-docs@fuzzydroid'&&r[1]==='project'&&r[3]===false)&&now.codex.some(r=>r[0]==='robo-docs@fuzzydroid'&&r[1]===false),'robo-docs stays in its project scope and disabled, in both apps',JSON.stringify(now));
  for(const kind of ['kicad','isaacsim','isaaclab'])check(m.state(kind).plugin_version===BASE&&fs.readFileSync(path.join(states[kind].venv_path,'marker'),'utf8').includes(BASE),`${kind}'s runtime is set up from v${BASE}`);
  check(fs.readFileSync(loader,'utf8').includes(BASE),'KiCad\'s loader comes from v'+BASE);
  fusionUpgraded(m,'full');
  const core=m.root('fuzzydroid@fuzzydroid');

  section(`v${NEXT} is published: the daily notice`);
  publish('v'+NEXT,`v${NEXT}`);
  const cache=cacheOf(m);
  fs.rmSync(path.join(cache,'update.json'),{force:true});
  const refs0=refsFetched();
  check(sessionStart(m,core)==='','the first session start prints nothing and checks in the background');
  await settled(m);
  const saved=JSON.parse(fs.readFileSync(path.join(cache,'update.json'),'utf8'));log(`saved check: ${JSON.stringify(saved)}`);
  check(saved.result?.update_available===true&&saved.result.latest===NEXT,'the background check found v'+NEXT);
  const refs1=refsFetched();check(refs1===refs0+1,'that check asked the server once',`${refs0} -> ${refs1}`);
  check(sessionStart(m,core)===`fuzzydroid v${NEXT} is available (you have v${BASE}). Run /fuzzydroid:update`,'the next session start shows the notice for Claude Code');
  check(sessionStart(m,core,{PLUGIN_ROOT:core})===`fuzzydroid v${NEXT} is available (you have v${BASE}). Run $fuzzydroid:update`,'and for Codex, with its command');
  await settled(m);
  const notice=m.sh('node',[path.join(core,'scripts','check.mjs'),'--notice']);
  check(notice.stdout.includes(`v${NEXT} is available`),'an explicit check the same day reports it from the saved result');
  check(refsFetched()===refs1,'no session start or check that day asked the server again',`${refs1} -> ${refsFetched()}`);
  check(sessionStart(m,core,{FUZZYDROID_NO_UPDATE_CHECK:'1'})==='','FUZZYDROID_NO_UPDATE_CHECK=1 silences it');
  fs.writeFileSync(path.join(m.config,'settings.json'),'{"checkUpdates": false}');
  check(sessionStart(m,core)==='','checkUpdates false in settings.json silences it');fs.rmSync(path.join(m.config,'settings.json'));

  section(`update to v${NEXT} with KiCad's doctor failing: the runtimes roll back; following the recovery returns the plugins`);
  const pluginsBefore=plugins(m),runtimesBefore=runtimes(m);
  ({plan,result}=update(m,'full-'+NEXT+'-failing',{FZD_E2E_FAIL:'kicad@'+NEXT}));
  check(plan?.installed===BASE&&plan.installedTag===true,`the plan counts the install as v${BASE}, which has a tag`);
  check(result?.ok===false&&/kicad is unhealthy after its upgrade: artifacts: Dependency drift/.test(result.error),'the update fails on KiCad\'s doctor',result?.error);
  check(result?.rolledBack===true&&!result.rollbackErrors?.length,'the runtimes it touched are restored',JSON.stringify(result?.rollbackErrors));
  check(result?.rechecked?.find(r=>r.plugin==='fusion')?.ok===true,'the restored Fusion runtime passes the previous release\'s doctor',JSON.stringify(result?.rechecked));
  check(!diff(runtimesBefore,runtimes(m)),'every runtime file is exactly as before the update',diff(runtimesBefore,runtimes(m)));
  check(new RegExp(`To return plugins to v${BASE.replaceAll('.','\\.')}`).test(result?.recovery||''),`the recovery returns plugins to v${BASE}`);
  section('follow the printed recovery');
  check(followRecovery(m,result?.recovery||'')===0,'every recovery command succeeds');
  check(!diff(pluginsBefore,plugins(m)),`both apps hold exactly the plugins they had before, on v${BASE}`,diff(pluginsBefore,plugins(m)));

  section(`update to v${NEXT} again, without the failure`);
  ({plan,result}=update(m,'full-'+NEXT));
  check(result?.ok===true&&result.message===`all good on v${NEXT}`,'the update succeeds',result?.error);
  now=plugins(m);
  check(now.claude.every(r=>r[2]===NEXT)&&now.codex.every(r=>r[2]===NEXT),`every plugin in both apps is on v${NEXT}`,JSON.stringify(now));
  for(const kind of ['fusion','kicad','isaacsim','isaaclab'])check(m.state(kind).plugin_version===NEXT,`${kind}'s state records v${NEXT}`);
  check(!sessionStart(m,m.root('fuzzydroid@fuzzydroid')),'the next session start is quiet');
}

// ── Scenario: Codex only, runtimes set up from Codex's plugin folders ────────
if(ONLY.includes('codex')){
  stage('3-codex');const m=machine('codex');
  section(`Codex only, from the public release (${BASELINE}): Fusion and KiCad set up from Codex's own plugin folders`);
  resetServer();publish(BASELINE,'the public release');
  m.sh('codex',['plugin','marketplace','add',URL_]);m.sh('codex',['plugin','add','fusion@fuzzydroid','--json']);m.sh('codex',['plugin','add','kicad@fuzzydroid','--json']);
  const publicRoot=codexFolders(m,'fusion')[0];
  publicFusion(m,publicRoot);
  check(realPath(runtimeSource({kind:'fusion',state:m.state('fusion')})||'')===realPath(publicRoot),`Fusion's venv runs from Codex's folder (${path.relative(m.home,publicRoot)})`,runtimeSource({kind:'fusion',state:m.state('fusion')}));
  fakeRuntime(m,'kicad',{venv_path:path.join(m.data,'kicad','venv'),plugin_version:'0.1.0',native_enabled:false},codexFolders(m,'kicad')[0]);
  publish('v'+BASE,`v${BASE}`);byHand(m,{claude:false});
  check(!fs.existsSync(publicRoot),'refreshing the marketplace by hand removed the folder Fusion runs from, before any update');

  section(`update to v${BASE} with KiCad's doctor failing: Fusion's previous folder cannot come back`);
  let {plan,result}=update(m,'codex-'+BASE+'-failing',{FZD_E2E_FAIL:'kicad@'+BASE});
  check(plan?.installed===BASE&&plan.runtimeVersions?.fusion===(FAKE_FUSION?'unnumbered':'0.2.0'),'Codex\'s refresh already moved its plugins to v'+BASE+', so the plan counts them so, and Fusion\'s setup as it recorded itself',JSON.stringify({installed:plan?.installed,runtimeVersions:plan?.runtimeVersions}));
  check(result?.ok===false&&/kicad is unhealthy after its upgrade/.test(result.error),'the update fails on KiCad\'s doctor',result?.error);
  check(result?.rolledBack===false&&result.rollbackErrors?.some(e=>/^fusion: restored, but not functional until recovery: it runs from .*, which no longer exists\. Fix the reported problem, then run the update again; it sets fusion up again from v/.test(e)),'Fusion is put back, but reported not functional until the update runs again, not rolled back',JSON.stringify(result?.rollbackErrors));
  check(new RegExp(`To return plugins to v${BASE.replaceAll('.','\\.')}`).test(result?.recovery||''),`the recovery returns Codex's plugins to v${BASE}, where they already are`,result?.recovery);
  section('follow the printed recovery, then run the update again, as the rollback error says');
  check(followRecovery(m,result?.recovery||'')===0,'every recovery command succeeds');
  ({plan,result}=update(m,'codex-'+BASE));
  check(result?.ok===true&&result.message===`all good on v${BASE}`,'the update succeeds',result?.error);
  fusionUpgraded(m,'codex');
  const baseRoot=codexFolders(m,'fusion')[0];
  check(path.basename(baseRoot)===BASE&&realPath(runtimeSource({kind:'fusion',state:m.state('fusion')})||'')===realPath(baseRoot),`Fusion runs from Codex's v${BASE} folder`);

  section(`v${NEXT}, with KiCad's doctor failing: Codex removes Fusion's v${BASE} folder, the rollback puts it back`);
  publish('v'+NEXT,`v${NEXT}`);
  let pluginsBefore=plugins(m),runtimesBefore=runtimes(m);
  ({plan,result}=update(m,'codex-'+NEXT+'-failing',{FZD_E2E_FAIL:'kicad@'+NEXT}));
  check(result?.ok===false&&result.rolledBack===true&&!result.rollbackErrors?.length,'the update fails, and the runtimes it touched are restored',JSON.stringify(result?.rollbackErrors));
  check(JSON.stringify(codexFolders(m,'fusion').map(f=>path.basename(f)).sort())===JSON.stringify([BASE,NEXT].sort()),`Fusion's v${BASE} folder is back beside v${NEXT}, which Codex keeps running`,JSON.stringify(codexFolders(m,'fusion')));
  check(result?.rechecked?.find(r=>r.plugin==='fusion')?.ok===true,'the restored Fusion runtime passes its doctor, run from that folder',JSON.stringify(result?.rechecked));
  check(fusionVersion(m)===`fzd-fusion, version ${BASE}`,`Fusion's tools run, at v${BASE}`);
  check(!diff(runtimesBefore,runtimes(m)),'every runtime file is exactly as before the update',diff(runtimesBefore,runtimes(m)));
  section('follow the printed recovery');
  check(followRecovery(m,result?.recovery||'')===0,'every recovery command succeeds');
  check(!diff(pluginsBefore,plugins(m)),`Codex holds exactly the plugins it had before, on v${BASE}`,diff(pluginsBefore,plugins(m)));

  section(`an update to v${NEXT} killed while it sets KiCad up: the next plan says so, and restore puts the runtimes back`);
  pluginsBefore=plugins(m);runtimesBefore=runtimes(m);
  const planned=m.json('node',[coreScript(m),'plan']);fs.writeFileSync(path.join(out,'plan-codex-killed.json'),JSON.stringify(planned,null,2));
  const held=path.join(m.home,'held');
  const child=spawn(tools.node,[coreScript(m),'apply','--plan',planned.planFile,'--yes'],{cwd:m.home,env:{...m.env,FZD_E2E_HOLD:'kicad',FZD_E2E_HELD:held},stdio:'ignore',windowsHide:true});
  const exited=new Promise(resolve=>child.on('exit',resolve));
  for(let i=0;i<3000&&!(fs.existsSync(held)&&fs.readFileSync(held,'utf8'));i++)await new Promise(r=>setTimeout(r,100));
  const setup=Number(fs.readFileSync(held,'utf8'));log(`apply (process ${child.pid}) is setting KiCad up (process ${setup}); killing the update outright`);
  // Ended at once: taskkill /F on Windows, SIGKILL elsewhere. Only the update is ended; its setup runs on.
  const hardKill=pid=>windows?spawnSync('taskkill',['/F','/PID',String(pid)],{windowsHide:true}):process.kill(pid,'SIGKILL');
  hardKill(child.pid);await exited;
  check(fs.existsSync(path.join(cacheOf(m),'update.lock')),'the killed update left its lock');
  const again=m.sh('node',[coreScript(m),'plan'],{lines:4});
  check(again.status!==0&&/was interrupted \(process \d+ is gone\).*restore/s.test(again.stderr),'the next plan says the update was interrupted and how to restore',again.stderr);
  const early=m.sh('node',[coreScript(m),'restore'],{lines:4});
  check(early.status!==0&&/still running: process \d+/.test(early.stderr),'restore waits while the setup the killed update started still runs',early.stderr);
  try{hardKill(setup);}catch{/* already gone */}
  // The setup's launcher ends with it.
  let restore;for(let i=0;i<100;i++){restore=m.sh('node',[coreScript(m),'restore'],{lines:0});if(!/still running/.test(restore.stderr))break;await new Promise(r=>setTimeout(r,200));}
  let restored={};try{restored=JSON.parse(restore.stdout);}catch{/* reported below */}
  fs.writeFileSync(path.join(out,'restore-codex-killed.json'),JSON.stringify(restored,null,2));log(`restore: ${JSON.stringify({error:restored.error,rolledBack:restored.rolledBack,rollbackErrors:restored.rollbackErrors,rechecked:restored.rechecked})}`);
  check(restored.rolledBack===true&&!restored.rollbackErrors?.length,'restore puts back the runtimes the killed update changed',restore.stdout+restore.stderr);
  check(!diff(runtimesBefore,runtimes(m)),'every runtime file is exactly as before the killed update',diff(runtimesBefore,runtimes(m)));
  check(!fs.existsSync(path.join(cacheOf(m),'update.lock')),'restore released the lock');
  ({plan,result}=update(m,'codex-'+NEXT));
  check(result?.ok===true&&result.message===`all good on v${NEXT}`,'the next update succeeds',result?.error);
  const now=plugins(m);
  check(now.codex.every(r=>r[2]===NEXT)&&now.codex.some(r=>r[0]==='fuzzydroid@fuzzydroid'),`every Codex plugin, the core included, is on v${NEXT}`,JSON.stringify(now.codex));
  check(fusionVersion(m)===`fzd-fusion, version ${NEXT}`,`Fusion's tools run, at v${NEXT}`);
  log(`(plugins before the killed update: ${JSON.stringify(pluginsBefore.codex)})`);
}

// ── The apps' own session start: does each run the core's hook, and find its scripts? ──
if(ONLY.includes('hooks')){
  stage('3-hooks');const m=machine('hooks');
  section('install the release under test in both apps');
  publish('v'+BASE,`v${BASE}`);
  m.sh('claude',['plugin','marketplace','add',URL_]);m.sh('claude',['plugin','install','fusion@fuzzydroid','--scope','user']);m.sh('claude',['plugin','install','fuzzydroid@fuzzydroid','--scope','user']);
  m.sh('codex',['plugin','marketplace','add',URL_]);m.sh('codex',['plugin','add','fuzzydroid@fuzzydroid','--json']);
  const cache=windows?path.join(m.env.LOCALAPPDATA,'fuzzydroid','cache'):path.join(m.home,'.cache','fuzzydroid');
  // Neither app has an account here: Codex talks to a closed local port, Claude Code to nothing.
  // A top-level key, so it goes before every table.
  const codexConfig=path.join(m.env.CODEX_HOME,'config.toml');fs.writeFileSync(codexConfig,'openai_base_url = "http://127.0.0.1:9/v1"\n'+fs.readFileSync(codexConfig,'utf8'));
  section('Codex starts a session: its SessionStart hook runs the core with ${CLAUDE_PLUGIN_ROOT} filled in');
  fs.rmSync(cache,{recursive:true,force:true});
  const codex=m.sh('codex',['exec','--dangerously-bypass-hook-trust','--skip-git-repo-check','say hi'],{env:{CODEX_API_KEY:'e2e-not-a-key'},input:'',timeout:120000,lines:40});
  await settled(m);
  check(/SessionStart Completed/.test(codex.stdout+codex.stderr),'Codex reports the SessionStart hook completed');
  check(fs.existsSync(path.join(cache,'update.json')),'the hook started the core\'s background check (its cache file exists)');
  section('Claude Code starts a session: its SessionStart hook runs the core');
  fs.rmSync(cache,{recursive:true,force:true});
  const claude=m.sh('claude',['-p','say hi','--debug'],{env:{ANTHROPIC_API_KEY:'e2e-not-a-key',ANTHROPIC_BASE_URL:'http://127.0.0.1:9'},timeout:45000,lines:0});
  const lines=(claude.stdout+claude.stderr).split('\n').filter(l=>/SessionStart|session-start|hook/i.test(l)).slice(0,20);log(lines.map(l=>'  '+l).join('\n'));
  await settled(m);
  check(fs.existsSync(path.join(cache,'update.json')),'the hook started the core\'s background check (its cache file exists)');
}

// ── Summary ──────────────────────────────────────────────────────────────────
server.kill();
stage('summary');
log(`${passes.length} passed, ${failures.length} failed${failures.length?':\n  '+failures.join('\n  '):''}`);
log(`evidence: ${out}`);
if(!flag('keep')&&!failures.length){for(const name of ['legacy','full','codex','hooks','src','srv'])fs.rmSync(path.join(work,name),{recursive:true,force:true});}
process.exitCode=failures.length?1:0;
