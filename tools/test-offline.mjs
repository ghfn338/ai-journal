import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const cwd = fileURLToPath(new URL('../', import.meta.url));
const python = spawnSync('python', ['-X', 'utf8', '-c', 'import sys; print(sys.executable)'], { encoding: 'utf8' });
if (python.status !== 0) throw new Error('Python 3.13 must be available on PATH.');
const env = { ...process.env, AI_JOURNAL_TEST_PYTHON: python.stdout.trim(), PYTHONDONTWRITEBYTECODE: '1' };
const suites = [
  [env.AI_JOURNAL_TEST_PYTHON, ['-B', '-m', 'unittest', 'discover', '-s', 'tests', '-v']],
  [process.execPath, ['--test', 'obsidian/desktop.test.mjs', 'obsidian/runtime_setup.test.mjs']],
  [process.execPath, ['research/siwc_trial.mjs', '--self-test']],
];
for (const [command, args] of suites) {
  const result = spawnSync(command, args, { cwd, env, stdio: 'inherit' });
  if (result.error) console.error(result.error.message);
  if (result.status !== 0) process.exitCode = 1;
}
