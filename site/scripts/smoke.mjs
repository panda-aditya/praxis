// The browser check before publishing: serves the static export as Pages will, opens it in a headless
// Chromium at desktop and phone widths, and checks that every section is there, the figures on the page
// are the ones in data/site.json, both charts drew, and nothing logged an error.
//   npm run build && npm run smoke
import { chromium } from "playwright";
import { start } from "./serve.mjs";
import data from "../data/site.json" with { type: "json" };

const port = 4321;
const server = await start(port);
const browser = await chromium.launch();
const fail = (m) => {
  throw new Error(m);
};
const sections = ["live", "changes", "backtest", "exposures", "factors", ...(data.orderBook ? ["orderbooks"] : []), "method"];
try {
  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 390, height: 844 },
  ]) {
    const page = await browser.newPage({ viewport });
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
    const res = await page.goto(`http://127.0.0.1:${port}/`);
    if (res?.status() !== 200) fail(`index: HTTP ${res?.status()}`);

    for (const id of sections) {
      if (!(await page.locator(`section#${id}`).count())) fail(`section #${id} missing`);
    }
    const text = await page.locator("main").innerText();
    const want = [
      data.backtest.performance.deflated_sharpe.toFixed(3),
      `${data.trials.configurations} configurations tried`,
      "Paper money only",
      ...data.live.sessions.map((s) => String(s.orders)),
    ];
    for (const w of want) if (!text.includes(w)) fail(`"${w}" not on the page`);
    if (!/paper/i.test(await page.locator("#live").innerText())) fail("the live record is not marked as paper trading");

    // the backtest chart drew every point it was given
    const bt = page.locator('[data-testid="backtest-chart"] path.line');
    const d = (await bt.getAttribute("d")) ?? "";
    if ((d.match(/[ML]/g) ?? []).length !== data.backtest.curve.length) fail("backtest chart is missing points");
    // the 3D figures: each shows its pin field once three.js is drawing, or its flat version until then (and on
    // a browser without WebGL), and always carries its numbers in a table for screen readers
    await page.waitForTimeout(2500);
    const fields = ["month-field", "factor-field"];
    if (data.live.equity.length >= 2) fields.push("live-chart");
    for (const id of fields) {
      const f = page.locator(`[data-testid="${id}"]`);
      const canvas = await f.locator("canvas").count();
      const flat = await f.locator('[aria-hidden="true"] table, [aria-hidden="true"] ul, [aria-hidden="true"] svg').count();
      if (!canvas && !flat) fail(`${id}: neither the 3D field nor its flat version`);
      if (!(await f.locator(".sr-only table").count())) fail(`${id}: no table for screen readers`);
    }

    // the page fits the phone's width
    const wide = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    if (viewport.width < 500 && wide > 1) fail(`page is ${wide}px wider than a ${viewport.width}px screen`);

    if (errors.length) fail(`errors on the page:\n${errors.join("\n")}`);
    await page.close();
  }
  console.log(
    `smoke: ${sections.length} sections, figures match data/site.json, backtest chart ${data.backtest.curve.length} points, ` +
      `3D figures present, desktop and phone, no errors`,
  );
} finally {
  await browser.close();
  server.close();
}
