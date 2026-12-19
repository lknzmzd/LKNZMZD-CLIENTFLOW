import tempfile
import unittest
from pathlib import Path
from clientflow import Store, cents, money, metrics
from app import dashboard

class ClientFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.sqlite3"
        self.store = Store(self.path)

    def test_exact_cents(self):
        self.assertEqual(cents("12.34"),1234)
        self.assertEqual(cents("0.1"),10)
        self.assertEqual(cents("0"),0)
        self.assertEqual(money(1234),"€12.34")
        for value in ("-1","1.001","nan","1e3","100000000",""):
            with self.subTest(value=value), self.assertRaises(ValueError):
                cents(value)

    def test_workflow_and_persistence(self):
        client = self.store.add_client("Example","fictional")
        job = self.store.add_job(client,"Website","120.50")
        self.store.update_job(job,"Quoted","Unpaid")
        self.assertEqual(metrics(*self.store.snapshot())["unpaid"],12050)
        self.store.update_job(job,"Completed","Paid")
        clients,jobs = Store(self.path).snapshot()
        self.assertEqual(metrics(clients,jobs),{"clients":1,"active":0,"unpaid":0,"paid":12050})

    def test_invalid_records(self):
        with self.assertRaises(ValueError):
            self.store.add_client(" ")
        with self.assertRaises(ValueError):
            self.store.add_job(999,"Test","1")
        client = self.store.add_client("Example")
        job = self.store.add_job(client,"Test","1")
        with self.assertRaises(ValueError):
            self.store.update_job(job,"Invalid","Paid")
        with self.assertRaises(ValueError):
            self.store.update_job(999,"Completed","Paid")

    def test_cancelled_and_inquiry_not_unpaid_quotes(self):
        client = self.store.add_client("Example")
        job = self.store.add_job(client,"Test","9")
        self.assertEqual(metrics(*self.store.snapshot())["unpaid"],0)
        self.store.update_job(job,"Cancelled","Unpaid")
        self.assertEqual(metrics(*self.store.snapshot())["active"],0)

    def test_escaped_html(self):
        client = self.store.add_client("<script>alert(1)</script>")
        self.store.add_job(client,"<img src=x>","1")
        clients, jobs = self.store.snapshot()
        page = dashboard(({"role":"editor","username":"tester","workspace":"Test"}, clients, jobs, [], []), "test-token")
        self.assertNotIn("<script>",page)
        self.assertNotIn("<img src=x>",page)
        self.assertIn("&lt;script&gt;",page)

