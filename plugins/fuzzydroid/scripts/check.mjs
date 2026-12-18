// Copied from devdroid's core plugin (plugins/devdroid/scripts/check.mjs,
// https://github.com/inbarajaldrin/devdroid) and adapted for fuzzydroid's names.
import { realpathSync } from 'node:fs';
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {read,write,locations,settings as loadSettings,installedVersion,marketplaceSource,latestRelease,compare} from './common.mjs';

export const disabled=(config,env)=>config.checkUpdates===false||/^(1|true|yes)$/i.test(env.FUZZYDROID_NO_UPDATE_CHECK||'');
export const updateCommand=env=>env.PLUGIN_ROOT||env.CODEX_THREAD_ID?'$fuzzydroid:update':'/fuzzydroid:update';

// The installed version is the core's own: the updater moves every plugin together with the core,
// and its plan reads every plugin's version. Reading the other plugins' versions here would mean
// running both apps' CLIs at every session start.
export async function checkUpdate({installed=installedVersion(),repo,cache=locations().cache,settings:config=loadSettings(),env=process.env,fetcher=fetch,now=Date.now(),force=false}={}) {
  if(disabled(config,env))return null;
  let lock,owned=false,kept=null;
  try {
    repo=config.source||repo||marketplaceSource(env).repo;
    const key=JSON.stringify([repo,config.channel||'stable',config.ref||'',installed]);
    const file=path.join(cache,'update.json'),previous=read(file,{});
    if(!force&&previous.key===key&&now>=previous.checkedAt&&now-previous.checkedAt<86400000)return previous.result||null;
    fs.mkdirSync(cache,{recursive:true,mode:0o700});
    lock=path.join(cache,'check.lock');
    try{fs.mkdirSync(lock);owned=true;}catch(e){if(e.code==='EEXIST'){if(Date.now()-fs.statSync(lock).mtimeMs>60000)fs.rmSync(lock,{recursive:true,force:true});return null;}throw e;}
    // Record attempts too: an offline machine must not retry on every session start. A release
    // found earlier for this install stays until a check succeeds, so going offline keeps the notice.
    kept=previous.key===key?previous.result||null:null;
    write(file,{key,checkedAt:now,result:kept});
    const release=await latestRelease({repo,settings:{channel:'stable',...config},fetcher,env});
    const result=release?{installed,latest:release.latest,update_available:compare(release.latest,installed)>0}:null;
    write(file,{key,checkedAt:now,result});return result;
  } catch {return kept;}
  finally {if(owned)try{fs.rmdirSync(lock);}catch{/* cache cleanup must stay silent */}}
}
if(process.argv[1]&&realpathSync(fileURLToPath(import.meta.url))===realpathSync(path.resolve(process.argv[1]))){
  const result=await checkUpdate();
  if(process.argv.includes('--notice')&&result?.update_available){
    console.log(JSON.stringify({systemMessage:`fuzzydroid v${result.latest} is available (you have v${result.installed}). Run ${updateCommand(process.env)}`}));
  }
}
