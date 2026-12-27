"""Registration and offline readiness of independent multi-service business checks."""
import copy
import unittest

from gargli import inputs
from gargli.service import Service
import test_gargli_preflight
from test_gargli_preflight import put


class BusinessContractTests(unittest.TestCase):
    def setUp(self):
        fixture = test_gargli_preflight.PreflightTests("runTest")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        snapshot = inputs.inventory(fixture.root, fixture.config["target"])
        self.members = {
            "web": {"service": "portal", "environment": "dev", "snapshot": snapshot, "deployment": "a"*64},
            "api": {"service": "records", "environment": "dev", "snapshot": "b"*64, "deployment": "c"*64},
        }
        self.definition = {
            "purpose": "business-cases-v1", "target_snapshot": snapshot, "members": self.members,
            "routes": {"page": {"origin":"https://example.invalid", "path":"/account", "resource_types":["document"], "member":"web"},
                       "lookup": {"origin":"https://api.example.invalid", "path":"/records", "resource_types":["fetch"], "member":"api"}},
            "required_routes":{"business":["page", "lookup"]},
            "required_requests":{"business":{"page":["1"*64], "lookup":["2"*64]}},
        }
        fixture.config["checkers"]["remote"]["service_binding"] = {
            "environment":"dev", "probe_timeout_seconds":3, "component_set":self.definition,
        }

    def service(self):
        put(self.fixture.conf, self.fixture.config)
        return Service(self.fixture.conf, self.fixture.db)

    def test_exact_business_registration_and_read_only_vector_preflight(self):
        fixture = self.fixture
        service = fixture.register()
        signature, frozen = service.history.contract(service.task)
        self.assertEqual(frozen["criteria"]["service_binding_version"], 5)
        self.assertEqual(len(frozen["checklist"]["items"]), 2)
        row = fixture.evidence["items"]["business"]
        del row["service_identity"]
        row["component_identities"] = self.members
        put(fixture.evid, fixture.evidence)
        before = fixture.history_files()
        result = fixture.inspect()
        self.assertTrue(result["ready"], result)
        self.assertEqual(result["contract"], signature)
        self.assertEqual((result["budget"]["calls"]["required"], result["budget"]["seconds"]["required"]), (4, 26))
        self.assertEqual(fixture.history_files(), before)
        row["component_identities"] = {"web":self.members["web"]}
        put(fixture.evid, fixture.evidence)
        unavailable = fixture.inspect()
        self.assertFalse(unavailable["ready"])
        self.assertIn("SERVICE_SCOPE_UNVERIFIED", unavailable["items"][0]["issues"])
        self.assertTrue(unavailable["items"][1]["ready"])
        self.assertEqual(fixture.history_files(), before)

    def test_all_case_and_item_ids_must_match_without_alias_or_double_count(self):
        fixture = self.fixture
        template = fixture.checklist["items"][0]
        for items in ([], [{**template,"id":"new-name"}], [{**template,"case":"other"}],
                      [template,{**template,"id":"again"}]):
            with self.subTest(items=items), self.assertRaisesRegex(ValueError, "business case and item"):
                self.service().register({**fixture.checklist,"items":items})
        self.definition["required_items"] = {"business":"planned-requirement"}
        with self.assertRaisesRegex(ValueError, "business case and item"):
            self.service().register(fixture.checklist)
        self.service().register({**fixture.checklist,"items":[{**template,"id":"planned-requirement"}]})

    def test_business_pins_all_requests_routes_and_at_least_two_members_per_case(self):
        original = copy.deepcopy(self.definition)
        for patch in ({"required_requests":{}}, {"required_requests":{"business":{"lookup":["2"*64]}}},
                      {"required_requests":{"other":original["required_requests"]["business"]}},
                      {"required_routes":{"business":["lookup"]},"required_requests":{"business":{"lookup":["2"*64]}}},
                      {"required_routes":{"business":["page"]},"required_requests":{"business":{"page":["1"*64]}}},
                      {"required_items":{"unreviewed":"business"}}, {"required_items":{"business":None}}):
            with self.subTest(fields=patch), self.assertRaises(ValueError):
                self.definition.clear()
                self.definition.update(original, **patch)
                self.service()

    def test_business_contract_cannot_be_confused_with_design_or_another_environment(self):
        fixture = self.fixture
        fixture.config["design"] = {"external_checker":"remote"}
        with self.assertRaisesRegex(ValueError, "their own checker"):
            self.service()
        del fixture.config["design"]
        fixture.config["environment"] = "other"
        with self.assertRaisesRegex(ValueError, "registered environment"):
            self.service()
        fixture.config["environment"] = "dev"
        del self.definition["purpose"]
        with self.assertRaisesRegex(ValueError, "restricted"):
            self.service()
        self.definition["purpose"] = "unknown"
        with self.assertRaises(ValueError):
            self.service()
