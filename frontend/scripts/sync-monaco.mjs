/**
 * 将本地安装的 monaco-editor/min/vs 静态资源同步至 public/monaco/vs，
 * 确保离线与桌面端运行时零外部 CDN 请求。
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const frontendRoot = path.resolve(__dirname, '..');

const srcDir = path.join(frontendRoot, 'node_modules', 'monaco-editor', 'min', 'vs');
const destDir = path.join(frontendRoot, 'public', 'monaco', 'vs');

if (!fs.existsSync(srcDir)) {
  console.error('[sync-monaco] 未找到 monaco-editor/min/vs，请先执行 npm install');
  process.exit(1);
}

fs.rmSync(destDir, { recursive: true, force: true });
fs.mkdirSync(path.dirname(destDir), { recursive: true });
fs.cpSync(srcDir, destDir, { recursive: true });
console.log(`[sync-monaco] 已同步本地离线 Monaco 资源 -> ${destDir}`);
