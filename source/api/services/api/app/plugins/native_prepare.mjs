// Validate package metadata and anchor Cordis plugin references in the installed tree.
// No package code is evaluated during this step.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const [bridge, stage, name, version, marketRange] = process.argv.slice(2);
const host = createRequire(path.join(bridge, 'package.json'));
const semver = host('semver');
const yaml = host('yaml');
const modules = path.join(stage, 'node_modules');
const hostModules = path.join(bridge, 'node_modules');
const bundle = path.join(modules, name);
const manifest = dir => JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8'));
function inside(base, file) {
  const rel = path.relative(base, file);
  return rel !== '..' && !rel.startsWith('..' + path.sep) && !path.isAbsolute(rel);
}
function need(condition, message) {
  if (!condition) throw new Error(message);
}
const pkg = manifest(bundle);
const harnessVersion = manifest(path.join(hostModules, '@deepseek-ai/dsh')).version;
need(pkg.name === name && pkg.version === version, 'package identity');
for (const rule of [marketRange, pkg.engines?.dsh]) {
  if (rule) need(semver.satisfies(harnessVersion, rule, { includePrerelease: true }), 'dsh version');
}
if (pkg.engines?.node) need(semver.satisfies(process.versions.node, pkg.engines.node), 'node version');

// Reuse the host's matching peer modules; ESM resolves from the bundle's directory.
// Only link dependencies referenced by installed packages, never copy the Harness.
const peers = new Map();
function collectPeers(dir) {
  for (const entry of fs.readdirSync(dir, {withFileTypes: true})) {
    if (!entry.isDirectory() || entry.name.startsWith('.')) continue;
    const folder = path.join(dir, entry.name);
    if (entry.name.startsWith('@')) { collectPeers(folder); continue; }
    if (!fs.existsSync(path.join(folder, 'package.json'))) continue;
    const data = manifest(folder);
    const importer = createRequire(path.join(folder, 'package.json'));
    for (const [peer, range] of Object.entries(data.peerDependencies || {})) {
      if (!/^(?:@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*$/.test(peer)) continue;
      const reachable = importer.resolve.paths(peer)?.map(p => path.join(p, peer))
        .find(p => inside(stage, p) && fs.existsSync(path.join(p, 'package.json')));
      if (reachable) {
        need(semver.satisfies(manifest(reachable).version, range, {includePrerelease: true}), 'installed peer version');
        continue;
      }
      const available = path.join(hostModules, peer);
      if (!fs.existsSync(path.join(available, 'package.json'))) {
        need(data.peerDependenciesMeta?.[peer]?.optional === true, 'required peer missing');
        continue;
      }
      const existing = path.join(modules, peer);
      need(semver.satisfies(manifest(available).version, range, {includePrerelease: true}), 'peer version');
      peers.set(existing, available);
    }
    if (fs.existsSync(path.join(folder, 'node_modules'))) collectPeers(path.join(folder, 'node_modules'));
  }
}
collectPeers(modules);
for (const [dest, source] of peers) {
  fs.mkdirSync(path.dirname(dest), {recursive: true});
  fs.symlinkSync(source, dest, process.platform === 'win32' ? 'junction' : 'dir');
}

const declared = pkg.dsh?.bundle?.patch;
const declarations = typeof declared === 'string' ? [declared] : declared;
need(Array.isArray(declarations) && declarations.length > 0 && declarations.length <= 64, 'bundle patch');
function anchor(entry, patch) {
  if (!yaml.isMap(entry)) return;
  const ref = entry.get('name');
  if (typeof ref === 'string' && !ref.startsWith('cordis:')) {
    need(!path.isAbsolute(ref) && !ref.includes(':') && !ref.includes('\\'), 'plugin reference');
    const file = fileURLToPath(import.meta.resolve(ref, pathToFileURL(patch)));
    const real = fs.realpathSync(file);
    need(inside(stage, real) || inside(hostModules, real), 'plugin reference outside installation');
    // Keep references relative to the source patch. The stage is later atomically renamed.
    if (inside(stage, file)) {
      const relative = path.relative(path.dirname(patch), file).split(path.sep).join('/');
      entry.set('name', relative.startsWith('.') ? relative : './' + relative);
    } else {
      entry.set('name', real);
    }
  }
  const inserts = entry.get('insert', true);
  if (yaml.isSeq(inserts)) inserts.items.forEach(item => anchor(item, patch));
  const children = entry.get('config', true);
  if ((entry.get('group') === true || ref === 'cordis:group') && yaml.isSeq(children)) children.items.forEach(item => anchor(item, patch));
}
const prepared = declarations.map((file, index) => {
  need(typeof file === 'string' && !path.isAbsolute(file), 'bundle patch path');
  const patch = fs.realpathSync(path.resolve(bundle, file));
  need(inside(bundle, patch) && fs.statSync(patch).size <= 262144, 'bundle patch path');
  const document = yaml.parseDocument(fs.readFileSync(patch, 'utf8'));
  need(!document.errors.length && yaml.isSeq(document.contents), 'invalid patch');
  document.contents.items.forEach(entry => anchor(entry, patch));
  const destination = path.join(path.dirname(patch), '.yai-market-' + index + '.patch.yml');
  fs.writeFileSync(destination, String(document), {flag: 'wx'});
  return path.relative(stage, destination);
});
process.stdout.write(JSON.stringify(prepared));
