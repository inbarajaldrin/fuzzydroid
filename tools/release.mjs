#!/usr/bin/env node
// Copied from devdroid's tools/release.mjs (https://github.com/inbarajaldrin/devdroid) and adapted
// for fuzzydroid: bump writes the Claude manifests and lets tools/sync_plugins.py regenerate the
// Codex ones, every runtime package carries the version too, and check also requires release
// notes for the current version.
//
//   node tools/release.mjs bump X.Y.Z   write VERSION, every plugin manifest and every runtime package's version
//   node tools/release.mjs check        refuse a manifest, package, marketplace entry or changelog that disagrees with VERSION
//   node tools/release.mjs check --tag vX.Y.Z  also refuse a release tag that does not name VERSION
//   node tools/release.mjs notes X.Y.Z  print the CHANGELOG.md section for a version
import { realpathSync } from 'node:fs';
import fs from 'node:fs';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {version} from '../plugins/fuzzydroid/scripts/common.mjs';

function catalog(root){
  const data=JSON.parse(fs.readFileSync(path.join(root,'.claude-plugin/marketplace.json'),'utf8'));
  for(const entry of data.plugins)if(Object.hasOwn(entry,'version'))throw Error('Keep version out of marketplace entry: '+entry.name);
  return data.plugins;
}
function manifests(root,hosts=['claude','codex']) {
  return catalog(root).flatMap(entry=>hosts.map(host=>{const file=path.join(root,entry.source,`.${host}-plugin/plugin.json`);return {file,data:JSON.parse(fs.readFileSync(file,'utf8'))};}));
}
const escape=text=>text.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
// Each plugin with a runtime package (lib/fuzzydroid_<name>) carries the version in its
// pyproject.toml, its package's __version__ (which setup records as plugin_version) and its
// uv.lock. Each pattern captures the text before the version, the version, and the text after.
export function packageVersions(root){
  return catalog(root).flatMap(entry=>{
    const name=path.basename(entry.source),lib=path.join(root,entry.source,'lib','fuzzydroid_'+name);
    if(!fs.existsSync(path.join(lib,'pyproject.toml')))return [];
    return [
      {file:path.join(lib,'pyproject.toml'),pattern:/^(\[project\][ \t]*\r?\n(?:(?!^\[)[\s\S])*?^version = ")([^"]*)(")/m},
      {file:path.join(lib,'fuzzydroid_'+name,'__init__.py'),pattern:/^(__version__ = ")([^"]*)(")/m},
      {file:path.join(lib,'uv.lock'),pattern:new RegExp(`^(\\[\\[package\\]\\]\\r?\\nname = "${escape('fuzzydroid-'+name)}"\\r?\\nversion = ")([^"]*)(")`,'m'),optional:true},
    ].filter(target=>!target.optional||fs.existsSync(target.file)).map(target=>({...target,lib}));
  });
}
function packageVersion(root,target){
  const relative=path.relative(root,target.file),text=fs.readFileSync(target.file,'utf8'),match=text.match(target.pattern);
  if(!match)throw Error(relative+' has no version where tools/release.mjs looks for it');
  return {relative,text,match};
}
// A recorded plugin_version comes from __version__; a version written out elsewhere would drift.
function literalPluginVersions(root){
  const found=[];
  for(const lib of new Set(packageVersions(root).map(t=>t.lib))){
    const walk=folder=>{for(const entry of fs.readdirSync(folder,{withFileTypes:true})){
      const file=path.join(folder,entry.name);
      if(entry.isDirectory()){if(!['tests','.venv','__pycache__'].includes(entry.name))walk(file);}
      else if(entry.name.endsWith('.py')&&/^\s*PLUGIN_VERSION\s*=\s*["']/m.test(fs.readFileSync(file,'utf8')))found.push(path.relative(root,file));
    }};
    walk(lib);
  }
  return found;
}
export function releaseNotes(root,selected) {
  version(selected);
  const text=fs.readFileSync(path.join(root,'CHANGELOG.md'),'utf8');
  for(const section of text.split(/(?=^## \[?v?\d+\.\d+\.\d+)/m)){
    const heading=section.match(/^## \[?v?([^\]\s]+).*\n/);
    if(heading?.[1]===selected){const notes=section.slice(heading[0].length).trim();if(notes)return notes;}
  }
  throw Error('No release notes for '+selected+' in CHANGELOG.md');
}
export function check(root,{notes=true,tag}={}) {
  const expected=version(fs.readFileSync(path.join(root,'VERSION'),'utf8').trim());
  if(tag!==undefined&&tag!=='v'+expected)throw Error(`Tag ${tag} does not match VERSION ${expected}; tag the release v${expected}`);
  for(const {file,data}of manifests(root))if(data.version!==expected)throw Error(`${path.relative(root,file)} is ${data.version}; expected ${expected}`);
  for(const target of packageVersions(root)){
    const {relative,match}=packageVersion(root,target);
    if(match[2]!==expected)throw Error(`${relative} is ${match[2]}; expected ${expected}`);
  }
  const literal=literalPluginVersions(root);
  if(literal.length)throw Error(`${literal.join(', ')} write PLUGIN_VERSION out; set it to the package's __version__`);
  if(notes)releaseNotes(root,expected);
  return expected;
}
// Codex manifests are generated from the Claude ones, so bump regenerates them instead of editing
// them, with the Python that PYTHON names, else python3 (python on Windows).
const python=process.env.PYTHON||(process.platform==='win32'?'python':'python3');
const regenerate=root=>execFileSync(python,[path.join(root,'tools/sync_plugins.py')],{cwd:root,stdio:['ignore','pipe','inherit']});
export function bump(root,next,{sync=regenerate}={}) {
  version(next);manifests(root);
  // Only the version changes, so the rest of each manifest keeps its bytes.
  const writes=manifests(root,['claude']).map(({file,data})=>{
    const text=fs.readFileSync(file,'utf8'),line=/^(  "version": ")[^"]*(",?)$/m;
    return [file,line.test(text)?text.replace(line,(_,before,after)=>before+next+after):JSON.stringify({...data,version:next},null,2)+'\n'];
  });
  for(const target of packageVersions(root)){
    const {text}=packageVersion(root,target);
    writes.push([target.file,text.replace(target.pattern,(_,before,__,after)=>before+next+after)]);
  }
  writes.push([path.join(root,'VERSION'),next+'\n']);
  for(const [file,contents]of writes)fs.writeFileSync(file,contents);
  sync(root);
  // The CHANGELOG.md section for the new version may still be unwritten; check refuses a release without it.
  return check(root,{notes:false});
}
if(process.argv[1]&&realpathSync(fileURLToPath(import.meta.url))===realpathSync(path.resolve(process.argv[1]))){
  try{
    const root=fileURLToPath(new URL('../',import.meta.url)),[command,next,...extra]=process.argv.slice(2);
    const tagged=command==='check'&&next==='--tag'&&extra.length===1;
    if(!tagged&&(extra.length||!(['bump','check','notes'].includes(command))||command!=='check'&&!next||command==='check'&&next))throw Error('Usage: node tools/release.mjs bump VERSION | check [--tag vX.Y.Z] | notes VERSION');
    console.log(command==='bump'?bump(root,next):command==='notes'?releaseNotes(root,next):check(root,tagged?{tag:extra[0]}:{}));
  }catch(error){console.error(error.message);process.exitCode=1;}
}
