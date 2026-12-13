const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');

test('normalizeServerUrl accepts MagicDNS and localhost host:port without explicit scheme', async () => {
  const mod = await import(path.join(ROOT, 'apps', 'mobile', 'src', 'offlineLogic.ts'));
  const magic = mod.normalizeServerUrl('my-mac.tailnet.ts.net:1543');
  assert.equal(magic.ok, true, `Expected my-mac.tailnet.ts.net:1543 to normalize, got: ${JSON.stringify(magic)}`);
  assert.equal(magic.url, 'http://my-mac.tailnet.ts.net:1543');
  assert.equal(magic.isTailscale, true);

  const local = mod.normalizeServerUrl('localhost:1543/');
  assert.equal(local.ok, true, `Expected localhost:1543/ to normalize, got: ${JSON.stringify(local)}`);
  assert.equal(local.url, 'http://localhost:1543');

  // Non-HTTP schemes must still be rejected
  assert.equal(mod.normalizeServerUrl('javascript:alert(1)').ok, false);
  assert.equal(mod.normalizeServerUrl('ftp://my-mac.tailnet.ts.net:21').ok, false);
});

test('workbench.js memory/MCP delete buttons do not interpolate raw keys into single-quoted onclick JS', () => {
  const src = fs.readFileSync(path.join(ROOT, 'flightclaw', 'ui', 'js', 'workbench.js'), 'utf8');
  assert.equal(
    /onclick="Workbench\.(?:deleteAssistantMemory|testMcpServer|deleteMcpServer)\([^"]*\$\{esc\(/.test(src),
    false,
    'workbench.js must not interpolate esc(...) inside single-quoted JS string inside onclick="..." (HTML entity &#39; decodes before JS parsing, allowing XSS)'
  );
});

test('stays.js escapes prop.deep_link in href attributes', () => {
  const src = fs.readFileSync(path.join(ROOT, 'flightclaw', 'ui', 'js', 'stays.js'), 'utf8');
  assert.equal(
    /href="\$\{prop\.deep_link\}"/.test(src),
    false,
    'stays.js must escape prop.deep_link with escapeHtml(...) inside href="..."'
  );
});

test('itinRegenerateDayPreview does not pass raw HTML tags to textContent-based confirmModal', () => {
  const notifSrc = fs.readFileSync(path.join(ROOT, 'flightclaw', 'ui', 'js', 'notifications.js'), 'utf8');
  const itinSrc = fs.readFileSync(path.join(ROOT, 'flightclaw', 'ui', 'js', 'itinerary.js'), 'utf8');
  const usesTextContent = /function confirmModal[\s\S]*?body\.textContent\s*=/.test(notifSrc);
  const fnMatch = itinSrc.match(/async function itinRegenerateDayPreview[\s\S]*?\n\}/);
  assert.ok(fnMatch, 'itinRegenerateDayPreview not found');
  if (usesTextContent && /confirmModal\s*\(/.test(fnMatch[0])) {
    assert.equal(
      /<p>|<b>/.test(fnMatch[0]),
      false,
      'itinRegenerateDayPreview passes HTML tags to confirmModal, which renders via textContent'
    );
  }
});
