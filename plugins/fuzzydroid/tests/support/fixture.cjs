// A throwaway machine for the updater tests: fake Claude Code, Codex and uv programs that record
// every call, plugin folders at the installed version, and runtimes recorded the way each plugin's
// setup records them. Adapted from the fixture in devdroid's core plugin tests
// (plugins/devdroid/tests/update.test.cjs, https://github.com/inbarajaldrin/devdroid).
const fs=require('node:fs');const path=require('node:path');const os=require('node:os');

const fake=String.raw`
const fs=require('node:fs'),path=require('node:path');const home=process.env.FIXTURE_HOME,args=process.argv.slice(2),bin=path.basename(process.argv[1]).replace(/\.js$/,'');
const LATEST=process.env.FIXTURE_LATEST||'1.1.0';
fs.appendFileSync(path.join(home,'calls.jsonl'),JSON.stringify({bin,args,cwd:process.cwd()})+'\n');
const read=f=>JSON.parse(fs.readFileSync(path.join(home,f),'utf8'));const put=(f,x)=>{fs.mkdirSync(path.dirname(f),{recursive:true});fs.writeFileSync(f,typeof x==='string'?x:JSON.stringify(x));};
const output=x=>console.log(JSON.stringify(x));
const fail=(message,code=1)=>{console.error(message);process.exit(code);};
// The version each app installs follows the tag its marketplace is pinned to (LATEST by default),
// and a tag offers only the plugins offers.json lists for it.
const ref=()=>{if(bin==='claude')return fs.existsSync(path.join(home,'claude-ref'))?fs.readFileSync(path.join(home,'claude-ref'),'utf8'):'';const m=fs.readFileSync(path.join(process.env.CODEX_HOME,'config.toml'),'utf8').match(/\[marketplaces\.fuzzydroid\][^\[]*?ref = "([^"]*)"/);return m?m[1]:'';};
const served=()=>/^v\d/.test(ref())?ref().slice(1):LATEST;
const offered=id=>{const file=path.join(home,'offers.json');if(!fs.existsSync(file))return true;const list=read('offers.json')[ref()];return !list||list.includes(id.split('@')[0]);};
// Codex keeps a plugin in a folder named after its version, or local without one, and removes the others on add.
const label=version=>/^\d+\.\d+\.\d+$/.test(version||'')?version:'local';
// The editable install record a venv keeps (PEP 610): the plugin folder it runs from.
const recordEditable=(venv,kind,root)=>put(path.join(venv,'lib/python3.11/site-packages/fuzzydroid_'+kind+'-0.dist-info/direct_url.json'),{url:require('node:url').pathToFileURL(path.join(root,'lib','fuzzydroid_'+kind)).href,dir_info:{editable:true}});
const pluginFolder=(name,version)=>{const root=path.join(home,'claude-cache',name,version);put(path.join(root,'.claude-plugin/plugin.json'),{name,version});fs.mkdirSync(path.join(root,'lib','fuzzydroid_'+name),{recursive:true});put(path.join(root,'addin/fusion_bridge/fusion_bridge.py'),'# '+version+'\n');return root;};
if(['update','install','add'].includes(args[1])&&args[2]&&!offered(args[2]))fail('Plugin "'+args[2].split('@')[0]+'" not found');
if(process.env.FAIL_AT==='rename-install'&&(!process.env.FAIL_APP||process.env.FAIL_APP===bin)&&['install','add'].includes(args[1])&&args[2]==='robo-docs@fuzzydroid')fail('replacement install failed');
if(bin==='claude'&&args[1]==='list')output(read('claude-list.json'));
else if(bin==='codex'&&args[1]==='list'){
 const rows=read('codex-list.json'),config=fs.readFileSync(path.join(process.env.CODEX_HOME,'config.toml'),'utf8');
 for(const row of rows.installed){const section=config.split('[plugins.'+JSON.stringify(row.pluginId)+']')[1]?.split('\n[')[0];if(section)row.enabled=section.includes('enabled = true');}
 // Like real Codex, a plugin the marketplace no longer offers (robodocs since its rename) is not listed.
 rows.installed=rows.installed.filter(row=>row.name!=='robodocs');output(rows);
}
// FIXTURE_LOCAL_MARKET: the only fuzzydroid marketplace is a repository's own, with no source.
else if(bin==='codex'&&args[1]==='marketplace'&&args[2]==='list')output({marketplaces:[{name:'fuzzydroid',root:path.join(home,'marketplace'),...(process.env.FIXTURE_LOCAL_MARKET?{}:{marketplaceSource:{sourceType:'git',source:process.env.FIXTURE_SOURCE_URL||'https://github.com/example/market.git'}})}]});
else if(bin==='claude'&&args[1]==='update'){
 if(process.env.FAIL_AT==='plugin')fail('plugin failed');
 const rows=read('claude-list.json');for(const p of rows.filter(p=>p.id===args[2]&&p.scope===args[args.indexOf('--scope')+1])){if(process.env.STALE_PLUGIN!==p.id){p.version=served();p.installPath=pluginFolder(p.id.split('@')[0],p.version);}}put(path.join(home,'claude-list.json'),rows);output({ok:true});
}
else if(bin==='claude'&&args[1]==='install'){
 const rows=read('claude-list.json'),scope=args[args.indexOf('--scope')+1],name=args[2].split('@')[0],version=process.env.STALE_RENAME?'1.0.0':served();
 rows.push({id:args[2],scope,enabled:true,version,installPath:pluginFolder(name,version),...(scope!=='user'?{projectPath:process.cwd()}:{})});put(path.join(home,'claude-list.json'),rows);output({ok:true});
}
// Like Claude Code, disabling an already-disabled plugin and removing a missing one both fail.
else if(bin==='claude'&&['disable','enable'].includes(args[1])){
 const rows=read('claude-list.json'),targets=rows.filter(r=>r.id===args[2]&&r.scope===args[args.indexOf('--scope')+1]),want=args[1]==='enable';
 if(!targets.length||targets.every(r=>r.enabled===want))fail('Plugin "'+args[2]+'" is already '+args[1]+'d');
 for(const row of targets)row.enabled=want;put(path.join(home,'claude-list.json'),rows);output({ok:true});
}
else if(bin==='claude'&&args[1]==='uninstall'){
 const rows=read('claude-list.json'),keep=rows.filter(r=>r.id!==args[2]||r.scope!==args[args.indexOf('--scope')+1]);
 if(keep.length===rows.length)fail('Plugin "'+args[2]+'" not found in installed plugins');
 put(path.join(home,'claude-list.json'),keep);output({ok:true});
}
else if(bin==='codex'&&args[1]==='add'){
 const name=args[2].split('@')[0],version=process.env.STALE_RENAME&&name==='robo-docs'?'1.0.0':served(),base=path.join(process.env.CODEX_HOME,'plugins/cache/fuzzydroid',name),root=path.join(base,label(version));
 // FIXTURE_PARTIAL_REMOVE: like a removal that stopped partway, the old folder loses only its manifest.
 if(fs.existsSync(base))for(const old of fs.readdirSync(base))if(old!==label(version))fs.rmSync(path.join(base,old,...(process.env.FIXTURE_PARTIAL_REMOVE?['.codex-plugin']:[])),{recursive:true,force:true});
 put(path.join(root,'.codex-plugin/plugin.json'),{name,...(label(version)==='local'?{}:{version})});put(path.join(root,'addin/fusion_bridge/fusion_bridge.py'),'# '+served()+'\n');fs.mkdirSync(path.join(root,'lib','fuzzydroid_'+name),{recursive:true});
 const file=path.join(process.env.CODEX_HOME,'config.toml'),header='[plugins.'+JSON.stringify(args[2])+']';let config=fs.readFileSync(file,'utf8');
 const start=config.indexOf(header);if(start<0)config+='\n'+header+'\nenabled = true\n';else {const end=config.indexOf('\n[',start+1);config=config.slice(0,start)+config.slice(start,end<0?undefined:end).replace('enabled = false','enabled = true')+(end<0?'':config.slice(end));}put(file,config);
 const rows=read('codex-list.json');let row=rows.installed.find(r=>r.pluginId===args[2]);if(!row)rows.installed.push(row={pluginId:args[2],name,marketplaceName:'fuzzydroid',installed:true,enabled:true});row.version=label(version);put(path.join(home,'codex-list.json'),rows);
 output({pluginId:args[2],name,marketplaceName:'fuzzydroid',version:label(version),installedPath:root});
}
else if(bin==='codex'&&args[1]==='remove'){
 const rows=read('codex-list.json');
 if(!rows.installed.some(r=>r.pluginId===args[2])&&!fs.readFileSync(path.join(process.env.CODEX_HOME,'config.toml'),'utf8').includes('[plugins.'+JSON.stringify(args[2])+']'))fail('plugin '+args[2]+' is not installed');
 rows.installed=rows.installed.filter(r=>r.pluginId!==args[2]);put(path.join(home,'codex-list.json'),rows);
 // Removal also drops the plugin's settings table and cached copy.
 const file=path.join(process.env.CODEX_HOME,'config.toml'),config=fs.readFileSync(file,'utf8'),header='[plugins.'+JSON.stringify(args[2])+']',start=config.indexOf(header);
 if(start>=0){const end=config.indexOf('\n[',start+1);put(file,config.slice(0,start)+(end<0?'':config.slice(end+1)));}
 fs.rmSync(path.join(process.env.CODEX_HOME,'plugins/cache/fuzzydroid',args[2].split('@')[0]),{recursive:true,force:true});output({ok:true});
}
// Like the real hosts, neither adds the marketplace again from a source its configuration does not declare.
else if(bin==='claude'&&args[1]==='marketplace'&&args[2]==='add'){
 if(process.env.FAIL_AT==='claude-pin')fail('marketplace add failed');
 const declared=fs.existsSync(path.join(process.env.CLAUDE_CONFIG_DIR,'settings.json'))?JSON.parse(fs.readFileSync(path.join(process.env.CLAUDE_CONFIG_DIR,'settings.json'),'utf8')).extraKnownMarketplaces?.fuzzydroid?.source:null;
 if(declared&&args[3]!==(declared.source==='github'?declared.repo:declared.url)+(declared.ref?'#'+declared.ref:''))fail("Cannot add marketplace \"fuzzydroid\": its source doesn't match its extraKnownMarketplaces entry");
 put(path.join(home,'claude-ref'),args[3].split('#')[1]||'');output({ok:true});
}
else if(bin==='codex'&&args[1]==='marketplace'&&args[2]==='add'&&fs.readFileSync(path.join(process.env.CODEX_HOME,'config.toml'),'utf8').includes('[marketplaces.fuzzydroid]'))fail("marketplace 'fuzzydroid' is already added from a different source");
else if(['claude','codex'].includes(bin)&&args[1]==='marketplace')output({ok:true});
// A plain git marketplace with releases v1.0.0 and LATEST.
else if(bin==='git'&&args[0]==='ls-remote')console.log(['1.0.0',LATEST].map(v=>'0123abcd\trefs/tags/v'+v).join('\n'));
else if(bin==='git'&&args[0]==='init')fs.mkdirSync(args.at(-1),{recursive:true});
else if(bin==='git'&&args[2]==='fetch'){}
else if(bin==='git'&&args[2]==='rev-parse')console.log('0123abcd');
else if(bin==='git'&&args[2]==='show'&&args[3].endsWith(':CHANGELOG.md'))console.log('# Changelog\n\n## '+LATEST+'\n\nFrom git.\n\n## 1.0.0\n\nOld.');
else if(bin==='git'&&args[2]==='show'&&args[3].endsWith('marketplace.json'))output({plugins:['fuzzydroid','fusion','kicad','isaacsim','isaaclab','robo-render','robo-docs'].map(name=>({name}))});
else if(bin==='uv'){
 // Each runtime's setup and doctor, keyed by the plugin root the updater passes.
 const editable=args.includes('--with-editable')?args[args.indexOf('--with-editable')+1]:null,launcher=args.find(a=>a.endsWith('run.py'));
 const root=editable?path.dirname(path.dirname(editable)):path.dirname(path.dirname(launcher)),kind=launcher?'kicad':path.basename(editable).replace('fuzzydroid_','');
 const manifest=['claude','codex'].map(h=>path.join(root,'.'+h+'-plugin/plugin.json')).find(f=>fs.existsSync(f));
 const version=JSON.parse(fs.readFileSync(manifest,'utf8')).version,config=path.join(home,'.config/fuzzydroid'),stateFile=path.join(config,kind+'.toml');
 const state=Object.fromEntries(fs.readFileSync(stateFile,'utf8').trim().split('\n').map(l=>l.split(' = ')).map(([k,v])=>[k,JSON.parse(v)]));
 const setup=args.includes('setup')||args.includes('fuzzydroid_'+kind+'.setup');
 fs.appendFileSync(path.join(home,'runtime-calls.jsonl'),JSON.stringify({kind,action:setup?'setup':'doctor',root,version,env:process.env.CLAUDE_PLUGIN_ROOT})+'\n');
 if(setup){
  if(process.env.FAIL_SETUP===kind)fail(kind+' setup exploded');
  // Like Fusion's setup with a linked add-in while Fusion runs: it changes nothing.
  if(kind==='fusion'&&process.env.FUSION_RUNNING==='before-venv')fail('The add-in links to the previous plugin folder, and Fusion is running. Quit Fusion and run setup again.',3);
  // FIXTURE_HOLD: this setup changes the venv, then waits, as a long setup would, for the test to stop the update.
  // FIXTURE_HOLD_STUBBORN: the held setup ignores the update's request to stop.
  if(process.env.FIXTURE_HOLD===kind){if(process.env.FIXTURE_HOLD_STUBBORN)process.on('SIGTERM',()=>{});put(path.join(state.venv_path,'marker'),'venv '+version);put(path.join(home,'held'),String(process.pid));Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,60000);}
  if(kind==='kicad'&&process.env.FAIL_SETUP==='kicad-download')fail('',1);
  put(path.join(state.venv_path,'marker'),'venv '+version);recordEditable(state.venv_path,kind,root);
  // Like Fusion's setup when Fusion holds the add-in: the venv already changed, the add-in did not.
  if(kind==='fusion'&&process.env.FUSION_RUNNING)fail('The installed add-in could not be replaced. Quit Fusion (fzd-fusion quit) and run setup again.',3);
  if(kind==='kicad'&&process.env.KICAD_DOWNLOAD_FAILS){output({ok:false,type:'DownloadError',error:'kicad-python archive failed its checksum twice'});process.exit(1);}
  if(kind==='fusion'){
   // Setup copies the add-in into Fusion's add-ins folder, replacing a link from an earlier install, and prunes Fusion's add-in list.
   const target=state.addin_path||state.addin_symlink_path;fs.rmSync(target,{recursive:true,force:true});
   fs.cpSync(path.join(root,'addin/fusion_bridge'),target,{recursive:true});state.addin_path=target;state.addin_mode='copy';state.addin_digest=version;delete state.addin_symlink_path;
   const list=process.env.FUSION_LIST;if(list&&fs.existsSync(list))put(list,'{"loadedScripts":["pruned by '+version+'"]}');
  }
  if(kind==='kicad'&&state.native_enabled)put(state.loader_path,'loader '+version);
  if(kind==='isaacsim'&&state.ros_enabled)put(state.kit_config,'{"persistent":{"exts":"'+version+'"}}');
  state.plugin_root=root;state.plugin_version=version;
  put(stateFile,Object.entries(state).map(([k,v])=>k+' = '+JSON.stringify(v)).join('\n')+'\n');
  if(kind==='kicad')output({ok:true,data:{installed:true,restart_required:true}});else console.log(kind+' setup done');
 }else{
  const broken=process.env.FAIL_DOCTOR===kind&&version===LATEST;
  if(kind==='kicad')output({ok:true,data:{checks:[{name:'state',ok:true},{name:'artifacts',ok:!broken,...(broken?{error:'Dependency drift; rerun setup'}:{})},{name:'ipc',ok:false,error:'KiCad is not running'},{name:'native',ok:false,error:process.env.KICAD_STALE?'Native process serves stale bridge code; restart PCB Editor':'No live embedded bridge'}]}});
  else{
   console.log('| Check | Status | Detail |\n|---|---|---|\n| state file | ✅ | version '+version+' |\n| venv | '+(broken?'❌':'✅')+' | '+(broken?'python not found':'ok')+' |');
   if(kind==='fusion'){console.log('| bridge | ❌ | '+(process.env.FUSION_BRIDGE||'no live endpoint')+' |');process.exit(1);}
   if(broken)process.exit(1);
  }
 }
}
else fail('Forbidden fixture command: '+bin+' '+args.join(' '),99);
`;

const RUNTIMES=['fusion','kicad','isaacsim','isaaclab'];
const PLUGINS=['fuzzydroid','fusion','kicad','isaacsim','isaaclab','robo-render','robo-docs'];
// installed: the version every plugin and runtime records (Claude Code lists a versionless plugin
// by its commit). fusionLayout: 'copy' (setup's add-in copy) or 'link' (an install that linked it).
// runtimeHost: the app whose plugin folders the runtimes were set up from.
function machine(t,{runtimes=RUNTIMES,codex=true,legacyRename=false,scope='user',renamedEnabled=false,uv=true,plugins=['fuzzydroid','fusion','kicad','isaacsim','isaaclab','robo-render'],installed='1.0.0',runtimeVersion=installed,fusionLayout='copy',tags=['v1.0.0'],offers=PLUGINS,runtimeHost='claude'}={}){
  const home=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'fuzzydroid-update-')));t.after(()=>fs.rmSync(home,{recursive:true,force:true}));
  // Windows' own folders point into the throwaway home too, so nothing reaches the real profile.
  const env={...process.env,HOME:home,USERPROFILE:home,APPDATA:path.join(home,'AppData','Roaming'),LOCALAPPDATA:path.join(home,'AppData','Local'),CLAUDE_CONFIG_DIR:path.join(home,'.claude'),CODEX_HOME:path.join(home,'.codex'),XDG_CACHE_HOME:path.join(home,'.cache'),FIXTURE_HOME:home,PATH:path.join(home,'bin')};
  const put=(file,data)=>{fs.mkdirSync(path.dirname(file),{recursive:true});fs.writeFileSync(file,typeof data==='string'?data:JSON.stringify(data));};
  const docs=legacyRename?'robodocs':'robo-docs',names=[...plugins,docs],folder=installed||'unnumbered';
  const claude=names.map(name=>({id:name+'@fuzzydroid',version:installed??undefined,scope:name===docs?scope:'user',enabled:name===docs?renamedEnabled:true,installPath:path.join(home,'claude-cache',name,folder),...(name===docs&&scope!=='user'?{projectPath:path.join(home,'project')}:{})}));
  fs.mkdirSync(path.join(home,'project'));
  const codexLabel=/^\d+\.\d+\.\d+$/.test(installed||'')?installed:'local';
  const codexRows=codex?names.filter(n=>!['kicad','isaaclab'].includes(n)).map(name=>({pluginId:name+'@fuzzydroid',name,marketplaceName:'fuzzydroid',installed:true,enabled:name===docs?renamedEnabled:true,version:codexLabel})):[];
  // Codex records an added marketplace in config.toml.
  put(path.join(env.CODEX_HOME,'config.toml'),'# keep this comment\n[plugins."'+docs+'@fuzzydroid"]\nenabled = '+renamedEnabled+'\n\n[marketplaces.fuzzydroid]\nsource_type = "git"\nsource = "https://github.com/example/market.git"\n');
  put(path.join(home,'claude-list.json'),[...claude,{id:'other@elsewhere',version:'2.0.0',scope:'user',enabled:true,installPath:path.join(home,'elsewhere')}]);
  put(path.join(home,'codex-list.json'),{installed:codexRows,available:[]});
  put(path.join(env.CLAUDE_CONFIG_DIR,'plugins/known_marketplaces.json'),{fuzzydroid:{source:{source:'github',repo:'example/market'},installLocation:path.join(home,'marketplace')}});
  const manifest=name=>({name,...(/^\d+\.\d+\.\d+$/.test(installed||'')?{version:installed}:{})});
  const codexRoot=name=>path.join(env.CODEX_HOME,'plugins/cache/fuzzydroid',name,codexLabel);
  for(const p of claude){put(path.join(p.installPath,'.claude-plugin/plugin.json'),manifest(p.id.split('@')[0]));put(path.join(p.installPath,'addin/fusion_bridge/fusion_bridge.py'),'# '+folder+'\n');fs.mkdirSync(path.join(p.installPath,'lib','fuzzydroid_'+p.id.split('@')[0]),{recursive:true});}
  for(const p of codexRows){put(path.join(codexRoot(p.name),'.codex-plugin/plugin.json'),manifest(p.name));fs.mkdirSync(path.join(codexRoot(p.name),'lib','fuzzydroid_'+p.name),{recursive:true});}
  // Runtimes as each plugin's setup records them, bound to the installed plugin folders.
  const config=path.join(home,'.config/fuzzydroid'),data=path.join(home,'.local/share/fuzzydroid'),fusionHome=path.join(home,'Library/Application Support/Autodesk/Autodesk Fusion 360'),addins=path.join(fusionHome,'API/AddIns');
  const loader=path.join(home,'Library/Preferences/kicad/10.0/scripting/plugins/fzd_kicad_loader.py'),list=path.join(fusionHome,'person1','JSLoadedScriptsinfo');
  const version=runtimeVersion?{plugin_version:runtimeVersion}:{};
  const states={
    fusion:fusionLayout==='link'?{venv_path:path.join(data,'fusion/venv'),addin_symlink_path:path.join(addins,'fusion_bridge'),...version}:{venv_path:path.join(data,'fusion/venv'),addin_path:path.join(addins,'fusion_bridge'),addin_mode:'copy',addin_digest:folder,...version},
    kicad:{venv_path:path.join(data,'kicad/venv'),plugin_root:path.join(home,'claude-cache/kicad',folder),kicad_cli:'/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli',native_enabled:true,loader_path:loader,setup_complete:true,...version},
    isaacsim:{venv_path:path.join(data,'isaacsim/venv'),variant:'pip',isaac_root:path.join(home,'isaac/env_sim'),isaac_python:path.join(home,'isaac/env_sim/bin/python'),mcp_port:9009,ros_enabled:true,kit_config:path.join(home,'isaac/user.config.json'),ros_distro:'humble',rmw_implementation:'rmw_cyclonedds_cpp',ros_domain_id:0,ros_localhost_only:1,...version},
    isaaclab:{venv_path:path.join(data,'isaaclab/venv'),variant:'source',lab_root:path.join(home,'IsaacLab'),mcp_port:9010,...version},
  };
  for(const kind of runtimes){
    put(path.join(config,kind+'.toml'),Object.entries(states[kind]).map(([k,v])=>k+' = '+JSON.stringify(v)).join('\n')+'\n');
    put(path.join(states[kind].venv_path,'marker'),'venv '+folder);
    const root=runtimeHost==='codex'?codexRoot(kind):path.join(home,'claude-cache',kind,folder);
    put(path.join(states[kind].venv_path,'lib/python3.11/site-packages/fuzzydroid_'+kind+'-0.dist-info/direct_url.json'),{url:require('node:url').pathToFileURL(path.join(root,'lib','fuzzydroid_'+kind)).href,dir_info:{editable:true}});
    if(kind==='fusion'){
      fs.mkdirSync(addins,{recursive:true});
      if(fusionLayout==='link')fs.symlinkSync(path.join(home,'claude-cache/fusion',folder,'addin/fusion_bridge'),states.fusion.addin_symlink_path,process.platform==='win32'?'junction':'dir');
      else put(path.join(states.fusion.addin_path,'fusion_bridge.py'),'# '+folder+'\n');
      put(list,'{"loadedScripts":["listed by '+folder+'"]}');env.FUSION_LIST=list;
    }
    if(kind==='kicad')put(loader,'loader '+folder);
    if(kind==='isaacsim')put(states.isaacsim.kit_config,'{"persistent":{"exts":"'+folder+'"}}');
  }
  // Each fake program: a script with a shebang, or on Windows a script and a .cmd launcher, as npm installs programs there.
  for(const name of ['claude','codex','node','git','gh','python3','curl','npm','ssh',...(uv?['uv']:[])]){
    if(process.platform==='win32'){put(path.join(home,'bin',name+'.js'),fake);put(path.join(home,'bin',name+'.cmd'),'@"'+process.execPath+'" "%~dp0'+name+'.js" %*\r\n');continue;}
    const file=path.join(home,'bin',name);put(file,'#!'+process.execPath+'\n'+fake);fs.chmodSync(file,0o700);
  }
  const lines=file=>fs.existsSync(path.join(home,file))?fs.readFileSync(path.join(home,file),'utf8').trim().split('\n').map(JSON.parse):[];
  const latest=()=>env.FIXTURE_LATEST||'1.1.0';
  const changelog=()=>'# Changelog\n\n## '+latest()+'\n\nNew update.\n\n## 1.0.0\n\nOld.\n\n## 0.2.0\n\nOlder.';
  const ok=json=>({ok:true,json:async()=>json}),encoded=text=>ok({content:Buffer.from(text).toString('base64')});
  return {home,env,put,states,config,list,codexRoot,
    calls:()=>lines('calls.jsonl'),runtimeCalls:()=>lines('runtime-calls.jsonl'),
    // GitHub as the updater reads it: the latest release, its CHANGELOG.md, which tags exist and
    // which plugins each app's marketplace offers at a tag.
    fetcher:async url=>url.endsWith('releases/latest')?ok({tag_name:'v'+latest(),body:'Release '+latest()})
      :url.includes('/git/ref/tags/')?(tags.includes(decodeURIComponent(url.split('/git/ref/tags/')[1]))?ok({ref:'refs/tags/x'}):{ok:false,status:404})
      :url.includes('marketplace.json')?encoded(JSON.stringify({plugins:offers.map(name=>({name}))}))
      :encoded(changelog())};
}
module.exports={machine,RUNTIMES,PLUGINS};
