import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { render } from './formatting.js';

const cases = JSON.parse(await readFile(new URL('../tests/golden/watchdog.json', import.meta.url)));
for (const {name, intent, text, blocks} of cases) {
  test(`monitor copy parity: ${name}`, () => {
    assert.deepEqual(render(intent), {text, blocks});
  });
}
