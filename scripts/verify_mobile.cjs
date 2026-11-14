// Start .venv/bin/python -m tests.browser_server first. Requires Playwright.
// Run: node scripts/verify_mobile.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { chromium } = require('playwright');

const base = 'http://127.0.0.1:8765';
const output = 'output/mobile-verification';
const ids = ['datePicker', 'syncButton', 'searchInput',
  'excelDownloadLink', 'pdfDownloadLink', 'archiveButton'];
const viewports = [[360, 800], [375, 667], [390, 844], [768, 1024], [1280, 800]];

async function geometry(page) {
  return page.evaluate(ids => {
    const rect = el => {
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom,
        width: r.width, height: r.height };
    };
    return {
      width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
      controls: ids.map(id => {
        const el = document.getElementById(id);
        return { id, ...rect(el), fontSize: getComputedStyle(el).fontSize,
          visible: el.checkVisibility() };
      }),
      label: rect(document.querySelector('.controls label')),
      toolbar: rect(document.querySelector('.controls')),
      table: { width: document.querySelector('.table-wrapper').clientWidth,
        scrollWidth: document.querySelector('.table-wrapper').scrollWidth },
    };
  }, ids);
}

function checkLayout(g, width, height) {
  assert.equal(g.width, width);
  assert.ok(g.scrollWidth <= width, 'page must not overflow horizontally');
  for (const c of g.controls) {
    assert.ok(c.visible && c.width > 0, `${c.id} visible`);
    assert.ok(c.left >= 0 && c.right <= width, `${c.id} horizontal bounds`);
    assert.ok(c.top >= 0 && c.bottom <= height, `${c.id} vertical bounds`);
    assert.ok(c.height >= (width <= 640 ? 40 : 34), `${c.id} touch size`);
    for (const other of g.controls.filter(o => o.id !== c.id)) {
      assert.ok(c.right <= other.left || c.left >= other.right ||
        c.bottom <= other.top || c.top >= other.bottom, `${c.id}/${other.id} overlap`);
    }
  }
  const byId = Object.fromEntries(g.controls.map(c => [c.id, c]));
  if (width <= 640) {
    for (const id of ['datePicker', 'searchInput']) assert.equal(byId[id].fontSize, '16px');
    assert.ok(g.label.right <= byId.datePicker.left);
    assert.ok(g.label.top >= byId.datePicker.top && g.label.bottom <= byId.datePicker.bottom);
    for (const id of ['syncButton', 'searchInput', 'archiveButton']) {
      assert.ok(Math.abs(byId[id].width - g.toolbar.width) < 1, `${id} full width`);
    }
    for (const [a, b] of [['excelDownloadLink', 'pdfDownloadLink']]) {
      assert.equal(byId[a].top, byId[b].top);
      assert.ok(Math.abs(byId[a].width - byId[b].width) < 1, 'equal columns');
    }
    assert.ok(g.table.scrollWidth > g.table.width, 'table has horizontal scrolling');
  } else if (width === 1280) {
    assert.equal(new Set(g.controls.map(c => c.top)).size, 1, 'desktop single row');
  } else {
    assert.ok(new Set(g.controls.map(c => c.top)).size > 1, 'tablet wraps');
  }
}

async function verify(page, width, height) {
  const mobile = width <= 640;
  const activate = selector => mobile ? page.locator(selector).tap() : page.locator(selector).click();
  await page.goto(`${base}/?date=2026-11-13`);
  await page.waitForFunction(() => document.querySelector('#rowCount').textContent === '2');
  const initial = await geometry(page);
  checkLayout(initial, width, height);
  await page.screenshot({ path: `${output}/${width}x${height}-slate.png`, fullPage: true });

  // Ordinary sync retains the current table throughout the pending request.
  assert.equal(await page.locator('#refreshButton').count(), 0);
  const syncResponse = page.waitForResponse(r => r.url().endsWith('/api/sync-scores?date=2026-11-13') &&
    r.request().method() === 'POST');
  await activate('#syncButton');
  assert.equal(await page.locator('#syncButton').isDisabled(), true);
  assert.equal(await page.locator('#chartBody tr').count(), 2);
  assert.ok(await page.locator('#chartBody').isVisible());
  assert.equal((await syncResponse).status(), 200);
  await page.waitForFunction(() => !document.querySelector('#syncButton').disabled);
  assert.equal(await page.locator('#requestStatus').textContent(), 'Scores synced.');
  assert.equal(await page.locator('#rowCount').textContent(), '2');

  await activate('#searchInput');
  await page.keyboard.type('uconn');
  assert.equal(await page.locator('#rowCount').textContent(), '1');
  assert.match(await page.locator('#chartBody').textContent(), /UConn/);
  await page.locator('#searchInput').fill('no-such-team');
  assert.equal(await page.locator('#rowCount').textContent(), '0');
  assert.match(await page.locator('#chartBody').textContent(), /No matchups/);
  assert.ok((await geometry(page)).scrollWidth <= width);
  await page.locator('#searchInput').fill('');
  await activate('#chartTable th:first-child');
  assert.deepEqual(await page.locator('#chartBody tr td:first-child').allTextContents(), ['Duke', 'UConn']);
  await activate('#chartTable th:first-child');
  assert.deepEqual(await page.locator('#chartBody tr td:first-child').allTextContents(), ['UConn', 'Duke']);

  if (mobile) {
    // Real touch gestures move the table's scroll container, not the document.
    const cdp = await page.context().newCDPSession(page);
    const box = await page.locator('.table-wrapper').boundingBox();
    const x = box.x + box.width - 15, y = box.y + 20;
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
    for (let dx = 20; dx <= 180; dx += 20) {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x - dx, y }] });
    }
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await page.waitForFunction(() => document.querySelector('.table-wrapper').scrollLeft > 0);
    assert.equal(await page.evaluate(() => window.scrollX), 0);
    await cdp.detach();
  }
  await activate('#chartTable th:nth-child(6)');
  const numeric = await page.locator('#chartBody tr td:nth-child(6)').allTextContents();
  assert.deepEqual(numeric.map(Number), [33.3, 33.4]);
  await page.locator('.table-wrapper').evaluate(el => { el.scrollLeft = 0; });
  await page.evaluate(() => window.scrollTo(0, 0));

  const open = async () => {
    await activate('#archiveButton');
    await page.waitForFunction(() => document.querySelector('#archivePanel').open &&
      document.querySelectorAll('.analysis-grid table').length === 3);
  };
  await open();
  const modal = await page.locator('#archivePanel').evaluate(dialog => {
    const r = dialog.getBoundingClientRect();
    const grid = dialog.querySelector('.analysis-grid').getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom,
      width: dialog.clientWidth, scrollWidth: dialog.scrollWidth, gridWidth: grid.width,
      tables: [...dialog.querySelectorAll('.analysis-grid table')].map(t => {
        const b = t.getBoundingClientRect();
        return { left: b.left, right: b.right, width: b.width, top: b.top, bottom: b.bottom,
          clientWidth: t.clientWidth, scrollWidth: t.scrollWidth };
      }) };
  });
  assert.ok(modal.left >= 0 && modal.right <= width && modal.top >= 0 && modal.bottom <= height);
  assert.ok(modal.scrollWidth <= modal.width, 'dialog has no horizontal overflow');
  assert.equal(modal.tables.length, 3);
  if (mobile) for (const [i, table] of modal.tables.entries()) {
    assert.ok(Math.abs(table.width - modal.gridWidth) < 1, 'analysis table full width');
    assert.ok(table.left >= modal.left && table.right <= modal.right);
    assert.ok(table.scrollWidth <= table.clientWidth, 'analysis table content fits');
    if (i) assert.ok(table.top >= modal.tables[i - 1].bottom + 11, 'tables stack');
    await page.locator('.analysis-grid table').nth(i).scrollIntoViewIfNeeded();
    assert.ok(await page.locator('.analysis-grid table').nth(i).isVisible());
  }
  await page.locator('#archivePanel').evaluate(el => { el.scrollTop = 0; });
  await page.screenshot({ path: `${output}/${width}x${height}-archive.png`, fullPage: true });
  await activate('#archiveModalTitle');
  assert.ok(await page.locator('#archivePanel').evaluate(el => el.open), 'content click stays open');
  await activate('#closeArchiveButton');
  assert.equal(await page.locator('#archivePanel').evaluate(el => el.open), false);
  assert.equal(await page.evaluate(() => document.activeElement.id), 'archiveButton');
  await open();
  if (mobile) await page.touchscreen.tap(2, 2); else await page.mouse.click(2, 2);
  assert.equal(await page.locator('#archivePanel').evaluate(el => el.open), false);
  await open();
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('#archivePanel').evaluate(el => el.open), false);
  await open();
  const response = page.waitForResponse(r => r.url().endsWith('/api/sync-scores?date=2026-11-12') && r.request().method() === 'POST');
  const date = page.locator('.archive-dates button').filter({ hasText: '2026-11-12' });
  if (mobile) await date.tap(); else await date.click();
  assert.equal(await page.locator('#archivePanel').evaluate(el => el.open), false);
  assert.equal(await page.locator('#datePicker').inputValue(), '2026-11-12');
  assert.match(await page.locator('#chartBody').textContent(), /Loading selected slate/);
  assert.equal((await response).status(), 200);
  await page.waitForFunction(() => document.querySelector('#requestStatus').textContent === 'Scores synced.');
  assert.equal(await page.locator('#rowCount').textContent(), '1');
  assert.match(await page.locator('#dailyRecord').textContent(), /1-0-0/);
  assert.match(await page.locator('#chartBody').textContent(), /Final 71-74/);
  for (const id of ['excelDownloadLink', 'pdfDownloadLink']) {
    assert.ok((await page.locator(`#${id}`).getAttribute('href')).endsWith('date=2026-11-12'));
  }
  checkLayout(await geometry(page), width, height);
  return { viewport: `${width}x${height}`, initial, modal, result: 'PASS' };
}

async function verifyChronologicalTimes(page) {
  await page.goto(`${base}/?date=2026-11-15`);
  await page.waitForFunction(() => document.querySelector('#rowCount').textContent === '6');
  const times = () => page.locator('#chartBody tr td:nth-child(8)').allTextContents();
  const ascending = ['11:00 AM', '12:00 PM', '1:00 PM', '1:00 PM', '10:00 PM', 'TBD'];
  assert.deepEqual(await times(), ascending, 'initial chronological order');
  // Exercise the client independently of the API's already sorted response.
  await page.evaluate(() => { currentRows.reverse(); filterRows(); });
  assert.deepEqual(await times(), ascending, 'client sorts unsorted rows');
  assert.deepEqual(await page.evaluate(() => [
    '12:00 AM', '11:00 AM', '12:00 PM', '1:00 PM', '10:30 PM', '11:59 PM',
    'TBD', 'bad', '13:00 PM', '1:60 PM', null, 42,
  ].map(parseTimeMinutes)), [0, 660, 720, 780, 1350, 1439,
    ...Array(6).fill(Number.MAX_SAFE_INTEGER)]);
  const tiedIds = await page.evaluate(() => {
    let rendered;
    const original = renderTable;
    renderTable = rows => { rendered = rows; original(rows); };
    filterRows();
    renderTable = original;
    return rendered.filter(r => r.Time === '1:00 PM').map(r => r._event_id);
  });
  assert.deepEqual(tiedIds, ['time-5', 'time-2'], 'equal times retain source order');
  await page.locator('#chartTable th:nth-child(8)').click();
  assert.deepEqual(await times(), ['10:00 PM', '1:00 PM', '1:00 PM', '12:00 PM', '11:00 AM', 'TBD']);
  await page.locator('#chartTable th:nth-child(8)').click();
  assert.deepEqual(await times(), ascending, 'Time header restores ascending chronology');
  await page.locator('#searchInput').fill('uconn');
  assert.deepEqual(await times(), ascending, 'filter preserves chronology');
  await page.locator('#searchInput').fill('');
  await page.locator('#syncButton').click();
  assert.deepEqual(await times(), ascending, 'sync retains rows while pending');
  await page.waitForFunction(() => !document.querySelector('#syncButton').disabled);
  assert.deepEqual(await times(), ascending, 'sync result remains chronological');
}

(async () => {
  await fs.mkdir(output, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  const results = [];
  try {
    for (const [width, height] of viewports) {
      const context = await browser.newContext({ viewport: { width, height },
        isMobile: width <= 640, hasTouch: width <= 640 });
      const page = await context.newPage();
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
      page.on('requestfailed', request => errors.push(`${request.url()}: ${request.failure().errorText}`));
      results.push(await verify(page, width, height));
      await verifyChronologicalTimes(page);
      assert.deepEqual(errors, [], 'browser errors');
      console.log(`PASS ${width}x${height}: layout, sync, filter/sort, scroll, archive selection/dismissal, chronological times`);
      await context.close();
    }
    await fs.writeFile(`${output}/results.json`, JSON.stringify(results, null, 2));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
