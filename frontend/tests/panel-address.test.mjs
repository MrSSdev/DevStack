import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')

test('DevStack’s sidebar and Environment settings display the same canonical browser origin', () => {
  const app = read('../src/App.tsx')
  assert.match(app, /const DEVSTACK_PANEL_ORIGIN = 'https:\/\/devstack\.local'/)
  assert.match(app, /Lokalnie · WSL2<\/div><div[^>]*>\{DEVSTACK_PANEL_ORIGIN\}/)
  assert.match(app, /<Info label="Panel" value=\{DEVSTACK_PANEL_ORIGIN\}\/>/)
  assert.doesNotMatch(app, /devstack\.test/)
  assert.match(app, /DevStack Hosts Event Sync/)
  assert.doesNotMatch(app, /windows\/sync-hosts\.ps1/)
})

test('supported browser-facing guides do not link to the retired panel origin', () => {
  for (const [path, destination] of [
    ['README.md', 'https://devstack.local'],
    ['docs/INSTALL-WINDOWS-WSL.md', 'https://devstack.local'],
    ['docs/FIRST-INSTALLATION-PACKAGE.md', 'https://devstack.local'],
    ['docs/UPGRADING.md', 'https://devstack.local'],
    ['docs/TROUBLESHOOTING.md', 'https://devstack.local'],
    ['docs/WINDOWS-CA.md', 'https://devstack.local'],
    ['docs/NOTIFICATIONS.md', 'https://devstack.local'],
    ['docs/LOCAL-MAIL.md', 'https://devstack.local/#/mail'],
    ['docs/EXTENSIONS.md', 'https://devstack.local/#/extensions/devstack-tools'],
    ['extensions/devstack-tools/README.md', 'https://devstack.local/#/extensions/devstack-tools'],
  ]) {
    const source = read('../../' + path)
    assert.ok(source.includes(destination), path)
    assert.doesNotMatch(source, /https:\/\/(devstack|paperclip)\.test\b/, path)
  }
})
