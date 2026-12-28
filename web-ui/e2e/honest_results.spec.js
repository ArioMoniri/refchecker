import { test, expect } from '@playwright/test';

// A reference nobody checked must never look like a pass, and a row's actions
// must reach the reference in that row. The API is a small in-memory server
// that numbers references the way the real one does: from 1, with a gap where
// one was removed.

if (process.env.PW_CHANNEL) test.use({ channel: process.env.PW_CHANNEL });

const ref = (i, status) => ({ index: i, title: `Example study ${i}`, authors: ['Jane Roe'], year: 2020, status, errors: [], warnings: [] });

async function serve(page, checks) {
  const requests = [];
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    const json = (status, body) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (pathname === '/api/auth/providers') return json(200, { providers: [] });
    if (pathname === '/api/llm-configs') return json(200, []);
    if (pathname === '/api/health') return json(200, { status: 'ok' });
    if (pathname === '/api/check') return json(400, { detail: 'Enter an HTTP(S) paper URL or valid arXiv ID.' });
    if (pathname === '/api/history') return json(200, Object.values(checks).map(({ results: _r, ...rest }) => rest));
    const row = pathname.match(/^\/api\/history\/(\d+)\/references\/([^/]+)(\/[\w-]+)?$/);
    if (row) {
      requests.push(`${request.method()} ${decodeURIComponent(row[2])}${row[3] || ''}`);
      const check = checks[row[1]];
      if (request.method() === 'DELETE') {
        check.results = check.results.filter((r) => String(r.index) !== row[2]);
        check.total_refs = check.processed_refs = check.results.length;
        return json(200, { removed: true });
      }
      return json(502, { detail: 'Lookup failed: example outage' });
    }
    const one = pathname.match(/^\/api\/history\/(\d+)$/);
    if (one) return json(200, checks[one[1]]);
    return json(404, {});
  });
  await page.goto('/');
  return requests;
}
const open = (page, title) => page.getByRole('button', { name: title, exact: true }).first().click();
const verdicts = (page) => page.locator('.rc-ref-verdict').allTextContents();
const rowAction = (page, i, name) => page.locator('[data-reference-row]').nth(i).getByRole('button', { name, exact: true });

test('a stopped or failed run shows unfinished references as not checked', async ({ page }) => {
  const results = [ref(1, 'verified'), ref(2, 'checking'), ref(3, 'pending'), ref(4, 'cancelled')];
  await serve(page, {
    1: { id: 1, paper_title: 'Stopped run', status: 'cancelled', total_refs: 4, processed_refs: 1, results },
    2: { id: 2, paper_title: 'Failed run', status: 'error', total_refs: 4, processed_refs: 1, results },
  });
  for (const [title, notice] of [['Stopped run', /stopped early/], ['Failed run', /failed before it finished/]]) {
    await open(page, title);
    await expect(page.getByRole('region', { name: 'Summary' })).toContainText(notice);
    expect(await verdicts(page)).toEqual(['Verified', 'Not checked', 'Not checked', 'Not checked']);
    await expect(page.getByRole('region', { name: 'Summary' })).not.toContainText('Citation health');
  }
});

test('Remove takes the reference in that row, also after a reload', async ({ page }) => {
  const checks = {
    1: { id: 1, paper_title: 'Finished run', status: 'completed', total_refs: 30, processed_refs: 30, results: Array.from({ length: 30 }, (_, i) => ref(i + 1, 'verified')) },
  };
  const requests = await serve(page, checks);
  await open(page, 'Finished run');
  await rowAction(page, 19, 'Remove').click();
  await expect(page.locator('[data-reference-row]')).toHaveCount(29);
  await rowAction(page, 19, 'Remove').click();
  await expect(page.locator('[data-reference-row]')).toHaveCount(28);
  expect(requests).toEqual(['DELETE 20', 'DELETE 21']);
  // The page stays where the reader was working.
  expect(await page.getByRole('main').evaluate((el) => el.scrollTop)).toBeGreaterThan(300);

  await page.reload();
  await open(page, 'Finished run');
  await expect(page.locator('.rc-ref-title')).toHaveCount(28);
  const titles = await page.locator('.rc-ref-title').allTextContents();
  expect(titles.slice(18, 20)).toEqual(['Example study 19', 'Example study 22']);
});

test('a failed row action says so where it was clicked', async ({ page }) => {
  await serve(page, {
    1: { id: 1, paper_title: 'Finished run', status: 'completed', total_refs: 12, processed_refs: 12, results: Array.from({ length: 12 }, (_, i) => ref(i + 1, 'verified')) },
  });
  await open(page, 'Finished run');
  await rowAction(page, 9, 'Suggest alternative').click();
  const alert = page.locator('[data-reference-row]').nth(9).getByRole('alert');
  await expect(alert).toContainText('Lookup failed: example outage');
  await expect(alert).toBeInViewport();
});

test('input the server refuses keeps the form and says why', async ({ page }) => {
  await serve(page, {});
  const field = page.getByRole('textbox', { name: 'URL or ArXiv ID' });
  await field.fill('hello world');
  await field.press('Enter');
  await expect(page.getByRole('alert')).toContainText('Enter an HTTP(S) paper URL');
  await expect(field).toHaveValue('hello world');
  await expect(field).toBeFocused();
});

test('nothing sticks out of a 320 px wide window', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await serve(page, { 1: { id: 1, paper_title: 'Finished run', status: 'completed', total_refs: 1, processed_refs: 1, results: [ref(1, 'verified')] } });
  await page.getByRole('button', { name: 'Open menu' }).click();
  await page.getByRole('button', { name: 'Finished run', exact: true }).filter({ visible: true }).click();
  await expect(page.getByRole('region', { name: 'Summary' })).toBeVisible();
  const out = await page.evaluate(() => ({
    main: document.querySelector('main').scrollWidth - document.querySelector('main').clientWidth,
    header: [...document.querySelectorAll('header button')].filter((b) => !b.closest('.rc-seg') && b.getBoundingClientRect().right > window.innerWidth).length,
  }));
  expect(out).toEqual({ main: 0, header: 0 });
});
