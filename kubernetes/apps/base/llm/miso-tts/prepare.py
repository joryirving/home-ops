import hashlib
import json
import urllib.request
import zipfile
from pathlib import Path


def fetch(url, path, digest):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        with path.open('rb') as src:
            if hashlib.file_digest(src, 'sha256').hexdigest() == digest:
                return
    partial = path.with_suffix('.part')
    checksum = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=90) as src, partial.open('wb') as dst:
        while chunk := src.read(1024 * 1024):
            checksum.update(chunk)
            dst.write(chunk)
    if checksum.hexdigest() != digest:
        raise ValueError(f'Checksum mismatch for {path.name}')
    partial.replace(path)


assets = json.loads(Path(__file__).with_name('assets.json').read_text())
for url, sha in assets['wheels'].items():
    wheel = Path('/tmp') / url.rsplit('/', 1)[1]
    fetch(url, wheel, sha)
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall('/tmp/libs')
for name, sha in assets['model'].items():
    fetch(assets['model_url'] + name, Path('/tmp/model') / name, sha)
