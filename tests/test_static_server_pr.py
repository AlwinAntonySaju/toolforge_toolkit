import unittest
from unittest.mock import patch

import db
from services import components_service


class StaticServerPrTests(unittest.TestCase):
    def test_url_derivation_does_not_prefill_tool_account(self):
        derived = db.derive_from_url(
            "https://github.com/Arjun-Ajay/sample-static-html-deployment-testing.git"
        )
        self.assertEqual(derived["tool"], "")

    def test_html_runtime_alias_is_normalized(self):
        self.assertEqual(components_service.normalize_runtime("HTML"), "static")
        self.assertEqual(components_service.normalize_runtime("static-html"), "static")

    def test_static_runtime_resolves_to_serve(self):
        command, package = components_service.resolve_start_command({
            "runtime": "static",
            "port": 8000,
        })
        self.assertEqual(command, "npx serve -s . -l 8000")
        self.assertEqual(package, "serve")

    def test_plain_html_repo_without_package_json_needs_pr(self):
        with patch.object(
            components_service,
            "_fetch_raw_github_file",
            return_value=None,
        ):
            result = components_service.check_http_server_in_repo(
                "https://github.com/owner/repo",
                branch="main",
                runtime="static",
                server_package="serve",
            )

        self.assertTrue(result["checked"])
        self.assertFalse(result["has_server"])
        self.assertEqual(result["server_package"], "serve")

    def test_static_repo_with_serve_and_procfile_is_configured(self):
        def fetch(owner, repo, branch, path):
            if path == "package.json":
                return '{"dependencies":{"serve":"^14.2.0"}}'
            if path == "Procfile":
                return "web: npx serve -s . -l $PORT\n"
            return None

        with patch.object(
            components_service,
            "_fetch_raw_github_file",
            side_effect=fetch,
        ):
            result = components_service.check_http_server_in_repo(
                "https://github.com/owner/repo",
                branch="main",
                runtime="html",
                server_package="serve",
            )

        self.assertTrue(result["checked"])
        self.assertTrue(result["has_server"])


if __name__ == "__main__":
    unittest.main()
