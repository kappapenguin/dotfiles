// SessionStart hook: inject zero-turn git state and HANDOFF.md context.
// Standalone Node.js ESM script (no external dependencies).
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

const MAX_STATUS_LINES = 20;
const MAX_HANDOFF_LINES = 150;
const MAX_HANDOFF_CHARS = 6000;

const readStdin = () => {
  try { return fs.readFileSync(0, 'utf8'); } catch { return ''; }
};

// trimOutput=false keeps status columns intact: porcelain lines start with ' M'.
function runGit(cwd, args, trimOutput = true) {
  try {
    const output = execFileSync('git', args, { cwd, encoding: 'utf8', timeout: 1500, stdio: ['ignore', 'pipe', 'ignore'] });
    return trimOutput ? output.trim() : output.replace(/[\r\n]+$/, '');
  } catch {
    return null;
  }
}

function getGitContext(targetDir) {
  if (runGit(targetDir, ['rev-parse', '--is-inside-work-tree']) !== 'true') return null;
  const branch = runGit(targetDir, ['branch', '--show-current']) || 'detached';
  const head = runGit(targetDir, ['log', '-1', '--oneline']) || '(no commits)';
  const statusLines = (runGit(targetDir, ['status', '--short'], false) || '')
    .split(/\r?\n/).filter((line) => line.length > 0);
  const shown = statusLines.slice(0, MAX_STATUS_LINES);
  if (statusLines.length > MAX_STATUS_LINES) shown.push(`... (+${statusLines.length - MAX_STATUS_LINES} more)`);
  return { branch, head, dirty: statusLines.length, shown };
}

function getHandoffContext(targetDir) {
  try {
    const handoffPath = path.join(targetDir, 'HANDOFF.md');
    if (!fs.existsSync(handoffPath) || !fs.statSync(handoffPath).isFile()) return '';
    let text = fs.readFileSync(handoffPath, 'utf8').replace(/^\uFEFF/, '').trim();
    if (!text) return '';
    let truncated = false;
    const lines = text.split(/\r?\n/);
    if (lines.length > MAX_HANDOFF_LINES) { text = lines.slice(0, MAX_HANDOFF_LINES).join('\n'); truncated = true; }
    if (text.length > MAX_HANDOFF_CHARS) { text = text.slice(0, MAX_HANDOFF_CHARS); truncated = true; }
    return truncated ? `${text}\n...[truncated]` : text;
  } catch {
    return '';
  }
}

function main() {
  let input = {};
  try {
    const parsed = JSON.parse(readStdin());
    if (parsed && typeof parsed === 'object') input = parsed;
  } catch { input = {}; }

  const targetDir = input.cwd || (Array.isArray(input.workspacePaths) ? input.workspacePaths[0] : '') || '';
  if (!targetDir || !fs.existsSync(targetDir)) { process.stdout.write('{}\n'); return; }

  const gitContext = getGitContext(targetDir);
  const handoffText = getHandoffContext(targetDir);
  if (!gitContext && !handoffText) { process.stdout.write('{}\n'); return; }

  let message = '[SessionStart Context]';
  if (gitContext) {
    message += `\nGit: branch=${gitContext.branch} | HEAD=${gitContext.head} | dirty=${gitContext.dirty}`;
    if (gitContext.dirty > 0) message += '\n' + gitContext.shown.join('\n');
  }
  if (handoffText) message += `\n\n[HANDOFF.md]\n${handoffText}`;

  const output = { injectSteps: [{ systemMessage: { systemMessage: message } }] };
  process.stdout.write(JSON.stringify(output) + '\n');
}

try {
  main();
} catch {
  process.stdout.write('{}\n');
}
