import json, sqlite3, tempfile, unittest, zipfile
from pathlib import Path
import recovery

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data=Path(self.tmp.name)
        self.rid="a"*16
        self.other="b"*16
        with sqlite3.connect(self.data/"rooms.db") as db:
            db.execute("CREATE TABLE rooms(id TEXT PRIMARY KEY,name TEXT,browser TEXT,user_hash TEXT,admin_hash TEXT)")
            db.execute("CREATE TABLE chat(id INTEGER PRIMARY KEY,room TEXT,message TEXT)")
            db.execute("CREATE TABLE branding_config(scope TEXT PRIMARY KEY,config TEXT)")
            db.executemany("INSERT INTO rooms VALUES(?,?,?,?,?)",[(self.rid,"Original","firefox","hash","admin"),(self.other,"Other","chromium","secret","secret")])
        (self.data/"deployment.json").write_text(json.dumps({"network":{},"admin_hash":"hash","secret":"secret"}))
        self.profile=self.data/"profiles"/self.rid/"profile"
        self.profile.mkdir(parents=True)
        (self.profile/"cookies").write_text("original")
        (self.profile/"SingletonLock").symlink_to("/etc/passwd")
    def test_full_roundtrip(self):
        m=recovery.create(self.data)
        p=recovery.path_for(self.data,m["id"])
        self.assertEqual(recovery.verify(p)["scope"],"server")
        self.assertNotIn("profiles/"+self.rid+"/profile/SingletonLock",m["files"])
        (self.profile/"cookies").write_text("changed")
        recovery.stage_restore(self.data,m["id"])
        recovery.apply_pending(self.data)
        self.assertEqual((self.profile/"cookies").read_text(),"original")
        self.assertFalse((recovery.vault(self.data)/"pending.json").exists())
    def test_room_roundtrip(self):
        m=recovery.create(self.data,"room",self.rid)
        with tempfile.TemporaryDirectory() as tmp:
            recovery.verify(recovery.path_for(self.data,m["id"]),Path(tmp))
            with sqlite3.connect(Path(tmp)/"rooms.db") as db:
                self.assertEqual(db.execute("SELECT id FROM rooms").fetchall(),[(self.rid,)])
        with sqlite3.connect(self.data/"rooms.db") as db:
            db.execute("UPDATE rooms SET name='Changed'")
        recovery.stage_restore(self.data,m["id"])
        recovery.apply_pending(self.data)
        with sqlite3.connect(self.data/"rooms.db") as db:
            self.assertEqual(dict(db.execute("SELECT id,name FROM rooms")),{self.rid:"Original",self.other:"Changed"})
    def test_profile_restore(self):
        m=recovery.create(self.data,"profile",self.rid)
        (self.profile/"cookies").write_text("changed")
        recovery.stage_restore(self.data,m["id"])
        recovery.apply_pending(self.data)
        self.assertEqual((self.profile/"cookies").read_text(),"original")
    def test_corruption(self):
        m=recovery.create(self.data)
        p=recovery.path_for(self.data,m["id"])
        bad=self.data/"bad.zip"
        with zipfile.ZipFile(p) as src,zipfile.ZipFile(bad,"w") as dst:
            for n in src.namelist(): dst.writestr(n,b"changed" if n=="deployment.json" else src.read(n))
        with self.assertRaises(ValueError): recovery.verify(bad)
    def test_traversal(self):
        for n in ("../escape","/etc/passwd","profiles/../../escape","profiles//bad","profiles\\bad"):
            with self.assertRaises(ValueError): recovery.safe_name(n)
    def test_retention(self):
        manual=recovery.create(self.data)
        recovery.create(self.data,automatic=True)
        recovery.create(self.data,automatic=True)
        recovery.prune(self.data,1)
        rows=recovery.listing(self.data)
        self.assertEqual(len(rows),2)
        self.assertIn(manual["id"],[r["id"] for r in rows])
if __name__=="__main__": unittest.main()
