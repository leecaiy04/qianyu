import unittest

from library import filter_files, split_query, inline_tags, related_tags


class TagSearch(unittest.TestCase):
    def setUp(self):
        self.tags = {
            1: dict(name='工作', category='', aliases=''),
            2: dict(name='通知', category='工作 / 公文', aliases='通告'),
            3: dict(name='工作组', category='', aliases=''),
            4: dict(name='归档', category='状态', aliases=''),
            5: dict(name='PDF', category='工作/资料', aliases=''),
        }
        self.rows = [dict(id=index,path='预算.txt',tags=frozenset(keys),note='tag:工作',missing=False)
                     for index,keys in enumerate([{1},{2},{3},{2,4},{5},set()])]

    def search(self, query, hits=None):
        return [row['id'] for row in filter_files(self.rows,self.tags,query=query,hits=hits)]

    def test_branch(self):
        self.assertEqual(self.search('tag:#工作'), [0,1,3,4])
        self.assertEqual(self.search('tag:工作/公文 -tag:归档 预算'), [1])
        self.assertEqual(self.search('tag:工作 tag:状态'), [3])
        self.assertEqual(self.search('tag:工作/资料/pdf'), [4])
        self.assertEqual(self.search('-tag:工作'), [2,5])

    def test_text_is_not_a_tag(self):
        self.assertEqual(split_query('tag:工作 细则')[0], ['细则'])
        self.assertEqual(self.search('tag:工作 细则', {1:set(),2:set()}), [1])
        self.assertEqual(self.search('通告'), [1,3])
        self.assertEqual(self.search('tag:通告'), [])

    def test_inline(self):
        text = r'#工作/公文 #TODO #todo #2026 #一季度 foo#anchor /#section \#跳过 #待办-本周'
        self.assertEqual(list(inline_tags(text)), ['工作/公文','TODO','一季度','待办-本周'])

    def test_related(self):
        self.rows.append(dict(tags={2,3},missing=True))
        self.assertEqual(related_tags(self.rows,2,lambda:False), [(4,1)])
        self.assertEqual(related_tags(self.rows,2,lambda:True), [])
