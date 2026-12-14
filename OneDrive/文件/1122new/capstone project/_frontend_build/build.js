// 把 index.html 內的 JSX 預先編譯成 dist/app.js，並使用本機 React，不再依賴 unpkg 與瀏覽器內的 Babel。
// 用法：在 _frontend_build 資料夾執行  node build.js   （改過 index.html 後請重新執行）
const fs = require("fs");
const path = require("path");
const esbuild = require("esbuild");

const root = path.resolve(__dirname, "..");
const dist = path.join(root, "dist");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8");

const open = '<script type="text/babel">';
const start = html.indexOf(open);
if (start < 0) throw new Error("找不到 <script type=\"text/babel\">");
const end = html.indexOf("</script>", start);
const source = html.slice(start + open.length, end);

const out = esbuild.transformSync(source, {
  loader: "jsx", minify: true, target: "es2019", legalComments: "none", charset: "utf8",
});
fs.mkdirSync(dist, { recursive: true });
fs.writeFileSync(path.join(dist, "app.js"), out.code, "utf8");
for (const [from, to] of [
  ["react/umd/react.production.min.js", "react.production.min.js"],
  ["react-dom/umd/react-dom.production.min.js", "react-dom.production.min.js"],
]) fs.copyFileSync(path.join(__dirname, "node_modules", from), path.join(dist, to));

const cdn = /[ \t]*<script src="https:\/\/unpkg\.com\/[^"]+"><\/script>\r?\n/g;
let built = html.slice(0, start) + '<script src="/assets/app.js"></script>' + html.slice(end + "</script>".length);
const before = built;
built = built.replace(cdn, "");
if (built === before) throw new Error("沒有找到 unpkg 的 script 標籤");
// 在 speech client 之前載入本機 React
built = built.replace('<div id="root"></div>',
  '<div id="root"></div>\n\n  <script src="/assets/react.production.min.js"></script>\n  <script src="/assets/react-dom.production.min.js"></script>');
// 預先編譯版一定是用 http 開啟，不需要 file: 判斷
fs.writeFileSync(path.join(dist, "index.html"), built, "utf8");
console.log("built dist/: app.js", fs.statSync(path.join(dist, "app.js")).size, "bytes; index.html", fs.statSync(path.join(dist, "index.html")).size, "bytes");
