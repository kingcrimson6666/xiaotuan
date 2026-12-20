import json, sqlite3, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import importlib.util
from assistant import memory, items
from datetime import datetime, timezone

class ProviderTest(unittest.TestCase):
    def test_first_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/"test.sqlite"
            db=sqlite3.connect(path)
            db.row_factory=sqlite3.Row
            memory.initialize(db)
            items.initialize(db)
            db.execute("CREATE TABLE hermes_bindings(account,conversation_id,logical_id)")
            db.execute("INSERT INTO hermes_bindings VALUES('a','1','real')")
            now=datetime.now(timezone.utc).isoformat()
            for account,city in [('a','杭州'),('b','南京')]:
                memory.ingest(db,account,'1','s','user','我住在'+city,now)
            db.commit()
            spec=importlib.util.spec_from_file_location('pa_provider','deploy/pa_memory_provider.py')
            module=importlib.util.module_from_spec(spec)
            with patch.dict('sys.modules',{'agent.memory_provider':SimpleNamespace(MemoryProvider=object)}):
                spec.loader.exec_module(module)
            (root/'pa.json').write_text(json.dumps(dict(account='a',database=str(path),root=str(Path.cwd()))))
            module.CONFIG=root/'pa.json'
            provider=module.PersonalMemory()
            provider.initialize('real')
            self.assertFalse(provider.prefetch('我住在哪里',session_id='real'))
            guard=patch.dict("sys.modules",{"agent.turn_context":SimpleNamespace(PA_EPHEMERAL_VERSION=1)})
            guard.start()
            self.addCleanup(guard.stop)
            self.assertEqual(provider.prefetch('我住在哪里',session_id='bad'),'')
            with patch.object(memory,'recall',side_effect=sqlite3.OperationalError('interrupted')):
                self.assertEqual(provider.prefetch('以前两次报价的差额',session_id='real'),'')
                self.assertEqual(provider.prefetch('一小时有几分钟',session_id='real'),'')
            answer=provider.prefetch('我住在哪里',session_id='real')
            self.assertIn('杭州',answer)
            self.assertNotIn('南京',answer)
            self.assertNotIn('杭州',provider.prefetch('我住在杭州',session_id='real'))
            memory.command(db,'a','forget',memory.listing(db,'a',now)[0]['id'],{},now)
            db.commit()
            self.assertNotIn('杭州',provider.prefetch('我住在哪里',session_id='real'))
            db.close()
