// Opens every page in a real browser. A script error, or a page that stays blank, fails the test.
// Usage: node tests/pages.js <base url> <book page> <a word in the book>   (needs playwright-core)
const { chromium } = require('playwright-core');
const [base, book, word] = process.argv.slice(2);
const PAGES = [['/', 'h1', 'Home'], ['/#books', 'h1', 'Books'], ['/nas-library/', 'h1', 'Book Store'],
  ['/nas-library/podcasts', 'h1', 'Podcast Store'], ['/nas-library/maps', 'h1', 'Map Store']];

(async () => {
  const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : { channel: 'chrome' });
  const open = async path => {
    const page = await browser.newPage(), errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(base + path, { waitUntil: 'domcontentloaded' });
    return [page, errors];
  };
  const finish = async (page, errors, what) => {
    await page.waitForTimeout(1500);
    if (errors.length) throw new Error(`${what}: ${errors.join(' | ')}`);
    await page.close(); console.log('✓', what);
  };
  for (const [path, sel, text] of PAGES) {
    const [page, errors] = await open(path);
    try {
      await page.locator(sel, { hasText: text }).first().waitFor({ timeout: 20000 });
      await page.locator('#side a.nav').first().waitFor({ timeout: 5000 });
    } catch (e) { throw new Error(`${text} (${path}) stayed blank. ${errors.join(' | ')}`); }
    if (text === 'Book Store') {
      await page.click('#pick'); await page.click('[data-add=folders]');
      await page.locator('.efs [data-do=toggle-watch]').waitFor({ timeout: 10000 });
    }
    if (text === 'Books') {
      await page.locator('.dots').first().click();
      await page.locator('.menu [data-act=zim]').waitFor({ timeout: 5000 });
    }
    await finish(page, errors, `${text} page loads`);
  }
  const [page, errors] = await open(book);
  await page.frameLocator('#frame').getByText(word).first().waitFor({ timeout: 20000 })
    .catch(() => { throw new Error(`the reader did not show the book. ${errors.join(' | ')}`); });
  await finish(page, errors, 'the reader shows the book');
  await browser.close();
})().catch(e => { console.error('✗', e.message); process.exit(1); });
