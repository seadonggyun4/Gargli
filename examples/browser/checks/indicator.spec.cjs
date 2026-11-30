const { test, expect } = require('playwright/test');
const { createHash } = require('node:crypto');
const { readFile } = require('node:fs/promises');
const path = require('node:path');

// Serve only this local target from memory. Hash the main document response
// received by the browser, including when an assertion subsequently fails.
async function openPreview(page) {
  const html = await readFile(path.join(__dirname, '../product/indicator.html'));
  const url = 'http://signal.invalid/indicator';
  await page.route('**/*', route => {
    if (route.request().url() === url && route.request().isNavigationRequest()) {
      return route.fulfill({ contentType: 'text/html', body: html });
    }
    return route.abort();
  });
  const response = await page.goto(url);
  return createHash('sha256').update(await response.body()).digest('hex');
}

async function attachState(page, info, targetHash) {
  const observed = await page.evaluate(() => ({
    screen: document.documentElement.dataset.screen,
    state: document.documentElement.dataset.state,
    viewport: { width: window.innerWidth, height: window.innerHeight },
  }));
  await info.attach('gargli-browser', {
    contentType: 'application/json',
    body: Buffer.from(JSON.stringify({ ...observed, target_sha256: targetHash })),
  });
}

test('idle control', async ({ page }, info) => {
  const targetHash = await openPreview(page);
  await attachState(page, info, targetHash);
  await expect(page.getByRole('button', { name: 'Show online signal' })).toBeVisible();
  await expect(page.getByRole('img')).toHaveCount(0);
});

test('online accessible signal', async ({ page }, info) => {
  const targetHash = await openPreview(page);
  await page.getByRole('button', { name: 'Show online signal' }).click();
  await attachState(page, info, targetHash);
  await expect(page.getByRole('img', { name: 'Online', exact: true })).toBeVisible();
  await expect(page.getByRole('button')).toHaveCount(0);
});

test('online appearance', async ({ page }, info) => {
  const targetHash = await openPreview(page);
  await page.getByRole('button', { name: 'Show online signal' }).click();
  await attachState(page, info, targetHash);
  await expect(page.getByRole('img')).toBeVisible();
  await info.attach('gargli-screenshot', {
    contentType: 'image/png',
    body: await page.screenshot({ animations: 'disabled', scale: 'css' }),
  });
});
