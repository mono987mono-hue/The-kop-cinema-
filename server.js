const WebTorrent = require('webtorrent');
const http = require('http');

const magnet = process.argv[2];
const port = parseInt(process.argv[3], 10) || 8888;

if (!magnet) {
  process.exit(1);
}

// Evitar que Node.js muera cuando el reproductor reconecta o salta en la barra de tiempo
process.on('uncaughtException', err => {
  if (err.code === 'PREMATURE_CLOSE' || err.message.includes('Writable stream closed')) {
    return; // Ignorar cierre normal de sockets por VLC / Just Player
  }
  console.error('[Error Node]:', err.message);
});

const TRACKERS = [
  'udp://tracker.opentrackr.org:1337/announce',
  'udp://open.stealth.si:80/announce',
  'udp://tracker.torrent.eu.org:451/announce',
  'udp://tracker.openbittorrent.com:6969/announce',
  'udp://exodus.desync.com:6969/announce',
  'wss://tracker.openwebtorrent.com'
];

const client = new WebTorrent({ maxConns: 60 });

client.add(magnet, { announce: TRACKERS }, torrent => {
  const file = torrent.files.find(f => 
    /\.(mp4|mkv|avi|mov|webm)$/i.test(f.name)
  ) || torrent.files[0];

  if (!file) {
    process.exit(1);
  }

  const ext = (file.name.split('.').pop() || '').toLowerCase();
  let mimeType = 'video/mp4';
  if (ext === 'mkv') mimeType = 'video/x-matroska';
  else if (ext === 'webm') mimeType = 'video/webm';
  else if (ext === 'avi') mimeType = 'video/x-msvideo';

  file.select();

  const server = http.createServer((req, res) => {
    res.setHeader('Access-Control-Allow-Origin', '*');
    res.setHeader('Access-Control-Allow-Headers', '*');
    res.setHeader('Accept-Ranges', 'bytes');

    if (req.method === 'HEAD') {
      res.writeHead(200, {
        'Content-Length': file.length,
        'Content-Type': mimeType
      });
      return res.end();
    }

    const range = req.headers.range;
    if (!range) {
      res.writeHead(200, {
        'Content-Length': file.length,
        'Content-Type': mimeType
      });
      const stream = file.createReadStream();
      stream.on('error', () => {});
      req.on('close', () => stream.destroy());
      return stream.pipe(res);
    }

    const parts = range.replace(/bytes=/, "").split("-");
    const start = parseInt(parts[0], 10);
    const end = parts[1] ? parseInt(parts[1], 10) : file.length - 1;
    const chunksize = (end - start) + 1;

    res.writeHead(206, {
      'Content-Range': `bytes ${start}-${end}/${file.length}`,
      'Content-Length': chunksize,
      'Content-Type': mimeType
    });

    const stream = file.createReadStream({ start, end });
    // Proteger el stream contra cierres bruscos del reproductor
    stream.on('error', () => {});
    req.on('close', () => stream.destroy());
    stream.pipe(res);
  });

  server.listen(port, '0.0.0.0', () => {
    console.log(`READY ${port} /${encodeURIComponent(file.name)}`);
  });

  server.on('error', () => process.exit(1));
});
