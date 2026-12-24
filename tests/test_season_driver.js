const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname,'../Extension/background.js'),'utf8');
const helpers = source.slice(source.indexOf('function isSeasonPage('), source.indexOf('let seasonClientPromise'));
const c = {URL}; vm.createContext(c); vm.runInContext(helpers,c);
assert(c.sameEpisode('https://anizium.co/watch/1?season=4&episode=1&u=x', 'https://anizium.co/watch/1?season=4&episode=1'));
assert(!c.sameEpisode('https://anizium.co/watch/1?season=4&episode=1','https://anizium.co/watch/1?season=5&episode=1'));
assert(!c.isSeasonPage('https://anizium.co.evil/watch/1'));
const task={season:4,episode:1,language:'tur'};
const media=[{kind:'media',url:'https://cdn.test/720p.mp4',type:'video/mp4'},
 {kind:'media',url:'https://cdn.test/2160p.mp4',type:'video/mp4'},
 {kind:'subtitle',url:'https://cdn.test/file.vtt',language:'tr'},
 {kind:'media',url:'https://cdn.test/2160p.mp4?season=3&episode=1',height:4000}];
assert.equal(c.chooseSeasonMedia(media,task,'tr').video.url,'https://cdn.test/2160p.mp4');
assert.equal(c.chooseSeasonMedia(media,{...task,height:1080},'tr').video.url,'https://cdn.test/720p.mp4');
assert.equal(c.chooseSeasonMedia(media,{...task,requiredHeight:1080},'tr'),null);
assert.equal(c.chooseSeasonMedia(media,{...task,requiredHeight:2160},'tr').video.url,'https://cdn.test/2160p.mp4');
assert.equal(c.chooseSeasonMedia(media,{...task,language:'eng'},'tr'),null);
const unknown=media.map(m=>({...m,language:''}));
assert(c.chooseSeasonMedia(unknown,task,'tr'));
assert.equal(c.chooseSeasonMedia(unknown,task,''),null);
assert.equal(c.chooseSeasonMedia([...unknown,{kind:'subtitle',url:'https://cdn.test/other.vtt'}],task,'tr'),null);
const hlsStage={...task,stage:'hls',exactHeight:2160,requiredHeight:2160};
assert.equal(c.chooseSeasonMedia(media,hlsStage,'tr'),null);
const hls={kind:'hls',url:'https://cdn.test/2160p-original/master.m3u8'};
assert.equal(c.chooseSeasonMedia([...media,hls],hlsStage,'tr').video.url,hls.url);
assert.equal(c.chooseSeasonMedia([...media,{...hls,url:'https://cdn.test/1080p/master.m3u8'}],hlsStage,'tr'),null);
// The 1080p MP4 stage never takes an HLS playlist; the Beta stage takes whatever the site offers at the exact height.
const mp41080={...task,stage:'direct1080',requiredHeight:1080};
assert.equal(c.chooseSeasonMedia([...media,hls],mp41080,'tr'),null);
assert.equal(c.chooseSeasonMedia([...media,{kind:'media',url:'https://cdn.test/1080p.original.mp4',type:'video/mp4'}],mp41080,'tr').video.url,'https://cdn.test/1080p.original.mp4');
assert.equal(c.chooseSeasonMedia([hls,media[2]],{...task,stage:'beta',requiredHeight:2160},'tr').video.url,hls.url);
// The 2K stage takes the 1440p MP4 of the same source, never an HLS playlist.
const mp41440={...task,stage:'direct1440',requiredHeight:1440};
const hls1440={kind:'hls',url:'https://cdn.test/1440p-original/master.m3u8'};
assert.equal(c.chooseSeasonMedia([hls1440,{kind:'media',url:'https://cdn.test/1440p.original.mp4',type:'video/mp4'},media[2]],mp41440,'tr').video.url,'https://cdn.test/1440p.original.mp4');
assert.equal(c.chooseSeasonMedia([hls1440,media[2]],mp41440,'tr'),null);
// A failed address of this episode is never picked again, and Beta never takes a DASH manifest.
// The heights are in the names, so each refusal below comes from its own rule and not from an unknown height.
const betaTask={...task,stage:'beta',requiredHeight:1080};
const failed={kind:'media',url:'https://cdn.test/failed-1080p.mp4',type:'video/mp4'};
const betaMp4={kind:'media',url:'https://cdn.test/beta-1080p.mp4',type:'video/mp4'};
const dash={kind:'dash',url:'https://cdn.test/beta-1080p.mpd'};
const betaSub=media[2];
assert.equal(c.chooseSeasonMedia([failed,betaMp4,betaSub],{...betaTask,avoid:[failed.url]},'tr').video.url,betaMp4.url);
assert.equal(c.chooseSeasonMedia([failed,betaSub],{...betaTask,avoid:[failed.url]},'tr'),null);
assert.equal(c.chooseSeasonMedia([dash,betaSub],betaTask,'tr'),null);
// An address without a known height is never taken for an exact height; a page-reported height makes it eligible.
const plainBeta={kind:'media',url:'https://cdn.test/beta.mp4',type:'video/mp4'};
assert.equal(c.chooseSeasonMedia([plainBeta,betaSub],betaTask,'tr'),null);
assert.equal(c.chooseSeasonMedia([{...plainBeta,height:1080},betaSub],betaTask,'tr').video.url,plainBeta.url);
console.log('Season driver: URL binding, stale episode rejection, quality, subtitle language, failed-address, DASH and unknown-height checks passed.');
