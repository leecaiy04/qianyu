import os
import tempfile
import unittest
from unittest.mock import patch

from extensions import rank_tags
from library import Library


class Recommendations(unittest.TestCase):
    def test_ranking(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'XDG_DATA_HOME':home, 'LOCALAPPDATA':home}):
            library = Library(os.path.join(home,'资料'))
            try:
                paths = ['项目/报销.pdf','项目/a','项目/b','项目/子/c']
                library.sync({path:('1',str(index),20,10) for index,path in enumerate(paths)})
                ids = {row['path']:row['id'] for row in library.files()}
                target = ids[paths[0]]
                for index in range(90):
                    library.save_tag('a'+str(index))
                finance = library.save_tag('财务',aliases='发票，报销')
                common = library.save_tag('常用')
                body = library.save_tag('采购')
                library.folder_tag('项目',library.save_tag('项目'))
                library.assign([ids[path] for path in paths[1:]],[common])
                with library.db:
                    library.db.execute('INSERT INTO documents VALUES(?,?)',(target,'采购'))
                row = next(row for row in library.files() if row['id']==target)
                ranked = rank_tags(library.database,row,library.tags(),lambda:False)
                self.assertEqual([(key,score) for key,score,_ in ranked if score],[(finance,10),(body,4),(common,2)])
                library.assign([target],[finance])
                library.undo()
                self.assertFalse(library.db.execute('SELECT 1 FROM links WHERE file=?',(target,)).fetchone())
            finally:
                library.db.close()
