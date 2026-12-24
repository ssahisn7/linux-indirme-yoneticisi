'use strict';
importScripts('vendor/ffmpeg-core.js');

const MAX_BYTES = 256 * 1024 * 1024;
let received = 0;

function progress(text, percent) {
  postMessage({ type: 'progress', text, percent });
}

function safeUrl(value, base) {
  const url = new URL(value, base);
  if (!['http:', 'https:'].includes(url.protocol)) throw new Error('Unsupported media URL');
  return url.href;
}

async function fetchBytes(url) {
  const response = await fetch(safeUrl(url), { credentials: 'include' });
  if (!response.ok) throw new Error('HTTP ' + response.status + ': ' + url);
  if (received + Number(response.headers?.get('content-length') || 0) > MAX_BYTES)
    throw new Error('Browser processing limit: 256 MB. Use desktop download.');
  const bytes = new Uint8Array(await response.arrayBuffer());
  received += bytes.byteLength;
  // shortcut: WASM input and output are held in memory; use the desktop path for larger downloads.
  if (received > MAX_BYTES) throw new Error('Browser processing limit: 256 MB. Use desktop download.');
  return bytes;
}

function concat(parts) {
  const out = new Uint8Array(parts.reduce((sum, part) => sum + part.byteLength, 0));
  let offset = 0;
  for (const part of parts) { out.set(part, offset); offset += part.byteLength; }
  return out;
}

async function fetchPlaylist(url) {
  const response = await fetch(safeUrl(url), { credentials: 'include' });
  if (!response.ok) throw new Error('HTTP ' + response.status + ': ' + url);
  const text = await response.text();
  if (text.length > 2_000_000) throw new Error('HLS playlist is too large');
  return text;
}

async function hlsInput(url, maxHeight) {
  let playlist = await fetchPlaylist(url);
  if (!playlist.startsWith('#EXTM3U')) throw new Error('Invalid HLS playlist');
  if (playlist.includes('#EXT-X-STREAM-INF:')) {
    const lines = playlist.split(/\r?\n/);
    const variants = [];
    for (let i = 0; i < lines.length - 1; i++) {
      if (!lines[i].startsWith('#EXT-X-STREAM-INF:')) continue;
      if (/\bAUDIO=/.test(lines[i])) throw new Error('Separate HLS audio is not supported here. Use desktop download.');
      const next = lines.slice(i + 1).find((line) => line && !line.startsWith('#'));
      if (!next) continue;
      const height = Number(lines[i].match(/RESOLUTION=\d+x(\d+)/)?.[1] || 0);
      const bandwidth = Number(lines[i].match(/BANDWIDTH=(\d+)/)?.[1] || 0);
      variants.push({ url: safeUrl(next, url), height, bandwidth });
    }
    if (!variants.length) throw new Error('No HLS variant found');
    variants.sort((a, b) => b.height - a.height || b.bandwidth - a.bandwidth);
    const selected = variants.find((v) => !maxHeight || (v.height && v.height <= maxHeight)) || variants[variants.length - 1];
    url = selected.url;
    playlist = await fetchPlaylist(url);
  }
  if (!playlist.startsWith('#EXTM3U') || !playlist.includes('#EXT-X-ENDLIST')) throw new Error('Only finished HLS playlists are supported. Use desktop download.');
  if (/#EXT-X-KEY:|#EXT-X-BYTERANGE:/.test(playlist)) throw new Error('Encrypted or byte-range HLS needs desktop download.');
  const lines = playlist.split(/\r?\n/).map((line) => line.trim());
  const map = lines.find((line) => line.startsWith('#EXT-X-MAP:'));
  const parts = [];
  if (map) {
    const uri = map.match(/URI="([^"]+)"/)?.[1];
    if (!uri) throw new Error('Invalid HLS initialization segment');
    parts.push(await fetchBytes(safeUrl(uri, url)));
  }
  const segments = lines.filter((line) => line && !line.startsWith('#'));
  if (!segments.length || segments.length > 10000) throw new Error('Invalid HLS segment count');
  for (let i = 0; i < segments.length; i++) {
    parts.push(await fetchBytes(safeUrl(segments[i], url)));
    progress('Downloading HLS segments: ' + (i + 1) + '/' + segments.length, Math.round(75 * (i + 1) / segments.length));
  }
  return { bytes: concat(parts), extension: map ? 'mp4' : 'ts' };
}

async function run(job) {
  const maxHeight = Number.isInteger(job.videoMaxHeight) ? job.videoMaxHeight : 0;
  const audioOnly = maxHeight < 0;
  const container = ['mp4', 'mkv', 'webm', 'original'].includes(job.videoContainer) ? job.videoContainer : 'mp4';
  const isHls = job.kind === 'hls' || /\.m3u8(?:[?#]|$)/i.test(job.url);
  progress('Downloading media…', 1);
  const input = isHls ? await hlsInput(job.url, maxHeight) :
    { bytes: await fetchBytes(job.url), extension: job.url.match(/\.([a-z0-9]+)(?:[?#]|$)/i)?.[1]?.toLowerCase() || 'mp4' };
  const outputExt = audioOnly ? (maxHeight === -2 ? 'mp3' : 'm4a') : container === 'original' ? (isHls ? 'mp4' : input.extension) : container;
  const title = String(job.filename || 'video').replace(/\.(mp4|mkv|webm|mov|m3u8|mpd|ts|m4a)$/i, '')
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').replace(/[. ]+$/, '').slice(0, 150) || 'video';
  if (!isHls && container === 'original' && !audioOnly && maxHeight <= 0) {
    postMessage({ type: 'done', bytes: input.bytes.buffer, filename: title + '.' + outputExt, mime: 'application/octet-stream' }, [input.bytes.buffer]);
    return;
  }
  progress('Loading media engine…', 78);
  const coreURL = new URL('vendor/ffmpeg-core.js', self.location.href).href;
  const wasmURL = new URL('vendor/ffmpeg-core.wasm', self.location.href).href;
  const core = await createFFmpegCore({ mainScriptUrlOrBlob: coreURL + '#' +
    btoa(JSON.stringify({ wasmURL, workerURL: '' })) });
  core.setLogger(({ type, message }) => { if (type === 'stderr' && /Error|Invalid|Unknown/.test(message)) progress(message, 90); });
  core.FS.writeFile('input.' + input.extension, input.bytes);
  const args = ['-i', 'input.' + input.extension];
  if (audioOnly) args.push('-vn', '-c:a', maxHeight === -2 ? 'libmp3lame' : 'aac');
  else if (container === 'webm') args.push('-c:v', 'libvpx', '-c:a', 'libopus');
  else if (maxHeight > 0 && !isHls) args.push('-vf', 'scale=-2:min(ih\\,' + maxHeight + ')', '-c:v', 'libx264', '-c:a', 'aac');
  else args.push('-c', 'copy');
  args.push('output.' + outputExt);
  progress('Processing with WASM…', 85);
  core.exec(...args);
  const result = core.ret;
  core.reset();
  if (result !== 0) throw new Error('Media processing failed (' + result + ')');
  const output = core.FS.readFile('output.' + outputExt);
  if (!output?.byteLength) throw new Error('Media processing produced an empty file');
  const bytes = output.slice().buffer;
  postMessage({ type: 'done', bytes, filename: title + '.' + outputExt,
    mime: audioOnly ? (outputExt === 'mp3' ? 'audio/mpeg' : 'audio/mp4') : outputExt === 'mp4' ? 'video/mp4' : 'application/octet-stream' }, [bytes]);
}

self.onmessage = ({ data }) => run(data).catch((error) => postMessage({ type: 'error', message: String(error.message || error) }));
