# Offline architecture report

Write a standalone HTML document. Lay out before and after diagrams in two columns with inline CSS. Draw labels and arrows with HTML or inline SVG. Use system fonts. Include a legend for modules, seams and leaks. Each card names the files, the problem, the proposed solution and the gain in leverage or locality. Mark ADR conflicts and link the top recommendation to its card.

```html
<!doctype html><html lang="en"><meta charset="utf-8"><title>Architecture review</title>
<style>body{font:1rem system-ui;max-width:68rem;margin:auto;padding:2rem}.pair{display:grid;grid-template-columns:repeat(2,1fr);gap:1rem}svg{width:100%}rect{fill:white;stroke:currentColor}@media print{article{break-inside:avoid}}</style>
<main><h1>Architecture review</h1><article id="candidate"><h2>Candidate name</h2>
<div class="pair"><figure><figcaption>Before</figcaption><svg viewBox="0 0 160 60" role="img" aria-label="Current module"><rect x="3" y="3" width="150" height="50"/><text x="12" y="32">Current module</text></svg></figure>
<figure><figcaption>After</figcaption><!-- Draw the proposed module and seam here. --></figure></div>
</article><a href="#candidate">Top recommendation</a></main></html>
```
