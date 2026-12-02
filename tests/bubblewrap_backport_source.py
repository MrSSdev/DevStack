"""Fetch the pinned CI source through APT, using two independent Ubuntu indexes."""
import os
from pathlib import Path
import re
import subprocess
import sys


MIRRORS = ('https://archive.ubuntu.com/ubuntu', 'https://azure.archive.ubuntu.com/ubuntu')
KEYRING = '/usr/share/keyrings/ubuntu-archive-keyring.gpg'
TRANSPORT_ERROR = re.compile(
    r'(?:404|408|410|429|5[0-9]{2})\s|'
    r'(?:Connection (?:failed|refused|timed out)|Could not (?:connect to|resolve|wait for server fd)'
    r'|Unable to connect to|Temporary failure resolving)\b'
)


def unavailable(output, mirror, version):
    """Only retry recognized APT acquisition diagnostics. Mixed failures are fatal."""
    availability_error = False
    lines = output.splitlines()
    missing_release = False
    for index, line in enumerate(lines):
        if line.startswith('Err:'):
            detail = lines[index + 1].strip() if index + 1 < len(lines) else ''
            if not TRANSPORT_ERROR.match(detail):
                return False
            if line.endswith(' ' + mirror + ' tenacious Release') and detail.startswith(('404 ', '410 ')):
                missing_release = True
            continue
        if not line.startswith(('E: ', 'W: ', 'Error: ', 'Warning: ')):
            continue
        reason = line.split(': ', 1)[1]
        if reason in ('Some index files failed to download. They have been ignored, or old ones used instead.',
                      'Failed to fetch some archives.'):
            continue
        if missing_release and reason == f"The repository '{mirror} tenacious Release' does not have a Release file.":
            availability_error = True
            continue
        if reason in (f"Can not find version '{version}' of package 'bubblewrap'",
                      'Unable to find a source package for bubblewrap',
                      "You must put some 'deb-src' URIs in your sources.list"):
            availability_error = True
            continue
        prefix = 'Failed to fetch ' + mirror + '/'
        if reason.startswith(prefix):
            parts = reason[len(prefix):].split(maxsplit=1)
            if len(parts) == 2 and TRANSPORT_ERROR.match(parts[1]):
                availability_error = True
                continue
        return False
    return availability_error


def fetch(work, version):
    for index, mirror in enumerate(MIRRORS):
        attempt = work / ('archive-' + str(index))
        attempt.mkdir()
        for name in ('lists', 'cache', 'source'):
            (attempt / name).mkdir()
        listing = attempt / 'source.list'
        listing.write_text(f'deb-src [signed-by={KEYRING}] {mirror} tenacious main\n')
        apt = ['apt-get', '-o', 'Dir::Etc::sourcelist=' + str(listing),
               '-o', 'Dir::Etc::sourceparts=-', '-o', 'Dir::State::lists=' + str(attempt / 'lists'),
               '-o', 'Dir::Cache=' + str(attempt / 'cache'), '-o', 'Acquire::Retries=0',
               '-o', 'Acquire::https::Timeout=10', '-o', 'Acquire::AllowInsecureRepositories=false',
               '-o', 'Acquire::AllowDowngradeToInsecureRepositories=false',
               '-o', 'APT::Get::AllowUnauthenticated=false']
        for args in (['--error-on=any', 'update'],
                     ['source', '--download-only', '--only-source', 'bubblewrap=' + version]):
            result = subprocess.run(apt + args, cwd=attempt / 'source', env={**os.environ, 'LC_ALL': 'C'},
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=90)
            print(result.stdout, end='', flush=True)
            if result.returncode:
                if index + 1 == len(MIRRORS) or not unavailable(result.stdout, mirror, version):
                    result.check_returncode()
                print(f'Source unavailable from {mirror}. Trying the alternate Ubuntu archive.', flush=True)
                break
        else:
            (attempt / 'source').rename(work / 'source')
            return


if __name__ == '__main__':
    fetch(Path(sys.argv[1]), sys.argv[2])
