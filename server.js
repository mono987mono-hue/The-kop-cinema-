const http = require('http');
const torrentStream = require('torrent-stream');

const magnet = process.argv[2];
const port = parseInt(process.argv[3], 10) || 8888;
const epHint = (process.argv[4] || '').toLowerCase();

if (!magnet) { process.exit(1); }

const engine = torrentStream(magnet, {
  connections: 60,
  uploads: 0,
  path: '/data/data/com.termux/files/usr/tmp/kop_p2p',
  trackers: [
    'udp://tracker.opentrackr.org:1337/announce',
    'udp://open.stealth.si:80/announce',
    'udp://tracker.torrent.eu.org:451/announce',
    'udp://tracker.openbittorrent.com:6969/announce',
    'udp://explodie.org:6969/announce'
  ]
});

function getMimeType(name) {
  const low = String(name || '').toLowerCase();
  if (low.endsWith('.mp4') || low.endsWith('.m4v')) return 'video/mp4';
  if (low.endsWith('.webm')) return 'video/webm';
  if (low.endsWith('.avi')) return 'video/x-msvideo';
  return 'video/x-matroska';
}

engine.on('ready', () => {
  const files = engine.files.filter(f => /\.(mkv|mp4|avi|webm|m4v)$/i.test(f.name));
  if (files.length === 0) { process.exit(1); }

  let target = files[0];
  if (epHint) {
    const matched = files.find(f => f.name.toLowerCase().includes(epHint));
    if (matched) target = matched;
  }
  if (!epHint && files.length > 1) {
    target = files.reduce((prev, curr) => (curr.length > prev.length ? curr : prev), files[0]);
  }

  target.select();
  const mime = getMimeType(target.name);
  const ext = /\.mp4$/i.test(target.name) ? '/video.mp4' : '/video.mkv';

  const server = http.createServer((req, res) => {
    const total = target.length;
    const range = req.headers.range;

    if (req.method === 'HEAD') {
      res.writeHead(200, {
        'Content-Length': total,
        'Content-Type': mime,
        'Accept-Ranges': 'bytes',
        'Cache-Control': 'no-store'
      });
      res.end();
      return;
    }

    let stream = null;
    const cleanup = () => {
      if (stream) {
        try { stream.destroy(); } catch (e) {}
        stream = null;
      }
    };
    req.on('close', cleanup);
    res.on('close', cleanup);
    res.on('error', cleanup);

    if (!range) {
      res.writeHead(200, {
        'Content-Length': total,
        'Content-Type': mime,
        'Accept-Ranges': 'bytes',
        'Cache-Control': 'no-store'
      });
      stream = target.createReadStream();
      stream.on('error', () => { try { res.end(); } catch (e) {} });
      stream.pipe(res);
      return;
    }

    const parts = range.replace(/^bytes=/i, '').split('-');
    let start = parseInt(parts[0], 10);
    let end = parts[1] ? parseInt(parts[1], 10) : (total - 1);
    if (isNaN(start) && !isNaN(end)) {
      start = Math.max(0, total - end);
      end = total - 1;
    }
    if (isNaN(start)) start = 0;
    if (isNaN(end) || end >= total) end = total - 1;
    if (start < 0 || start > end || start >= total) {
      res.writeHead(416, { 'Content-Range': `bytes */${total}` });
      res.end();
      return;
    }

    res.writeHead(206, {
      'Content-Range': `bytes ${start}-${end}/${total}`,
      'Accept-Ranges': 'bytes',
      'Content-Length': (end - start) + 1,
      'Content-Type': mime,
      'Cache-Control': 'no-store'
    });
    stream = target.createReadStream({ start, end });
    stream.on('error', () => { try { res.end(); } catch (e) {} });
    stream.pipe(res);
  });

  server.listen(port, '0.0.0.0', () => {
    console.log(`READY ${port} ${ext}`);
  });
});

engine.on('idle', () => {});
