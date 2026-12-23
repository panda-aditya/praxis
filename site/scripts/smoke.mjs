// The browser check before publishing: serves the static export as Pages will, opens it in a headless
// Chromium at desktop and phone widths, and checks that every section is there, the figures on the page
// are the ones in data/site.json, the figures drew and answer to clicks, and nothing logged an error.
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
const sections = ["flow", "result", "limits", "method", "tried"];
const signed = (x) => `${x < 0 ? "−" : "+"}${Math.abs(x).toFixed(2)}`;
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
    const last = data.hypotheses[0].samples[0];
    const want = [
      `${signed(last.holdout.effect)} bp`,
      `${signed(last.development.effect)} bp`,
      `${signed(last.holdout.low)} to ${signed(last.holdout.high)}`,
      `0 of ${data.hypotheses.filter((h) => !h.passed).length} hypotheses passed`,
      data.v1.deflated.toFixed(3),
    ];
    for (const w of want) if (!text.includes(w)) fail(`"${w}" not on the page`);
    const runs = await page.locator("#tried tbody tr").count();
    if (runs !== data.registry.rows) fail(`${runs} registered runs shown, not ${data.registry.rows}`);

    // the calculator: a 2% rise by default, then a 1% fall for the second ETF
    const calc = page.locator('[data-testid="flow-calculator"]');
    if (!/must buy about/.test(await calc.innerText())) fail("the calculator does not say the funds buy");
    await calc.getByRole("button").nth(1).click();
    await calc.locator("input").fill("-1");
    const second = data.flow.byYear[1].dates.at(-1).musd;
    const said = await calc.innerText();
    if (!said.includes(`must sell about $${Math.round(second)} million`)) fail(`the calculator is wrong: ${said}`);

    // the estimates: every sample of the window chosen
    const plot = page.locator('[data-testid="result-plot"]');
    for (const [k, h] of data.hypotheses.entries()) {
      await plot.getByRole("button").nth(k).click();
      const table = await plot.locator("table").textContent();
      for (const s of h.samples)
        for (const e of [s.development, s.holdout])
          if (!table.includes(`${signed(e.effect)} bp`)) fail(`${h.name} ${s.sample}: estimate missing`);
    }

    // the 3D figures: each shows its pin field once three.js is drawing, or its flat version until then (and on
    // a browser without WebGL), and always carries its numbers in a table for screen readers
    await page.waitForTimeout(2500);
    for (const id of ["flow-field", "year-field", "power-field"]) {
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
    `smoke: ${sections.length} sections, figures match data/site.json, ` +
      `calculator, estimates and 3D figures work, desktop and phone, no errors`,
  );
} finally {
  await browser.close();
  server.close();
}
