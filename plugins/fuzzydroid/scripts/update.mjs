#!/usr/bin/env node
// Copied from devdroid's core plugin (plugins/devdroid/scripts/update.mjs,
// https://github.com/inbarajaldrin/devdroid) and adapted for fuzzydroid: its names, marketplaces
// served from any git URL, programs started through scripts/programs.mjs (Windows launchers
// included), the robodocs -> robo-docs migration, and fuzzydroid's own runtime adapters
// (scripts/runtimes.mjs) in place of devdroid's text and sign-in runtimes.
import { realpathSync } from 'node:fs';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {MARKETPLACE,UNNUMBERED,numbered,read,write,version,compare,locations,settings,sourceRepo,isGitHub,tomlTable,latestRelease,contents,hasTag,notesBetween,redact} from './common.mjs';
import {execute,hasCommand,stopPrograms,watchPrograms,envValue} from './programs.mjs';
import {execFileSync} from 'node:child_process';
import {RUNTIME_PLUGINS,ADAPTERS,installedRuntimes,backupRuntime,restoreRuntime,upgradeRuntime,runtimeHealth,runtimeNote,runtimeSource,copy,digest} from './runtimes.mjs';

const CORE=MARKETPLACE,suffix='@'+MARKETPLACE,SCRIPT=fileURLToPath(import.meta.url);
// An error the user can act on: `code` names the case, the message says what to do.
const typed=(code,message)=>Object.assign(Error(message),{code});
const exec=(bin,args,options)=>new Promise((resolve,reject)=>{
  try{execute(bin,args,options,(error,stdout,stderr)=>error?reject(Object.assign(error,{stdout,stderr})):resolve({stdout,stderr}));}
  catch(error){reject(error);}
});
async function run(bin,args,{env=process.env,cwd,timeout=120000,json=false}={}) {
  let result;
  try{result=await exec(bin,args,{env,cwd,encoding:'utf8',timeout,maxBuffer:8*1024*1024});}
  catch(error){
    let report;for(const stream of [error.stdout,error.stderr])try{report=JSON.parse(stream);break;}catch{/* the CLI may return plain diagnostics */}
    throw Object.assign(Error(redact(`${bin} ${args.join(' ')} failed: ${(error.stderr||error.stdout||error.message).trim()}`,env)),{report});
  }
  if(!json)return result.stdout;
  let data;
  try{data=JSON.parse(result.stdout);}catch{throw Error(`${bin} returned invalid JSON. Update ${bin} and retry.`);}
  if(data.ok===false)throw Object.assign(Error(redact(JSON.stringify(data),env)),{report:data});
  return JSON.parse(redact(JSON.stringify(data),env));
}
const manifestVersion=(root,host)=>version(read(path.join(root,`.${host}-plugin/plugin.json`)).version);
function claudePlugins(rows){
  if(!Array.isArray(rows))throw Error('Unrecognized claude plugin list JSON; update Claude Code.');
  return rows.filter(p=>p.id?.endsWith(suffix)).map(p=>{
    if(!['user','project','local','managed'].includes(p.scope)||!path.isAbsolute(p.readFromFolder||p.installPath||''))throw Error('Unrecognized fuzzydroid installation: '+p.id);
    return {name:p.id.split('@')[0],id:p.id,scope:p.scope,path:p.readFromFolder||p.installPath,version:p.version,enabled:p.enabled,...(p.projectPath?{projectPath:p.projectPath}:{})};
  });
}
// Plugins renamed in a release. The update installs the new name in the old one's place.
const RENAMED={robodocs:'robo-docs'};
const renameNote='robodocs is now robo-docs. The update replaces it, keeping its scope and whether it is enabled.';
// Codex lists an installed plugin by its folder's name: the manifest's version, or local for a
// manifest without one. The version is read from the manifest in that folder.
function codexFolder(env,name,listed){
  const base=path.join(locations(env).codex,'plugins/cache',MARKETPLACE,name);
  const folders=fs.existsSync(base)?fs.readdirSync(base,{withFileTypes:true}).filter(e=>e.isDirectory()).map(e=>e.name):[];
  return path.join(base,folders.includes(listed)?listed:folders.length===1?folders[0]:listed||'local');
}
function codexPlugins(rows,env){
  if(!Array.isArray(rows.installed))throw Error('Unrecognized codex plugin list JSON; update Codex.');
  const plugins=rows.installed.filter(p=>p.marketplaceName===MARKETPLACE).map(p=>{
    const root=codexFolder(env,p.name,p.version);
    return {name:p.name,id:p.pluginId,path:root,version:read(path.join(root,'.codex-plugin/plugin.json'),{}).version||p.version||UNNUMBERED,enabled:p.enabled};
  });
  // Codex stops listing an installed plugin its marketplace no longer offers, such as one renamed
  // since; its settings table and cached copy remain, and `codex plugin remove` still removes it.
  const file=path.join(locations(env).codex,'config.toml'),config=fs.existsSync(file)?fs.readFileSync(file,'utf8'):'';
  for(const name of Object.keys(RENAMED)){
    const id=name+suffix,table=tomlTable(config,'plugins.'+id),root=codexFolder(env,name);
    if(plugins.some(p=>p.name===name)||!Object.keys(table).length&&!fs.existsSync(path.dirname(root)))continue;
    plugins.push({name,id,path:root,version:read(path.join(root,'.codex-plugin/plugin.json'),{}).version||UNNUMBERED,enabled:table.enabled!==false});
  }
  return plugins;
}
// Claude Code's fuzzydroid plugins. A plugin installed for a project folder is changed from that
// folder, so one whose folder is gone is left as it is, and `untouched` says so.
async function listClaude(env,untouched=[]){
  return claudePlugins(await run('claude',['plugin','list','--json'],{env,json:true})).filter(p=>{
    if(!p.projectPath||fs.existsSync(p.projectPath))return true;
    untouched.push(`${p.id} is installed for the project at ${p.projectPath}, which no longer exists, so the update leaves it as it is. Restore that folder, or recreate it and run claude plugin uninstall ${p.id} --scope ${p.scope} in it.`);
    return false;
  });
}
// The apps holding fuzzydroid plugins. What the update cannot change (an app, or a plugin) is left
// out, and `untouched` says why.
async function discover(env,platform=process.platform,untouched=[]){
  const providers=[];
  // Programs are looked up as `execute` starts them: on the computer this runs on.
  if(hasCommand('claude',env)){
    const plugins=await listClaude(env,untouched);
    if(plugins.length){const known=read(path.join(locations(env,platform).claude,'plugins/known_marketplaces.json'))[MARKETPLACE];providers.push({host:'claude',plugins,repo:sourceRepo(known?.source),root:known.installLocation});}
  }
  if(hasCommand('codex',env)){
    const plugins=codexPlugins(await run('codex',['plugin','list','--json'],{env,json:true}),env);
    if(plugins.length){
      // A repository's own marketplace (its .agents folder) has no source: nothing to update it from.
      const data=await run('codex',['plugin','marketplace','list','--json'],{env,json:true}),markets=data.marketplaces?.filter(m=>m.name===MARKETPLACE)||[],market=markets.find(m=>m.marketplaceSource);
      if(market)providers.push({host:'codex',plugins,repo:sourceRepo(market.marketplaceSource),root:market.root});
      else untouched.push(`Codex: its fuzzydroid marketplace${markets[0]?.root?' ('+markets[0].root+')':''} has no git source, so the update leaves Codex's fuzzydroid plugins as they are.`);
    }
  }
  if(!providers.length)throw Error('No installed fuzzydroid plugins found with an available Claude Code or Codex CLI.'+(untouched.length?' '+untouched.join(' '):''));
  return providers;
}
const sourceFor=(providers,name)=>providers.flatMap(p=>p.plugins).find(p=>p.name===name)?.path;
const oldest=versions=>versions.reduce((a,b)=>compare(a,b)<=0?a:b);
// The plugins each app's marketplace offers at a tag, by name.
const marketplaceFiles={claude:'.claude-plugin/marketplace.json',codex:'.agents/plugins/marketplace.json'};
async function tagOffers(repo,tag,providers,fetcher,env){
  const offers={};
  for(const {host} of providers){
    const names=JSON.parse(await contents(repo,marketplaceFiles[host],tag,fetcher,env)).plugins?.map(p=>p?.name);
    if(!Array.isArray(names)||!names.every(n=>typeof n==='string'))throw Error('No plugin list in '+marketplaceFiles[host]+' at '+tag);
    offers[host]=names;
  }
  return offers;
}
// Codex records a marketplace added with `codex plugin marketplace add` in its config.toml. One
// declared in another layer (a system or project config, or a -c override) is out of the update's reach.
function marketplaceElsewhere(providers,ref,env){
  if(!providers.some(p=>p.host==='codex'))return;
  const file=path.join(locations(env).codex,'config.toml'),text=fs.existsSync(file)?fs.readFileSync(file,'utf8'):'';
  if(tomlTable(text,'marketplaces.'+MARKETPLACE).source)return;
  // An inline table or dotted keys declare it in config.toml too, in a form the update does not edit.
  if(new RegExp(`^\\s*(?:marketplaces\\s*=\\s*\\{.*\\b${MARKETPLACE}\\b|${MARKETPLACE}\\s*=\\s*\\{|marketplaces\\.["']?${MARKETPLACE}["']?\\s*[.=])`,'m').test(text))
    throw typed('MARKETPLACE_INLINE',`${file} declares the fuzzydroid marketplace inline, which the update does not edit. Write it as a [marketplaces.${MARKETPLACE}] table, with source_type, source and ref keys, then run the update again.`);
  throw typed('MARKETPLACE_ELSEWHERE',`Codex declares the fuzzydroid marketplace outside ${file} (in a system or project config, or a -c override), where the update cannot move it to ${ref}. Move its [marketplaces.${MARKETPLACE}] table into ${file}, then run the update again.`);
}
export async function planUpdate({env=process.env,fetcher=fetch,platform=process.platform}={}){
  refuseLocked(locations(env,platform));
  const untouched=[],config=settings(env),providers=await discover(env,platform,untouched),repo=config.source||providers[0].repo;
  if(!config.source&&providers.some(p=>p.repo!==repo))throw Error('Claude Code and Codex use different fuzzydroid sources. Choose FUZZYDROID_UPDATE_SOURCE explicitly.');
  // The oldest installed plugin is the installed release, not the core running this: an install
  // from before numbered releases gets the core by hand, already on the latest version.
  const installed=oldest(providers.flatMap(p=>p.plugins).map(p=>numbered(p.version)));
  // A runtime set up by older plugin code (its state's plugin_version) still needs the notes since
  // then, even when its plugin files are already new.
  const present=installedRuntimes(env,platform),upgraded=present.filter(r=>sourceFor(providers,r.kind));
  const runtimeVersions=Object.fromEntries(upgraded.map(r=>[r.kind,numbered(r.state.plugin_version)]));
  const notesFrom=oldest([installed,...Object.values(runtimeVersions)]);
  const release=await latestRelease({repo,settings:config,fetcher,env});
  if(!release)throw Error('No eligible fuzzydroid release found for this channel.');
  const changelog=release.changelog?release.notes:await contents(repo,'CHANGELOG.md',release.ref,fetcher,env);
  const notes=notesBetween(changelog,notesFrom,release.latest);
  if(compare(release.latest,notesFrom)>0&&!notes)throw Error('CHANGELOG.md has no release notes between the installed and selected versions.');
  marketplaceElsewhere(providers,release.ref,env);
  // Recovery names only a tag the source repository has, and returns each app to the plugins that
  // tag offers; both are read now so a failure needs no network. Without both it names no tag.
  const tagged=installed!==UNNUMBERED&&await hasTag(repo,'v'+installed,fetcher,env);
  const installedOffers=tagged?await tagOffers(repo,'v'+installed,providers,fetcher,env).catch(()=>undefined):undefined;
  const migrations=providers.flatMap(p=>p.plugins.filter(x=>RENAMED[x.name]).map(x=>({host:p.host,scope:x.scope,projectPath:x.projectPath,from:x.name,to:RENAMED[x.name]})));
  const migrationNotes=migrations.length&&!notes.includes('robo-docs')?'\n\n'+renameNote:'';
  // Codex ignores a plugin's dependencies, so the update adds the core where Codex lacks it.
  const additions=providers.filter(p=>p.host==='codex'&&!p.plugins.some(x=>x.name===CORE)).map(p=>({host:p.host,plugin:CORE}));
  return {format:1,installed,installedTag:Boolean(installedOffers),installedOffers,latest:release.latest,repo,ref:release.ref,channel:config.channel,
    notes:redact((notes||'Already on this version; verify plugins and runtimes.')+migrationNotes,env),providers,migrations,additions,untouched,
    runtimes:upgraded.map(r=>r.kind),runtimeVersions,createdAt:Date.now()};
}
function keepCodexDisabled(plugin,env){
  if(plugin.enabled!==false)return;
  const file=path.join(locations(env).codex,'config.toml'),text=fs.readFileSync(file,'utf8');
  const headers=[...text.matchAll(/^\s*\[([^\]\n]+)\][^\n]*(?:\n|$)/gm)];
  const target=headers.findIndex(m=>['plugins.'+JSON.stringify(plugin.id),"plugins.'"+plugin.id+"'"].includes(m[1].trim()));
  if(target<0)throw Error('Codex did not write a plugin settings table for '+plugin.id+'; its previous config was restored.');
  const begin=headers[target].index+headers[target][0].length,end=headers[target+1]?.index??text.length;
  const section=text.slice(begin,end);
  if(!/^[ \t]*enabled[ \t]*=[ \t]*(true|false)[ \t]*(?:#.*)?$/m.test(section))throw Error('Cannot preserve the disabled setting for '+plugin.id+'; its previous config was restored. Use a [plugins.'+JSON.stringify(plugin.id)+'] table with enabled = false, then retry.');
  const changed=text.slice(0,begin)+section.replace(/^([ \t]*enabled[ \t]*=[ \t]*)true([ \t]*(?:#.*)?)$/m,'$1false$2')+text.slice(end);
  const temporary=file+'.fuzzydroid-'+process.pid;
  try{fs.writeFileSync(temporary,changed,{mode:0o600,flag:'wx'});fs.renameSync(temporary,file);}finally{fs.rmSync(temporary,{force:true});}
}
async function addCodex(plugin,env){
  const configFile=path.join(locations(env).codex,'config.toml'),before=fs.existsSync(configFile)?fs.readFileSync(configFile):null;
  let added;
  try{added=await run('codex',['plugin','add',plugin.id,'--json'],{env,json:true});}
  finally{if(plugin.enabled===false)try{keepCodexDisabled(plugin,env);}catch(error){if(before)fs.writeFileSync(configFile,before,{mode:0o600});else fs.rmSync(configFile,{force:true});throw error;}}
  const installedPath=added.installedPath;
  if(!path.isAbsolute(installedPath||''))throw Error('Codex returned no installed path for '+plugin.id);
  plugin.path=installedPath;
}
async function migrateRenamed(provider,{env,latest,completed}){
  const host=provider.host;
  for(const old of provider.plugins.filter(p=>RENAMED[p.name])){
    const name=RENAMED[old.name];
    if(host==='claude'&&old.scope==='managed')throw Error(old.name+' is policy-managed; ask your administrator to replace it with '+name+'.');
    const existing=provider.plugins.find(p=>p.name===name&&p.scope===old.scope&&p.projectPath===old.projectPath);
    if(existing){if(manifestVersion(existing.path,host)!==latest)throw Error(name+' did not install v'+latest);}
    else{
      const plugin={...old,name,id:name+suffix};
      if(host==='claude'){
        await run(host,['plugin','install',plugin.id,'--scope',old.scope],{env,cwd:old.projectPath});
        if(old.enabled===false)await run(host,['plugin','disable',plugin.id,'--scope',old.scope],{env,cwd:old.projectPath});
        const installed=claudePlugins(await run(host,['plugin','list','--json'],{env,json:true}));
        const row=installed.find(p=>p.id===plugin.id&&p.scope===old.scope&&p.projectPath===old.projectPath);
        if(!row)throw Error('Replacement plugin was not installed in the original '+old.name+' scope: '+plugin.id);
        Object.assign(plugin,row);
      }else await addCodex(plugin,env);
      if(manifestVersion(plugin.path,host)!==latest)throw Error(plugin.id+' did not install v'+latest+'; '+old.name+' was kept.');
      provider.plugins.push(plugin);completed.push(host+':'+plugin.id);
    }
    await run(host,['plugin',host==='claude'?'uninstall':'remove',old.id,...(host==='claude'?['--scope',old.scope]:[])],{env,cwd:old.projectPath});
    provider.plugins=provider.plugins.filter(p=>p!==old);
    completed.push(host+':removed '+old.id);
  }
}
const validRepo=repo=>{try{return typeof repo==='string'&&sourceRepo({url:repo})===repo;}catch{return false;}};
// The marketplace source to register: the current one moved to the reviewed ref when it points at
// the same repository, else the chosen repository in the host's own shape.
function pinnedSource(repo,ref,current){
  if(current&&sourceRepo(current)===repo)return {...current,ref};
  return isGitHub(repo)?{source:'github',repo,ref}:{source:'git',url:repo,ref};
}
const claudeAddArgument=source=>(source.source==='github'?source.repo:source.url)+'#'+source.ref;
// Neither host adds a marketplace again from another ref: Claude Code ignores a registration that
// differs from its declaration in user settings, and Codex refuses a second source. So the updater
// moves the declared ref first, then registers or refreshes it; a refused step puts the file back.
async function withRestore(file,change,step){
  const before=fs.existsSync(file)?fs.readFileSync(file):null;
  try{change();await step();}
  catch(error){if(before)fs.writeFileSync(file,before,{mode:0o600});else fs.rmSync(file,{force:true});throw error;}
}
async function pinClaude(plan,env){
  const dirs=locations(env),file=path.join(dirs.claude,'settings.json'),declared=read(file,{});
  const entry=declared.extraKnownMarketplaces?.[MARKETPLACE],known=read(path.join(dirs.claude,'plugins/known_marketplaces.json'),{})[MARKETPLACE];
  const source=pinnedSource(plan.repo,plan.ref,entry?.source||known?.source);
  if(!['github','git'].includes(source.source))throw Error('Claude Code registers the fuzzydroid marketplace from a '+source.source+' source; add it from its git repository to update it.');
  await withRestore(file,()=>{if(entry)write(file,{...declared,extraKnownMarketplaces:{...declared.extraKnownMarketplaces,[MARKETPLACE]:{...entry,source}}});},async()=>{
    await run('claude',['plugin','marketplace','add',claudeAddArgument(source)],{env});
  });
  await run('claude',['plugin','marketplace','update',MARKETPLACE],{env});
}
// Sets string keys in one TOML table, keeping every other line, comment and table as it was.
export function setTomlKeys(text,table,values){
  const lines=text.split('\n'),name=table.split('.');
  const header=lines.findIndex(line=>{const m=line.match(/^\s*\[([^\]]+)\]\s*(?:#.*)?$/);return m&&m[1].split('.').map(s=>s.trim().replace(/^["'](.*)["']$/,'$1')).join('.')===name.join('.');});
  if(header<0)throw Error('No ['+table+'] table');
  let end=lines.findIndex((line,i)=>i>header&&/^\s*\[/.test(line));if(end<0)end=lines.length;
  for(const [key,value]of Object.entries(values)){
    const at=lines.findIndex((line,i)=>i>header&&i<end&&new RegExp('^\\s*'+key+'\\s*=').test(line));
    if(at>=0)lines[at]=key+' = '+JSON.stringify(value);else{lines.splice(header+1,0,key+' = '+JSON.stringify(value));end++;}
  }
  return lines.join('\n');
}
async function pinCodex(plan,providers,env){
  marketplaceElsewhere(providers,plan.ref,env);
  const file=path.join(locations(env).codex,'config.toml'),text=fs.readFileSync(file,'utf8'),table=tomlTable(text,'marketplaces.'+MARKETPLACE);
  if(table.source_type&&table.source_type!=='git')throw Error('Codex registers the fuzzydroid marketplace from a '+table.source_type+' source; add it from its git repository to update it.');
  const source=sourceRepo(table)===plan.repo?table.source:isGitHub(plan.repo)?`https://github.com/${plan.repo}.git`:plan.repo;
  await withRestore(file,()=>fs.writeFileSync(file,setTomlKeys(text,'marketplaces.'+MARKETPLACE,{source,ref:plan.ref}),{mode:0o600}),
    ()=>run('codex',['plugin','marketplace','upgrade',MARKETPLACE],{env}));
}
// What each app has once an update stops: what it lists, and in Codex every fuzzydroid settings
// table too, because Codex stops listing a plugin its marketplace no longer offers. An app that
// cannot be read is taken as the update last left it.
async function afterFailure(env,fallback,platform){
  let found=[];try{found=await discover(env,platform);}catch{/* fall back to what the update last saw */}
  const codex=found.find(p=>p.host==='codex'),file=path.join(locations(env).codex,'config.toml');
  if(codex&&fs.existsSync(file)){
    const text=fs.readFileSync(file,'utf8'),pattern=new RegExp(`^\\s*\\[plugins\\.(?:"([^"]+${suffix})"|'([^']+${suffix})')\\]`,'gm');
    for(const m of text.matchAll(pattern)){
      const id=m[1]||m[2];
      if(!codex.plugins.some(p=>p.id===id))codex.plugins.push({name:id.split('@')[0],id,enabled:tomlTable(text,'plugins.'+id).enabled!==false});
    }
  }
  return fallback.map(p=>found.find(f=>f.host===p.host)||p);
}
const listNames=names=>names.length<2?names[0]:names.slice(0,-1).join(', ')+' and '+names.at(-1);
// Following the recovery returns each app to the plugins it had before the update, as far as the
// installed release's tag offers them: plugins it had are updated back, or installed again when
// the update removed them (robodocs), and plugins it did not have are removed (robo-docs, and the
// core when that tag has none). Each command matches the app's state when the update stopped, so
// each one succeeds.
export function recovery(plan,current=plan.providers){
  if(plan.installed===UNNUMBERED||!plan.installedTag||!plan.installedOffers)return `${plan.installed===UNNUMBERED?'The installed plugins are from before numbered releases and have':'The installed release has'} no tag to return to, so plugins this update changed stay on v${plan.latest}. Fix the reported problem, then run the update again. Keep the runtime backup until verified.`;
  const ref='v'+plan.installed,missing=new Set();
  const same=(a,b)=>a.id===b.id&&(a.scope||'')===(b.scope||'')&&(a.projectPath||'')===(b.projectPath||'');
  const scope=x=>` --scope ${x.scope}${x.projectPath?' (from '+x.projectPath+')':''}`;
  const steps=plan.providers.map(p=>{
    const offered=new Set(plan.installedOffers[p.host]||[]),keep=p.plugins.filter(x=>offered.has(x.name));
    for(const x of p.plugins)if(!offered.has(x.name))missing.add(x.name);
    const now=(current.find(c=>c.host===p.host)||p).plugins;
    // The core goes last, after the plugins that depend on it.
    const extra=now.filter(x=>!keep.some(k=>same(k,x))).sort((a,b)=>(a.name===CORE)-(b.name===CORE));
    if(p.host==='claude'){
      const commands=[];
      for(const k of keep){
        const found=now.find(x=>same(x,k));
        if(!found){commands.push('claude plugin install '+k.id+scope(k));if(k.enabled===false)commands.push('claude plugin disable '+k.id+scope(k));}
        else{commands.push('claude plugin update '+k.id+scope(k));if(found.enabled!==k.enabled)commands.push(`claude plugin ${k.enabled===false?'disable':'enable'} ${k.id}${scope(k)}`);}
      }
      for(const x of extra)commands.push('claude plugin uninstall '+x.id+scope(x));
      return `Claude Code: set extraKnownMarketplaces.${MARKETPLACE}.source.ref to "${ref}" in its settings.json if it is declared there, then run claude plugin marketplace add ${p.repo}#${ref}; claude plugin marketplace update ${MARKETPLACE}; `+commands.join('; ');
    }
    return `Codex: set ref = "${ref}" under [marketplaces.${MARKETPLACE}] in config.toml, then run codex plugin marketplace upgrade ${MARKETPLACE}; `+[...extra.map(x=>'codex plugin remove '+x.id),...keep.map(x=>'codex plugin add '+x.id+(x.enabled===false?` (it was disabled: set enabled = false under [plugins."${x.id}"] in config.toml afterwards)`:''))].join('; ');
  });
  const names=[...missing].sort((a,b)=>(b===CORE)-(a===CORE)).map(n=>n===CORE?'fuzzydroid core':n);
  // The pin holds each app on a tag without the core, so updating again starts by taking it out.
  const hosts=plan.providers.map(p=>p.host),claude=plan.providers.find(p=>p.host==='claude');
  const again=missing.has(CORE)?` To update again later, take the ref these steps set back out of ${[hosts.includes('claude')&&'settings.json',hosts.includes('codex')&&'config.toml'].filter(Boolean).join(' and ')}, then install the core again: `+[claude&&`in Claude Code, run claude plugin marketplace add ${claude.repo}, claude plugin marketplace update ${MARKETPLACE} and claude plugin install ${CORE}${suffix} --scope user`,hosts.includes('codex')&&`in Codex, run codex plugin marketplace upgrade ${MARKETPLACE} and codex plugin add ${CORE}${suffix}`].filter(Boolean).join('; ')+'. Then update as usual.':'';
  const gone=names.length?` ${ref} has no ${listNames(names)}, so these steps remove ${names.length>1?'them':'it'}.${again}`:'';
  return `To return plugins to ${ref}, pin the fuzzydroid marketplace back to ${ref} in each app, then put back the plugins it had before this update.${gone} `+steps.join(' | ')+'. Keep the runtime backup until verified.';
}
// One update at a time. The lock is a folder holding owner.json, complete before it appears: the
// updating process and the computer and boot it runs in, its plan, the plugins it must keep
// disabled, the programs it started and its backup folder once made. A lock is stale when its
// process is gone or not this user's, or it is from another computer or an earlier boot: that is an
// interrupted update, which `restore` puts back. An update marks its lock done before releasing it.
const BOOT_TOLERANCE=120000;
const machineId=()=>({host:os.hostname(),boot:Date.now()-os.uptime()*1000});
// The lock is per user, so a process this user may not signal (EPERM) is no update of theirs.
const alive=pid=>{try{process.kill(pid,0);return true;}catch{return false;}};
const ours=owner=>{const here=machineId();return (owner.host===undefined||owner.host===here.host)&&(owner.boot===undefined||Math.abs(owner.boot-here.boot)<BOOT_TOLERANCE);};
const runs=(owner,pid)=>Number.isInteger(pid)&&ours(owner)&&alive(pid);
// Releases a lock through a rename, so it is never seen half removed.
function release(lock){
  const gone=lock+'.released-'+process.pid+'-'+Date.now();
  try{fs.renameSync(lock,gone);}catch(error){if(error.code==='ENOENT')return;throw error;}
  fs.rmSync(gone,{recursive:true,force:true});
}
function lockState(dirs){
  const lock=path.join(dirs.cache,'update.lock');
  if(!fs.existsSync(lock))return null;
  let owner={};try{owner=read(path.join(lock,'owner.json'),{});}catch{/* a damaged lock counts as interrupted */}
  if(owner.done){release(lock);return null;}
  return {lock,owner,running:runs(owner,owner.pid)};
}
const restoreCommand=force=>`node "${SCRIPT}" restore${force?' --force':''}`;
function refuseLocked(dirs){
  const held=lockState(dirs);
  if(!held)return;
  const started=held.owner.startedAt?`, started ${new Date(held.owner.startedAt).toISOString()}`:'';
  if(held.running)throw typed('UPDATE_RUNNING',`Another fuzzydroid update is running (process ${held.owner.pid})${started}; its lock is ${held.lock}. Wait for it to finish, then try again. If process ${held.owner.pid} is no fuzzydroid update, run ${restoreCommand(true)}.`);
  throw typed('UPDATE_INTERRUPTED',`An update${held.owner.latest?' to v'+held.owner.latest:''} was interrupted (process ${held.owner.pid??'unknown'} is gone), and may have left runtimes half set up; its lock is ${held.lock}. Run ${restoreCommand()} to put back what it changed and release its lock, then run the update again.`);
}
// The programs an interrupted update started that still run. On Windows a launcher it started can
// end with it while the program the launcher started runs on; such a process keeps its parent's
// id, so the recorded programs' descendants started since the update began count too.
function stillRunning(owner){
  const recorded=owner.children||[],living=recorded.filter(pid=>runs(owner,pid));
  // Processes are those of the computer this runs on, whatever layout `platform` names.
  if(process.platform!=='win32'||!recorded.length||!ours(owner))return living;
  const shell=path.join(envValue(process.env,'SystemRoot')||'C:\\Windows','System32','WindowsPowerShell','v1.0','powershell.exe');
  let rows;
  try{rows=execFileSync(shell,['-NoProfile','-NonInteractive','-Command','Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId) $($_.ParentProcessId) $([int64]($_.CreationDate.ToUniversalTime()-[datetime]::new(1970,1,1,0,0,0,[DateTimeKind]::Utc)).TotalMilliseconds)" }'],{encoding:'utf8',windowsHide:true,timeout:60000})
    .split(/\r?\n/).map(line=>line.trim().split(' ').map(Number)).filter(row=>row.length===3&&row.every(Number.isFinite));}
  catch(error){throw typed('PROCESS_LIST_FAILED',`Cannot list running processes to check that the interrupted update's programs have ended: ${error.message}. Once they have, run ${restoreCommand(true)}.`);}
  const found=new Set(recorded);let grew=true;
  while(grew){grew=false;for(const [pid,parent,created]of rows)if(found.has(parent)&&!found.has(pid)&&created>=(owner.startedAt||0)-2000){found.add(pid);grew=true;}}
  const running=new Set(rows.map(row=>row[0]));
  return [...found].filter(pid=>running.has(pid)&&(living.includes(pid)||!recorded.includes(pid)));
}
// Plugins the update must leave disabled: those disabled now, and what replaces a disabled renamed one.
const disabledPlugins=plan=>plan.providers.flatMap(p=>p.plugins.filter(x=>x.enabled===false).flatMap(x=>[x.id,...(RENAMED[x.name]?[RENAMED[x.name]+suffix]:[])]
  .map(id=>({host:p.host,id,...(x.scope?{scope:x.scope}:{}),...(x.projectPath?{projectPath:x.projectPath}:{})}))));
function takeLock(dirs,plan){
  refuseLocked(dirs);
  const lock=path.join(dirs.cache,'update.lock'),staging=lock+'.'+process.pid;
  for(const name of fs.readdirSync(dirs.cache))if(name.startsWith('update.lock.released-'))fs.rmSync(path.join(dirs.cache,name),{recursive:true,force:true});
  fs.rmSync(staging,{recursive:true,force:true});fs.mkdirSync(staging,{recursive:true,mode:0o700});
  write(path.join(staging,'owner.json'),{pid:process.pid,...machineId(),startedAt:Date.now(),latest:plan.latest,plan,disabled:disabledPlugins(plan),children:[]});
  try{fs.renameSync(staging,lock);}catch{fs.rmSync(staging,{recursive:true,force:true});refuseLocked(dirs);throw typed('UPDATE_RUNNING','Another fuzzydroid update is running; its lock is '+lock+'.');}
  return lock;
}
const updateOwner=(lock,changes)=>{const file=path.join(lock,'owner.json');write(file,{...read(file),...changes});};
// Compared as resolved paths: a venv records its plugin folder resolved, and a home or Codex's
// folder may be reached through a link (/tmp is one on macOS).
const real=file=>{try{return fs.realpathSync(file);}catch{return path.resolve(file);}};
const inside=(file,folder)=>{const relative=path.relative(real(folder),real(file));return relative&&!relative.startsWith('..')&&!path.isAbsolute(relative);};
// Codex runs a plugin's local folder when there is one, else its highest numbered one. A previous
// folder goes back only where Codex keeps running the newer one beside it.
function codexKeepsNewer(folder){
  const label=path.basename(folder);let labels;
  try{labels=fs.readdirSync(path.dirname(folder),{withFileTypes:true}).filter(e=>e.isDirectory()).map(e=>e.name);}catch{return false;}
  if(numbered(label)===UNNUMBERED||labels.some(l=>numbered(l)===UNNUMBERED))return false;
  return labels.some(l=>compare(l,label)>0);
}
// Whether a runtime can run: the plugin folder its venv runs from must exist. Codex removes a
// plugin's previous folder when it installs another version, so the update keeps a copy of it and
// puts it back where Codex keeps running the newer folder.
function pluginFiles(saved,plan){
  const source=runtimeSource(saved.runtime)||saved.previousRoot;
  const copied=saved.plugin&&path.resolve(saved.plugin.from)===path.resolve(source||'');
  // Codex's removal of the previous folder can stop partway, and on Windows a failed one is
  // ignored, so a folder still there must also be as it was.
  if(!source||fs.existsSync(source)&&(!copied||digest(source)===saved.plugin.digest))return {source,functional:true};
  if(copied&&codexKeepsNewer(source)){fs.rmSync(source,{recursive:true,force:true});copy(saved.plugin.to,source);return {source,functional:true};}
  if(fs.existsSync(source))return {source,functional:true};
  // The recovery installs the tagged release's folder, named after its version: only that very
  // folder comes back by following it.
  const restores=plan?.installedTag&&path.basename(source)===plan.installed;
  return {source,functional:false,reason:`it runs from ${source}, which ${saved.plugin?'Codex removed':'no longer exists'}`,
    remedy:restores?'Following the recovery installs those plugin files again.':`Fix the reported problem, then run the update again; it sets ${saved.kind} up again from v${plan?.latest}.`};
}
// Puts back each runtime the update changed, newest first, and says whether each works again: with
// its plugin files in place, it is rechecked with the code it runs from, unless `recheck` is off.
async function rollback(saved,{env,platform,plan,recheck=true}){
  const errors=[],rechecked=[];
  for(const s of [...saved].reverse()){
    if(s.touched){try{restoreRuntime(s,platform);}catch(error){errors.push(s.kind+': '+error.message);continue;}}
    let files;try{files=pluginFiles(s,plan);}catch(error){errors.push(s.kind+': '+error.message);continue;}
    if(!files.functional){
      rechecked.push({plugin:s.kind,checked:false,functional:false,reason:files.reason,remedy:files.remedy});
      errors.push(`${s.kind}: ${s.touched?'restored, but ':''}not functional until recovery: ${files.reason}. ${files.remedy}`);continue;
    }
    if(!s.touched)continue;
    if(!recheck||!files.source){rechecked.push({plugin:s.kind,checked:false,functional:true,reason:recheck?'its venv records no plugin folder to recheck it with':'the update was interrupted'});continue;}
    try{
      const health=await runtimeHealth(s.runtime,files.source,env);
      rechecked.push({plugin:s.kind,checked:true,ok:health.ok,functional:true,failures:health.failures});
      if(!health.ok)errors.push(s.kind+': restored runtime is unhealthy: '+health.failures.map(f=>`${f.name}: ${f.detail}`).join('; '));
    }catch(error){errors.push(s.kind+': '+error.message);}
  }
  return {rolledBack:saved.some(s=>s.touched)&&!errors.length,rollbackErrors:errors.map(e=>redact(e,env)),rechecked};
}
const receipt=(file,plan,saved)=>write(file,{installed:plan.installed,latest:plan.latest,backups:saved.map(({runtime,...rest})=>rest)});
const SIGNALS={SIGHUP:1,SIGINT:2,SIGTERM:15};
const reload='Claude Code: run /reload-plugins. Codex: restart the session and review changed hooks in /hooks.';
export async function applyUpdate(plan,{env=process.env,confirmed=false,platform=process.platform}={}){
  if(!confirmed)throw Error('Review the release notes and confirm before applying (apply --plan FILE --yes).');
  if(plan.format!==1||!Array.isArray(plan.providers)||!plan.providers.length||!validRepo(plan.repo)||typeof plan.ref!=='string'||plan.ref.startsWith('-')||/[\r\n\0]/.test(plan.ref))throw Error('Invalid update plan.');
  if(plan.installed!==UNNUMBERED)version(plan.installed);version(plan.latest);
  if(compare(plan.latest,plan.installed)<0)throw Error('The selected version is older. Choose the previous tag explicitly using the recovery commands.');
  if(Date.now()-plan.createdAt>3600000)throw Error('Update plan is over an hour old. Run plan again and review its release notes.');
  const dirs=locations(env,platform);fs.mkdirSync(dirs.cache,{recursive:true,mode:0o700});
  const lock=takeLock(dirs,plan);
  // A stopped update (Ctrl-C, Esc, or the app ending the command) stops the program it is running,
  // puts back what it changed and releases the lock. Stopped again, or killed outright, it leaves
  // that to `restore`, which needs the programs it started, recorded as they start, to have ended.
  let interrupted=null;
  const started=[],unwatch=watchPrograms(pid=>{started.push(pid);updateOwner(lock,{children:started});});
  const stop=signal=>{
    if(!interrupted){interrupted=signal;stopPrograms();return;}
    const result={ok:false,interrupted:signal,error:`The update was stopped again (${signal}) before it put back what it changed. Once the programs it started have ended, run ${restoreCommand()}.`,lock};
    try{write(path.join(dirs.cache,'last-update.json'),result);}catch{/* the result is printed below too */}
    console.log(JSON.stringify(result,null,2));process.exit(128+SIGNALS[signal]);
  };
  for(const signal of Object.keys(SIGNALS))process.on(signal,stop);
  const checkpoint=()=>{if(interrupted)throw typed('INTERRUPTED',`The update was interrupted (${interrupted}).`);};
  const saved=[],completed=[],runtimes=[],skipped=[],pending=[],untouched=[];let done=false;
  const backup=path.join(dirs.cache,'backups',new Date().toISOString().replaceAll(':','-')+'-'+process.pid),receiptFile=path.join(backup,'receipt.json');
  let providers;
  try{
    providers=await discover(env,platform,untouched);checkpoint();
    const identity=ps=>JSON.stringify(ps.map(p=>({host:p.host,plugins:p.plugins.map(x=>({id:x.id,scope:x.scope,path:x.path,version:x.version,projectPath:x.projectPath,enabled:x.enabled})),repo:p.repo})));
    if(identity(providers)!==identity(plan.providers))throw Error('Installed plugins changed since the preview. Run plan again.');
    const present=installedRuntimes(env,platform),upgrades=[];
    for(const kind of RUNTIME_PLUGINS)if(!present.some(r=>r.kind===kind))skipped.push(kind+' runtime not installed');
    for(const runtime of present){
      if(sourceFor(providers,runtime.kind))upgrades.push(runtime);
      else skipped.push(runtime.kind+' runtime left unchanged: the '+runtime.kind+' plugin is not installed');
    }
    if(upgrades.length&&!hasCommand('uv',env))throw Error('Upgrading '+upgrades.map(r=>r.kind).join(', ')+' needs uv on PATH. Install uv, then run the update again.');
    // Before any plugin changes: each runtime's plugin folder, to recheck it after a rollback, and a
    // copy of a Codex plugin folder it runs from, which Codex removes when it installs the new version.
    const codexCache=path.join(dirs.codex,'plugins','cache');
    for(const runtime of upgrades){
      const s={kind:runtime.kind,runtime,state:runtime.state,folder:path.join(backup,runtime.kind),previousRoot:sourceFor(providers,runtime.kind),entries:[],touched:false,plugin:null};
      const source=runtimeSource(runtime);
      if(source&&fs.existsSync(source)&&inside(source,codexCache)){s.plugin={from:source,to:path.join(s.folder,'plugin'),digest:digest(source)};copy(source,s.plugin.to);}
      saved.push(s);
    }
    if(saved.some(s=>s.plugin)){receipt(receiptFile,plan,saved);write(path.join(lock,'owner.json'),{...read(path.join(lock,'owner.json')),backup});}
    // Pin the reviewed ref so a newer commit cannot silently replace the approved release.
    for(const provider of providers){
      const host=provider.host;
      if(host==='claude')await pinClaude(plan,env);else await pinCodex(plan,providers,env);
      checkpoint();
      for(const plugin of provider.plugins.filter(p=>!RENAMED[p.name])){
        if(host==='claude')await run(host,['plugin','update',plugin.id,'--scope',plugin.scope],{env,cwd:plugin.projectPath});
        else await addCodex(plugin,env);
        checkpoint();completed.push(host+':'+plugin.id);
      }
      // Codex ignores a plugin's dependencies, so the core is added where Codex lacks it.
      if(host==='codex'&&!provider.plugins.some(p=>p.name===CORE)){
        const core={name:CORE,id:CORE+suffix,enabled:true};
        await addCodex(core,env);checkpoint();provider.plugins.push(core);completed.push(host+':added '+core.id);
      }
      if(host==='claude')provider.plugins=await listClaude(env);
      // A plugin left on another version stops the update here, before a renamed plugin moves or the next app changes.
      for(const plugin of provider.plugins.filter(p=>!RENAMED[p.name]))if(manifestVersion(plugin.path,host)!==plan.latest)throw Error(`${host} ${plugin.id} did not install v${plan.latest}; runtimes were not changed.`);
      await migrateRenamed(provider,{env,latest:plan.latest,completed});checkpoint();
    }
    // Re-read Claude's paths after updates; the versioned cache path changes at a release.
    const claude=providers.find(p=>p.host==='claude');
    if(claude)claude.plugins=await listClaude(env);
    checkpoint();
    for(const provider of providers)for(const plugin of provider.plugins)if(manifestVersion(plugin.path,provider.host)!==plan.latest)throw Error(`${provider.host} ${plugin.id} did not install v${plan.latest}; runtimes were not changed.`);
    for(const s of saved)Object.assign(s,backupRuntime(s.runtime,s.folder));
    if(saved.length){receipt(receiptFile,plan,saved);write(path.join(lock,'owner.json'),{...read(path.join(lock,'owner.json')),backup});}
    for(const s of saved){
      checkpoint();
      // The NEW plugin code sets its runtime up: the updated plugin folder is the root it installs from.
      const runtime=s.runtime,root=sourceFor(providers,runtime.kind);
      s.touched=true;
      let setup;
      try{setup=await upgradeRuntime(runtime,root,env);}
      catch(error){
        if(!error.blocked||interrupted)throw error;
        // The application is running, so its setup stopped; the rest of the update goes on. The
        // venv stays as setup left it, since a venv set up from the new release runs its new
        // plugin folder; everything else goes back, waiting for the next update.
        restoreRuntime(s,platform,{keep:[runtime.state.venv_path]});s.touched=false;
        const files=pluginFiles(s,plan);
        pending.push({plugin:runtime.kind,reason:redact(error.message,env),functional:files.functional,remedy:files.functional?error.remedy:ADAPTERS[runtime.kind].pendingBroken||error.remedy+' '+files.remedy});
        continue;
      }
      checkpoint();
      const health=await runtimeHealth(runtime,root,env);
      checkpoint();
      runtimes.push({plugin:runtime.kind,root,setup:setup.command,health,note:runtimeNote(runtime,health)});
      if(!health.ok)throw Object.assign(Error(`${runtime.kind} is unhealthy after its upgrade: `+health.failures.map(f=>`${f.name}: ${f.detail}`).join('; ')),{health});
    }
    // Done before anything else is written: from here on, a kill leaves nothing to restore.
    updateOwner(lock,{done:true});done=true;
    write(path.join(dirs.cache,'last-update.json'),{ok:true,version:plan.latest,backup:fs.existsSync(backup)?backup:undefined,completed,runtimes,skipped,pending,untouched});
    fs.rmSync(path.join(dirs.cache,'update.json'),{force:true});
    const notes=runtimes.map(r=>r.note).filter(Boolean);
    const message=pending.length?`Updated to v${plan.latest}, except the ${listNames(pending.map(p=>p.plugin))} runtime: `+[...new Set(pending.map(p=>p.remedy))].join(' '):'all good on v'+plan.latest;
    return {ok:true,message,backup:fs.existsSync(backup)?backup:undefined,completed,runtimes,skipped,pending,untouched,notes,reload};
  }catch(error){
    const message=interrupted?`The update was interrupted (${interrupted}).`:error.message;
    // A stopped update puts back what it changed without rechecking it, to stop promptly.
    const undone=await rollback(saved,{env,platform,plan,recheck:!interrupted});
    const result={ok:false,error:redact(message,env),...(interrupted?{interrupted}:{}),...undone,backup:fs.existsSync(backup)?backup:undefined,completed,runtimes,skipped,pending,untouched,
      recovery:recovery(plan,await afterFailure(env,providers||plan.providers,platform)),reload};
    updateOwner(lock,{done:true});done=true;
    write(path.join(dirs.cache,'last-update.json'),result);return result;
  }finally{
    for(const signal of Object.keys(SIGNALS))process.off(signal,stop);
    unwatch();
    // A lock not marked done is left for `restore`: what the update changed may not all be back.
    if(done)release(lock);
  }
}
// Plugins an update stopped between adding (which enables) and disabling them again.
async function disableAgain(owner,current,env){
  const disabled=[],errors=[];
  for(const want of owner.disabled||[]){
    const found=current.find(p=>p.host===want.host)?.plugins.find(p=>p.id===want.id&&(p.scope||'')===(want.scope||'')&&(p.projectPath||'')===(want.projectPath||''));
    if(!found||found.enabled===false)continue;
    try{
      if(want.host==='claude')await run('claude',['plugin','disable',want.id,'--scope',want.scope],{env,cwd:want.projectPath});
      else keepCodexDisabled({id:want.id,enabled:false},env);
      found.enabled=false;disabled.push(want.host+':'+want.id);
    }catch(error){errors.push(`${want.host} ${want.id}: could not disable it again: ${error.message}`);}
  }
  return {disabled,errors};
}
// After an update was killed outright: once the programs it started have ended, puts back the
// runtimes it backed up, as a failed update does, disables again what it had to keep disabled, and
// releases its lock. `force` takes over a lock whose process seems to run, and its programs.
export async function restoreInterrupted({env=process.env,platform=process.platform,force=false}={}){
  const dirs=locations(env,platform),held=lockState(dirs);
  if(!held)throw typed('NOTHING_TO_RESTORE','No interrupted fuzzydroid update to restore.');
  const {owner,lock}=held,plan=owner.plan;
  if(held.running&&!force)throw typed('UPDATE_RUNNING',`A fuzzydroid update is still running (process ${owner.pid}); its lock is ${lock}. Wait for it to finish. If process ${owner.pid} is no fuzzydroid update, run ${restoreCommand(true)}.`);
  const busy=stillRunning(owner);
  if(busy.length&&!force)throw typed('SETUP_RUNNING',`Programs the interrupted update started are still running: ${busy.map(pid=>'process '+pid).join(', ')}. Wait for them to end, or end them, then run ${restoreCommand()} again.`);
  const backups=owner.backup?read(path.join(owner.backup,'receipt.json'),{backups:[]}).backups:[];
  const saved=backups.map(b=>({...b,runtime:{kind:b.kind,state:b.state},touched:true}));
  const undone=await rollback(saved,{env,platform,plan});
  const current=plan?await afterFailure(env,plan.providers,platform):[];
  const again=await disableAgain(owner,current,env);
  const what=saved.length?'the runtimes it had backed up are put back':'it had changed no runtime';
  const result={ok:false,error:`The update${plan?' to v'+plan.latest:''} was interrupted (process ${owner.pid??'unknown'}); ${what}.`,...undone,
    rolledBack:undone.rolledBack&&!again.errors.length,rollbackErrors:[...undone.rollbackErrors,...again.errors.map(e=>redact(e,env))],redisabled:again.disabled,backup:owner.backup,
    recovery:plan?recovery(plan,current):'Run the update again.',reload};
  write(path.join(dirs.cache,'last-update.json'),result);
  release(lock);
  return result;
}

async function main(){
  const [command,...args]=process.argv.slice(2);
  if(command==='plan'&&args.length===0){const plan=await planUpdate();const file=path.join(locations().cache,'update-plan.json');write(file,plan);console.log(JSON.stringify({...plan,planFile:file},null,2));return;}
  if(command==='apply'&&args.length===3&&args[0]==='--plan'&&args[2]==='--yes'){
    const result=await applyUpdate(read(args[1]),{confirmed:true});console.log(JSON.stringify(result,null,2));
    if(!result.ok)process.exitCode=result.interrupted?128+SIGNALS[result.interrupted]:1;return;
  }
  if(command==='restore'&&(args.length===0||args.length===1&&args[0]==='--force')){const result=await restoreInterrupted({force:args[0]==='--force'});console.log(JSON.stringify(result,null,2));process.exitCode=1;return;}
  throw Error('Usage: node scripts/update.mjs plan | apply --plan FILE --yes | restore [--force]');
}
if(process.argv[1]&&realpathSync(fileURLToPath(import.meta.url))===realpathSync(path.resolve(process.argv[1])))main().catch(error=>{console.error(redact(error.message));process.exitCode=1;});
