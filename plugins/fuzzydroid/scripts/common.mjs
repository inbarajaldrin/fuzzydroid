// Copied from devdroid's core plugin (plugins/devdroid/scripts/common.mjs,
// https://github.com/inbarajaldrin/devdroid) and adapted for fuzzydroid: its marketplace name,
// folders and FUZZYDROID_ environment prefix, and marketplaces served from any git URL as well
// as from GitHub.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {envValue,executeSync} from './programs.mjs';

export const MARKETPLACE='fuzzydroid';
export const ROOT = fileURLToPath(new URL('../',import.meta.url));
export const semver = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$/;
export function version(value) {
  if(typeof value!=='string'||!semver.test(value))throw Error('Invalid semver: '+value);
  return value;
}
export const UNNUMBERED='unnumbered';
// A plugin or runtime without a version number (Claude Code lists such a plugin by its commit)
// is from before numbered releases: it sorts below every numbered version.
export const numbered=value=>typeof value==='string'&&semver.test(value)?value:UNNUMBERED;
export function compare(a,b) {
  if(a===UNNUMBERED||b===UNNUMBERED)return a===b?0:a===UNNUMBERED?-1:1;
  const x=version(a).match(semver),y=version(b).match(semver);
  for(let i=1;i<=3;i++){const d=BigInt(x[i])-BigInt(y[i]);if(d)return d>0n?1:-1;}
  if(!x[4]||!y[4])return x[4]===y[4]?0:x[4]?-1:1;
  const left=x[4].split('.'),right=y[4].split('.');
  for(let i=0;i<Math.max(left.length,right.length);i++){
    if(left[i]===right[i])continue;
    if(left[i]===undefined)return -1;if(right[i]===undefined)return 1;
    const numeric=s=>/^\d+$/.test(s);
    if(numeric(left[i])&&numeric(right[i]))return BigInt(left[i])>BigInt(right[i])?1:-1;
    if(numeric(left[i])!==numeric(right[i]))return numeric(left[i])?-1:1;
    return left[i]>right[i]?1:-1;
  }
  return 0;
}
export function read(file,fallback) {
  try{return JSON.parse(fs.readFileSync(file,'utf8'));}catch(e){if(e.code==='ENOENT'&&arguments.length>1)return fallback;throw e;}
}
export function write(file,data) {
  fs.mkdirSync(path.dirname(file),{recursive:true,mode:0o700});
  const temporary=file+'.'+process.pid+'.tmp';
  try{fs.writeFileSync(temporary,JSON.stringify(data,null,2)+'\n',{mode:0o600,flag:'wx'});fs.renameSync(temporary,file);}finally{fs.rmSync(temporary,{force:true});}
}
function required(value,name){if(!value)throw Error(name+' is not set');return value;}
// Settings sit in the folder where fuzzydroid's plugins keep their state files (docs/CONVENTIONS.md):
// ~/.config/fuzzydroid, or %APPDATA%\fuzzydroid on Windows. Plugin venvs live under `data`.
export function locations(env=process.env,platform=process.platform) {
  const windows=platform==='win32',get=name=>envValue(env,name);
  const home=(windows?get('USERPROFILE'):get('HOME'))||os.homedir();
  const join=windows?path.win32.join:path.posix.join;
  if(windows){
    const appdata=required(get('APPDATA'),'APPDATA'),localappdata=required(get('LOCALAPPDATA'),'LOCALAPPDATA');
    const config=join(appdata,'fuzzydroid'),data=join(localappdata,'fuzzydroid');
    return {home,appdata,localappdata,config,data,cache:join(data,'cache'),settings:join(config,'settings.json'),claude:get('CLAUDE_CONFIG_DIR')||join(home,'.claude'),codex:get('CODEX_HOME')||join(home,'.codex')};
  }
  const config=join(home,'.config','fuzzydroid');
  return {home,config,data:join(home,'.local','share','fuzzydroid'),cache:join(get('XDG_CACHE_HOME')||join(home,'.cache'),'fuzzydroid'),settings:join(config,'settings.json'),claude:get('CLAUDE_CONFIG_DIR')||join(home,'.claude'),codex:get('CODEX_HOME')||join(home,'.codex')};
}
const GITHUB=/^[\w.-]+\/[\w.-]+$/;
const GIT_URL=/^(?:(?:https?|ssh|git|file):\/\/[^\s#]+|[\w.-]+@[\w.-]+:[^\s#]+)$/;
// A source is a GitHub owner/repo, read through GitHub's API, or any other git URL, read with git.
export const isGitHub=repo=>GITHUB.test(repo)&&!repo.split('/').some(s=>s==='.'||s==='..');
export const isSource=value=>typeof value==='string'&&!value.startsWith('-')&&(isGitHub(value)||GIT_URL.test(value));
export function settings(env=process.env) {
  const saved=read(locations(env).settings,{});
  const result={checkUpdates:true,channel:'stable',...saved};
  if(env.FUZZYDROID_UPDATE_CHANNEL)result.channel=env.FUZZYDROID_UPDATE_CHANNEL;
  if(env.FUZZYDROID_UPDATE_REF)result.ref=env.FUZZYDROID_UPDATE_REF;
  if(env.FUZZYDROID_UPDATE_SOURCE)result.source=env.FUZZYDROID_UPDATE_SOURCE;
  if(!['stable','prerelease'].includes(result.channel))throw Error('FUZZYDROID_UPDATE_CHANNEL must be stable or prerelease');
  if(result.ref&&(typeof result.ref!=='string'||/[\r\n\0]/.test(result.ref)||result.ref.startsWith('-')))throw Error('Invalid fuzzydroid update ref');
  if(result.source&&!isSource(result.source))throw Error('FUZZYDROID_UPDATE_SOURCE must be a GitHub owner/repo or a git URL');
  return result;
}
export const installedVersion=()=>version(read(path.join(ROOT,'.claude-plugin/plugin.json')).version);
// The repository a registered marketplace source points at: owner/repo on GitHub, else its git URL.
export function sourceRepo(source) {
  const value=source?.repo||source?.url||source?.source;
  if(typeof value!=='string')throw Error('fuzzydroid marketplace has no git source');
  const github=value.match(/^(?:https:\/\/github\.com\/|git@github\.com:)?([\w.-]+\/[\w.-]+?)(?:\.git)?\/?(?:[#@].*)?$/);
  if(github&&isGitHub(github[1]))return github[1];
  const url=value.replace(/#.*$/,'');
  if(isSource(url))return url;
  throw Error('fuzzydroid marketplace must have a GitHub or git source');
}
// Reads one table of a TOML file: its string, boolean and integer keys. Enough for Codex's
// [marketplaces.NAME] table and for the flat state files fuzzydroid's plugins write.
export function tomlTable(text,table) {
  const result={};let inside=table===null;
  for(const raw of text.split(/\r?\n/)){
    const line=raw.trim();
    if(!line||line.startsWith('#'))continue;
    const header=line.match(/^\[([^\]]+)\]\s*(?:#.*)?$/);
    if(header){inside=header[1].split('.').map(s=>s.trim().replace(/^"(.*)"$/,'$1').replace(/^'(.*)'$/,'$1')).join('.')===table;continue;}
    if(!inside)continue;
    const pair=line.match(/^("[^"]+"|'[^']+'|[\w-]+)\s*=\s*(.+?)\s*$/);
    if(!pair)continue;
    const key=pair[1].replace(/^["']|["']$/g,''),value=pair[2];
    let parsed;
    if(/^"(?:[^"\\]|\\.)*"\s*(?:#.*)?$/.test(value))parsed=JSON.parse(value.match(/^"(?:[^"\\]|\\.)*"/)[0]);
    else if(/^'[^']*'\s*(?:#.*)?$/.test(value))parsed=value.match(/^'([^']*)'/)[1];
    else if(/^(true|false)\s*(?:#.*)?$/.test(value))parsed=value.startsWith('true');
    else if(/^[+-]?\d+\s*(?:#.*)?$/.test(value))parsed=Number(value.match(/^[+-]?\d+/)[0]);
    else continue;
    result[key]=parsed;
  }
  return result;
}
export function marketplaceSource(env=process.env) {
  const dirs=locations(env),known=read(path.join(dirs.claude,'plugins/known_marketplaces.json'),{})[MARKETPLACE];
  if(known?.source)return {repo:sourceRepo(known.source),ref:known.source.ref};
  const file=path.join(dirs.codex,'config.toml');
  if(fs.existsSync(file)){
    const source=tomlTable(fs.readFileSync(file,'utf8'),'marketplaces.'+MARKETPLACE);
    return {repo:sourceRepo(source),ref:source.ref};
  }
  throw Error('No registered fuzzydroid marketplace source. Add its marketplace first.');
}
export function redact(text,env=process.env) {
  for(const token of [env.GH_TOKEN,env.GITHUB_TOKEN])if(token)text=String(text).replaceAll(token,'[redacted]');
  return text;
}
export async function github(repo,endpoint,fetcher=fetch,env=process.env) {
  const token=env.GH_TOKEN||env.GITHUB_TOKEN;
  const response=await fetcher(`https://api.github.com/repos/${repo}/${endpoint}`,{headers:{Accept:'application/vnd.github+json',...(token?{Authorization:`Bearer ${token}`}:{})},signal:AbortSignal.timeout(5000),redirect:'error'});
  if(!response.ok){
    if([401,403,404].includes(response.status)){
      try{
        // Let gh use its saved login. Secrets are never passed as command arguments.
        const ghEnv={...env,GH_PROMPT_DISABLED:'1'};delete ghEnv.GH_TOKEN;delete ghEnv.GITHUB_TOKEN;
        return JSON.parse(executeSync('gh',['api','--hostname','github.com',`repos/${repo}/${endpoint}`],{env:ghEnv,encoding:'utf8',timeout:7000,stdio:['ignore','pipe','pipe'],maxBuffer:4*1024*1024}));
      }catch{throw Error(`Cannot read GitHub repository ${repo}. For a private repository, run gh auth login or set GH_TOKEN (or GITHUB_TOKEN) with repository read access; check that the repository and release exist.`);}
    }
    throw Error('GitHub request failed ('+response.status+')');
  }
  return response.json();
}
// git never prompts here: a background check has nobody to answer, and an update reports the failure.
function git(args,env,timeout) {
  try{return executeSync('git',args,{env:{...env,GIT_TERMINAL_PROMPT:'0',GCM_INTERACTIVE:'never'},encoding:'utf8',timeout,stdio:['ignore','pipe','pipe'],maxBuffer:16*1024*1024});}
  catch(error){throw Error(redact(`Cannot read git repository ${args.find(a=>isSource(a))||''}: ${(error.stderr||error.message||'').trim()}`,env));}
}
// Whether the release source has tag `tag`; any error counts as no.
export async function hasTag(repo,tag,fetcher=fetch,env=process.env) {
  try{
    if(!isGitHub(repo))return gitTags(repo,env).includes(tag);
    await github(repo,'git/ref/tags/'+encodeURIComponent(tag),fetcher,env);return true;
  }catch{return false;}
}
export function gitTags(url,env=process.env,timeout=7000) {
  return git(['ls-remote','--tags','--refs',url],env,timeout).split('\n').map(line=>line.split('\t')[1]?.replace(/^refs\/tags\//,'')).filter(tag=>tag?.startsWith('v')&&semver.test(tag.slice(1)));
}
const fetched=new Map();
export function gitFile(url,ref,file,env=process.env,timeout=60000) {
  let folder=fetched.get(url+'\0'+ref);
  if(!folder){
    // One shallow fetch per ref into a private bare repository, read without a working tree.
    folder=fs.mkdtempSync(path.join(os.tmpdir(),'fuzzydroid-ref-'));
    process.once('exit',()=>fs.rmSync(folder,{recursive:true,force:true}));
    git(['init','-q','--bare',folder],env,timeout);
    git(['--git-dir',folder,'fetch','-q','--depth','1','--',url,ref],env,timeout);
    fetched.set(url+'\0'+ref,folder);
  }
  const commit=git(['--git-dir',folder,'rev-parse','FETCH_HEAD^{commit}'],env,timeout).trim();
  try{return git(['--git-dir',folder,'show',`${commit}:${file}`],env,timeout);}catch{throw Error(`${url} has no ${file} at ${ref}`);}
}
export async function contents(repo,file,ref,fetcher,env) {
  if(!isGitHub(repo))return gitFile(repo,ref,file,env);
  const data=await github(repo,`contents/${file}?ref=${encodeURIComponent(ref)}`,fetcher,env);
  if(data.encoding&&data.encoding!=='base64'||typeof data.content!=='string')throw Error('GitHub returned no file: '+file);
  return Buffer.from(data.content,'base64').toString('utf8');
}
export function notesBetween(changelog,installed,latest) {
  const sections=changelog.split(/(?=^## \[?v?\d+\.\d+\.\d+)/m).filter(section=>/^## \[?v?\d/.test(section));
  return sections.filter(section=>{const v=section.match(/^## \[?v?([^\]\s]+)/)?.[1];return v&&compare(v,installed)>0&&compare(v,latest)<=0;}).join('\n').trim();
}
export async function latestRelease({repo,settings:config,fetcher=fetch,env=process.env}) {
  if(config.ref){
    const manifest=JSON.parse(await contents(repo,'plugins/fuzzydroid/.claude-plugin/plugin.json',config.ref,fetcher,env));
    const latest=version(manifest.version);
    if(config.channel==='stable'&&latest.match(semver)[4])return null;
    return {latest,ref:config.ref,notes:await contents(repo,'CHANGELOG.md',config.ref,fetcher,env),changelog:true};
  }
  if(!isGitHub(repo)){
    // A plain git host has no release objects: a release is a vX.Y.Z tag, and its notes are CHANGELOG.md at that tag.
    const tags=gitTags(repo,env).filter(tag=>config.channel==='prerelease'||!tag.slice(1).match(semver)[4]).sort((a,b)=>compare(b.slice(1),a.slice(1)));
    return tags.length?{latest:tags[0].slice(1),ref:tags[0],notes:''}:null;
  }
  const releases=config.channel==='prerelease'?await github(repo,'releases?per_page=100',fetcher,env):[await github(repo,'releases/latest',fetcher,env)];
  const eligible=releases.filter(r=>!r.draft&&(config.channel==='prerelease'||!r.prerelease)&&semver.test(r.tag_name?.replace(/^v/,''))&&(config.channel==='prerelease'||!r.tag_name.replace(/^v/,'').match(semver)[4])).sort((a,b)=>compare(b.tag_name.replace(/^v/,''),a.tag_name.replace(/^v/,'')));
  const release=eligible[0];return release?{latest:release.tag_name.replace(/^v/,''),ref:release.tag_name,notes:release.body||'',url:release.html_url}:null;
}
