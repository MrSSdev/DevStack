"""Windows-owned llama.cpp launchers. The panel never supplies paths, files or commands."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat

from project_isolation_preflight import REGISTRY, read_control_json

ROOT = Path('/mnt/c/AI')
CATALOG = REGISTRY.with_name('llama-launchers.json')
MAX_ITEMS = 32
MAX_SCRIPT = 65536
KEY = re.compile(r'[a-f0-9]{64}')
STEM = r'[A-Za-z0-9][A-Za-z0-9 _.-]{0,117}'
ENTRY = re.compile(STEM + r'\.cmd', re.I)
TARGET = re.compile(r'(?i)-file\s+"?%~dp0(?:(\.\.\\configs\\))?(' + STEM + r'\.ps1)"?(?:\s|$)')
MODEL = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._+ -]{0,159}')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def model_id(model):
    # Normalize only the legacy Windows GGUF path, never a namespaced alias.
    if re.fullmatch(r'(?i)[a-z]:[\\/].+\.gguf', model):
        return model.replace('\\', '/').rsplit('/', 1)[-1]
    return model


def model_key(model):
    return sha(model_id(model).encode())


def read_script(folder, name):
    if ROOT.is_symlink() or (ROOT / folder).is_symlink():
        raise ValueError('Niedozwolony katalog launchera.')
    fd = os.open(ROOT / folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_SCRIPT:
            raise ValueError('Nieprawidłowy plik launchera.')
        data = stream.read(MAX_SCRIPT + 1)
    if len(data) != info.st_size or b'\0' in data:
        raise ValueError('Nieprawidłowy format launchera.')
    return sha(data), data.decode('utf-8-sig', errors='replace')


def suggest(script):
    # Literal metadata only. Never invoke PowerShell to discover a model.
    for pattern in (r"""(?im)^\s*\$modelId\s*=\s*['"]([^'"\r\n]+)['"]""",
                    r"""(?i)(?:--alias|-a)['"]?[\s,]+['"]?([a-z0-9._+-]+)""",
                    r"""(?im)^\s*\$model\s*=[^\r\n]*?['"\\/]([^'"\\/\r\n]+\.gguf)['"]"""):
        match = re.search(pattern, script)
        if match and MODEL.fullmatch(match[1]):
            return match[1]
    match = re.search(r"""(?i)(?<!\S)(?:--model|-m)(?:\s+|=)(?:"([^"\r\n]+)"|'([^'\r\n]+)'|(\S+))""", script)
    if match:
        name = next(v for v in match.groups() if v).replace('\\', '/').rsplit('/', 1)[-1]
        if name.lower().endswith('.gguf') and MODEL.fullmatch(name):
            return name
    return ''


def inspect_entry(name):
    if not isinstance(name, str) or not ENTRY.fullmatch(name):
        raise ValueError('Nieprawidłowa nazwa pliku CMD.')
    digest, text = read_script('launcher', name)
    targets = TARGET.findall(text)
    parts = dict(entry=name, sha=digest, script='', scriptSha='')
    if re.search(r'(?i)\bpwsh(?:\.exe)?\b', text):
        raise ValueError('Wymagany Windows PowerShell.')
    if (len(targets) == 1 and len(re.findall(r'(?i)-file\s+', text)) == 1
            and re.search(r'(?i)\bpowershell(?:\.exe)?"?\s+[^\r\n]*-file\s+', text)):
        folder = 'configs' if targets[0][0] else 'launcher'
        child = targets[0][1]
        parts['script'] = folder + '\\' + child
        parts['scriptSha'], text = read_script(folder, child)
    elif targets or re.search(r'(?i)\b(?:powershell|pwsh)(?:\.exe)?\b', text):
        raise ValueError('Nieobsługiwane wywołanie PowerShell.')
    elif not re.search(r'(?im)^[ \t]*@?"?(?:C:\\AI\\llama\.cpp\\|%~dp0\.\.\\llama\.cpp\\)llama-server\.exe"?(?:\s|$)', text):
        raise ValueError('Nieobsługiwane wywołanie llama-server.exe.')
    if 'llama-server.exe' not in text.lower():
        raise ValueError('Nie znaleziono llama-server.exe.')
    revision = sha(json.dumps(parts, sort_keys=True).encode())
    model = suggest(text)
    return dict(**parts, revision=revision, model=model, name=(model.removesuffix('.gguf') or Path(name).stem)[:80])


def candidates():
    result = []
    try:
        if ROOT.is_symlink() or (ROOT / 'launcher').is_symlink():
            return []
        for name in sorted(os.listdir(ROOT / 'launcher'))[:256]:
            if not ENTRY.fullmatch(name):
                continue
            try:
                result.append(inspect_entry(name))
            except (OSError, ValueError):
                continue
            if len(result) >= 64:
                break
    except OSError:
        return []
    return result


def display_name(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.isprintable():
        raise ValueError('Podaj nazwę modelu do 80 znaków.')
    return name.strip()


def saved():
    rows = read_control_json(CATALOG, confidential=True, missing_ok=True)
    if not isinstance(rows, dict) or len(rows) > MAX_ITEMS:
        raise ValueError('Uszkodzony katalog launcherów.')
    for key, row in rows.items():
        if (not KEY.fullmatch(key) or not isinstance(row, dict)
                or set(row) != {'entry', 'name', 'model', 'revision'}
                or not all(isinstance(v, str) for v in row.values())
                or not ENTRY.fullmatch(row['entry']) or not KEY.fullmatch(row['revision'])
                or not MODEL.fullmatch(row['model']) or display_name(row['name']) != row['name']):
            raise ValueError('Uszkodzony wpis launchera.')
    return rows


def inventory():
    entries = candidates()
    found = {c['revision'] for c in entries}
    return dict(launchers=[dict(id=k, **r, valid=r['revision'] in found) for k, r in saved().items()],
                candidates=[{k: row[k] for k in ('entry', 'name', 'model', 'revision', 'sha', 'script')} for row in entries])


def resolve(key):
    if isinstance(key, str) and KEY.fullmatch(key):
        row = saved().get(key)
        if row:
            try:
                entry = inspect_entry(row['entry'])
                if entry['revision'] == row['revision']:
                    return dict(entry, **row)
            except (OSError, ValueError):
                pass
    raise ValueError('Launcher zniknął lub został zmieniony. Sprawdź pliki i dodaj go ponownie.')


def change(data):
    # The caller holds qwen_lock across the read, validation and atomic replacement.
    from project_executor_sessions import replace_private, encoded
    rows = saved()
    if data.get('action') == 'remove' and set(data) == {'action', 'id'} and isinstance(data['id'], str):
        if not rows.pop(data['id'], None):
            raise ValueError('Wpis już nie istnieje.')
        result = dict(state='removed')
    elif data.get('action') == 'add' and set(data) == {'action', 'revision', 'name', 'model'}:
        entry = next((r for r in candidates() if r['revision'] == data['revision']), None)
        if not entry or len(rows) >= MAX_ITEMS:
            raise ValueError('Odśwież launchery i sprawdź limit 32 wpisów.')
        name, model = display_name(data['name']), data['model']
        if not isinstance(model, str) or not MODEL.fullmatch(model) or model.strip() != model:
            raise ValueError('Sprawdź identyfikator modelu llama.cpp.')
        if any(row['entry'].casefold() == entry['entry'].casefold() or row['name'].casefold() == name.casefold()
               for row in rows.values()):
            raise ValueError('Ta nazwa lub plik jest już na liście.')
        key = secrets.token_hex(32)
        rows[key] = dict(name=name, model=model, entry=entry['entry'], revision=entry['revision'])
        result = dict(state='added', id=key)
    else:
        raise ValueError('Nieprawidłowa operacja launchera.')
    replace_private(CATALOG, encoded(rows))
    return result


def start_operation(key):
    entry = resolve(key)
    proof = {k: entry[k] for k in ('entry', 'sha', 'script', 'scriptSha')}
    # Only a base64 argument constructed from verified files reaches the fixed helper.
    return "Start-DevStackLlama '" + base64.b64encode(json.dumps(proof).encode()).decode('ascii') + "'"
