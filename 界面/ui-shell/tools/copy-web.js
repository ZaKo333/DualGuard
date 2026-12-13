/* 把 ..\web 镜像进 ui-shell\web，供 electron-packager 打进壳。
 * 为什么需要：web 与 ui-shell 是兄弟目录，main.js 用 __dirname\web 找页面，
 * 打包只打 app 目录，所以打包前必须把页面搬到壳目录里来。
 * 跳过：_archive（历史副本）、_qa_before_*（早期备份页）、_probe*（临时探针）。
 */
const fs = require('fs');
const path = require('path');

const SRC = path.join(__dirname, '..', '..', 'web');   // 界面\web
const DST = path.join(__dirname, '..', 'web');         // 界面\ui-shell\web

const SKIP_DIRS = new Set(['_archive']);
const SKIP_FILE = (n) =>
  n.startsWith('_qa_before_') ||
  n.startsWith('_probe') ||
  n.endsWith('.log') ||
  // 改前端时留下的自带备份（*.bak / *.bak_deskaudio / *.orig / *.rej …）——
  // 不是页面资源，进镜像只会让包凭空胖几百 KB（12-13 实测多出 568 KB）
  /\.(bak|orig|rej|swp|tmp)([._-].*)?$/i.test(n) ||
  /~$/.test(n);

let files = 0, bytes = 0;

function copyDir(src, dst) {
  fs.mkdirSync(dst, { recursive: true });
  for (const ent of fs.readdirSync(src, { withFileTypes: true })) {
    const s = path.join(src, ent.name);
    const d = path.join(dst, ent.name);
    if (ent.isDirectory()) {
      if (SKIP_DIRS.has(ent.name)) continue;
      copyDir(s, d);
    } else {
      if (SKIP_FILE(ent.name)) continue;
      fs.copyFileSync(s, d);
      files++;
      bytes += fs.statSync(s).size;
    }
  }
}

if (!fs.existsSync(SRC)) {
  console.error('[copy-web] 找不到源目录：' + SRC);
  process.exit(1);
}

if (fs.existsSync(DST)) fs.rmSync(DST, { recursive: true, force: true });
copyDir(SRC, DST);

const kb = (bytes / 1024).toFixed(1);
console.log(`[copy-web] ${files} 个文件 / ${kb} KB → ${DST}`);

// 打不开 index.html 等于壳白屏，宁可让打包在这一步失败
if (!fs.existsSync(path.join(DST, 'index.html'))) {
  console.error('[copy-web] 复制后没有 index.html，中止');
  process.exit(1);
}
