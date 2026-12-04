import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const configuration = await readFile(new URL('./wrangler.toml', import.meta.url), 'utf8');

test('deployment omits the email binding until a sender subdomain is onboarded', () => {
  // The checked-in deployment configuration is the contract under test.
  assert.doesNotMatch(configuration, /^\s*\[\[send_email\]\]/m);
});
