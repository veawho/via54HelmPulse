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


if __name__ == "__main__":
    unittest.main()
