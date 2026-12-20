"""Regression coverage for schema 3, permissions, workflow and real HTTP routes."""
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import date
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from app import LocalServer, COOKIE
from crm import optional_date, filter_jobs
from crm_ui import parse_filters
from workspaces import WorkspaceStore, SCHEMA, Denied, Unauthenticated, csrf, new_password, digest, TTL, copy_database

PASSWORD = "fictional-test-passphrase"

class CRMTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.path=self.root/"crm.sqlite3"
        self.kdf=patch("workspaces.ROUNDS",1000)
        self.kdf.start()
        self.addCleanup(self.kdf.stop)
        self.store=WorkspaceStore(self.path)
        self.store.create_workspace("Alpha","alice",PASSWORD)
        self.store.create_workspace("Beta","bob",PASSWORD)
        self.a=self.store.login("alice",PASSWORD)
        self.b=self.store.login("bob",PASSWORD)
        self.ca=self.store.add_client(self.a,"A client",company="Alpha Studio",email="a@example.test")
        self.cb=self.store.add_client(self.b,"B client",notes="B private")
        self.ja=self.store.add_job(self.a,self.ca,"Design","120.45","2026-12-10","High","A notes")
        self.jb=self.store.add_job(self.b,self.cb,"B project","100")
        self.ia=self.store.add_interaction(self.a,self.ca,"Meeting","2026-12-01","Discussed scope")
        self.ib=self.store.add_interaction(self.b,self.cb,"Call","2026-12-02","B confidential")
        self.ta=self.store.add_task(self.a,self.ja,"Approval","Milestone","2026-12-09")
        self.tb=self.store.add_task(self.b,self.jb,"B secret task")

    def snapshot(self,token):
        return self.store.snapshot(token,extended=True)

    def test_edit_preserves_identity_status_and_relationships(self):
        self.store.update_job(self.a,self.ja,"Quoted","Paid")
        self.store.edit_client(self.a,self.ca,"Updated","Reference","Studio","test@example.test","555","client notes")
        self.store.edit_job(self.a,self.ja,"New title","230.01","2026-12-21","Urgent","updated")
        _,clients,jobs,_,events,history,tasks=self.snapshot(self.a)
        self.assertEqual((clients[0]["id"],clients[0]["phone"],clients[0]["notes"]),(self.ca,"555","client notes"))
        self.assertEqual((jobs[0]["id"],jobs[0]["client_id"],jobs[0]["amount"],jobs[0]["payment"],jobs[0]["stage"]),(self.ja,self.ca,23001,"Paid","Quoted"))
        self.assertEqual(history[0]["client_id"],self.ca)
        self.assertEqual(tasks[0]["job_id"],self.ja)
        self.assertEqual([x["action"] for x in events[:2]],["job_edited","client_edited"])

    def test_task_completion_reopening_and_idempotence(self):
        self.store.set_task_completed(self.a,self.ta,1)
        self.assertEqual(self.snapshot(self.a)[6][0]["completed"],1)
        count=len(self.snapshot(self.a)[4])
        self.store.set_task_completed(self.a,self.ta,1)
        self.assertEqual(len(self.snapshot(self.a)[4]),count)
        self.store.set_task_completed(self.a,self.ta,0)
        self.assertEqual(self.snapshot(self.a)[6][0]["completed"],0)
        self.assertEqual(self.snapshot(self.a)[4][0]["action"],"task_reopened")

    def test_cross_workspace_and_viewer_denial_all_new_operations(self):
        self.store.add_member(self.a,"viewer",PASSWORD,"viewer")
        viewer=self.store.login("viewer",PASSWORD)
        self.store.add_member(self.a,"editor",PASSWORD,"editor")
        editor=self.store.login("editor",PASSWORD)
        for method,args in [(self.store.edit_client,(self.cb,"Fake")),(self.store.edit_job,(self.jb,"Fake","1")),
            (self.store.add_interaction,(self.cb,"Note","2026-12-10","Fake")),(self.store.add_task,(self.jb,"Fake")),
            (self.store.set_task_completed,(self.tb,1))]:
            with self.subTest(method=method.__name__),self.assertRaises(ValueError):
                method(editor,*args)
        for method,args in [(self.store.edit_client,(self.ca,"Fake")),(self.store.edit_job,(self.ja,"Fake","1")),
            (self.store.add_interaction,(self.ca,"Note","2026-12-10","Fake")),(self.store.add_task,(self.ja,"Fake")),
            (self.store.set_task_completed,(self.ta,1))]:
            with self.subTest(method=method.__name__),self.assertRaises(Denied):
                method(viewer,*args)
        self.assertEqual([x["id"] for x in self.snapshot(viewer)[5]],[self.ia])
        self.assertEqual([x["id"] for x in self.snapshot(editor)[6]],[self.ta])
        self.assertEqual(self.snapshot(self.b)[6][0]["completed"],0)
        self.store.add_task(editor,self.ja,"Editor task")
        self.assertEqual(len(self.snapshot(self.a)[6]),2)

    def test_db_foreign_keys_for_cross_workspace_children(self):
        with self.store.tx(write=False) as db:
            user=self.store.actor(db,self.a)
        for sql,args in [
            ("INSERT INTO tasks(workspace_id,job_id,title,kind) VALUES(?,?,?,'Task')",(user["workspace_id"],self.jb,"Bad")),
            ("INSERT INTO interactions(workspace_id,client_id,actor_id,channel,occurred_on,body) VALUES(?,?,?,'Note','2026-12-20','Bad')",(user["workspace_id"],self.cb,user["id"]))]:
            with self.subTest(sql=sql),self.assertRaises(sqlite3.IntegrityError),self.store.tx() as db:
                db.execute(sql,args)

    def test_validation_and_rollback(self):
        before=len(self.snapshot(self.a)[4])
        for method,args in [
            (self.store.edit_client,(self.ca," ")),(self.store.edit_job,(self.ja,"Title","-1")),
            (self.store.add_job,(self.ca,"Title","1","2026-02-30")),(self.store.add_job,(self.ca,"Title","1","","Extreme")),
            (self.store.add_interaction,(self.ca,"Fax","2026-12-20","Body")),
            (self.store.add_interaction,(self.ca,"Note","","Body")),
            (self.store.add_task,(self.ja,"Task","Bad")),
            (self.store.set_task_completed,(self.ta,2))]:
            with self.subTest(method=method.__name__),self.assertRaises(ValueError):
                method(self.a,*args)
        self.assertEqual(len(self.snapshot(self.a)[4]),before)
        self.assertEqual(optional_date("2024-02-29"),"2024-02-29")
        for value in ("20261220","2026-W01-1","2026-2-1","2026-02-29"):
            with self.assertRaises(ValueError):
                optional_date(value)

    def test_filters_and_deadlines(self):
        ontime=self.store.add_job(self.a,self.ca,"Today","1","2026-12-20","Urgent")
        parked=self.store.add_job(self.a,self.ca,"Done","2","2026-12-05","Low")
        self.store.update_job(self.a,parked,"Completed","Paid")
        rows=[dict(x) for x in self.snapshot(self.a)[2]]
        self.assertEqual([x["id"] for x in filter_jobs(rows,due="overdue",today="2026-12-20")],[self.ja])
        self.assertEqual([x["id"] for x in filter_jobs(rows,due="today",today="2026-12-20")],[ontime])
        self.assertEqual([x["id"] for x in filter_jobs(rows,q="DESIGN",priority="High")],[self.ja])
        self.assertEqual([x["id"] for x in filter_jobs(rows,sort="priority")],[ontime,self.ja,parked])
        self.assertEqual([x["id"] for x in filter_jobs(rows,sort="deadline")],[parked,self.ja,ontime])
        self.assertEqual(parse_filters("q=Design&sort=deadline")["q"],"Design")
        for query in ("sort=wrong","q=a&q=b","stage=wrong","due=wrong","q="+"a"*121):
            with self.assertRaises(ValueError):
                parse_filters(query)

    def test_rendered_form_structure_and_profile_search(self):
        from html.parser import HTMLParser
        from app import dashboard
        class FormParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.active=None
                self.forms=[]
                self.ids=set()
                self.duplicates=[]
            def handle_starttag(self,tag,attrs):
                attrs=dict(attrs)
                if "id" in attrs:
                    if attrs["id"] in self.ids:
                        self.duplicates.append(attrs["id"])
                    self.ids.add(attrs["id"])
                if tag=="form":
                    assert self.active is None,"Nested form"
                    self.active={"method":attrs.get("method"),"path":attrs.get("action"),"csrf":False}
                elif tag=="input" and self.active and attrs.get("name")=="csrf":
                    self.active["csrf"]=attrs.get("value")=="demo-csrf"
            def handle_endtag(self,tag):
                if tag=="form":
                    assert self.active is not None
                    self.forms.append(self.active)
                    self.active=None
        page=dashboard(self.snapshot(self.a),"demo-csrf",filters=parse_filters("q=Alpha+Studio"))
        parser=FormParser()
        parser.feed(page)
        self.assertIsNone(parser.active)
        self.assertEqual(parser.duplicates,[])
        self.assertIn("Design",page)
        self.assertIn("1 of 1 projects",page)
        self.assertNotIn("B project",page)
        post_paths={x["path"] for x in parser.forms if x["method"]=="post" and x["csrf"]}
        self.assertTrue({"/clients","/jobs","/edit-client","/edit-job","/tasks","/task-status","/interactions","/update","/logout"} <= post_paths)
        self.assertTrue(all(x["csrf"] for x in parser.forms if x["method"]=="post"))

    def test_backup_restore_crm_records(self):
        backup=self.root/"copy.sqlite3"
        restored=self.root/"restore.sqlite3"
        copy_database(self.path,backup)
        copy_database(backup,restored,restore=True)
        other=WorkspaceStore(restored)
        with self.assertRaises(Unauthenticated):
            other.snapshot(self.a)
        t=other.login("alice",PASSWORD)
        data=other.snapshot(t,extended=True)
        self.assertEqual(data[1][0]["company"],"Alpha Studio")
        self.assertEqual(data[5][0]["body"],"Discussed scope")
        self.assertEqual(data[6][0]["title"],"Approval")
        self.assertEqual(len(data[5]),1)

    def test_http_new_routes_and_filters(self):
        server=LocalServer(("127.0.0.1",0),self.store)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join,2)
        self.addCleanup(server.shutdown)
        def request(method,path,token,fields=None):
            headers={"Host":server.host_header,"Cookie":f"{COOKIE}={token}"}
            body=None
            if method=="POST":
                headers.update({"Origin":server.origin,"Content-Type":"application/x-www-form-urlencoded"})
                body=urlencode({"csrf":csrf(token),**(fields or {})})
            with closing(HTTPConnection("127.0.0.1",server.server_port,timeout=5)) as con:
                con.request(method,path,body,headers)
                r=con.getresponse()
                return r.status,r.read().decode()
        self.assertEqual(request("POST","/edit-client",self.a,{"id":self.ca,"name":"A client","notes":"<script>test</script>"})[0],303)
        self.assertEqual(request("POST","/interactions",self.a,{"client_id":self.ca,"channel":"Email","occurred_on":"2026-12-20","body":"<img src=x onerror=alert(1)>"} )[0],303)
        self.assertEqual(request("POST","/tasks",self.a,{"job_id":self.ja,"title":"Review","kind":"Task"})[0],303)
        self.assertEqual(request("POST","/task-status",self.a,{"id":self.ta,"completed":1})[0],303)
        self.assertEqual(request("POST","/edit-job",self.a,{"id":self.ja,"title":"Revised","amount":"2.50","priority":"High"})[0],303)
        status,body=request("GET","/?q=Revised&priority=High",self.a)
        self.assertEqual(status,200)
        self.assertIn("Revised",body)
        self.assertIn("&lt;script&gt;test&lt;/script&gt;",body)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;",body)
        self.assertNotIn("B confidential",body)
        self.assertNotIn("B secret task",body)
        self.assertEqual(request("GET","/?sort=invalid",self.a)[0],400)
        for path,fields in [
            ("/edit-client",{"id":self.cb,"name":"X"}),("/edit-job",{"id":self.jb,"title":"X","amount":"1"}),
            ("/interactions",{"client_id":self.cb,"channel":"Note","occurred_on":"2026-12-20","body":"X"}),
            ("/tasks",{"job_id":self.jb,"title":"X","kind":"Task"}),("/task-status",{"id":self.tb,"completed":1})]:
            with self.subTest(path=path):
                self.assertEqual(request("POST",path,self.a,fields)[0],400)
        self.store.add_member(self.a,"reader",PASSWORD,"viewer")
        viewer=self.store.login("reader",PASSWORD)
        self.assertEqual(request("POST","/tasks",viewer,{"job_id":self.ja,"title":"X","kind":"Task"})[0],403)
        self.assertNotIn('action="/edit-client"',request("GET","/",viewer)[1])

class MigrationTests(unittest.TestCase):
    def test_v2_upgrade_and_backups(self):
        with tempfile.TemporaryDirectory() as d,patch("workspaces.ROUNDS",1000):
            p=Path(d)/"old.sqlite3"
            salt,hashed=new_password(PASSWORD)
            with closing(sqlite3.connect(p)) as db,db:
                db.executescript(SCHEMA)
                db.execute("INSERT INTO workspaces(id,name) VALUES(1,'Existing')")
                db.execute("INSERT INTO users(id,workspace_id,username,salt,password_hash,role) VALUES(8,1,'legacy',?,?,'owner')",(salt,hashed))
                db.execute("INSERT INTO clients(id,workspace_id,name,contact) VALUES(9,1,'Existing Client','Existing Contact')")
                db.execute("INSERT INTO jobs(id,workspace_id,client_id,title,stage,amount,payment) VALUES(10,1,9,'Existing Job','Completed',1234,'Paid')")
                db.execute("INSERT INTO sessions VALUES(?,?,?)",(digest("a"*43),8,100+TTL))
                db.execute("INSERT INTO audit(workspace_id,actor_id,action,target_id) VALUES(1,8,'job_created',10)")
            backup=Path(d)/"old-backup.sqlite3"
            copy_database(p,backup)
            with patch("workspaces.MIGRATION_3","ALTER TABLE clients ADD COLUMN company TEXT; INVALID SQL;"):
                with self.assertRaises(sqlite3.Error):
                    WorkspaceStore(p)
            with closing(sqlite3.connect(p)) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],2)
                self.assertNotIn("company",[r[1] for r in db.execute("PRAGMA table_info(clients)")])
            s=WorkspaceStore(p,clock=lambda:100)
            token="a"*43
            data=s.snapshot(token,extended=True)
            self.assertEqual((data[1][0]["id"],data[1][0]["contact"],data[1][0]["company"]),(9,"Existing Contact",""))
            self.assertEqual((data[2][0]["id"],data[2][0]["amount"],data[2][0]["payment"],data[2][0]["priority"]),(10,1234,"Paid","Normal"))
            self.assertEqual(data[4][0]["action"],"job_created")
            self.assertEqual(data[5:],([],[]))
            self.assertEqual(WorkspaceStore(p,clock=lambda:100).snapshot(token)[1][0]["id"],9)
            # Restore a v2 snapshot as a new database; upgrade on open and require login.
            restored=Path(d)/"restored.sqlite3"
            copy_database(backup,restored,restore=True)
            r=WorkspaceStore(restored,clock=lambda:100)
            with self.assertRaises(Unauthenticated):
                r.snapshot(token)
            self.assertEqual(r.snapshot(r.login("legacy",PASSWORD))[2][0]["id"],10)
            with closing(sqlite3.connect(p)) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],3)

if __name__=="__main__":
    unittest.main()
