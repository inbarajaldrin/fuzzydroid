// How the updater finds and starts claude, codex, uv, git and gh: by full path from PATH's absolute
// folders only, and on Windows a .cmd or .bat launcher through cmd.exe with every argument escaped.
require('./support/environment.cjs');
const test=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const path=require('node:path');const os=require('node:os');const {spawnSync}=require('node:child_process');

function folder(t){const root=fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(),'fuzzydroid-programs-')));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));return root;}
test('programs are found only in PATH\'s absolute folders, and only when runnable',async t=>{
  if(process.platform==='win32')return t.skip('needs POSIX file modes');
  const {which}=await import('../scripts/programs.mjs'),root=folder(t),bin=path.join(root,'bin'),other=path.join(root,'other');
  fs.mkdirSync(bin);fs.mkdirSync(other);fs.writeFileSync(path.join(bin,'tool'),'#!/bin/sh\n',{mode:0o644});fs.writeFileSync(path.join(other,'tool'),'#!/bin/sh\n',{mode:0o755});
  assert.equal(which('tool',{PATH:['relative',bin,other].join(':')},'linux'),path.join(other,'tool'));
  assert.equal(which('tool',{PATH:'.:relative'},'linux'),null);
});
test('Windows: PATHEXT order, case-insensitive PATH and no extensionless shell script',async t=>{
  const {which}=await import('../scripts/programs.mjs');
  if(process.platform!=='win32')return t.skip('needs Windows paths');
  const root=folder(t);fs.writeFileSync(path.join(root,'claude'),'#!/bin/sh\n');fs.writeFileSync(path.join(root,'claude.cmd'),'@echo off\n');
  assert.equal(which('claude',{Path:'relative;'+root,PATHEXT:'.COM;.EXE;.BAT;.CMD;.PS1'},'win32').toLowerCase(),path.join(root,'claude.cmd').toLowerCase());
  fs.writeFileSync(path.join(root,'claude.exe'),'');assert.match(which('claude',{PATH:root},'win32'),/claude\.exe$/i);
});
test('Windows launchers run through cmd.exe with each argument quoted and escaped, twice when the launcher passes them on',async t=>{
  const {invocation,escapeArgument}=await import('../scripts/programs.mjs'),root=folder(t);
  const shim=path.join(root,'claude.cmd'),plain=path.join(root,'tool.bat');
  fs.writeFileSync(shim,'@ECHO off\r\n"%_prog%" "%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n');fs.writeFileSync(plain,'@echo %1\r\n');
  const env={ComSpec:'C:\\Windows\\System32\\cmd.exe'};
  const run=invocation(shim,['plugin','add','a b&c'],env,'win32');
  assert.equal(run.file,'C:\\Windows\\System32\\cmd.exe');assert.deepEqual(run.args.slice(0,3),['/d','/s','/c']);assert.equal(run.options.windowsVerbatimArguments,true);
  assert.ok(run.args[3].includes(escapeArgument('a b&c',true)));assert.equal(escapeArgument('a b&c',true),'^^^"a^^^ b^^^&c^^^"');
  assert.ok(invocation(plain,['x y'],env,'win32').args[3].endsWith(' '+escapeArgument('x y',false)+'"'));assert.equal(escapeArgument('x y',false),'^"x^ y^"');
  // Backslashes before a quote are doubled for the program's own parser.
  assert.equal(escapeArgument('C:\\a b\\',false),'^"C:\\a^ b\\\\^"');
  assert.deepEqual(invocation(path.join(root,'claude.exe'),['x'],env,'win32'),{file:path.join(root,'claude.exe'),args:['x'],options:{}});
  assert.throws(()=>invocation('nothing-here',[],{PATH:''},'win32'),/not on PATH/);
});
test('Windows, for real: arguments with spaces, quotes and cmd.exe metacharacters reach the program through a launcher unchanged',async t=>{
  if(process.platform!=='win32')return t.skip('needs Windows');
  const {executeSync}=await import('../scripts/programs.mjs'),root=folder(t),dir=path.join(root,'with space & (parens)');fs.mkdirSync(dir);
  fs.writeFileSync(path.join(dir,'echo-args.js'),'process.stdout.write(JSON.stringify(process.argv.slice(2)))');
  // An npm-style launcher that passes its arguments on, and a plain one that does not.
  fs.writeFileSync(path.join(dir,'shim.cmd'),'@ECHO off\r\n"'+process.execPath+'" "%~dp0\\echo-args.js" %*\r\n');
  const args=['plain','with space','quote"inside','amp&pipe|caret^','percent%PATH%','bang!','paren(x)','C:\\trailing\\','<>','semi;colon,comma','*?','',"single'quote"];
  const out=executeSync(path.join(dir,'shim.cmd'),args,{encoding:'utf8',env:process.env});
  assert.deepEqual(JSON.parse(out),args);
});
test('a copied environment holding both Path and PATH reads PATH, as Node gives a child process',async()=>{
  const {envValue}=await import('../scripts/programs.mjs');
  assert.equal(envValue({Path:'C:\\Windows',PATH:'C:\\tools'},'PATH'),'C:\\tools');
  assert.equal(envValue({PATH:'C:\\tools',Path:'C:\\Windows'},'path'),'C:\\tools');
  assert.equal(envValue({Path:'C:\\Windows'},'PATH'),'C:\\Windows');
});
// npm's launchers, as npm writes them: one starts its package's native program, the other node on its package's script.
const npmExeShim=exe=>'@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n"%dp0%\\'+exe+'"   %*\r\n';
const npmShim=script=>'@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n\r\nIF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n  SET "_prog=node"\r\n  SET PATHEXT=%PATHEXT:;.JS;=;%\r\n)\r\n\r\nendLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\'+script+'" %*\r\n';
const TRIPLES={x64:'x86_64-pc-windows-msvc',arm64:'aarch64-pc-windows-msvc'};
// An npm prefix as npm installs codex (its native codex.exe in the platform package), claude (its
// native claude.exe) and a package whose launcher starts node on its script.
function npmPrefix(t,{native=true}={}){
  const root=folder(t),put=(file,text)=>{fs.mkdirSync(path.dirname(path.join(root,file)),{recursive:true});fs.writeFileSync(path.join(root,file),text);};
  put('codex.cmd',npmShim('node_modules\\@openai\\codex\\bin\\codex.js'));put('claude.cmd',npmExeShim('node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe'));put('tool.cmd',npmShim('node_modules\\tool\\cli.js'));
  put('node_modules/@openai/codex/package.json','{"name":"@openai/codex"}');put('node_modules/@openai/codex/bin/codex.js','');
  put('node_modules/@anthropic-ai/claude-code/package.json','{"name":"@anthropic-ai/claude-code"}');put('node_modules/@anthropic-ai/claude-code/bin/claude.exe','');
  put('node_modules/tool/package.json','{"name":"tool"}');put('node_modules/tool/cli.js','');
  const platformPackage='node_modules/@openai/codex/node_modules/@openai/codex-win32-'+(process.arch==='arm64'?'arm64':'x64');
  put(platformPackage+'/package.json','{"name":"@openai/codex-win32"}');
  if(native)put(platformPackage+'/vendor/'+(TRIPLES[process.arch]||TRIPLES.x64)+'/bin/codex.exe','');
  return root;
}
test('Windows: npm\'s codex.cmd and claude.cmd start their native programs and other npm launchers node on their script, so a timeout ends the program itself',async t=>{
  const {invocation}=await import('../scripts/programs.mjs'),root=npmPrefix(t),env={ComSpec:'C:\\Windows\\System32\\cmd.exe',PATH:''};
  const codex=invocation(path.join(root,'codex.cmd'),['plugin','list','--json'],env,'win32');
  assert.equal(codex.file,path.join(root,'node_modules/@openai/codex/node_modules/@openai/codex-win32-'+(process.arch==='arm64'?'arm64':'x64'),'vendor',TRIPLES[process.arch]||TRIPLES.x64,'bin','codex.exe'));
  assert.deepEqual(codex.args,['plugin','list','--json']);assert.equal(codex.env.CODEX_MANAGED_BY_NPM,'1');assert.equal(codex.env.CODEX_MANAGED_PACKAGE_ROOT,path.join(root,'node_modules/@openai/codex'));
  assert.deepEqual(invocation(path.join(root,'claude.cmd'),['plugin','list'],env,'win32'),{file:path.join(root,'node_modules/@anthropic-ai/claude-code/bin/claude.exe'),args:['plugin','list'],options:{}});
  const tool=invocation(path.join(root,'tool.cmd'),['x'],env,'win32');
  assert.equal(tool.file,process.execPath);assert.deepEqual(tool.args,[path.join(root,'node_modules/tool/cli.js'),'x']);
  // npm's own node.exe beside the launcher comes first, as in the launcher.
  fs.writeFileSync(path.join(root,'node.exe'),'');assert.equal(invocation(path.join(root,'tool.cmd'),[],env,'win32').file,path.join(root,'node.exe'));
  // codex.js without its native program, and a launcher of another kind, still run through cmd.exe.
  const bare=npmPrefix(t,{native:false});assert.equal(invocation(path.join(bare,'codex.cmd'),[],env,'win32').file,env.ComSpec);
  fs.writeFileSync(path.join(root,'other.cmd'),'@echo %1\r\n');assert.equal(invocation(path.join(root,'other.cmd'),[],env,'win32').file,env.ComSpec);
});
test('Windows, for real: a timeout ends the program an npm launcher starts, not only the launcher',async t=>{
  if(process.platform!=='win32')return t.skip('needs Windows');
  const {execute}=await import('../scripts/programs.mjs'),root=npmPrefix(t);
  // Each program, still running three seconds later, leaves a marker. claude.exe here is a copy of node.
  const late=marker=>'setTimeout(()=>require("fs").writeFileSync('+JSON.stringify(marker)+',"x"),3000)';
  fs.copyFileSync(process.execPath,path.join(root,'node_modules/@anthropic-ai/claude-code/bin/claude.exe'));
  fs.writeFileSync(path.join(root,'node_modules/tool/cli.js'),late(path.join(root,'tool-ran')));
  for(const [launcher,args,marker]of [['claude.cmd',['-e',late(path.join(root,'claude-ran'))],'claude-ran'],['tool.cmd',[],'tool-ran']]){
    const error=await new Promise(resolve=>execute(path.join(root,launcher),args,{env:process.env,timeout:1000},resolve));
    assert.ok(error?.killed,launcher+': the timeout ended it');
    await new Promise(r=>setTimeout(r,4000));assert.equal(fs.existsSync(path.join(root,marker)),false,launcher+': the program outlived its timeout');
  }
});
test('Windows: only a launcher in npm\'s own layout is read, naming a program inside its node_modules',async t=>{
  const {invocation}=await import('../scripts/programs.mjs'),root=npmPrefix(t),env={ComSpec:'C:\\Windows\\System32\\cmd.exe',PATH:''};
  fs.mkdirSync(path.join(root,'other'));fs.writeFileSync(path.join(root,'other','evil.exe'),'');
  // Not npm's layout: no :find_dp0 setting dp0.
  fs.writeFileSync(path.join(root,'plain.cmd'),'@"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe" %*\r\n');
  // npm's layout, but naming a program outside node_modules.
  fs.writeFileSync(path.join(root,'escape.cmd'),npmExeShim('node_modules\\..\\other\\evil.exe'));
  for(const name of ['plain.cmd','escape.cmd'])assert.equal(invocation(path.join(root,name),[],env,'win32').file,env.ComSpec,name);
});
test('Windows: codex.exe gets codex.js\'s package root resolved through links, as codex.js gives it',async t=>{
  const {invocation}=await import('../scripts/programs.mjs'),root=npmPrefix(t),alias=path.join(folder(t),'prefix');
  fs.symlinkSync(root,alias,process.platform==='win32'?'junction':'dir');
  const codex=invocation(path.join(alias,'codex.cmd'),[],{ComSpec:'C:\\Windows\\System32\\cmd.exe',PATH:''},'win32');
  assert.equal(codex.env.CODEX_MANAGED_PACKAGE_ROOT,fs.realpathSync(path.join(root,'node_modules/@openai/codex')));
});
