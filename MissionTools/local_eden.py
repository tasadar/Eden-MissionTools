"""Per-process environment for Eden checkouts. No profile or global Git edits."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from diagnostics import report

from worktree_pool import ROOT, check, git


def checkout(path):
    repo = Path(path).resolve(strict=True)
    for name in ('Server', 'Launcher', 'Eden-MissionTools'):
        main = ROOT / name
        if repo == main:
            return repo
        if repo.parent == ROOT / 'Worktrees' / name:
            registered = git(main, 'worktree', 'list', '--porcelain')
            if any(Path(line[9:]) == repo for line in registered.splitlines() if line.startswith('worktree ')):
                return repo
    raise ValueError('Expected an Eden repository or its registered local checkout')


def test_env(root, artifacts, scratch):
    sdk = root / 'dotnet'
    home = artifacts / 'dotnet-home'
    for folder in (home, scratch):
        folder.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, DOTNET_ROOT=str(sdk), DOTNET_ROOT_X64=str(sdk),
               DOTNET_CLI_HOME=str(home), EDEN_TEST_TEMP_DIRECTORY=str(scratch),
               DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_NOLOGO='1')
    env['PATH'] = str(sdk) + os.pathsep + env['PATH']
    packages = Path.home() / '.nuget/packages'
    if packages.is_dir():
        env.setdefault('NUGET_PACKAGES', str(packages))
    return env


def main(args):
    check(len(args) >= 3, 'Local.ps1 git <repo> <args...> | test <worktree> <filter> [-Focused]')
    action, path, *options = args
    repo = checkout(path)
    if action == 'git':
        return subprocess.call(['git', '-c', 'safe.directory=' + repo.as_posix(), '-C', repo, *options])
    check(action == 'test' and repo.parent == ROOT / 'Worktrees/Server', 'Use test in your Server task checkout')
    check(len(options) == 1 or options[1:] == ['-Focused'], 'Expected filter and optional -Focused')
    artifacts = repo / 'artifacts/feature-tests'
    env = test_env(ROOT, artifacts, artifacts / 'tmp')
    old = set(artifacts.glob('results/*/tests.trx'))
    with tempfile.NamedTemporaryFile(dir=artifacts, prefix='test-', suffix='.log', delete=False) as log:
        code = subprocess.call(['pwsh', '-NoProfile', '-File', repo / 'tools/Test-Feature.ps1',
                                '-Filter', *options], env=env, cwd=repo, stdout=log, stderr=subprocess.STDOUT)
    results = set(artifacts.glob('results/*/tests.trx')) - old
    trx = results.pop() if len(results) == 1 else None
    import re
    exact = re.fullmatch(r'FullyQualifiedName=([\w.]+)', options[0])
    ok = report(log.name, trx, code, exact=exact[1] if exact else None)
    if not trx:
        print('Expected one new TRX in', artifacts / 'results')
    return code or int(not ok)


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
