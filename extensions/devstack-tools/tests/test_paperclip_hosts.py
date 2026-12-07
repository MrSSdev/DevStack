"""The Tools hook recognizes a configured loopback vhost without live services."""
from pathlib import Path
import subprocess
import unittest

HELPER = Path(__file__).resolve().parents[1] / 'paperclip-hosts.sh'
VHOST = '''
server {
    listen 127.0.0.1:443 ssl;
    server_name paperclip.test;
    allow 127.0.0.1;
    deny all;
    location / {
        proxy_pass http://127.0.0.1:3100;
    }
}
'''


class PaperclipHostsTests(unittest.TestCase):
    def matches(self, config, domain='paperclip.test'):
        return subprocess.run(['bash', '-c', 'source "$1"; paperclip_loopback_vhost "$2"', 'test', str(HELPER), domain],
                              input=config, text=True, capture_output=True, timeout=5).returncode == 0

    def test_vhost_detection_does_not_depend_on_service_readiness(self):
        self.assertTrue(self.matches(VHOST))

    def test_missing_or_unexpected_vhost_is_not_registered(self):
        for config in ('', VHOST.replace('listen 127.0.0.1:443 ssl;', '# listen 127.0.0.1:443 ssl;'),
                       VHOST.replace('127.0.0.1:443', '0.0.0.0:443'),
                       VHOST.replace('paperclip.test', 'other.test'),
                       VHOST.replace('deny all;', ''),
                       VHOST.replace('http://127.0.0.1:3100', 'http://192.0.2.1:3100')):
            with self.subTest(config=config):
                self.assertFalse(self.matches(config))

    def test_only_the_two_paperclip_vhosts_are_configured(self):
        local = (HELPER.parent / 'examples/zz-paperclip.local.conf').read_text()
        self.assertTrue(self.matches(local, 'paperclip.local'))
        self.assertFalse(self.matches(local))
        self.assertFalse(self.matches(local.replace('paperclip.local', 'other.local'), 'other.local'))
