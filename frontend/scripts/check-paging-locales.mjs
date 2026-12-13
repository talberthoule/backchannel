import assert from "node:assert/strict";

export async function checkPagingLocales(page) {
  await page.setViewportSize({ width: 320, height: 800 });
  for (const language of await page.evaluate(() => window.pagingLocales)) {
    const nav = await page.evaluate(async (lang) => {
      await window.changePagingLocale(lang);
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const el = document.querySelector("nav");
      return {
        fits: el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().bottom <= innerHeight,
        buttons: Array.from(el.querySelectorAll("button"), button => button.textContent),
      };
    }, language);
    assert.ok(nav.fits, language);
    assert.equal(nav.buttons.length, 4, language);
    assert.equal(new Set(nav.buttons).size, 4, language);
    assert.ok(nav.buttons.every(label => label && !/\?|paging\./.test(label)), language);
  }
}
