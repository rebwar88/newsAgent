import unittest
from distribution_transports import agent_metadata, pna_payload

class AgentIdentityTests(unittest.TestCase):
    def test_explicit_future_agent(self):
        self.assertEqual(agent_metadata({"agent_key":"science","category":"health"}), {"agent_key":"science"})
    def test_category_is_not_identity(self):
        self.assertEqual(agent_metadata({"category":"health","source_type":"health"}), {})
    def test_legacy_bridge_markers(self):
        self.assertEqual(agent_metadata({"health_inbox":True}), {"agent_key":"health"})
        self.assertEqual(agent_metadata({"government_inbox":True}), {"agent_key":"government"})
    def test_payload(self):
        job={"article":{"id":"health:1","source_type":"health","agent_key":"health","health_category":"research"},"prepared":{"title":"test","body":"test"}}
        item=pna_payload(job)["items"][0]
        self.assertEqual(item["agent_key"],"health")
        self.assertEqual(item["category"],"health")
        self.assertEqual(item["tags"],["health","research"])

if __name__ == "__main__":
    unittest.main()
