// The runtime adapters on their own: what each one backs up, the setup and doctor it runs, how it
// judges health, and that backups restore exactly.
require('./support/environment.cjs');
const test=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const path=require('node:path');const os=require('node:os');const {pathToFileURL}=require('node:url');

function home(t){const root=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'fuzzydroid-runtimes-')));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));return root;}
const put=(file,text)=>{fs.mkdirSync(path.dirname(file),{recursive:true});fs.writeFileSync(file,text);};
const state=(root,kind,values)=>put(path.join(root,'.config/fuzzydroid',kind+'.toml'),Object.entries(values).map(([k,v])=>k+' = '+JSON.stringify(v)).join('\n')+'\n');

test('doctor tables: Fusion reports its bridge and add-in list rows without failing on them; Isaac fails on any failing row or a silent non-zero exit',async()=>{
  const {ADAPTERS,doctorRows}=await import('../scripts/runtimes.mjs');
  const fusion='| Check | Status | Detail |\n|---|---|---|\n| state file | ✅ | version 0.2.0 |\n| venv | ✅ | /v |\n| addin symlink | ✅ | /a |\n| bridge | ❌ | no live endpoint - is Fusion running? |\n[fusion] ERROR One or more checks failed';
  assert.deepEqual(doctorRows(fusion).map(r=>[r.name,r.status]),[['state file','✅'],['venv','✅'],['addin symlink','✅'],['bridge','❌']]);
  const healthy=ADAPTERS.fusion.judge({code:1,stdout:fusion,stderr:''});assert.equal(healthy.ok,true);assert.deepEqual(healthy.ignored.map(r=>r.name),['bridge']);
  const listed=ADAPTERS.fusion.judge({code:1,stdout:fusion+'\n| add-in list | ❌ | stale fusion_bridge entries (they stay idle) |',stderr:''});assert.equal(listed.ok,true);assert.deepEqual(listed.ignored.map(r=>r.name),['bridge','add-in list']);
  assert.match(ADAPTERS.fusion.note({},listed),/add-in list still names old copies/);assert.equal(ADAPTERS.fusion.note({},healthy),null);
  const broken=ADAPTERS.fusion.judge({code:1,stdout:fusion.replace('| addin symlink | ✅','| addin symlink | ❌'),stderr:''});assert.equal(broken.ok,false);assert.deepEqual(broken.failures.map(r=>r.name),['addin symlink']);
  const isaac='| component | status | detail |\n|---|---|---|\n| state file | ✅ | ok |\n| bridge list_tools | ⚠️ | sim not running |\n| isaac-ctl | N/A | not installed on this box (normal) |\n\nall recorded components healthy.';
  assert.equal(ADAPTERS.isaacsim.judge({code:0,stdout:isaac,stderr:''}).ok,true);
  assert.deepEqual(ADAPTERS.isaaclab.judge({code:1,stdout:isaac.replace('| state file | ✅','| static-TLS guard rule | ❌'),stderr:''}).failures.map(r=>r.name),['static-TLS guard rule']);
  assert.equal(ADAPTERS.isaacsim.judge({code:1,stdout:isaac,stderr:'Traceback'}).ok,false);
  assert.match(ADAPTERS.isaacsim.judge({code:2,stdout:'',stderr:'No module named fuzzydroid_isaacsim'}).failures[0].detail,/No module named/);
});
test('KiCad health counts its install checks; a closed editor is not a failure',async()=>{
  const {ADAPTERS}=await import('../scripts/runtimes.mjs');
  const report=(artifacts)=>({code:0,stderr:'',stdout:JSON.stringify({ok:true,data:{checks:[{name:'state',ok:true},{name:'artifacts',ok:artifacts,error:artifacts?undefined:'Dependency drift; rerun setup'},{name:'ipc',ok:false,error:'not running'},{name:'native',ok:false,error:'No live embedded bridge'}]}})});
  const healthy=ADAPTERS.kicad.judge(report(true));assert.equal(healthy.ok,true);assert.deepEqual(healthy.ignored.map(c=>c.name),['ipc','native']);
  assert.deepEqual(ADAPTERS.kicad.judge(report(false)).failures.map(c=>[c.name,c.detail]),[['artifacts','Dependency drift; rerun setup']]);
  assert.equal(ADAPTERS.kicad.judge({code:1,stdout:'',stderr:'KiCad plugin is not set up'}).ok,false);
  assert.equal(ADAPTERS.kicad.judge({code:1,stdout:JSON.stringify({ok:false,error:'boom'}),stderr:''}).ok,false);
  assert.equal(ADAPTERS.kicad.judge({code:0,stdout:JSON.stringify({ok:true,data:{checks:[]}}),stderr:''}).ok,false);
  assert.deepEqual(ADAPTERS.kicad.setupResult({code:0,stdout:'{"ok": true, "data": {}}'}),{ok:true});assert.equal(ADAPTERS.kicad.setupResult({code:0,stdout:'{"ok": false}'}).ok,false);
  assert.deepEqual(ADAPTERS.kicad.setupResult({code:1,stdout:'{"error": "No kicad-cli found.", "type": "FileNotFoundError", "ok": false}'}),{ok:false,detail:'FileNotFoundError: No kicad-cli found.'});
  assert.match(ADAPTERS.kicad.setupResult({code:1,stdout:'{"error": "checksum fails twice", "type": "DownloadError", "ok": false}'}).detail,/^DownloadError: checksum fails twice Check the network/);
  assert.deepEqual(ADAPTERS.fusion.setupResult({code:3,stdout:'Quit Fusion',stderr:''}),{ok:false,blocked:true,detail:'Quit Fusion'});assert.equal(ADAPTERS.fusion.setupResult({code:1,stdout:'boom',stderr:''}).blocked,undefined);
});
test('setup commands run the new plugin code with the choices recorded at first setup',async()=>{
  const {ADAPTERS}=await import('../scripts/runtimes.mjs'),root=path.join(os.tmpdir(),'plugin root');
  assert.deepEqual(ADAPTERS.fusion.setup(root,{}).args,['run','--no-project','--python','3.11','--with-editable',path.join(root,'lib/fuzzydroid_fusion'),'python','-m','fuzzydroid_fusion.setup']);
  assert.deepEqual(ADAPTERS.fusion.health(root,{}).args.slice(-3),['python','-m','fuzzydroid_fusion.doctor']);
  // KiCad's setup looks kicad-cli up itself, starting from the one it recorded.
  assert.deepEqual(ADAPTERS.kicad.setup(root,{native_enabled:false,kicad_cli:'/k/kicad-cli',loader_path:'/p/fzd_kicad_loader.py'}).args.slice(6),['fzd-kicad','--json','setup','--plugin-root',root,'--no-native']);
  assert.deepEqual(ADAPTERS.kicad.setup(root,{native_enabled:true,loader_path:'/p/fzd_kicad_loader.py'}).args.slice(-2),['--plugin-dir','/p']);
  assert.deepEqual(ADAPTERS.kicad.health(root,{}).args,['run','--no-project','--python','3.11',path.join(root,'scripts/run.py'),'--json','doctor']);
  assert.deepEqual(ADAPTERS.isaacsim.setup(root,{variant:'viewer',viewer_app:'/Applications/Isaac Connect.app',sim_box_host:'sim',mcp_port:9009}).args.slice(6),['python','-m','fuzzydroid_isaacsim.setup','--variant','viewer','--mcp-port','9009','--viewer-app','/Applications/Isaac Connect.app','--sim-box-host','sim']);
  assert.throws(()=>ADAPTERS.isaacsim.setup(root,{}),/no install variant/);assert.throws(()=>ADAPTERS.isaaclab.setup(root,{variant:'pip'}),/Lab root/);
  const stale={ignored:[{name:'native',detail:'Native process serves stale bridge code; restart PCB Editor'}]},closed={ignored:[{name:'native',detail:'No live embedded bridge'}]};
  assert.equal(ADAPTERS.kicad.note({native_enabled:false},stale),null);assert.match(ADAPTERS.kicad.note({native_enabled:true},stale),/Restart PCB Editor/);assert.equal(ADAPTERS.kicad.note({native_enabled:true},closed),null);
  assert.match(ADAPTERS.fusion.note({},{ignored:[{name:'bridge',detail:'bridge_restart_required: Fusion runs add-in code with fingerprint a'}]}),/^Fusion still runs the previous add-in\. Save your work, then restart Fusion \(or ask your agent to\) to load the new one\.$/);
  assert.equal(ADAPTERS.fusion.note({},{ignored:[{name:'bridge',detail:'no live endpoint'}]}),null);
});
test('installed runtimes come from state files; dangerous or missing recorded paths are refused',async t=>{
  const {installedRuntimes}=await import('../scripts/runtimes.mjs'),root=home(t),env={HOME:root};
  assert.deepEqual(installedRuntimes(env,'darwin'),[]);
  state(root,'kicad',{venv_path:path.join(root,'.local/share/fuzzydroid/kicad/venv'),native_enabled:false,loader_path:path.join(root,'loader.py')});
  state(root,'isaaclab',{venv_path:path.join(root,'.local/share/fuzzydroid/isaaclab/venv'),variant:'pip',lab_root:'/opt/lab'});
  const found=installedRuntimes(env,'darwin');
  assert.deepEqual(found.map(r=>r.kind),['kicad','isaaclab']);assert.deepEqual(found[0].paths,[path.join(root,'.config/fuzzydroid/kicad.toml'),path.join(root,'.local/share/fuzzydroid/kicad/venv')]);
  for(const venv of [root,path.dirname(root),'/','relative/venv',process.platform==='win32'?'C:\\Windows':'/usr/local']){state(root,'fusion',{venv_path:venv});assert.throws(()=>installedRuntimes(env,'darwin'),/Refusing/,venv);}
  state(root,'fusion',{plugin_version:'0.2.0'});assert.throws(()=>installedRuntimes(env,'darwin'),/no venv_path/);
  // Fusion's backup holds its add-in, by either name an install recorded it, and Fusion's add-in lists.
  const fusionHome=path.join(root,'Library/Application Support/Autodesk/Autodesk Fusion 360'),addin=path.join(fusionHome,'API/AddIns/fusion_bridge');
  put(path.join(fusionHome,'person1/JSLoadedScriptsinfo'),'{}');put(path.join(fusionHome,'person2/other'),'');
  state(root,'fusion',{venv_path:path.join(root,'.local/share/fuzzydroid/fusion/venv'),addin_path:addin,addin_symlink_path:addin});
  assert.deepEqual(installedRuntimes(env,'darwin').find(r=>r.kind==='fusion').paths.slice(1),[path.join(root,'.local/share/fuzzydroid/fusion/venv'),addin,path.join(fusionHome,'person1/JSLoadedScriptsinfo')]);
  if(process.platform!=='win32')return;
  const windows={USERPROFILE:root,APPDATA:path.join(root,'Roaming'),LOCALAPPDATA:path.join(root,'Local')};
  put(path.join(windows.APPDATA,'fuzzydroid/fusion.toml'),'venv_path = '+JSON.stringify(path.join(windows.LOCALAPPDATA,'fuzzydroid/fusion/venv'))+'\n');
  put(path.join(windows.LOCALAPPDATA,'Autodesk/Autodesk Fusion 360/person1/JSLoadedScriptsinfo'),'{}');
  assert.deepEqual(installedRuntimes(windows,'win32').map(r=>r.paths.length),[3]);
});
test('a backup restores folders, files and links exactly, and removes what an upgrade added',async t=>{
  const {backupRuntime,restoreRuntime}=await import('../scripts/runtimes.mjs'),root=home(t);
  const venv=path.join(root,'data/venv'),link=path.join(root,'AddIns/fusion_bridge'),file=path.join(root,'config/fusion.toml'),absent=path.join(root,'loader.py');
  // A venv's python is a link to the interpreter it was made from.
  const python=process.platform==='win32'?'C:\\Windows\\System32\\where.exe':'/usr/bin/true';
  put(path.join(venv,'lib/site.py'),'old');fs.symlinkSync(python,path.join(venv,'python'));put(file,'old = true\n');
  fs.mkdirSync(path.dirname(link),{recursive:true});fs.symlinkSync(path.join(root,'plugins/1.0.0/addin'),link,'dir');
  const saved=backupRuntime({kind:'fusion',paths:[file,venv,link,absent]},path.join(root,'backup'));
  assert.deepEqual(saved.entries.map(e=>e.type),['file','dir','link','absent']);
  put(path.join(venv,'lib/site.py'),'new');put(path.join(venv,'lib/added.py'),'new');put(file,'new = true\n');put(absent,'new loader');
  fs.unlinkSync(link);fs.symlinkSync(path.join(root,'plugins/1.1.0/addin'),link,'dir');
  restoreRuntime(saved,'darwin');
  assert.equal(fs.readFileSync(path.join(venv,'lib/site.py'),'utf8'),'old');assert.equal(fs.existsSync(path.join(venv,'lib/added.py')),false);
  assert.equal(fs.readlinkSync(path.join(venv,'python')),python);assert.equal(fs.readFileSync(file,'utf8'),'old = true\n');
  assert.equal(fs.readlinkSync(link),path.join(root,'plugins/1.0.0/addin'));assert.equal(fs.existsSync(absent),false);
  // Restoring never follows the add-in link into the plugin folder it points at.
  put(path.join(root,'plugins/1.1.0/addin/keep.py'),'plugin file');restoreRuntime(saved,'darwin');assert.equal(fs.readFileSync(path.join(root,'plugins/1.1.0/addin/keep.py'),'utf8'),'plugin file');
});
test('a restore leaves a path still as it was alone, so files a running app holds are not rewritten',async t=>{
  const {backupRuntime,restoreRuntime}=await import('../scripts/runtimes.mjs'),root=home(t);
  const addin=path.join(root,'AddIns/fusion_bridge'),venv=path.join(root,'venv');
  put(path.join(addin,'fusion_bridge.py'),'# 1.0.0\n');put(path.join(venv,'marker'),'old');
  const saved=backupRuntime({kind:'fusion',paths:[venv,addin]},path.join(root,'backup'));
  const inode=fs.statSync(path.join(addin,'fusion_bridge.py')).ino;
  put(path.join(venv,'marker'),'new');restoreRuntime(saved,'darwin');
  assert.equal(fs.readFileSync(path.join(venv,'marker'),'utf8'),'old');assert.equal(fs.statSync(path.join(addin,'fusion_bridge.py')).ino,inode);
});
test('a runtime runs from the plugin folder its venv records as the editable install of its package',async t=>{
  const {runtimeSource}=await import('../scripts/runtimes.mjs'),root=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'fuzzydroid-source-')));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
  const venv=path.join(root,'venv'),plugin=path.join(root,'plugins','fusion','0.3.0'),record=(site,data)=>{fs.mkdirSync(site,{recursive:true});fs.writeFileSync(path.join(site,'direct_url.json'),JSON.stringify(data));};
  assert.equal(runtimeSource({kind:'fusion',state:{venv_path:venv}}),null);
  record(path.join(venv,'lib','python3.11','site-packages','fuzzydroid_kicad-0.3.0.dist-info'),{url:pathToFileURL(path.join(root,'k','lib','fuzzydroid_kicad')).href,dir_info:{editable:true}});
  record(path.join(venv,'lib','python3.11','site-packages','fuzzydroid_fusion-0.3.0.dist-info'),{url:pathToFileURL(path.join(plugin,'lib','fuzzydroid_fusion')).href,dir_info:{editable:true}});
  assert.equal(runtimeSource({kind:'fusion',state:{venv_path:venv}}),plugin);
  // A Windows venv keeps it under Lib; an install that is not editable records no plugin folder.
  const windows=path.join(root,'win');record(path.join(windows,'Lib','site-packages','fuzzydroid_fusion-0.3.0.dist-info'),{url:pathToFileURL(path.join(plugin,'lib','fuzzydroid_fusion')).href,dir_info:{editable:true}});
  assert.equal(runtimeSource({kind:'fusion',state:{venv_path:windows}}),plugin);
  const wheel=path.join(root,'wheel');record(path.join(wheel,'lib','python3.11','site-packages','fuzzydroid_fusion-0.3.0.dist-info'),{url:'https://example.com/x.whl',archive_info:{}});
  assert.equal(runtimeSource({kind:'fusion',state:{venv_path:wheel}}),null);
});
