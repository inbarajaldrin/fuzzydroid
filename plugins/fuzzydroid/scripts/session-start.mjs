// Copied from devdroid's core plugin (plugins/devdroid/scripts/session-start.mjs,
// https://github.com/inbarajaldrin/devdroid) and adapted for fuzzydroid's names, with a notice for
// runtimes set up by an older release.
import { realpathSync } from 'node:fs';
import fs from 'node:fs';
import path from 'node:path';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {ROOT,read,locations,settings as loadSettings,installedVersion,marketplaceSource,tomlTable,numbered,compare} from './common.mjs';
import {disabled,updateCommand} from './check.mjs';
import {RUNTIME_PLUGINS} from './runtimes.mjs';

const NAMES={fusion:'Fusion 360',kicad:'KiCad',isaacsim:'Isaac Sim',isaaclab:'Isaac Lab'};

// Runs before the session opens, so it only reads the saved result of the last check:
// the person sees a hook's systemMessage only when the hook is synchronous. The network
// check runs detached with no output and its result is shown at a later session start.
export function savedNotice({env=process.env,installed=installedVersion(),config=loadSettings(env),cache=locations(env).cache}={}) {
  if(disabled(config,env))return null;
  const repo=config.source||marketplaceSource(env).repo;
  const key=JSON.stringify([repo,config.channel||'stable',config.ref||'',installed]);
  const saved=read(path.join(cache,'update.json'),{});
  if(saved.key!==key||!saved.result?.update_available)return null;
  return `fuzzydroid v${saved.result.latest} is available (you have v${installed}). Run ${updateCommand(env)}`;
}

// Runtimes whose setup ran from an older release than the plugins installed: an update that left
// one pending while its application ran, or plugin files refreshed outside the update. Only
// runtimes whose plugin sits beside this core are named, so a runtime of a removed plugin stays quiet.
export function laggingNotice({env=process.env,platform=process.platform,installed=installedVersion(),root=ROOT}={}) {
  const config=locations(env,platform).config,cache=path.resolve(root,'..','..');
  const behind=RUNTIME_PLUGINS.filter(kind=>{
    const file=path.join(config,kind+'.toml');
    if(!fs.existsSync(file)||!fs.existsSync(path.join(cache,kind)))return false;
    return compare(numbered(tomlTable(fs.readFileSync(file,'utf8'),null).plugin_version),installed)<0;
  });
  if(!behind.length)return null;
  const names=behind.map(kind=>NAMES[kind]),list=names.length<2?names[0]:names.slice(0,-1).join(', ')+' and '+names.at(-1);
  return `fuzzydroid: the ${list} setup is from an older release than v${installed}. Run ${updateCommand(env)} to bring it up to date.`;
}

if(process.argv[1]&&realpathSync(fileURLToPath(import.meta.url))===realpathSync(path.resolve(process.argv[1]))){
const notices=[];
try {
  const config=loadSettings();
  if(!disabled(config,process.env)){
    for(const notice of [()=>savedNotice({config}),()=>laggingNotice()])try{const text=notice();if(text)notices.push(text);}catch{/* each notice stays silent on its own errors */}
  }
} catch {/* Update hints never prevent a session from opening. */}
if(notices.length)console.log(JSON.stringify({systemMessage:notices.join('\n')}));
try {
  spawn(process.execPath,[path.join(ROOT,'scripts/check.mjs')],{detached:true,stdio:'ignore',windowsHide:true}).unref();
} catch {/* An unavailable check stays silent. */}
}
