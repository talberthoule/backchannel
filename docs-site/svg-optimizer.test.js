import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

// Exercise the transitive dependency used by Astro, including the CJS
// selector engine. This guards the scoped override during fresh CI resolves.
test('Astro SVG optimization matches child and attribute selectors', () => {
  const fromAstro = createRequire(import.meta.resolve('astro'));
  const { optimize } = fromAstro('svgo');
  const { data } = optimize(`<svg xmlns="http://www.w3.org/2000/svg">
    <style>g > .mark[data-kind='brand']{fill:#123456}.absent{stroke:blue}</style>
    <g><path class="mark" data-kind="brand" d="M0 0h7v4Z"/></g>
  </svg>`);
  assert.match(data, /fill[:=" ]+#123456/);
  assert.doesNotMatch(data, /absent|stroke:blue/);
});
