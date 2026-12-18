// The local runtimes fuzzydroid's updater upgrades, one adapter per plugin. A runtime is installed
// when its plugin's setup has written a state file (<config>/<plugin>.toml, docs/CONVENTIONS.md);
// absent runtimes are skipped and never installed. Each adapter names what to back up, runs the
// NEW plugin code's own setup with the facts recorded in the state file, and judges health by the
// plugin's own doctor. Checks that need the application running (Fusion's bridge, KiCad's IPC and
// embedded bridge) do not decide health: an update never starts, stops or restarts an application.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {locations,tomlTable,redact} from './common.mjs';
import {execute} from './programs.mjs';

const uvRun=(root,pkg,args)=>['run','--no-project','--python','3.11','--with-editable',path.join(root,'lib',pkg),...args];
const tail=text=>String(text||'').trim().split(/\r?\n/).slice(-12).join('\n');
function options(args,pairs){
  for(const [flag,value]of pairs)if(value!==undefined&&value!==null&&value!=='')args.push(flag,String(value));
  return args;
}

// Rows of the markdown tables the Fusion and Isaac doctors print: | name | status | detail |.
export function doctorRows(text){
  return String(text||'').split(/\r?\n/).map(line=>line.trim())
    .filter(line=>line.startsWith('|')&&line.endsWith('|')&&!/^\|[\s|:-]+\|$/.test(line))
    .map(line=>line.slice(1,-1).split('|').map(cell=>cell.trim()))
    .filter(cells=>cells.length>=3&&!['check','component'].includes(cells[0].toLowerCase()))
    .map(([name,status,...detail])=>({name,status,detail:detail.join(' | ')}));
}
// `advisory` rows are reported but never fail the update: they need the application running, or
// name leftovers that stay idle.
function tableHealth(result,advisory=[]){
  const checks=doctorRows(result.stdout),failed=checks.filter(row=>row.status.includes('❌'));
  const failures=failed.filter(row=>!advisory.includes(row.name)),ignored=failed.filter(row=>advisory.includes(row.name));
  if(!checks.length||result.code!==0&&!failed.length)failures.push({name:'doctor',detail:`exited ${result.code} without a failing check: ${tail(result.stderr||result.stdout)}`});
  return {ok:!failures.length,failures,ignored,checks};
}
// KiCad's doctor reports JSON checks; state and artifacts are the install, ipc and native need a
// running PCB Editor.
function kicadHealth(result){
  let report;
  try{report=JSON.parse(result.stdout);}catch{return {ok:false,failures:[{name:'doctor',detail:'returned no JSON: '+tail(result.stderr||result.stdout)}],ignored:[],checks:[]};}
  if(report.ok===false)return {ok:false,failures:[{name:'doctor',detail:report.error||JSON.stringify(report)}],ignored:[],checks:[]};
  const checks=(report.data?.checks||[]).map(c=>({name:c.name,status:c.ok?'ok':'failed',detail:c.error||''}));
  const failed=checks.filter(c=>c.status==='failed'),install=['state','artifacts'];
  const failures=failed.filter(c=>install.includes(c.name));
  if(!install.every(name=>checks.some(c=>c.name===name)))failures.push({name:'doctor',detail:'did not report its state and artifacts checks'});
  return {ok:!failures.length,failures,ignored:failed.filter(c=>!install.includes(c.name)),checks};
}
const failure=result=>[tail(result.stdout),tail(result.stderr)].filter(Boolean).join('\n');
// KiCad's setup answers {"ok": false, "type": <its error class>, "error": ...}, DownloadError among them.
function kicadSetup(result){
  let report;try{report=JSON.parse(result.stdout);}catch{/* reported below */}
  if(result.code===0&&report?.ok===true)return {ok:true};
  if(report?.ok===false)return {ok:false,detail:`${report.type||'error'}: ${report.error}`+(report.type==='DownloadError'?' Check the network, then run the update again.':'')};
  return {ok:false,detail:failure(result)};
}
// Fusion's setup exits with this code when it changes nothing because Fusion is running: a linked
// add-in is replaced, or the add-in's files are swapped, only while Fusion is closed.
export const FUSION_BLOCKED=3;
const exitSetup=result=>result.code===0?{ok:true}:{ok:false,detail:failure(result)};
const fusionHome=(dirs,platform)=>platform==='win32'
  ?[dirs.appdata,dirs.localappdata].filter(Boolean).map(base=>path.join(base,'Autodesk','Autodesk Fusion 360'))
  :[path.join(dirs.home,'Library','Application Support','Autodesk','Autodesk Fusion 360')];
// Fusion's add-in lists (<Fusion folder>/<user>/JSLoadedScriptsinfo): setup removes stale
// fusion_bridge entries from them while Fusion is closed.
function fusionLists(dirs,platform){
  return fusionHome(dirs,platform).flatMap(folder=>{
    let users=[];try{users=fs.readdirSync(folder,{withFileTypes:true}).filter(e=>e.isDirectory()).map(e=>e.name);}catch{/* no Fusion folder */}
    return users.map(user=>path.join(folder,user,'JSLoadedScriptsinfo')).filter(file=>fs.existsSync(file));
  });
}

export const ADAPTERS={
  fusion:{
    // addin_path names the installed add-in; a state file from a release that linked it names the link addin_symlink_path.
    paths:(state,dirs,platform)=>[state.venv_path,state.addin_path,state.addin_symlink_path,...fusionLists(dirs,platform)],
    setup:root=>({bin:'uv',args:uvRun(root,'fuzzydroid_fusion',['python','-m','fuzzydroid_fusion.setup'])}),
    setupResult:result=>result.code===FUSION_BLOCKED?{ok:false,blocked:true,detail:failure(result)}:exitSetup(result),
    pending:'Quit Fusion (or ask your agent to), then run the update again.',
    // When Fusion's tools cannot run, the agent cannot quit Fusion either.
    pendingBroken:'Fusion\'s tools cannot run until this update finishes: save your work, quit Fusion yourself, then run the update again.',
    health:root=>({bin:'uv',args:uvRun(root,'fuzzydroid_fusion',['python','-m','fuzzydroid_fusion.doctor'])}),
    judge:result=>tableHealth(result,['bridge','add-in list']),
    note:(state,health)=>{
      const notes=[];
      if(health.ignored.some(row=>row.name==='bridge'&&/bridge_restart_required|bridge_not_installed_copy/.test(row.detail)))
        notes.push('Fusion still runs the previous add-in. Save your work, then restart Fusion (or ask your agent to) to load the new one.');
      if(health.ignored.some(row=>row.name==='add-in list'))
        notes.push('Fusion\'s add-in list still names old copies of the add-in; they stay idle. Running the update again while Fusion is closed removes them.');
      return notes.join(' ')||null;
    },
  },
  kicad:{
    paths:state=>[state.venv_path,state.native_enabled?state.loader_path:null],
    // Setup finds kicad-cli itself: the one it recorded, then PATH, then KiCad's usual places.
    setup:(root,state)=>({bin:'uv',args:options(uvRun(root,'fuzzydroid_kicad',['fzd-kicad','--json','setup','--plugin-root',root]),[
      ['--plugin-dir',state.native_enabled&&state.loader_path?path.dirname(state.loader_path):null],
    ]).concat(state.native_enabled===false?['--no-native']:[])}),
    setupResult:kicadSetup,
    // The launcher runs the doctor inside the recorded venv, so it checks the install that was upgraded.
    health:root=>({bin:'uv',args:['run','--no-project','--python','3.11',path.join(root,'scripts','run.py'),'--json','doctor']}),
    judge:kicadHealth,
    note:(state,health)=>state.native_enabled!==false&&health.ignored.some(c=>c.name==='native'&&/stale bridge code/.test(c.detail))
      ?'PCB Editor still runs the previous KiCad bridge. Restart PCB Editor to load the new one.':null,
  },
  isaacsim:{
    paths:state=>[state.venv_path,state.ros_enabled?state.kit_config:null],
    setup:(root,state)=>{
      if(!state.variant)throw Error('isaacsim state records no install variant; ask the isaacsim skill to run its setup.');
      const args=options(['python','-m','fuzzydroid_isaacsim.setup'],[
        ['--variant',state.variant],['--isaac-bin',state.isaac_bin],['--isaac-python',state.isaac_python],['--isaac-root',state.isaac_root],
        ['--isaac-version',state.isaac_version],['--kit-config',state.kit_config],['--mcp-port',state.mcp_port],['--omni-kit-mcp',state.omni_kit_mcp],
        ['--isaac-ctl',state.isaac_ctl],['--bind-host',state.bind_host],['--viewer-app',state.viewer_app],['--operate-client',state.operate_client],
        ['--sim-box-host',state.sim_box_host],['--sim-box-port',state.sim_box_port],
      ]);
      if(state.ros_enabled){
        args.push('--ros');
        options(args,[['--ros-distro',state.ros_distro],['--rmw',state.rmw_implementation],['--ros-domain-id',state.ros_domain_id],['--ros-localhost-only',state.ros_localhost_only]]);
      }
      return {bin:'uv',args:uvRun(root,'fuzzydroid_isaacsim',args)};
    },
    setupResult:exitSetup,
    health:root=>({bin:'uv',args:uvRun(root,'fuzzydroid_isaacsim',['python','-m','fuzzydroid_isaacsim.doctor'])}),
    judge:result=>tableHealth(result),
    note:()=>null,
  },
  isaaclab:{
    paths:state=>[state.venv_path],
    setup:(root,state)=>{
      if(!state.variant||!state.lab_root)throw Error('isaaclab state records no install variant or Lab root; ask the isaaclab skill to run its setup.');
      return {bin:'uv',args:uvRun(root,'fuzzydroid_isaaclab',options(['python','-m','fuzzydroid_isaaclab.setup'],[
        ['--variant',state.variant],['--lab-root',state.lab_root],['--lab-python',state.lab_python],['--lab-version',state.lab_version],
        ['--isaac-version',state.isaac_version],['--omni-kit-mcp',state.omni_kit_mcp],['--mcp-port',state.mcp_port],
      ]))};
    },
    setupResult:exitSetup,
    health:root=>({bin:'uv',args:uvRun(root,'fuzzydroid_isaaclab',['python','-m','fuzzydroid_isaaclab.doctor'])}),
    judge:result=>tableHealth(result),
    note:()=>null,
  },
};
export const RUNTIME_PLUGINS=Object.keys(ADAPTERS);

// A recorded path is backed up and later replaced wholesale, so refuse anything that could be a
// user's whole home or a system folder before touching it.
function safePath(file,home){
  if(!path.isAbsolute(file))throw Error('Refusing a relative runtime path: '+file);
  const resolved=path.resolve(file),parts=resolved.split(path.sep).filter(Boolean);
  if(parts.length<3||path.relative(resolved,path.resolve(home))===''||!path.relative(resolved,path.resolve(home)).startsWith('..'))throw Error('Refusing to back up or replace '+file+'; check the state file that recorded it.');
  return resolved;
}
const same=(a,b,platform)=>platform==='win32'?a.toLowerCase()===b.toLowerCase():a===b;

export function installedRuntimes(env=process.env,platform=process.platform){
  const dirs=locations(env,platform);
  return RUNTIME_PLUGINS.flatMap(kind=>{
    const stateFile=path.join(dirs.config,kind+'.toml');
    if(!fs.existsSync(stateFile))return [];
    const state=tomlTable(fs.readFileSync(stateFile,'utf8'),null);
    if(!state.venv_path)throw Error(`${stateFile} records no venv_path; ask the ${kind} skill to run its doctor and repair setup before updating.`);
    const paths=[];
    for(const file of [stateFile,...ADAPTERS[kind].paths(state,dirs,platform)].filter(Boolean).map(f=>safePath(f,dirs.home)))
      if(!paths.some(p=>same(p,file,platform)))paths.push(file);
    return [{kind,stateFile,state,paths}];
  });
}

// A digest of a file, a link's target, or a folder's every name, link and file (links are not followed).
export function digest(file){
  const hash=crypto.createHash('sha256');
  const walk=(at,name)=>{
    let stat;try{stat=fs.lstatSync(at);}catch(error){if(error.code==='ENOENT'){hash.update('absent\0'+name);return;}throw error;}
    if(stat.isSymbolicLink())hash.update('link\0'+name+'\0'+fs.readlinkSync(at)+'\0');
    else if(stat.isDirectory()){hash.update('dir\0'+name+'\0');for(const entry of fs.readdirSync(at).sort())walk(path.join(at,entry),name+'/'+entry);}
    else hash.update('file\0'+name+'\0'+String(stat.mode&0o111)+'\0').update(fs.readFileSync(at)).update('\0');
  };
  walk(file,'');
  return hash.digest('hex');
}
// The plugin folder a runtime runs from: every runtime's venv holds its package installed editable
// from <plugin folder>/lib/fuzzydroid_<plugin>, recorded in the package's direct_url.json (PEP 610).
// Null when the venv records none.
export function runtimeSource(runtime){
  const venv=runtime.state.venv_path,pkg='fuzzydroid_'+runtime.kind;
  const sites=[path.join(venv,'Lib','site-packages')];
  try{for(const entry of fs.readdirSync(path.join(venv,'lib')))sites.push(path.join(venv,'lib',entry,'site-packages'));}catch{/* a Windows venv, or none */}
  for(const site of sites){
    let entries;try{entries=fs.readdirSync(site);}catch{continue;}
    for(const entry of entries.filter(e=>e.toLowerCase().startsWith(pkg+'-')&&e.endsWith('.dist-info'))){
      try{
        const record=JSON.parse(fs.readFileSync(path.join(site,entry,'direct_url.json'),'utf8'));
        if(!record.dir_info?.editable||!record.url?.startsWith('file:'))continue;
        const source=fileURLToPath(record.url);
        if(path.basename(source)===pkg&&path.basename(path.dirname(source))==='lib')return path.dirname(path.dirname(source));
      }catch{/* not an editable install */}
    }
  }
  return null;
}
export const copy=(from,to)=>fs.cpSync(from,to,{recursive:true,preserveTimestamps:true,verbatimSymlinks:true,mode:fs.constants.COPYFILE_FICLONE});
export function backupRuntime(runtime,folder){
  fs.mkdirSync(folder,{recursive:true,mode:0o700});
  const entries=runtime.paths.map((from,index)=>{
    const to=path.join(folder,index+'-'+path.basename(from));
    let stat;
    try{stat=fs.lstatSync(from);}catch(error){if(error.code==='ENOENT')return {from,to,type:'absent'};throw error;}
    // A linked add-in (a symlink, or a junction on Windows) is kept as the link, not the folder it leads to.
    if(stat.isSymbolicLink())return {from,to,type:'link',target:fs.readlinkSync(from),digest:digest(from)};
    copy(from,to);
    return {from,to,type:stat.isDirectory()?'dir':'file',digest:digest(from)};
  });
  return {kind:runtime.kind,folder,entries};
}
function remove(file){
  let stat;
  try{stat=fs.lstatSync(file);}catch(error){if(error.code==='ENOENT')return;throw error;}
  if(!stat.isSymbolicLink())return fs.rmSync(file,{recursive:true,force:true});
  // A junction is removed with rmdir on Windows; neither removes what the link leads to.
  try{fs.unlinkSync(file);}catch{fs.rmdirSync(file);}
}
// Puts each backed-up path back as it was, except the paths in `keep`. A path still as it was is
// left alone, so a restore never replaces files a running application holds open without need.
export function restoreRuntime(backup,platform=process.platform,{keep=[]}={}){
  for(const entry of backup.entries){
    if(keep.some(file=>same(path.resolve(file),path.resolve(entry.from),platform)))continue;
    if(entry.type==='absent'?!fs.existsSync(entry.from)&&!isLink(entry.from):entry.digest&&digest(entry.from)===entry.digest)continue;
    remove(entry.from);
    if(entry.type==='link'){fs.mkdirSync(path.dirname(entry.from),{recursive:true});fs.symlinkSync(entry.target,entry.from,platform==='win32'?'junction':'dir');}
    else if(entry.type!=='absent')copy(entry.to,entry.from);
  }
}
const isLink=file=>{try{return fs.lstatSync(file).isSymbolicLink();}catch{return false;}};

export function capture(bin,args,{env=process.env,cwd,timeout=900000}={}){
  return new Promise(resolve=>{
    try{
      execute(bin,args,{env,cwd,encoding:'utf8',timeout,maxBuffer:32*1024*1024},(error,stdout,stderr)=>
        resolve({code:error?(typeof error.code==='number'?error.code:-1):0,stdout:stdout||'',stderr:stderr||(error&&typeof error.code!=='number'?error.message:'')}));
    }catch(error){resolve({code:-1,stdout:'',stderr:error.message});}
  });
}
const pluginEnv=(env,root)=>({...env,CLAUDE_PLUGIN_ROOT:root,PLUGIN_ROOT:root});
// Runs the new plugin code's setup. A setup that changed nothing because the application is
// running throws with `blocked`, so the update can leave that runtime pending.
export async function upgradeRuntime(runtime,root,env=process.env){
  const adapter=ADAPTERS[runtime.kind],command=adapter.setup(root,runtime.state);
  const result=await capture(command.bin,command.args,{env:pluginEnv(env,root),cwd:root});
  const outcome=adapter.setupResult(result);
  if(!outcome.ok)throw Object.assign(Error(redact(`${runtime.kind} setup ${outcome.blocked?'did not run':'failed'} (exit ${result.code}): ${outcome.detail}`,env)),{blocked:Boolean(outcome.blocked),remedy:outcome.blocked?adapter.pending:undefined});
  return {command:[command.bin,...command.args],output:tail(result.stdout)};
}
export async function runtimeHealth(runtime,root,env=process.env){
  const adapter=ADAPTERS[runtime.kind],command=adapter.health(root,runtime.state);
  const result=await capture(command.bin,command.args,{env:pluginEnv(env,root),cwd:root,timeout:120000});
  return {...adapter.judge(result),command:[command.bin,...command.args]};
}
export const runtimeNote=(runtime,health)=>ADAPTERS[runtime.kind].note(runtime.state,health);
