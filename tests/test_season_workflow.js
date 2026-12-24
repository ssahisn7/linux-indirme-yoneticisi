const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname,'../Extension/background.js'),'utf8');
const driver = source.slice(source.indexOf('// ---------- Persistent season browser driver'), source.indexOf('// ---------- Settings ----------'));
async function main() {
  let task={id:'job',token:'token',season:4,episode:1,language:'tur',height:0,stage:'direct',exactHeight:0,attempt:'',url:'https://anizium.co/watch/1?season=4&episode=1'};
  const local={},session={},events=[];
  const storage = obj => ({get:async k=>({[k]:obj[k]}),set:async patch=>Object.assign(obj,patch),remove:async k=>{delete obj[k];}});
  let tab,playerServer=1,betaActive=false,betaFound=true,qualityReady=true,qualityHeight=2160,mediaHeight=2160,hlsUrl='https://cdn.test/2160p-original/master.m3u8';
  const api={storage:{local:storage(local),session:storage(session)},tabs:{
    get:async id=>{if(!tab||tab.id!==id)throw Error('closed');return tab;},
    query:async()=>tab?[tab]:[],
    create:async opt=>{events.push(['create',opt]);tab={id:7,status:'complete',url:opt.url};return tab;},
    update:async (id,opt)=>{assert.equal(id,7);events.push(['navigate',opt.url]);tab.url=opt.url;return tab;},
    sendMessage:async (id,msg,opts)=>{
      if(msg.type==='seasonQuality'){assert.equal(opts.frameId,42);return {ok:true,height:qualityHeight,available:[1080,2160],ready:qualityReady};}
      assert.equal(opts.frameId,0);
      if(msg.type==='seasonSelectSource'){
        if(msg.server==='beta'){events.push(['beta',betaFound]);betaActive=betaFound;return {ok:betaFound};}
        events.push(['source',msg.server]);playerServer=msg.server;return {ok:true};}
      return {url:tab.url,episodes:[tab.url],playerLanguage:'tr',playerServer,betaActive};}
  }};
  const context={api,URL,AbortSignal,crypto:{randomUUID:()=> '11111111-1111-4111-8111-111111111111'},
    navigator:{userAgent:'test'},cookiesFor:async url=>({header:'test=1',list:[]}),startProgress(){},
    readMedia:async()=>[{url:`https://cdn.test/${mediaHeight}p.mp4`,kind:'media',type:'video/mp4',size:123456789,frameId:42},
      {url:'https://cdn.test/file.vtt',kind:'subtitle',language:'tr'},
      {url:hlsUrl,kind:'hls',frameId:42}],
    clearMedia:async tabId=>{events.push(['clear',tabId]);},
    bridgeJSON:async (path,init)=>{if(path.startsWith('/seasons/next'))return {ok:true,next:task};
      const payload=JSON.parse(init.body);events.push(['capture',payload]);return {ok:true};}};
  const captureCount=()=>events.filter(e=>e[0]==='capture').length;
  const lastCapture=()=>events.filter(e=>e[0]==='capture').at(-1)[1];
  vm.createContext(context);vm.runInContext(driver,context);
  await context.seasonTick();
  assert.equal(events[0][0],'create');assert.equal(events[0][1].active,false);
  assert(!events.some(e=>e[0]==='capture'));
  qualityReady=false;
  await context.seasonTick();
  assert(!events.some(e=>e[0]==='capture'));
  qualityReady=true;mediaHeight=1080;
  await context.seasonTick();
  assert(!events.some(e=>e[0]==='capture'));
  mediaHeight=2160;
  await context.seasonTick();
  let captures=events.filter(e=>e[0]==='capture');assert.equal(captures.length,1);
  assert.equal(captures[0][1].id,'job');assert.equal(captures[0][1].token,'token');
  assert.equal(captures[0][1].media.subtitle.cookieHeader,'test=1');
  assert.equal(captures[0][1].media.video.size,123456789);
  assert.equal(captures[0][1].selectedHeight,2160);
  assert.deepEqual(captures[0][1].availableHeights,[1080,2160]);
  assert.equal(captures[0][1].stage,'direct');assert.equal(captures[0][1].attempt,'');
  task={...task,episode:2,url:'https://anizium.co/watch/1?season=4&episode=2'};
  await context.seasonTick();assert.equal(events.at(-1)[0],'navigate');
  assert.equal(events.filter(e=>e[0]==='capture').length,1);
  // A new MV3 worker reuses its own session tab after suspension.
  const resumed={...context};vm.createContext(resumed);vm.runInContext(driver,resumed);
  await resumed.seasonTick();assert.equal(events.filter(e=>e[0]==='capture').length,2);
  assert.equal(events.filter(e=>e[0]==='create').length,1);
  // A loading redirect must not spawn another tab.
  tab.status='loading';tab.url='https://example.com/redirect';
  await resumed.seasonTick();
  assert.equal(events.filter(e=>e[0]==='create').length,1);
  tab.status='complete';
  // Never take over an unrelated page or continuously spawn replacements.
  tab.url='https://example.com';await resumed.seasonTick();
  assert.equal(events.filter(e=>e[0]==='create').length,1);
  tab.url=task.url;
  // Extension reload can lose session storage; keep the durable owned tab.
  delete session.seasonTab;
  await resumed.seasonTick();
  assert.equal(events.filter(e=>e[0]==='create').length,1);
  // Recover an owned marked tab if its storage write was interrupted by No SW.
  delete local.seasonTab;tab.url=task.url+'#linux-download-manager-season';
  await resumed.seasonTick();
  assert.equal(events.filter(e=>e[0]==='create').length,1);
  assert.equal(local.seasonTab,7);
  delete local.seasonTab;delete session.seasonTab;tab.url=task.url;
  await resumed.seasonTick(tab);
  assert.equal(events.filter(e=>e[0]==='create').length,1);
  assert.equal(local.seasonTab,7);
  // Fallback 2160p HLS: the same-quality HLS source (server 2), exact 2160, and the stage token echoed back.
  // Every source change first drops the cached media of the previous source, then switches.
  task={...task,stage:'hls',exactHeight:2160,height:2160,attempt:'h2160'};playerServer=1;
  const beforeHls=captureCount();
  await resumed.seasonTick();assert.deepEqual(events.slice(-2),[['clear',7],['source',2]]);
  assert.equal(captureCount(),beforeHls);
  await resumed.seasonTick();
  const hls=lastCapture();
  assert.equal(hls.playerServer,2);assert.equal(hls.stage,'hls');assert.equal(hls.attempt,'h2160');
  assert.equal(hls.media.video.url,'https://cdn.test/2160p-original/master.m3u8');
  task={...task,stage:'direct',exactHeight:0,height:0,attempt:''};
  await resumed.seasonTick();assert.deepEqual(events.slice(-2),[['clear',7],['source',1]]);
  await resumed.seasonTick();
  assert.equal(lastCapture().media.video.url,'https://cdn.test/2160p.mp4');
  // Fallback 1080p MP4: exact 1080 from the player; the HLS playlist is never picked for this stage.
  mediaHeight=1080;qualityHeight=1080;hlsUrl='https://cdn.test/1080p-original/master.m3u8';
  task={...task,stage:'direct1080',height:1080,exactHeight:1080,attempt:'d1080'};
  let before=captureCount();
  await resumed.seasonTick();assert.equal(captureCount(),before+1);
  let last=lastCapture();
  assert.equal(last.stage,'direct1080');assert.equal(last.attempt,'d1080');assert.equal(last.selectedHeight,1080);
  assert.match(last.media.video.url,/1080p\.mp4$/);
  // Fallback 1080p HLS: switches to server 2 first, then captures the 1080p playlist.
  task={...task,stage:'hls',height:1080,exactHeight:1080,attempt:'h1080'};
  await resumed.seasonTick();assert.deepEqual(events.slice(-2),[['clear',7],['source',2]]);
  before=captureCount();
  await resumed.seasonTick();assert.equal(captureCount(),before+1);
  last=lastCapture();
  assert.equal(last.media.video.url,'https://cdn.test/1080p-original/master.m3u8');
  assert.equal(last.playerServer,2);assert.equal(last.attempt,'h1080');
  // The player offers only 720p for an exact 1080p stage: refused and waiting, never a silent downgrade.
  qualityHeight=720;before=captureCount();
  const refused=await resumed.seasonTick();
  assert.equal(refused.ok,false);assert.match(refused.error,/1080p/);
  assert.equal(captureCount(),before);
  qualityHeight=1080;
  // Beta: found by label only. Without the label it waits with a message; with it, it is selected and verified.
  task={...task,stage:'beta',height:1080,exactHeight:1080,attempt:'b1080'};
  betaFound=false;
  const beforeBeta=captureCount();
  const noBeta=await resumed.seasonTick();
  assert.equal(noBeta.ok,false);assert.match(noBeta.error,/Beta/);
  assert.deepEqual(events.slice(-2),[['clear',7],['beta',false]]);
  assert.equal(captureCount(),beforeBeta);
  betaFound=true;
  await resumed.seasonTick();assert.deepEqual(events.slice(-2),[['clear',7],['beta',true]]);
  assert.equal(captureCount(),beforeBeta);
  await resumed.seasonTick();
  last=lastCapture();
  assert.equal(captureCount(),beforeBeta+1);
  assert.equal(last.stage,'beta');assert.equal(last.playerBeta,true);assert.equal(last.attempt,'b1080');
  const warnings=[];
  context.console={warn:(...args)=>warnings.push(args)};
  api.alarms={create:async()=>{throw Error('No SW');}};
  await context.startSeasonAlarm();
  assert.equal(warnings.length,1);
  api.alarms.create=async()=>{};
  await context.startSeasonAlarm();
  assert.equal(warnings.length,1);
  console.log('Season workflow: owned tab, handoff, navigation, worker recovery, cache drop at each source change and the 2160p/1080p/HLS/Beta stages passed.');
}
main().catch(e=>{console.error(e);process.exitCode=1;});
