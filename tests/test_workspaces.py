import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from app import LocalServer, COOKIE
from clientflow import Store
from workspaces import WorkspaceStore, Denied, Unauthenticated, TTL, csrf, digest, copy_database

PASSWORD = "fictional-test-passphrase"

class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "db.sqlite3"
        self.now = 100000
        # Lower KDF work only in the bulk test fixtures; production constant separately checked.
        self.kdf = patch("workspaces.ROUNDS",1000)
        self.kdf.start()
        self.addCleanup(self.kdf.stop)
        self.store = WorkspaceStore(self.path,lambda:self.now)
        self.store.create_workspace("Alpha","alice",PASSWORD)
        self.store.create_workspace("Beta","bob",PASSWORD)
        self.a = self.store.login("alice",PASSWORD)
        self.b = self.store.login("bob",PASSWORD)
        self.ca = self.store.add_client(self.a,"Alpha client")
        self.cb = self.store.add_client(self.b,"Beta client")
        self.ja = self.store.add_job(self.a,self.ca,"Alpha job","12.30")
        self.jb = self.store.add_job(self.b,self.cb,"Beta job","99")

    def test_isolation(self):
        for token, own, other, jid in [(self.a,self.ca,self.cb,self.jb),(self.b,self.cb,self.ca,self.ja)]:
            data = self.store.snapshot(token)
            self.assertEqual([x["id"] for x in data[1]],[own])
            self.assertEqual(len(data[2]),1)
            with self.assertRaises(ValueError):
                self.store.add_job(token,other,"Cross tenant","1")
            with self.assertRaises(ValueError):
                self.store.update_job(token,jid,"Completed","Paid")
        self.assertTrue(all(x["username"]=="alice" for x in self.store.snapshot(self.a)[4]))
        self.assertEqual(self.store.snapshot(self.b)[2][0]["payment"],"Unpaid")

    def test_db_foreign_key(self):
        with self.assertRaises(sqlite3.IntegrityError), self.store.tx() as db:
            wid = self.store.actor(db,self.a)["workspace_id"]
            db.execute("INSERT INTO jobs(workspace_id,client_id,title,amount,stage,payment) VALUES(?,?,?,1,'Inquiry','Unpaid')",(wid,self.cb,"forged"))

    def test_viewer_and_editor(self):
        self.store.add_member(self.a,"reader",PASSWORD,"viewer")
        self.store.add_member(self.a,"staff",PASSWORD,"editor")
        reader = self.store.login("reader",PASSWORD)
        staff = self.store.login("staff",PASSWORD)
        for action,args in [(self.store.add_client,("No",)),(self.store.add_job,(self.ca,"No","1")),(self.store.update_job,(self.ja,"Completed","Paid")),(self.store.add_member,("no",PASSWORD,"editor"))]:
            with self.subTest(action=action.__name__), self.assertRaises(Denied):
                action(reader,*args)
        self.assertEqual(self.store.snapshot(reader)[3:],([],[]))
        self.store.update_job(staff,self.ja,"Completed","Paid")
        with self.assertRaises(Denied):
            self.store.add_member(staff,"no",PASSWORD,"viewer")
        self.assertEqual(self.store.snapshot(self.a)[2][0]["payment"],"Paid")

    def test_disable_and_owner_protection(self):
        uid = self.store.add_member(self.a,"reader",PASSWORD,"viewer")
        r = self.store.login("reader",PASSWORD)
        with self.assertRaises(ValueError):
            self.store.disable_member(self.b,uid)
        with self.assertRaises(ValueError):
            self.store.disable_member(self.a,self.store.snapshot(self.a)[0]["id"])
        self.store.disable_member(self.a,uid)
        with self.assertRaises(Unauthenticated):
            self.store.snapshot(r)
        with self.assertRaises(Unauthenticated):
            self.store.login("reader",PASSWORD)

    def test_sessions_and_password(self):
        with self.store.tx(write=False) as db:
            hashes = [x[0] for x in db.execute("SELECT token_hash FROM sessions")]
            self.assertIn(digest(self.a),hashes)
            self.assertNotIn(self.a,hashes)
            self.assertNotIn(PASSWORD,[x[0] for x in db.execute("SELECT password_hash FROM users")])
        second = self.store.login("alice",PASSWORD)
        self.store.password_change(self.a,PASSWORD,"new-password-1234")
        for t in (self.a,second):
            with self.assertRaises(Unauthenticated):
                self.store.snapshot(t)
        with self.assertRaises(Unauthenticated):
            self.store.login("alice",PASSWORD)
        new = self.store.login("alice","new-password-1234")
        self.now += TTL
        with self.assertRaises(Unauthenticated):
            self.store.snapshot(new)

    def test_operator_reset(self):
        self.store.reset_password("alice","replacement-passphrase")
        with self.assertRaises(Unauthenticated):
            self.store.snapshot(self.a)
        with self.assertRaises(Unauthenticated):
            self.store.login("alice",PASSWORD)
        token = self.store.login("alice","replacement-passphrase")
        self.assertIn("operator_password_reset",[e["action"] for e in self.store.snapshot(token)[4]])
        self.assertEqual(self.store.snapshot(self.b)[0]["username"],"bob")
        with self.assertRaises(ValueError):
            self.store.reset_password("nobody",PASSWORD)

    def test_logout_unknown_login(self):
        self.store.logout(self.a)
        with self.assertRaises(Unauthenticated):
            self.store.snapshot(self.a)
        for name,password in [("alice","wrong"),("nobody",PASSWORD)]:
            with self.assertRaisesRegex(Unauthenticated,"Invalid credentials"):
                self.store.login(name,password)

    def test_audit_and_rollback(self):
        before = len(self.store.snapshot(self.a)[4])
        with self.assertRaises(ValueError):
            self.store.add_job(self.a,self.cb,"Invalid","100")
        self.assertEqual(len(self.store.snapshot(self.a)[4]),before)
        self.store.update_job(self.a,self.ja,"Quoted","Unpaid")
        self.assertEqual(self.store.snapshot(self.a)[4][0]["action"],"job_updated")

    def test_import_only_explicit_empty_target(self):
        src = self.root/"legacy.sqlite3"
        legacy = Store(src)
        client = legacy.add_client("Legacy")
        job = legacy.add_job(client,"Old job","42.01")
        legacy.update_job(job,"Completed","Paid")
        before = src.read_bytes()
        with self.assertRaises(ValueError):
            self.store.import_legacy(src,"alice")
        self.store.create_workspace("Imported","legacyowner",PASSWORD)
        self.assertEqual(self.store.import_legacy(src,"legacyowner"),(1,1))
        self.assertEqual(src.read_bytes(),before)
        token = self.store.login("legacyowner",PASSWORD)
        data = self.store.snapshot(token)
        self.assertEqual(data[2][0]["amount"],4201)
        self.assertEqual(data[2][0]["payment"],"Paid")
        self.assertNotEqual(data[1][0]["id"],client)
        with self.assertRaises(ValueError):
            self.store.import_legacy(src,"legacyowner")
        self.assertEqual(len(self.store.snapshot(self.a)[1]),1)

    def test_backup_restore_and_no_overwrite(self):
        backup, restored = self.root/"backup.sqlite3",self.root/"restored.sqlite3"
        copy_database(self.path,backup)
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],0)
        with self.assertRaises(FileExistsError):
            copy_database(self.path,backup)
        copy_database(backup,restored,restore=True)
        s = WorkspaceStore(restored,lambda:self.now)
        with self.assertRaises(Unauthenticated):
            s.snapshot(self.a)
        token = s.login("alice",PASSWORD)
        self.assertEqual(s.snapshot(token)[2][0]["amount"],1230)
        self.assertEqual(len(s.snapshot(token)[1]),1)
        with self.assertRaises(FileExistsError):
            copy_database(backup,restored,restore=True)

    def test_no_silent_upgrade(self):
        old = self.root/"legacy.sqlite3"
        Store(old)
        with self.assertRaises(ValueError):
            WorkspaceStore(old)

    def test_http_boundaries(self):
        server = LocalServer(("127.0.0.1",0),self.store)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join,2)
        self.addCleanup(server.shutdown)
        def request(method,path="/",fields=None,token="",origin=None,host=None):
            con = HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            headers = {"Host":host or server.host_header}
            body = None
            if token:
                headers["Cookie"] = f"{COOKIE}={token}"
            if method == "POST":
                headers["Origin"] = server.origin if origin is None else origin
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                body = urlencode(fields or {})
            try:
                con.request(method,path,body,headers)
                res = con.getresponse()
                return res.status,res.getheader("Set-Cookie"),res.read().decode()
            finally:
                con.close()
        status,_,body = request("GET")
        self.assertEqual(status,200)
        self.assertIn("Sign in",body)
        self.assertNotIn("Alpha client",body)
        self.assertEqual(request("GET",host="evil.local")[0],403)
        self.assertEqual(request("POST","/clients",{"name":"bad"})[0],403)
        self.assertEqual(request("POST","/clients",{"csrf":csrf(self.a),"name":"bad"},self.a,origin="http://evil.local")[0],403)
        self.assertEqual(request("POST","/clients",{"csrf":csrf(self.a),"name":"bad"},self.b)[0],403)
        status,cookie,body = request("POST","/login",{"csrf":server.login_csrf,"username":"alice","password":PASSWORD})
        self.assertEqual(status,303)
        self.assertIn("HttpOnly",cookie)
        self.assertIn("SameSite=Strict",cookie)
        token = cookie.split(";",1)[0].split("=",1)[1]
        status,_,body = request("GET",token=token)
        self.assertEqual(status,200)
        self.assertIn("Alpha client",body)
        self.assertNotIn("Beta client",body)
        self.assertEqual(request("POST","/update",{"csrf":csrf(token),"id":self.jb,"stage":"Completed","payment":"Paid"},token)[0],400)
        self.assertEqual(request("POST","/clients",{"csrf":csrf(token),"name":"<script>evil</script>"},token)[0],303)
        self.assertIn("&lt;script&gt;evil&lt;/script&gt;",request("GET",token=token)[2])
        self.store.add_member(self.a,"viewer",PASSWORD,"viewer")
        viewer = self.store.login("viewer",PASSWORD)
        self.assertNotIn("Add client",request("GET",token=viewer)[2])
        self.assertEqual(request("POST","/clients",{"csrf":csrf(viewer),"name":"bad"},viewer)[0],403)
        self.assertEqual(request("POST","/logout",{"csrf":csrf(token)},token)[0],303)
        self.assertNotIn("Alpha client",request("GET",token=token)[2])
        for _ in range(5):
            self.assertEqual(request("POST","/login",{"csrf":server.login_csrf,"username":"alice","password":"wrong"})[0],401)
        self.assertEqual(request("POST","/login",{"csrf":server.login_csrf,"username":"alice","password":PASSWORD})[0],429)

class ProductionKDFTests(unittest.TestCase):
    def test_production_password_hash(self):
        import workspaces
        self.assertEqual(workspaces.ROUNDS,600000)
        salt,h = workspaces.new_password(PASSWORD)
        salt2,h2 = workspaces.new_password(PASSWORD)
        self.assertNotEqual(salt,salt2)
        self.assertNotEqual(h,h2)
        self.assertEqual(workspaces.derive(PASSWORD,bytes.fromhex(salt)).hex(),h)

if __name__ == "__main__":
    unittest.main()
