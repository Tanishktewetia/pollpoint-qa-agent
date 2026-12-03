// Compile small, framework-independent TS modules in memory; no build or network.
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const ts = require("typescript");
const cache = new Map();

function loadTS(filename) {
  let resolved = path.resolve(__dirname, "..", filename);
  if (!path.extname(resolved)) resolved += fs.existsSync(resolved + ".ts") ? ".ts" : ".tsx";
  if (cache.has(resolved)) return cache.get(resolved).exports;
  const loaded = new Module(resolved, module);
  loaded.filename = resolved;
  loaded.paths = Module._nodeModulePaths(path.dirname(resolved));
  const originalRequire = loaded.require.bind(loaded);
  loaded.require = (name) => name.startsWith("@/") ? loadTS("src/" + name.slice(2))
    : name.startsWith(".") ? loadTS(path.resolve(path.dirname(resolved), name))
      : originalRequire(name);
  cache.set(resolved, loaded);
  const { outputText } = ts.transpileModule(fs.readFileSync(resolved, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    fileName: resolved,
  });
  loaded._compile(outputText, resolved);
  return loaded.exports;
}
module.exports = { loadTS };
