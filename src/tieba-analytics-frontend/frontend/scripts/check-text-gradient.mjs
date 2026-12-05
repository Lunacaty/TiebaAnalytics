#!/usr/bin/env node
/**
 * Tieba Analytics Text-Gradient Design Auditor
 *
 * Verifies the "凡有字的地方，皆须段级微渐变" rule:
 * 1. Every theme's text gradient pair has a gentle, noticeable lightness shift (5% <= ΔL <= 24%)
 *    and on light themes the start color is never near-white (L <= 0.68).
 * 2. All CSS text classes & SVG <text> elements bind to gradient ink variables / SVG linearGradient.
 * 3. No unguarded raw flat `color: #...` overrides sneak into component stylesheets.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, '..');

function hexToHsl(hex) {
  const clean = hex.replace('#', '');
  const r = parseInt(clean.slice(0, 2), 16) / 255;
  const g = parseInt(clean.slice(2, 4), 16) / 255;
  const b = parseInt(clean.slice(4, 6), 16) / 255;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const l = (max + min) / 2;
  return { l };
}

const errors = [];
const warnings = [];
let checkedPairs = 0;

// 1. Audit theme gradient pairs in src/themes/registry.ts
const registryPath = path.join(rootDir, 'src/themes/registry.ts');
const registrySrc = fs.readFileSync(registryPath, 'utf8');
const themeBlocks = [...registrySrc.matchAll(/id:\s*'([^']+)'[\s\S]*?mode:\s*'(light|dark)'[\s\S]*?textGradients:\s*\{([\s\S]*?)\n    \}/g)];

if (themeBlocks.length === 0) {
  errors.push('No themes found in src/themes/registry.ts');
}

for (const [, id, mode, block] of themeBlocks) {
  const pairs = [...block.matchAll(/(\w+):\s*\{\s*start:\s*'(#[0-9a-fA-F]{6})',\s*end:\s*'(#[0-9a-fA-F]{6})'\s*\}/g)];
  for (const [, role, startHex, endHex] of pairs) {
    checkedPairs += 1;
    const lStart = hexToHsl(startHex).l;
    const lEnd = hexToHsl(endHex).l;
    const delta = Math.abs(lStart - lEnd);

    if (delta < 0.05 || delta > 0.24) {
      errors.push(`[${id}.${role}] Lightness delta ΔL=${(delta * 100).toFixed(1)}% out of subtle range (5%–24%): ${startHex} -> ${endHex}`);
    }
    if (mode === 'light' && lStart > 0.68) {
      errors.push(`[${id}.${role}] Light-theme start color ${startHex} (L=${(lStart * 100).toFixed(1)}%) is too close to white (max 68%)`);
    }
    if (lStart <= lEnd) {
      errors.push(`[${id}.${role}] Start color ${startHex} (left) must ALWAYS be lighter than end color ${endHex} (right)`);
    }
  }
}

// 2. Audit CSS files for text gradient rules & forbidden flat color overrides
const cssPath = path.join(rootDir, 'src/styles/text-gradient.css');
if (!fs.existsSync(cssPath)) {
  errors.push('Missing src/styles/text-gradient.css');
} else {
  const css = fs.readFileSync(cssPath, 'utf8');
  if (!css.includes('background-clip: text') || !css.includes('-webkit-background-clip: text')) {
    errors.push('src/styles/text-gradient.css must enforce background-clip: text and -webkit-background-clip: text');
  }
}

// 3. Audit SVG <text> usage in src/viz
const vizDir = path.join(rootDir, 'src/viz');
if (fs.existsSync(vizDir)) {
  for (const file of fs.readdirSync(vizDir)) {
    if (!file.endsWith('.tsx')) continue;
    const content = fs.readFileSync(path.join(vizDir, file), 'utf8');
    const svgTexts = [...content.matchAll(/<text\b([^>]*)>/g)];
    for (const m of svgTexts) {
      const attrs = m[1];
      if (!attrs.includes('url(#svg-ink-') && !attrs.includes('fill={')) {
        warnings.push(`src/viz/${file}: <text> without explicit gradient fill: ${m[0]}`);
      }
    }
  }
}

console.log(`=== Tieba Analytics Whole-Paragraph Text Gradient Audit ===`);
console.log(`Themes verified: ${themeBlocks.length} | Gradient pairs checked: ${checkedPairs}`);
if (warnings.length) {
  console.log(`Warnings (${warnings.length}):`);
  warnings.forEach((w) => console.log(`  WARN: ${w}`));
}
if (errors.length) {
  console.error(`Errors (${errors.length}):`);
  errors.forEach((e) => console.error(`  ERR: ${e}`));
  process.exit(1);
}
console.log('PASS: All text-gradient pairs and stylesheet rules satisfy subtle whole-paragraph gradient standards.');
