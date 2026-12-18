// Stand-in for GitHub in the end-to-end test: a smart-HTTP git server over `git http-backend`,
// serving the bare repositories under a folder on 127.0.0.1, and logging every request.
//
//   node tools/e2e/serve.mjs ROOT PORT LOG GIT
import http from 'node:http';
import fs from 'node:fs';
import {spawn} from 'node:child_process';

const [root,port,log,git]=process.argv.slice(2);
http.createServer((req,res)=>{
  fs.appendFileSync(log,new Date().toISOString()+' '+req.method+' '+req.url+'\n');
  const url=new URL(req.url,'http://127.0.0.1');
  const child=spawn(git,['http-backend'],{env:{...process.env,GIT_PROJECT_ROOT:root,GIT_HTTP_EXPORT_ALL:'1',PATH_INFO:decodeURIComponent(url.pathname),
    QUERY_STRING:url.search.slice(1),REQUEST_METHOD:req.method,CONTENT_TYPE:req.headers['content-type']||'',REMOTE_ADDR:'127.0.0.1',
    ...(req.headers['content-encoding']?{HTTP_CONTENT_ENCODING:req.headers['content-encoding']}:{}),...(req.headers['git-protocol']?{GIT_PROTOCOL:req.headers['git-protocol']}:{})}});
  req.pipe(child.stdin);
  let head=Buffer.alloc(0),started=false;
  child.stdout.on('data',chunk=>{
    if(started){res.write(chunk);return;}
    head=Buffer.concat([head,chunk]);const at=head.indexOf('\r\n\r\n');if(at<0)return;
    started=true;let status=200;
    for(const line of head.subarray(0,at).toString().split('\r\n')){const i=line.indexOf(':'),key=line.slice(0,i).trim(),value=line.slice(i+1).trim();if(key.toLowerCase()==='status')status=parseInt(value);else res.setHeader(key,value);}
    res.writeHead(status);res.write(head.subarray(at+4));
  });
  child.stdout.on('end',()=>res.end());
  child.stderr.on('data',data=>process.stderr.write(data));
}).listen(Number(port),'127.0.0.1',()=>console.log('listening'));
