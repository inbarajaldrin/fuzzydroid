// Reference: https://github.com/moxystudio/node-cross-spawn (lib/util/escape.js, MIT) for the
// cmd.exe quoting in `escapeArgument` and `escapeCommand`; https://github.com/openai/codex
// (sdk/typescript/src/exec.ts and codex-cli/bin/codex.js, Apache-2.0) for finding the native
// codex.exe an npm install of Codex runs.
//
// The programs the updater runs (claude, codex, uv, git, gh) are found by their full path in
// PATH's absolute folders only. Run by a bare name, Windows would look in the current folder
// first. On Windows a program may be a .exe or a .cmd/.bat launcher (npm installs claude and
// codex as claude.cmd and codex.cmd). Node starts a .cmd only through a shell, and ending that
// shell on a timeout leaves the program it started running, so an npm launcher is read instead
// and what it starts runs directly: the native program it names (claude.exe), codex.cmd's native
// codex.exe, or node on the script it names. Any other launcher runs through cmd.exe with every
// argument quoted and escaped for it.
import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';
import {execFile,execFileSync} from 'node:child_process';

// Windows environment names are case-insensitive, but a copied environment object is not: one
// built as {...process.env,PATH} holds both Path and PATH. Like Node starting a child, the first
// matching name in sorted order wins.
export function envValue(env,name){
  const key=Object.keys(env).filter(k=>k.toUpperCase()===name.toUpperCase()).sort()[0];
  return key===undefined?undefined:env[key];
}
const RUNNABLE=['.com','.exe','.bat','.cmd'];
export function which(name,env=process.env,platform=process.platform){
  const windows=platform==='win32',paths=windows?path.win32:path.posix;
  const extensions=windows?(envValue(env,'PATHEXT')||'.COM;.EXE;.BAT;.CMD').toLowerCase().split(';').filter(e=>RUNNABLE.includes(e)):[''];
  for(const raw of String(envValue(env,'PATH')||'').split(windows?';':':')){
    const folder=raw.replace(/^"(.*)"$/,'$1');
    if(!folder||!paths.isAbsolute(folder)||windows&&!/^(?:[a-zA-Z]:\\|\\\\)/.test(folder.replaceAll('/','\\')))continue;
    for(const extension of extensions){
      const file=paths.join(folder,name+extension);
      try{
        if(!fs.statSync(file).isFile())continue;
        if(!windows)fs.accessSync(file,fs.constants.X_OK);
        return file;
      }catch{/* not here */}
    }
  }
  return null;
}
export const hasCommand=(name,env=process.env,platform=process.platform)=>Boolean(which(name,env,platform));

const META=/([()\][%!^"`<>&|;, *?])/g;
export const escapeCommand=command=>command.replace(META,'^$1');
// Quote for the program's own argument parsing (backslashes doubled before a quote), then escape
// every cmd.exe metacharacter, twice when cmd.exe parses the line again inside the launcher.
export function escapeArgument(argument,twice){
  let value=String(argument).replace(/(?=(\\+?)?)\1"/g,'$1$1\\"').replace(/(?=(\\+?)?)\1$/,'$1$1');
  value=`"${value}"`.replace(META,'^$1');
  return twice?value.replace(META,'^$1'):value;
}
// A launcher that passes its arguments on with %* (npm's are of that kind) has cmd.exe parse them
// a second time.
const forwards=file=>{try{return /%\*/.test(fs.readFileSync(file,'latin1'));}catch{return true;}};

// What an npm launcher starts: "%dp0%\node_modules\<package>\<program, or script for node>" %*,
// in a launcher of npm's layout (its :find_dp0 sets dp0 to the launcher's folder), and only a file
// inside that node_modules.
function npmScript(file){
  let text;try{text=fs.readFileSync(file,'latin1');}catch{return null;}
  if(!/^:find_dp0\r?\nSET dp0=%~dp0\r?$/im.test(text))return null;
  const match=text.match(/"%dp0%\\(node_modules\\[^"%]+\.(?:[cm]?js|exe))"\s+%\*/i);
  if(!match||match[1].split('\\').some(part=>part==='..'||part==='.'||!part))return null;
  const script=path.join(path.dirname(file),...match[1].split('\\'));
  return script&&fs.existsSync(script)?script:null;
}
const CODEX_TARGETS={x64:['x86_64-pc-windows-msvc','@openai/codex-win32-x64'],arm64:['aarch64-pc-windows-msvc','@openai/codex-win32-arm64']};
// The codex.exe that codex.js would start, and the environment codex.js gives it.
function codexNative(script,arch){
  const root=path.dirname(path.dirname(script)),target=CODEX_TARGETS[arch];
  if(!target||path.basename(script)!=='codex.js'||!fs.existsSync(path.join(root,'package.json')))return null;
  const vendors=[path.join(root,'vendor')];
  try{vendors.unshift(path.join(path.dirname(createRequire(path.join(root,'package.json')).resolve(target[1]+'/package.json')),'vendor'));}catch{/* the package's own vendor folder */}
  for(const vendor of vendors)for(const exe of [path.join(vendor,target[0],'bin','codex.exe'),path.join(vendor,target[0],'codex','codex.exe')])
    if(fs.existsSync(exe))return {file:exe,env:{CODEX_MANAGED_BY_NPM:'1',CODEX_MANAGED_PACKAGE_ROOT:fs.realpathSync(root)}};
  return null;
}
// What to start for `name args`: the program's full path, what an npm launcher starts, or cmd.exe
// for any other Windows launcher. `env` holds variables to add to the program's environment.
export function invocation(name,args,env=process.env,platform=process.platform,arch=process.arch){
  const file=path.isAbsolute(name)?name:which(name,env,platform);
  if(!file)throw Object.assign(Error(`${name} is not on PATH.`),{code:'ENOENT'});
  if(platform!=='win32'||!/\.(cmd|bat)$/i.test(file))return {file,args,options:{}};
  const script=npmScript(file);
  if(script&&/\.exe$/i.test(script))return {file:script,args,options:{}};
  if(script){
    const native=codexNative(script,arch);
    if(native)return {file:native.file,args,options:{},env:native.env};
    // npm's launcher prefers the node.exe beside it, then node on PATH.
    if(path.basename(script)!=='codex.js'){
      const local=path.join(path.dirname(file),'node.exe');
      return {file:fs.existsSync(local)?local:which('node',env,platform)||process.execPath,args:[script,...args],options:{}};
    }
  }
  const twice=forwards(file),line=[escapeCommand(file),...args.map(a=>escapeArgument(a,twice))].join(' ');
  const shell=envValue(env,'ComSpec')||path.win32.join(envValue(env,'SystemRoot')||'C:\\Windows','System32','cmd.exe');
  return {file:shell,args:['/d','/s','/c',`"${line}"`],options:{windowsVerbatimArguments:true}};
}
const startOptions=(run,options)=>({windowsHide:true,...options,...run.options,...(run.env?{env:{...(options.env||process.env),...run.env}}:{})});
// The programs started by `execute` that are still running, so an interrupted update can stop
// them, and whoever watches the programs started, to record them.
const running=new Set(),watchers=new Set();
export function stopPrograms(){for(const child of running)try{child.kill();}catch{/* already gone */}}
export function watchPrograms(watcher){watchers.add(watcher);return ()=>watchers.delete(watcher);}
export function execute(name,args,options={},callback){
  const run=invocation(name,args,options.env||process.env);
  const child=execFile(run.file,run.args,startOptions(run,options),callback);
  running.add(child);child.once('exit',()=>running.delete(child));
  if(child.pid)for(const watcher of watchers)watcher(child.pid);
  return child;
}
export function executeSync(name,args,options={}){
  const run=invocation(name,args,options.env||process.env);
  return execFileSync(run.file,run.args,startOptions(run,options));
}
