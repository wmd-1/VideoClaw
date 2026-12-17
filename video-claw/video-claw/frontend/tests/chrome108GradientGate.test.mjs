import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { findGradientViolations } from '../scripts/check-chrome108.mjs';

const OLD_RULE = '.bg-gradient-to-r{--tw-gradient-position:to right in oklab;background-image:linear-gradient(var(--tw-gradient-stops))}';
const NEW_RULE = '.bg-gradient-to-r{--tw-gradient-position:to right}';

test('无插值覆盖的 Tailwind 渐变类会被门禁拦截', () => {
  const violations = findGradientViolations(OLD_RULE);
  assert.equal(violations.length, 1);
  assert.match(violations[0], /bg-gradient-to-r/);
});

test('覆盖规则位于渐变定义之后时通过', () => {
  assert.deepEqual(findGradientViolations(OLD_RULE + NEW_RULE), []);
});

test('覆盖规则位于渐变定义之前时仍拦截', () => {
  const violations = findGradientViolations(NEW_RULE + OLD_RULE);
  assert.equal(violations.length, 1);
  assert.match(violations[0], /bg-gradient-to-r/);
});

test('直接写在渐变值里的 in oklab 插值会被拦截', () => {
  const css = '.demo{background-image:linear-gradient(in oklab, red, blue)}';
  const violations = findGradientViolations(css);
  assert.equal(violations.length, 1);
  assert.match(violations[0], /直接使用/);
});

test('globals.css 覆盖全部 8 个方向的新旧渐变类', () => {
  const css = readFileSync(new URL('../app/globals.css', import.meta.url), 'utf-8');
  for (const suffix of ['t', 'tr', 'r', 'br', 'b', 'bl', 'l', 'tl']) {
    assert.match(css, new RegExp(`\\.bg-gradient-to-${suffix}[^}]*--tw-gradient-position`));
    assert.match(css, new RegExp(`\\.bg-linear-to-${suffix}[^}]*--tw-gradient-position`));
  }
});
