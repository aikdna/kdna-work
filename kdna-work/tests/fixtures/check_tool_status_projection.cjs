// Run the actual transcript projection against saved synthetic backend messages.
// Explicit existing compiler path: no dependency installation or package cache writes.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const cp = require('node:child_process');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const [repo, compiler, evidenceRoot, report] = process.argv.slice(2);
if (!repo || !compiler || !evidenceRoot || !report) throw Error('repo compiler evidence-root report required');
const ts = require(path.resolve(compiler));
const relative = 'kdna-work/surfaces/gui/src/itemsFromMessages.ts';
const current = fs.readFileSync(path.join(repo, relative), 'utf8');
const old = cp.execFileSync('git', ['show', `ca49aabda15f2afb196a9d49e270112e48c4027f:${relative}`], { cwd: repo, encoding: 'utf8' });
function load(source) {
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }, reportDiagnostics: true });
  assert.equal((compiled.diagnostics || []).filter(d => d.category === ts.DiagnosticCategory.Error).length, 0);
  const exported = {};
  vm.runInNewContext(compiled.outputText, { exports: exported, require: name => {
    if (name === './i18n') return { tr: (_key, fallback) => fallback };
    throw Error(`unexpected runtime dependency ${name}`);
  } });
  return exported.itemsFromMessages;
}
function files(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap(e => e.isDirectory() ? files(path.join(dir, e.name)) : [path.join(dir, e.name)]);
}
const project = load(current), before = load(old);
const results = [];
for (const file of files(evidenceRoot).filter(p => /conversations\/(proof|transport-proof|stopped-proof)\.jsonl$/.test(p))) {
  const messages = fs.readFileSync(file, 'utf8').trim().split('\n').map(JSON.parse);
  const expected = new Map(messages.filter(m => m.role === 'tool').map(m => [m.tool_call_id, m._display?.tool_status || 'unconfirmed']));
  const snapshot = JSON.stringify(messages);
  const actual = project(messages).filter(item => item.kind === 'tool');
  assert(actual.length > 0);
  for (const item of actual) assert.equal(item.status, expected.get(item.id) || 'unconfirmed');
  assert.equal(JSON.stringify(messages), snapshot);
  const oldMismatch = before(messages).filter(item => item.kind === 'tool' && item.status !== (expected.get(item.id) || 'unconfirmed')).length;
  results.push({ file: path.relative(repo, file), toolRows: actual.length, oldMismatches: oldMismatch, currentMismatches: 0 });
}
assert(results.length >= 7, 'Need saved backend error/refusal/interruption controls');
assert(results.some(row => row.oldMismatches > 0));
const historical = [{ role: 'assistant', tool_calls: [{ id: 'no-result', function: { name: 'old', arguments: '{}' } }] }];
assert.equal(project(historical)[0].status, 'unconfirmed');
const result = { sourceSha256: crypto.createHash('sha256').update(current).digest('hex'),
  scope: 'Actual transpiled projection, persisted synthetic messages; translation stub only. Not browser/native UI acceptance or TypeScript project typecheck.',
  compilerVersion: ts.version, results, historicalUnanswered: 'unconfirmed' };
fs.mkdirSync(path.dirname(report), { recursive: true });
fs.writeFileSync(report, JSON.stringify(result, null, 2) + '\n');
console.log(JSON.stringify({ transcripts: results.length, oldMismatches: results.reduce((n,r) => n+r.oldMismatches,0), currentMismatches: 0 }));
