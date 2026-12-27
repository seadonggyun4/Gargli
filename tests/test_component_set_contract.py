"""Native verification of the independently reviewed component route and identity contract."""
import copy
import hashlib
import unittest

from gargli import design_components as components, preflight


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def identity(service):
    return {"service": service, "environment": "dev", "snapshot": sha(service + "-sources"),
            "deployment": sha(service + "-artifacts")}


def route(path, kind, member):
    return {"origin": "https://example.invalid", "path": path, "resource_types": [kind], "member": member}


class ComponentContractTests(unittest.TestCase):
    def setUp(self):
        members = {"shell": identity("cms"), "body": identity("front")}
        self.definition = {"target_snapshot": members["body"]["snapshot"], "members": members,
                           "routes": {"main": route("/page", "document", "shell"),
                                      "other": route("/other", "document", "shell"),
                                      "fetched": route("/page", "fetch", "shell"),
                                      "style": route("/body.css", "stylesheet", "body")},
                           "required_routes": {"a": ["main", "style"], "b": ["other", "style"]}}
        self.binding = {"environment": "dev", "probe_timeout_seconds": 2, "component_set": self.definition}
        components.validate(self.binding)

    def row(self, key):
        selected = self.definition["routes"][key]
        url = selected["origin"] + selected["path"] + "?fixture=one"
        return {"route": key, "member": selected["member"], "route_sha256": components.route_digest(url),
                "url_sha256": sha(url), "resource_type": selected["resource_types"][0], "status": 200,
                "body_sha256": sha(key + "-body"), "receipt_sha256": sha(key + "-receipt"),
                "service_identity": self.definition["members"][selected["member"]]}

    def test_actual_page_must_itself_be_a_required_document(self):
        rows = [self.row(key) for key in ("other", "main", "style")]
        with self.assertRaisesRegex(ValueError, "Missing required"):
            components.witnesses(self.definition, "a", rows, rows[0]["url_sha256"])
        self.assertEqual(components.witnesses(self.definition, "a", rows, rows[1]["url_sha256"]), rows)

    def test_same_route_fetched_as_data_cannot_cover_actual_navigation(self):
        rows = [self.row(key) for key in ("other", "fetched", "style")]
        with self.assertRaises(ValueError):
            components.witnesses(self.definition, "a", rows, rows[0]["url_sha256"])

    def test_missing_or_foreign_route_receipt_affects_only_its_case(self):
        rows = [self.row(key) for key in ("main", "style")]
        with self.assertRaises(ValueError):
            components.witnesses(self.definition, "b", rows, rows[0]["url_sha256"])
        self.assertEqual(components.witnesses(self.definition, "a", rows, rows[0]["url_sha256"]),rows)
        for key in ("member", "route", "receipt_sha256", "body_sha256", "service_identity"):
            with self.subTest(field=key):
                forged = copy.deepcopy(rows)
                forged[1][key] = None
                with self.assertRaises(ValueError):
                    components.witnesses(self.definition, "a", forged, rows[0]["url_sha256"])

    def test_proof_does_not_reveal_query_or_credentials(self):
        navigation, style = self.row("main"), self.row("style")
        evidence = components.witnesses(self.definition, "a", [navigation, style], navigation["url_sha256"])
        self.assertNotIn("fixture=one", repr(evidence))
        self.assertNotIn("https://", repr(evidence))
        self.assertNotEqual(navigation["url_sha256"], components.route_digest("https://example.invalid/page"))
        self.assertEqual(navigation["route_sha256"], components.route_digest("https://example.invalid/page"))

    def test_malformed_route_rejected_as_validation_error(self):
        for field, value in (("origin", "http://x:65536"), ("origin", "http://x:wrong"),
                             ("origin", "https://user:x@example.invalid"),
                             ("path", "/foo\nbar"), ("resource_types", [{}]), ("member", [])):
            with self.subTest(field=field, value=value):
                broken = copy.deepcopy(self.binding)
                broken["component_set"]["routes"]["main"][field] = value
                with self.assertRaises(ValueError):
                    components.validate(broken)

    def test_malformed_witness_is_validation_error(self):
        rows = [self.row(key) for key in ("main", "style")]
        for field, value in (("status", True), ("resource_type", []), ("member", []), ("service_identity", 1)):
            broken = copy.deepcopy(rows)
            broken[0][field] = value
            with self.assertRaises(ValueError):
                components.witnesses(self.definition, "a", broken, rows[0]["url_sha256"])
        with self.assertRaises(ValueError):
            components.witnesses(self.definition, [], rows, rows[0]["url_sha256"])

    def test_offline_preflight_cannot_substitute_a_scalar_or_a_member_subset(self):
        spec = {"target_mode": "external-service", "service_binding": self.binding}
        member_set = self.definition["members"]
        snapshot = self.definition["target_snapshot"]
        exact = {"component_identities": member_set}
        self.assertEqual(preflight._prerequisites(spec, {}, exact, "dev", snapshot), [])
        for broken in ({"service_identity": member_set["body"]}, {"component_identities": {"body": member_set["body"]}},
                       dict(exact, service_identity=member_set["body"])):
            self.assertIn("SERVICE_SCOPE_UNVERIFIED", preflight._prerequisites(spec, {}, broken, "dev", snapshot))
        self.assertIn("SERVICE_SCOPE_UNVERIFIED", preflight._prerequisites(spec, {}, exact, "dev", sha("wrong")))
        self.assertIn("ITEM_EVIDENCE_INVALID", preflight._prerequisites(
            {"target_mode": "local-process"}, {}, exact, "dev", snapshot))

    def test_body_and_case_budgets_are_checked_before_receipt_or_body_access(self):
        from unittest.mock import Mock
        from gargli.design_live import _component_witness
        response = Mock(url="https://example.invalid/page")
        source = {"resource_type": "document"}
        for headers in ({"content-length": "100"}, {"content-length": "2", "content-encoding": "gzip"},
                        {"content-length": "-1"}, {"content-length": None}, {}, {"content-length": "999999999"}):
            with self.subTest(headers=headers):
                response.headers = headers
                verify = Mock()
                with self.assertRaises(ValueError):
                    _component_witness(response, self.definition["routes"], verify, source, 10)
                verify.assert_not_called()
                response.body.assert_not_called()

    def test_identity_encoded_body_must_match_both_size_and_authenticated_digest(self):
        from unittest.mock import Mock
        from gargli.design_live import _component_witness
        response = Mock(url="https://example.invalid/page", headers={"content-length": "3"})
        response.body.return_value = b"ok?"
        verify = Mock(return_value={"service_identity": self.definition["members"]["shell"],
                                    "body_sha256": sha("ok?"), "receipt_sha256": sha("independent")})
        base = {"resource_type": "document"}
        evidence, charged = _component_witness(response, self.definition["routes"], verify, base, 3)
        self.assertEqual((charged, evidence["route"]), (3, "main"))
        response.headers = {"content-length": "2"}
        with self.assertRaises(ValueError):
            _component_witness(response, self.definition["routes"], verify, base, 3)
        response.headers = {"content-length": "3"}
        response.body.return_value = b"bad"
        with self.assertRaises(ValueError):
            _component_witness(response, self.definition["routes"], verify, base, 3)
