import { readFileSync, writeSync } from 'node:fs';

const [marker, port, browserPath] = process.argv.slice(2);
const address = `127.0.0.1:${port}`;

function finish(error) {
  if (error) writeSync(2, `${error}\n`);
  process.exit(error ? 1 : 0);
}

setTimeout(() => finish('CDP の応答が3秒以内にありません'), 3000);
try {
  const [currentPort, currentPath] = readFileSync(marker, 'utf8').split(/\r?\n/);
  if (currentPort !== port || currentPath !== browserPath) {
    throw new Error('DevToolsActivePort が起動時と一致しません');
  }
  const response = await fetch(`http://${address}/json/version`, { redirect: 'error' });
  if (!response.ok) throw new Error(`/json/version: HTTP ${response.status}`);
  const { webSocketDebuggerUrl } = await response.json();
  if (!/^\/devtools\/browser\/[\w-]+$/.test(browserPath) ||
      webSocketDebuggerUrl !== `ws://${address}${browserPath}`) {
    throw new Error('CDP の接続先が起動時と一致しません');
  }

  const socket = new WebSocket(webSocketDebuggerUrl);
  socket.addEventListener('open', () => socket.send(JSON.stringify({ id: 1, method: 'Browser.close' })));
  socket.addEventListener('error', () => finish('CDP の WebSocket 接続に失敗しました'));
  socket.addEventListener('close', () => finish('CDP が終了命令への応答前に切断されました'));
  socket.addEventListener('message', ({ data }) => {
    try {
      const reply = JSON.parse(data);
      if (reply.id === 1) finish(reply.result ? null : (reply.error?.message || 'CDP が終了命令を拒否しました'));
    } catch (error) {
      finish(error.message);
    }
  });
} catch (error) {
  finish(error.cause?.message || error.message);
}
