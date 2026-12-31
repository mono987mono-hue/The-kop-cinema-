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

engine.on('ready', () => {
  const files = engine.files.filter(f => /\.(mkv|mp4|avi|webm)$/i.test(f.name));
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

  const server = http.createServer((req, res) => {
    const range = req.headers.range;
    if (!range) {
      res.writeHead(200, {
        'Content-Length': target.length,
        'Content-Type': 'video/x-matroska',
        'Accept-Ranges': 'bytes'
      });
      target.createReadStream().pipe(res);
      return;
    }
    const parts = range.replace(/bytes=/, '').split('-');
    const start = parseInt(parts[0], 10);
    const end = parts[1] ? parseInt(parts[1], 10) : target.length - 1;
    res.writeHead(206, {
      'Content-Range': `bytes ${start}-${end}/${target.length}`,
      'Accept-Ranges': 'bytes',
      'Content-Length': (end - start) + 1,
      'Content-Type': 'video/x-matroska'
    });
    target.createReadStream({ start, end }).pipe(res);
  });

  server.listen(port, '0.0.0.0', () => {
    console.log(`READY ${port} /video.mkv`);
  });
});

engine.on('idle', () => {});
