"""Package a committed COO+dsh tree without the ERP service's root deployment configuration."""
import argparse
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def package(revision, destination):
    """Export committed source only and use the COO configuration at the artifact root."""
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=ROOT)
    commit = git('rev-parse', '--verify', '--end-of-options', revision + '^{commit}').decode().strip()
    tree = git('rev-parse', commit + '^{tree}').decode().strip()
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=False)
    names = git('ls-tree', '-r', '--name-only', commit, '--', 'coo', 'dsh', '.dockerignore').decode().splitlines()
    for name in names:
        parts = Path(name).parts
        if any(p.startswith(('.env', '.sandbox')) or p in ('node_modules', '__pycache__', '.venv-dsh') for p in parts):
            raise ValueError('Private or generated source cannot enter a release: ' + name)
        path = (destination / name).resolve()
        path.relative_to(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(git('show', commit + ':' + name))
    (destination / 'railway.json').write_bytes((destination / 'coo/railway.json').read_bytes())
    config = json.loads((destination / 'railway.json').read_text(encoding='utf-8'))
    if config['build']['dockerfilePath'] != 'coo/Dockerfile' or (destination / 'backend').exists():
        raise ValueError('Release contains the wrong service configuration')
    manifest = {
        'source_commit': commit,
        'source_tree': tree,
        'distribution': 'coo-and-dsh-only',
        'packaged_at_ns': __import__('time').time_ns(),
    }
    (destination / 'dsh/release.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return {**manifest, 'artifact': str(destination), 'source_files': len(names)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision', help='Committed Git revision to release')
    parser.add_argument('destination', help='New, empty artifact directory')
    options = parser.parse_args()
    print(json.dumps(package(options.revision, options.destination)))
