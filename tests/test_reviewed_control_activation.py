"""Count trusted click events at actual activation, including the interval after Tab."""
import importlib.util
import json
import unittest

from gargli.design_browser import browser_session
import test_reviewed_control_flow as reviewed


class ObservedBrowser:
    """Listen to Chromium events without replacing its page, focus or keyboard APIs."""
    def __init__(self, browser):
        self.browser = browser
        self.activations = []

    def new_context(self, **options):
        context = self.browser.new_context(**options)
        clicks = []
        self.activations.append(clicks)

        def record(message):
            if message.text.startswith("reviewed-event "):
                clicks.append(json.loads(message.text[len("reviewed-event "):]))

        context.on("page", lambda page: page.on("console", record))
        return context


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the Chromium design extra")
class ReviewedActivationBoundaries(unittest.TestCase):
    def setUp(self):
        self.fixture = reviewed.ReviewedControlFlow()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.script = """
document.querySelector('#other').onclick=()=>{
  details.hidden=false;stage.textContent='Other stage';
};
document.addEventListener('click',e=>{
  console.info('reviewed-event '+JSON.stringify([e.target.id,e.isTrusted]));
});
window.restoreState=()=>{details.hidden=true;stage.textContent='';document.activeElement.blur()};
"""
        self.fixture.ref.write_text(reviewed.page_html().replace("</script>", self.script + "</script>"))
        self.correct = self.fixture.correct.replace("</script>", self.script + "</script>")
        self.fixture.target.write_text(self.correct)
        self.fixture.contract["reference_sha256"] = reviewed.digest(self.fixture.ref.read_bytes())
        second = {"selector":"#other", "position":2, "role":"button", "kind":"activate", "key":"Space",
                  "name":"Keep", "visible_text":"Keep",
                  "outcome":{"selector":"#stage", "before":None, "after":"Other stage"}}
        self.fixture.f.manifest["control_contracts"].append(
            {**self.fixture.contract, "id":"keep", "reference":second, "target":dict(second)})
        self.fixture.save()

    def test_valid_actions_are_independent_and_a_name_changed_by_tab_prevents_press(self):
        with browser_session() as browser:
            for event, expected, clicks in (("", "PASS", [["switch", True], ["other", True]]),
                    ("""onfocus="this.setAttribute('aria-label','Different action')" """, "FAIL", [["switch", True]])):
                with self.subTest(event=event):
                    self.fixture.target.write_text(self.correct.replace('id="other"', 'id="other" ' + event))
                    seen = ObservedBrowser(browser)
                    def restore(page):
                        page.evaluate("restoreState()")
                    state = self.fixture.observe(seen, reset_state=restore)
                    self.assertEqual(state["status"], expected, state)
                    self.assertEqual(seen.activations, [[["switch", True], ["other", True]], clicks])

    def test_missing_or_incomplete_restore_cannot_trigger_a_second_action(self):
        with browser_session() as browser:
            for reset, pattern, expected in ((None, "reset_state", []),
                    (lambda page: None, "not restored", [["switch", True]])):
                with self.subTest(pattern=pattern):
                    seen = ObservedBrowser(browser)
                    with self.assertRaisesRegex(ValueError, pattern):
                        self.fixture.observe(seen, reset_state=reset)
                    self.assertEqual(seen.activations, [expected])
