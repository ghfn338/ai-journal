import { isAbsolute } from 'node:path';

const bootstrap = 'import runpy,sys; sys.path.append(sys.argv.pop(1)); runpy.run_module(sys.argv.pop(1),run_name="__main__",alter_sys=True)';

export function moduleArgs(repository, module, ...args) {
  if (!isAbsolute(repository)) throw new Error('Expected the absolute AI Journal bundle directory');
  return ['-I', '-S', '-B', '-c', bootstrap, repository, module, ...args];
}
