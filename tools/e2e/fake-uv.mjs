// Stand-in for uv in the end-to-end test. Fusion's commands go to the real uv (FZD_E2E_REAL_UV),
// so Fusion's real setup and doctor run against the test's own home folder. KiCad, Isaac Sim and
// Isaac Lab are fake runtimes: their setup rewrites the recorded state, a venv marker and KiCad's
// loader as the real setup would, and their doctor reports health. Nothing here runs KiCad or Isaac.
//
// With FZD_E2E_FAKE_FUSION=1 Fusion is a fake runtime too, for a computer where Fusion's real
// doctor would reach a Fusion another account runs. Its setup links the add-in (a junction on
// Windows) as releases before the copied add-in did, or copies it into Fusion's add-ins folder and
// tidies Fusion's add-in list as setup does now; it stops with exit 3, changing nothing, when a
// linked add-in would be replaced while FZD_E2E_FUSION_RUNNING says Fusion runs.
//
// FZD_E2E_FAIL=<kind>@<version> makes that runtime's doctor fail at that plugin version.
// FZD_E2E_HOLD=<kind> makes that runtime's setup change its venv, then wait, as a long setup
// would, until the test stops the update; it writes its process id to FZD_E2E_HELD first.
//
// Like a real setup, each fake one records in its venv the plugin folder it runs from (an editable
// install's direct_url.json), which the updater reads.
import fs from 'node:fs';
import path from 'node:path';
import {spawnSync} from 'node:child_process';
import {pathToFileURL} from 'node:url';

const args=process.argv.slice(2),real=process.env.FZD_E2E_REAL_UV,windows=process.platform==='win32';
const editable=args.includes('--with-editable')?args[args.indexOf('--with-editable')+1]:null;
const launcher=args.find(a=>/[\\/]scripts[\\/]run\.py$/.test(a));
const fakes=process.env.FZD_E2E_FAKE_FUSION?/fuzzydroid_(fusion|kicad|isaacsim|isaaclab)$/:/fuzzydroid_(kicad|isaacsim|isaaclab)$/;
const kind=launcher?'kicad':editable?.match(fakes)?.[1];
// Fusion's CLI itself (fzd-fusion --version, say) is real even with a fake Fusion runtime.
if(!kind||kind==='fusion'&&!args.some(a=>/^fuzzydroid_fusion\.(setup|doctor)$/.test(a))){
  if(!real)throw Error('FZD_E2E_REAL_UV must name the real uv');
  const result=spawnSync(real,args,{stdio:'inherit'});
  process.exit(result.status??1);
}
const root=editable?path.dirname(path.dirname(editable)):path.dirname(path.dirname(launcher));
const manifest=['claude','codex'].map(h=>path.join(root,`.${h}-plugin`,'plugin.json')).find(f=>fs.existsSync(f));
const version=JSON.parse(fs.readFileSync(manifest,'utf8')).version||'unnumbered';
const config=windows?path.join(process.env.APPDATA,'fuzzydroid'):path.join(process.env.HOME,'.config','fuzzydroid');
const data=windows?path.join(process.env.LOCALAPPDATA,'fuzzydroid'):path.join(process.env.HOME,'.local','share','fuzzydroid');
const fusionHome=windows?path.join(process.env.APPDATA,'Autodesk','Autodesk Fusion 360'):path.join(process.env.HOME,'Library','Application Support','Autodesk','Autodesk Fusion 360');
const stateFile=path.join(config,kind+'.toml');
const setup=args.some(a=>a==='setup'||a===`fuzzydroid_${kind}.setup`);
const read=()=>fs.existsSync(stateFile)?Object.fromEntries(fs.readFileSync(stateFile,'utf8').trim().split(/\r?\n/).filter(Boolean).map(line=>line.split(' = ')).map(([k,v])=>[k,JSON.parse(v)])):{};
const write=state=>{fs.mkdirSync(config,{recursive:true});fs.writeFileSync(stateFile,Object.entries(state).map(([k,v])=>`${k} = ${JSON.stringify(v)}`).join('\n')+'\n');};
const state=read();
fs.appendFileSync(process.env.FZD_E2E_LOG,JSON.stringify({kind,action:setup?'setup':'doctor',version,root})+'\n');
const isLink=file=>{try{return fs.lstatSync(file).isSymbolicLink();}catch{return false;}};
function recordEditable(venv){
  const record=path.join(venv,...(windows?['Lib']:['lib','python3.11']),'site-packages',`fuzzydroid_${kind}-0.dist-info`);
  fs.mkdirSync(record,{recursive:true});
  fs.writeFileSync(path.join(record,'direct_url.json'),JSON.stringify({url:pathToFileURL(path.join(root,'lib','fuzzydroid_'+kind)).href,dir_info:{editable:true}}));
}
function hold(venv){
  if(process.env.FZD_E2E_HOLD!==kind)return;
  fs.mkdirSync(venv,{recursive:true});fs.writeFileSync(path.join(venv,'marker'),`fake ${kind} venv from ${version}, half set up\n`);
  fs.writeFileSync(process.env.FZD_E2E_HELD,String(process.pid));
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,120000);
}
function fusionSetup(){
  const addin=path.join(fusionHome,'API','AddIns','fusion_bridge'),source=path.join(root,'addin','fusion_bridge');
  const copies=fs.existsSync(path.join(root,'lib','fuzzydroid_fusion','fuzzydroid_fusion','core','addin_install.py'));
  if(copies&&isLink(addin)&&process.env.FZD_E2E_FUSION_RUNNING){
    console.log(`${addin} links to ${fs.realpathSync(addin)}, and Fusion is running (pid 4242). Quit Fusion (\`fzd-fusion quit\`) and run setup again.`);
    process.exit(3);
  }
  const venv=state.venv_path||path.join(data,'fusion','venv');
  hold(venv);
  fs.mkdirSync(venv,{recursive:true});fs.writeFileSync(path.join(venv,'marker'),`fake fusion venv from ${version}\n`);recordEditable(venv);
  fs.mkdirSync(path.dirname(addin),{recursive:true});
  if(isLink(addin))try{fs.unlinkSync(addin);}catch{fs.rmdirSync(addin);}else fs.rmSync(addin,{recursive:true,force:true});
  const common={venv_path:venv,plugin_version:version,pyproject_hash:'e2e',install_timestamp:new Date().toISOString(),python_version:'3.11'};
  if(!copies){fs.symlinkSync(source,addin,windows?'junction':'dir');write({...common,addin_symlink_path:addin});return;}
  fs.cpSync(source,addin,{recursive:true});write({...common,addin_path:addin,addin_mode:'copy',addin_digest:'e2e'});
  // Setup keeps only the installed copy in Fusion's add-in lists while Fusion is closed.
  for(const user of fs.existsSync(fusionHome)?fs.readdirSync(fusionHome):[]){
    const list=path.join(fusionHome,user,'JSLoadedScriptsinfo');if(!fs.existsSync(list))continue;
    const data=JSON.parse(fs.readFileSync(list,'utf8')),installed=path.join(addin,'fusion_bridge.py').replaceAll('\\','/');
    data.loadedScripts=data.loadedScripts.filter(e=>path.normalize(e.path)===path.normalize(installed));
    if(!data.loadedScripts.length)data.loadedScripts.push({name:'fusion_bridge',path:installed,location:3,isRemoved:false,isFavorite:false,runOnStartup:true});
    fs.writeFileSync(list,JSON.stringify(data,null,'\t'));
  }
}

if(setup){
  if(kind==='fusion')fusionSetup();
  else{
    hold(state.venv_path);
    fs.mkdirSync(state.venv_path,{recursive:true});fs.writeFileSync(path.join(state.venv_path,'marker'),`fake ${kind} venv from ${version}\n`);recordEditable(state.venv_path);
    if(kind==='kicad'&&state.native_enabled)fs.writeFileSync(state.loader_path,`# fuzzydroid kicad loader from ${version}\n`);
    write({...state,plugin_root:root,plugin_version:version,...(kind==='kicad'?{setup_complete:true}:{})});
  }
  console.log(kind==='kicad'?JSON.stringify({ok:true,data:{installed:true,restart_required:true}}):`${kind} setup done (${version})`);
}else{
  const broken=process.env.FZD_E2E_FAIL===`${kind}@${version}`;
  if(kind==='kicad')console.log(JSON.stringify({ok:true,data:{checks:[{name:'state',ok:true},{name:'artifacts',ok:!broken,...(broken?{error:'Dependency drift; rerun setup'}:{})},{name:'ipc',ok:false,error:'KiCad is not running'},{name:'native',ok:false,error:'No live embedded bridge; restart KiCad 10 PCB Editor after setup'}]}}));
  else{
    console.log(`| Check | Status | Detail |\n|---|---|---|\n| state file | ✅ | version ${state.plugin_version} |\n| venv | ${broken?'❌':'✅'} | ${state.venv_path} |`);
    if(kind==='fusion')console.log('| bridge | ❌ | no live endpoint (fake Fusion runtime) |');
  }
  process.exit(kind==='kicad'?0:broken||kind==='fusion'?1:0);
}
