import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "leads"))
sys.path.insert(0, str(ROOT / "pulse"))

import marvis_bridge

_spec = importlib.util.spec_from_file_location("leads_server", ROOT / "leads" / "server.py")
leads_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(leads_server)


class TestVia54HelmPulseStandalone(unittest.TestCase):
    def test_lead_scoring_conversion_and_marvis_probe(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            app = leads_server.LeadsApp(Path(td) / "leads.db")
            try:
                created = app.capture_lead({
                    "brand_id": "acme_health_cn",
                    "contact_name": "陈经理",
                    "company": "示例连锁药房",
                    "contact": "13800008888",
                    "source_platform": "xiaohongshu",
                    "message": "咨询批量集采报价与供货周期",
                })
                self.assertEqual(created["intent_tier"], "HOT")
                conv = app.convert_lead(created["lead_id"], 56000.0)
                self.assertEqual(conv["stage"], "won")
                self.assertAlmostEqual(conv["amount_rmb"], 56000.0)
            finally:
                app.conn.close()

        st = marvis_bridge.probe_marvis_pro_channel("")
        self.assertEqual(st["status"], "standby")

    def test_public_url_parser_covers_global_sources(self):
        import collector
        p_rd, id_rd, _ = collector.parse_post_url("https://www.reddit.com/r/LocalLLaMA/comments/abc123/test_post/")
        self.assertEqual((p_rd, id_rd), ("reddit", "abc123"))
        p_gh, _, _ = collector.parse_post_url("https://github.com/veawho/via54Helm")
        self.assertEqual(p_gh, "independent_site")
        p_site, _, _ = collector.parse_post_url("https://via54.net/index/blog/geo-llms-txt-jsonld-2026-empirical-guide.html")
        self.assertEqual(p_site, "independent_site")


if __name__ == "__main__":
    unittest.main()
