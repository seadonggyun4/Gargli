// Operator setup only. This renders the independent design and refuses to
// replace a baseline. The QA command never invokes this script.
const { chromium } = require('playwright');
const { readFile, writeFile } = require('node:fs/promises');
const path = require('node:path');

async function main() {
  const browser = await chromium.launch(process.argv[2] ? {executablePath: process.argv[2]} : {});
  try {
    const page = await browser.newPage({ viewport: { width: 160, height: 120 }, deviceScaleFactor: 1 });
    await page.setContent(await readFile(path.join(__dirname, 'reference.html'), 'utf8'));
    const png = await page.screenshot({ animations: 'disabled', scale: 'css' });
    await writeFile(path.join(__dirname, 'online.png'), png, { flag: 'wx' });
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
