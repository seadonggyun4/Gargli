"""Geometry comes from a real, stable Chromium page. Matching must not disclose page text."""
import json
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
BROWSER_SCRIPT = r"""
const {chromium} = require(process.argv[1]);
const {captureLayout, compareLayout} = require(process.argv[2]);
const {createHash} = require('node:crypto');
const hash = bytes => createHash('sha256').update(bytes).digest('hex');
(async () => {
  const browser = await chromium.launch({executablePath:process.env.GARGLI_CHROMIUM_EXECUTABLE || undefined});
  const pages = [];
  try {
    async function page(body, css='', viewport={width:330,height:240}) {
      const context = await browser.newContext({viewport});
      const page = await context.newPage();
      pages.push(context);
      await page.route('**/*', r => r.fulfill({contentType:'text/html',body:
        '<!DOCTYPE html><meta charset=utf-8><style>*{box-sizing:border-box}body{margin:0}'+css+'</style>'+body}));
      await page.goto('https://layout.test/');
      const before = hash(await page.screenshot());
      const capture = await captureLayout(page);
      const after = hash(await page.screenshot());
      if (before !== after) throw Error('observer changed the measured page');
      return {capture, image:before};
    }
    function compare(a, b, inputs={}) {
      return compareLayout(a.capture, b.capture, {case_id:'synthetic-portrait',state_sha256:hash('same-state'),
        basis_sha256:hash('basis'),reference_sha256:a.image,current_sha256:b.image,...inputs});
    }
    const markup='<div class="viewport"><main><table><tr><td>Account 9745</td></tr></table>'+
      '<label><svg width="30" height="10"></svg>private witness text</label>'+
      '<button>Confirm</button></main></div>';
    const css='.viewport{display:flex;align-items:center;height:240px}main{width:180px;flex:none}'+
      'label{display:flex;width:76px;align-items:center;overflow-wrap:anywhere;font:15px monospace}'+
      'td{font-variant-numeric:tabular-nums}label svg{flex-shrink:0}';
    const reference = await page(markup, css);
    const current = await page(markup, css+'label svg{flex-shrink:1}td{font-variant-numeric:normal}');
    const geometry = compare(reference,current);
    const defaults = await page('<div><span>Repeated</span><span>Repeated</span></div>');
    const repeated = await page('<div><span>Repeated</span><span>Repeated</span></div>', 'span{font-size:32px}');
    const capped = await page('<div>'+'<b>X</b>'.repeat(1300)+'</div>');
    const wrongViewport = await page(markup, css, {width:300,height:240});
    const far = await page('<main style="position:absolute;top:-360px">Unseen</main>');
    const farther = await page('<main style="position:absolute;top:-380px;height:70px">Unseen</main>');
    const panel = (wrapper, container, childHeight, shiftedLabel) =>
      '<div style="position:absolute;left:500px">outside-key'+(!shiftedLabel ? '<span>Shared label</span>' : '')+'</div>'+
      '<aside style="position:fixed;inset:0">'+(wrapper ? '<article>' : '')+
      '<div style="height:240px;display:flex;align-items:center"><'+container+' style="width:220px;flex:none">'+
      (shiftedLabel ? '<span>Shared label</span>' : '')+
      '<header>Top</header><table><tr><td>Sample 3478</td></tr></table>'+
      '<div style="height:'+childHeight+'px">Below</div><footer>End</footer></'+container+'></div>'+
      (wrapper ? '</article>' : '')+'</aside>';
    const oldPanel = await page(panel(true, 'div', 280, false));
    const newPanel = await page(panel(false, 'section', 220, true));
    console.log(JSON.stringify({geometry, panel:compare(oldPanel,newPanel),
      localCase:compare(reference,current,{case_id:'결제: 모바일'}).case_id,
      invalidCase:compare(reference,current,{case_id:'bad\ncase'}),
      repeat:compare(defaults,repeated),outside:compare(far,farther),
      bounded:compare(capped,capped),incomparable:compare(reference,wrongViewport),
      invalid:compare(reference,current,{state_sha256:'bogus'}),opaque:JSON.stringify(reference.capture)}));
  } finally {
    for (const instance of pages) await instance.close();
    await browser.close();
  }
})().catch(e => {console.error(e);process.exitCode=1});
"""


@unittest.skipUnless(os.environ.get("GARGLI_PLAYWRIGHT_CLI"), "select Playwright and Chromium")
class LayoutProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cli = Path(os.environ["GARGLI_PLAYWRIGHT_CLI"]).resolve(strict=True)
        result = subprocess.run(["node", "-e", BROWSER_SCRIPT, str(cli.parent),
                                 str(ROOT / "gargli/layout_probe.cjs")],
                                cwd=ROOT, text=True, capture_output=True, timeout=45)
        if result.returncode:
            raise RuntimeError(result.stderr)
        cls.measurement = json.loads(result.stdout)

    def test_measured_shrink_wrapper_and_figure_variant_share_selected_context(self):
        report = self.measurement["geometry"]
        self.assertIsNotNone(report)
        nodes = report["nodes"]
        self.assertLessEqual(len(nodes), 16)
        svg = next(n for n in nodes if n["tag"] == "svg")
        self.assertTrue(svg["direct"])
        self.assertEqual((svg["reference"]["shrink"], svg["current"]["shrink"]), (0, 1))
        self.assertEqual(svg["current"]["declared_width"], 30)
        self.assertLess(svg["current"]["box"][2], svg["reference"]["box"][2])
        label = next(n for n in nodes if n["id"] == svg["parent"])
        self.assertGreater(label["reference"]["lines"], label["current"]["lines"])
        cell = next(n for n in nodes if n["tag"] == "td")
        self.assertEqual((cell["reference"]["numeric"], cell["current"]["numeric"]), ("tabular", "normal"))
        self.assertNotIn("private witness", json.dumps(self.measurement))
        self.assertNotIn("9745", json.dumps([n["tag"] for n in nodes]))
        self.assertEqual(self.measurement["opaque"], "{}")

    def test_ambiguous_equal_names_do_not_gain_positional_identity(self):
        result = self.measurement["repeat"]
        self.assertGreaterEqual(result["ambiguous"], 2)
        self.assertEqual(result["nodes"], [])

    def test_incomplete_or_incompatible_state_omits_evidence(self):
        self.assertEqual(self.measurement["localCase"], "결제: 모바일")
        for key in ("bounded", "incomparable", "invalid", "invalidCase"):
            self.assertIsNone(self.measurement[key], key)

    def test_outside_viewport_measured_without_scrolling(self):
        row = next(n for n in self.measurement["outside"]["nodes"] if n["tag"] == "main")
        self.assertEqual(row["reference"]["visibility"], "outside")
        self.assertEqual(row["current"]["visibility"], "outside")

    def test_centered_panel_can_change_tag_without_cross_layer_label_matching(self):
        nodes = self.measurement["panel"]["nodes"]
        panel = next(n for n in nodes if n["tag"] == "section")
        parent = next(n for n in nodes if n["id"] == panel["parent"])
        self.assertTrue(panel["direct"])
        self.assertEqual(parent["current"]["align"], "center")
        self.assertEqual(parent["current"]["display"], "flex")
        self.assertNotEqual(panel["reference"]["box"][3], panel["current"]["box"][3])
        self.assertFalse(any(n["tag"] == "span" for n in nodes))
