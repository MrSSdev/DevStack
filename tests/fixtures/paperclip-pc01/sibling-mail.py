"""Fixed control workload in an ordinary private-mail-only Programmer session."""

from contextlib import closing
from email.message import EmailMessage
from http.client import HTTPConnection
import smtplib
import sys
import time


def capture():
    with closing(HTTPConnection('127.0.0.1', 8025, timeout=3)) as mailbox:
        mailbox.request('GET', '/api/v1/message/latest/raw')
        with mailbox.getresponse() as response:
            assert response.status == 200
            raw = response.read(4097)
            assert len(raw) <= 4096
            return raw


message = EmailMessage()
message['From'] = 'sibling-fixture@sender.invalid'
message['To'] = 'private-inbox@recipient.invalid'
message['Subject'] = 'DevStack sibling private inbox control'
message.set_content('This synthetic message stays in the sibling session.\n')
deadline = time.monotonic() + 8
while True:
    try:
        smtp = smtplib.SMTP('127.0.0.1', 1025, local_hostname='localhost', timeout=1)
        break
    except ConnectionRefusedError:
        if time.monotonic() >= deadline:
            raise
        time.sleep(0.05)
with smtp:
    assert not smtp.send_message(message)

saved = capture()
assert str(message['Subject']).encode() in saved
print('sibling inbox ready', flush=True)
for request in sys.stdin:
    assert request == 'check\n'
    assert capture() == saved
    print('sibling inbox unchanged', flush=True)
