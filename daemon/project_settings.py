"""Synchronize project files as their developer. Never import project code."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import tempfile

GUIDE = 'DEVSTACK-MAIL.md'
TEMPLATE = Path(__file__).with_name('devstack-mail.md')
LINK = (b'<!-- devstack:mail -->\n'
        b'Local test email: see [DevStack Mail](DEVSTACK-MAIL.md).\n'
        b'<!-- /devstack:mail -->\n')
LIMIT = 1024 * 1024


def read(name):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, None
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_size > LIMIT):
            raise ValueError('Unsafe file')
        data = stream.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError('Large file')
        return data, info


def replace(name, previous, content, mode=0o600):
    old, info = previous
    if old == content:
        return
    with tempfile.NamedTemporaryFile(dir='.', delete=False) as out:
        tmp = Path(out.name)
        try:
            if content is not None:
                out.write(content)
                out.flush()
                os.fchmod(out.fileno(), mode)
                os.fsync(out.fileno())
            if old is None:
                os.link(tmp, name)  # Atomic no-replace for newly managed files.
                return
            current, check = read(name)
            if current != old or not os.path.samestat(info, check):
                raise ValueError('File changed during update')
            if content is None:
                os.unlink(name)
            else:
                os.replace(tmp, name)
        finally:
            tmp.unlink(missing_ok=True)


def sync_docs(enabled, template):
    guide = read(GUIDE)
    if guide[0] is not None:
        header, _, body = guide[0].partition(b'\n')
        if header != signature(body):
            raise ValueError('User guide')
    agents = read('AGENTS.md')
    text = agents[0] or b''
    link = LINK
    joined = b'\n' + LINK.replace(b'devstack:mail -->', b'devstack:mail nl -->', 1)
    empty_file = LINK.replace(b'devstack:mail -->', b'devstack:mail empty -->', 1)
    if joined in text:
        link = joined
    elif empty_file in text or agents[0] == b'':
        link = empty_file
    if b'devstack:mail' in text and (text.count(link) != 1 or text.count(b'devstack:mail') != 2):
        raise ValueError('User instructions')
    if enabled:
        replace(GUIDE, guide, signature(template) + b'\n' + template)
        if link not in text and GUIDE.encode() not in text:
            # Keep the original file byte-for-byte, including the last newline.
            prefix = b'' if not text or text.endswith(b'\n') else b'\n'
            block = link if not prefix else LINK.replace(b'devstack:mail -->', b'devstack:mail nl -->', 1)
            replace('AGENTS.md', agents, text + prefix + block,
                    stat.S_IMODE(agents[1].st_mode) & 0o777 if agents[1] else 0o600)
    else:
        if link in text:
            remaining = text.replace(link, b'', 1)
            replace('AGENTS.md', agents, remaining if remaining or link == empty_file else None, stat.S_IMODE(agents[1].st_mode) & 0o777)
        replace(GUIDE, guide, None)


def signature(body):
    return b'<!-- DevStack Mail sha256=' + hashlib.sha256(body).hexdigest().encode() + b' -->'


def protect_env():
    previous = read('.gitignore')
    rules = previous[0] or b''
    if not any(line.strip() in (b'.env', b'/.env') for line in rules.splitlines()):
        if rules and not rules.endswith(b'\n'):
            rules += b'\n'
        mode = stat.S_IMODE(previous[1].st_mode) if previous[1] else 0o600
        replace('.gitignore', previous, rules + b'/.env\n', mode & 0o777)


def environment(settings):
    previous = read('.env')
    original = (previous[0] or b'').decode('utf-8')
    # Treat a multiline or otherwise ambiguous dotenv file as user-managed.
    for line in original.splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            match = re.fullmatch(r'\s*(?:export\s+)?[\w.]+\s*=\s*(.*)', line)
            if not match or (match[1].startswith(('"', "'")) and
                             not re.fullmatch(r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*(?:#.*)?""", match[1])):
                raise ValueError('Ambiguous environment')
    values = {}
    slug = settings['slug']
    domain = settings['domain']
    if settings.get('initial'):
        if not re.search(r'(?m)^\s*REDIS_PREFIX\s*=', original):
            values['REDIS_PREFIX'] = slug + ':'
        if not re.search(r'(?m)^\s*CACHE_PREFIX\s*=', original):
            values['CACHE_PREFIX'] = slug + ':cache:'
        if 'database' in settings:
            name, user, password = settings['database']
            values.update(DB_CONNECTION='mariadb', DB_HOST='127.0.0.1', DB_PORT='3306',
                          DB_DATABASE=name, DB_USERNAME=user, DB_PASSWORD=password,
                          DB_SOCKET='null', DB_URL='null', DATABASE_URL='null')
    if settings['enabled']:
        for field in ('MAIL_URL', 'MAIL_USERNAME', 'MAIL_PASSWORD'):
            for value in re.findall(r'(?m)^\s*(?:export\s+)?' + field + r'\s*=([^\r\n]*)', original):
                if value.strip() not in ('', 'null', '""', "''"):
                    raise ValueError('Existing mail credentials')
        values.update(MAIL_MAILER='smtp', MAIL_SCHEME='null', MAIL_URL='null',
                      MAIL_HOST='127.0.0.1', MAIL_PORT='1025', MAIL_USERNAME='null',
                      MAIL_PASSWORD='null', MAIL_ENCRYPTION='null', MAIL_FROM_ADDRESS='hello@' + domain)
    elif not settings.get('initial') and re.search(r'(?m)^MAIL_HOST=127\.0\.0\.1\r?$', original) and re.search(
            r'(?m)^MAIL_PORT=1025\r?$', original):
        values.update(MAIL_MAILER='log')
    if not values:
        return
    changed = original
    for key, value in values.items():
        pattern = r'(?m)^[ \t]*(?:export[ \t]+)?' + key + r'[ \t]*=([^\r\n]*)'
        matches = re.findall(pattern, original)
        if len(matches) > 1 or any(v.strip().startswith(('"', "'")) and not v.strip().endswith(v.strip()[0]) for v in matches):
            raise ValueError('Ambiguous environment')
        if matches:
            changed = re.sub(pattern, lambda _: key + '=' + value, changed)
        else:
            if changed and not changed.endswith('\n'):
                changed += '\n'
            changed += key + '=' + value + '\n'
    protect_env()
    replace('.env', previous, changed.encode())


def main():
    if os.geteuid() == 0:
        raise SystemExit(1)
    settings = json.load(sys.stdin)
    slug = settings['slug']
    if not re.fullmatch('[a-z][a-z0-9-]{1,39}', slug):
        raise SystemExit(1)
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    os.chdir(home)
    for name in ('projects', slug):
        fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(fd).st_uid != os.geteuid():
                raise SystemExit(1)
            os.fchdir(fd)
        finally:
            os.close(fd)
    if not settings.get('docs_only'):
        environment(settings)
    if settings['enabled'] or not settings.get('initial'):
        try:
            sync_docs(settings['enabled'], TEMPLATE.read_bytes())
        except (OSError, ValueError):
            raise SystemExit(3)


if __name__ == '__main__':
    main()
