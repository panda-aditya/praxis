// Checks the links in the built pages: every in-page link (#id) has its target, every other link is
// https, and links into the repository point at files that exist in it.
//   npm run build && npm run check-links
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const site = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repo = path.resolve(site, "..");
const REPO_BLOB = "https://github.com/panda-aditya/praxis/blob/main/";
const problems = [];
let checked = 0;
for (const page of ["index.html", "v1/index.html"]) {
  const html = readFileSync(path.join(site, "out", page), "utf-8");
  const ids = new Set([...html.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]));
  const hrefs = [...new Set([...html.matchAll(/\shref="([^"]+)"/g)].map((m) => m[1]))];
  checked += hrefs.length;
  for (const h of hrefs) {
    if (h.startsWith("#")) {
      if (!ids.has(h.slice(1))) problems.push(`${page} ${h}: no element with that id`);
    } else if (h.startsWith("/")) {
      // the build's own assets and pages
      const file = h.split("?")[0];
      if (!existsSync(path.join(site, "out", file, file.endsWith("/") ? "index.html" : "")))
        problems.push(`${page} ${h}: not in the build`);
    } else if (!h.startsWith("https://")) {
      problems.push(`${page} ${h}: not https`);
    } else if (h.startsWith(REPO_BLOB) && !existsSync(path.join(repo, h.slice(REPO_BLOB.length)))) {
      problems.push(`${page} ${h}: no such file in the repository`);
    }
  }
}
if (problems.length) {
  console.error(problems.join("\n"));
  process.exit(1);
}
console.log(`links: ${checked} checked on 2 pages, all resolve`);
